"""Ferramentas dos agentes. Toda leitura passa pelo filtro de ACL do usuário."""

from __future__ import annotations

import re
import statistics
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from kc.ai.providers import get_embeddings
from kc.ai.text import STOPWORDS, normalize, stem, tokens
from kc.db import vec_literal
from kc.models import Asset, AssetAcl, Domain, Person, Team


# --------------------------------------------------------------------------- identidade/ACL
def user_principals(session: Session, email: str | None) -> list[str]:
    if not email:
        return ["anyone"]
    email = email.lower()
    out = {f"user:{email}", f"domain:{email.split('@')[-1]}", "anyone"}
    groups = session.scalar(select(Person.groups).where(Person.email == email, Person.active.is_(True)))
    out |= {f"group:{g}" for g in groups or []}
    return sorted(out)


def can_read(session: Session, asset_id: int, principals: list[str]) -> bool:
    return bool(
        session.scalar(
            select(func.count()).select_from(AssetAcl).where(AssetAcl.asset_id == asset_id, AssetAcl.principal.in_(principals))
        )
    )


# --------------------------------------------------------------------------- busca híbrida
@dataclass
class Hit:
    chunk_id: int
    asset_id: int
    title: str
    uri: str
    kind: str
    domain_id: int | None
    text: str
    meta: dict
    score: float
    vec_sim: float


def tsquery_for(q: str) -> str:
    toks = sorted({stem(t) for t in tokens(q)})
    return " | ".join(f"{t}:*" for t in toks)


@dataclass
class AspectFilter:
    """Filtro sobre um aspect: aspect existe e (opcionalmente) data[field] <op> value."""

    aspect: str
    field: str | None = None
    op: str = "exists"  # exists | eq | ne | in | contains | gte | lte
    value: Any = None


FILTER_OPS = {"exists", "eq", "ne", "in", "contains", "gte", "lte"}


class FilterError(ValueError):
    pass


def compile_filters(filters: list[AspectFilter]) -> tuple[str, dict]:
    """Gera SQL seguro: slug/campo validados contra o registro de aspects; valores sempre como bind."""
    from kc.aspects import REGISTRY

    clauses, params = [], {}
    for i, f in enumerate(filters):
        t = REGISTRY.get(f.aspect)
        if t is None:
            raise FilterError(f"aspect desconhecido: {f.aspect}")
        if f.op not in FILTER_OPS:
            raise FilterError(f"operador inválido: {f.op}")
        params[f"fa{i}"] = f.aspect
        cond = ""
        if f.op != "exists":
            if f.field not in t.fields:
                raise FilterError(f"campo '{f.field}' não existe em {f.aspect}; campos: {sorted(t.fields)}")
            params[f"ff{i}"] = f.field
            params[f"fv{i}"] = f.value
            if f.op == "eq":
                cond = f"AND x.data->>:ff{i} = CAST(:fv{i} AS text)"
                params[f"fv{i}"] = _as_text(f.value)
            elif f.op == "ne":
                cond = f"AND x.data->>:ff{i} IS DISTINCT FROM CAST(:fv{i} AS text)"
                params[f"fv{i}"] = _as_text(f.value)
            elif f.op == "in":
                if not isinstance(f.value, list):
                    raise FilterError("'in' exige lista")
                cond = f"AND x.data->>:ff{i} = ANY(CAST(:fv{i} AS text[]))"
                params[f"fv{i}"] = [_as_text(v) for v in f.value]
            elif f.op == "contains":  # elemento de array (ex.: drive.sharing.principals)
                cond = f"AND jsonb_exists(x.data->:ff{i}, CAST(:fv{i} AS text))"
            elif f.op in ("gte", "lte"):
                cmp = ">=" if f.op == "gte" else "<="
                if isinstance(f.value, (int, float)) and not isinstance(f.value, bool):
                    cond = f"AND (x.data->>:ff{i})::numeric {cmp} CAST(:fv{i} AS numeric)"
                else:  # datas ISO-8601 comparam como texto
                    cond = f"AND x.data->>:ff{i} {cmp} CAST(:fv{i} AS text)"
        clauses.append(
            f"EXISTS (SELECT 1 FROM asset_aspects x WHERE x.asset_id = a.id AND x.aspect_type = :fa{i} {cond})"
        )
    return (" AND " + " AND ".join(clauses)) if clauses else "", params


def _as_text(v: Any) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    return str(v)


def search(
    session: Session,
    query: str,
    principals: list[str],
    domain_ids: list[int] | None = None,
    k: int = 8,
    query_vec: list[float] | None = None,
    kinds: list[str] | None = None,
    filters: list[AspectFilter] | None = None,
) -> list[Hit]:
    """Vetorial (pgvector) + lexical (tsvector) fundidos por Reciprocal Rank Fusion.

    Busca sobre chunks de conteúdo E de aspects; ACL, domínio, tipo e filtros de aspect são aplicados antes do ranking.
    """
    v = query_vec or get_embeddings().embed([query])[0]
    tq = tsquery_for(query)
    filter_sql, filter_params = compile_filters(filters or [])
    rows = session.execute(
        text(
            f"""
            WITH allowed AS (
              SELECT DISTINCT asset_id FROM asset_acl WHERE principal = ANY(:p)
            ),
            base AS (
              SELECT c.id, c.asset_id, c.text, c.meta, c.embedding, c.tsv,
                     a.title, a.uri, a.kind, a.domain_id
              FROM chunks c
              JOIN assets a ON a.id = c.asset_id
              WHERE a.status <> 'deleted'
                AND c.asset_id IN (SELECT asset_id FROM allowed)
                AND (CAST(:d AS int[]) IS NULL OR a.domain_id = ANY(CAST(:d AS int[])))
                AND (CAST(:kinds AS text[]) IS NULL OR a.kind = ANY(CAST(:kinds AS text[])))
                {filter_sql}
            ),
            vec AS (
              SELECT id, 1 - (embedding <=> CAST(:v AS vector)) AS sim,
                     row_number() OVER (ORDER BY embedding <=> CAST(:v AS vector)) AS r
              FROM base ORDER BY embedding <=> CAST(:v AS vector) LIMIT 60
            ),
            kw AS (
              SELECT id, row_number() OVER (ORDER BY ts_rank_cd(tsv, to_tsquery('simple', :tq)) DESC) AS r
              FROM base WHERE :tq <> '' AND tsv @@ to_tsquery('simple', :tq) LIMIT 60
            ),
            fused AS (
              SELECT id, sum(score) AS score FROM (
                SELECT id, 1.0 / (60 + r) AS score FROM vec
                UNION ALL SELECT id, 1.0 / (60 + r) FROM kw
              ) u GROUP BY id
            )
            SELECT b.id, b.asset_id, b.title, b.uri, b.kind, b.domain_id, b.text, b.meta,
                   f.score, coalesce(vec.sim, 0) AS vec_sim
            FROM fused f JOIN base b ON b.id = f.id LEFT JOIN vec ON vec.id = f.id
            ORDER BY f.score DESC LIMIT :k
            """
        ),
        {"p": principals, "d": domain_ids, "kinds": kinds, "v": vec_literal(v), "tq": tq, "k": k, **filter_params},
    ).all()
    return [
        Hit(r.id, r.asset_id, r.title, r.uri, r.kind, r.domain_id, r.text, r.meta or {}, float(r.score), float(r.vec_sim))
        for r in rows
    ]


# --------------------------------------------------------------------------- dados tabulares
OPS = {
    "avg": ["media", "medio", "average", "mean"],
    "sum": ["soma", "total", "somatorio", "sum"],
    "max": ["maior", "maximo", "max", "mais alto", "mais alta", "mais caro"],
    "min": ["menor", "minimo", "min", "mais baixo", "mais baixa", "mais barato"],
    "count": ["quantos", "quantas", "quantidade", "numero de", "count"],
}


def _detect_op(qn: str) -> str | None:
    for op, words in OPS.items():
        if any(re.search(rf"\b{re.escape(w)}\b", qn) for w in words):
            return op
    return None


def _is_num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


@dataclass
class TabularResult:
    sheet: str
    op: str
    column: str | None
    filters: dict[str, str]
    value: float | int | None
    n_rows: int
    label: str | None = None
    extras: dict = field(default_factory=dict)


def sheet_query(sheets_data: dict | None, question: str) -> TabularResult | None:
    """Sobre o aspect `sheets.data`: responde agregações simples (média/soma/máx/mín/contagem) com filtros por igualdade."""
    if not sheets_data:
        return None
    qn = normalize(question)
    op = _detect_op(qn)
    if op is None:
        return None
    qstems = {stem(t) for t in tokens(question)}
    best: TabularResult | None = None
    best_score = -1
    for sh in sheets_data.get("sheets", []):
        cols, rows = sh["columns"], sh["rows"]
        numeric, categorical = [], []
        for i, c in enumerate(cols):
            vals = [r[i] for r in rows if i < len(r) and r[i] is not None]
            (numeric if vals and all(_is_num(v) for v in vals) else categorical).append(i)

        filters: dict[int, str] = {}
        for i in categorical:
            for val in {str(r[i]) for r in rows if i < len(r) and r[i] is not None}:
                nv = normalize(val).strip()
                if len(nv) < 2 or nv in STOPWORDS:  # evita casar "a", "de"... com valores curtos
                    continue
                if re.search(rf"\b{re.escape(nv)}\b", qn):
                    filters[i] = val

        col_idx, col_score = None, 0
        for i in numeric:
            score = len(qstems & {stem(t) for t in tokens(cols[i].replace("_", " "))})
            if score > col_score:
                col_idx, col_score = i, score
        if col_idx is None and op != "count":
            continue

        sel = [r for r in rows if all(i < len(r) and str(r[i]) == v for i, v in filters.items())]
        value, label = None, None
        if op == "count":
            value = len(sel)
        else:
            nums = [(r[col_idx], r) for r in sel if col_idx < len(r) and _is_num(r[col_idx])]
            if not nums:
                continue
            xs = [x for x, _ in nums]
            if op == "avg":
                value = round(statistics.fmean(xs), 2)
            elif op == "sum":
                value = round(sum(xs), 2)
            else:
                x, row = (max if op == "max" else min)(nums, key=lambda t: t[0])
                value = x
                label = " / ".join(str(row[i]) for i in categorical[:2] if i < len(row))
        score = col_score * 2 + len(filters)
        if score > best_score:
            best_score = score
            best = TabularResult(
                sheet=sh["name"],
                op=op,
                column=cols[col_idx] if col_idx is not None else None,
                filters={cols[i]: v for i, v in filters.items()},
                value=value,
                n_rows=len(sel),
                label=label,
            )
    return best


# --------------------------------------------------------------------------- donos/hierarquia
def who_owns(session: Session, domain_id: int) -> dict | None:
    team = session.scalar(select(Team).where(Team.domain_id == domain_id).order_by(Team.id).limit(1))
    if team is None:
        return None
    people = session.scalars(select(Person).where(Person.team_id == team.id, Person.active.is_(True))).all()
    emails = {p.email for p in people}
    # gestor = membro cujo gestor está fora do time (ou o gestor de alguém do time)
    lead = next((p for p in people if p.manager_email not in emails), None)
    return {
        "team": team.name,
        "team_slug": team.slug,
        "slack_channel": team.slack_channel,
        "lead": {"name": lead.name, "email": lead.email, "title": lead.title} if lead else None,
        "members": [{"name": p.name, "email": p.email, "title": p.title} for p in people],
    }


def team_tree(session: Session, slug: str) -> dict | None:
    team = session.scalar(select(Team).where(Team.slug == slug))
    if team is None:
        return None
    chain, cur = [], team
    while cur.parent_team_id:
        cur = session.get(Team, cur.parent_team_id)
        chain.insert(0, {"slug": cur.slug, "name": cur.name})
    children = session.scalars(select(Team).where(Team.parent_team_id == team.id)).all()
    people = session.scalars(select(Person).where(Person.team_id == team.id, Person.active.is_(True))).all()
    n_assets = session.scalar(
        select(func.count()).select_from(Asset).where(Asset.team_id == team.id, Asset.status != "deleted")
    )
    dom = session.get(Domain, team.domain_id) if team.domain_id else None
    return {
        "team": {"slug": team.slug, "name": team.name, "org_unit_path": team.org_unit_path, "slack_channel": team.slack_channel},
        "domain": {"slug": dom.slug, "name": dom.name, "description": dom.description} if dom else None,
        "ancestors": chain,
        "children": [{"slug": c.slug, "name": c.name} for c in children],
        "people": [{"name": p.name, "email": p.email, "title": p.title, "manager": p.manager_email} for p in people],
        "assets": n_assets,
    }
