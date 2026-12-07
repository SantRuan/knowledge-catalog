"""Atribuição automática de time/domínio a um ativo.

Ordem (do mais confiável ao menos):
  1. source_map  — Shared Drive/pasta mapeada para o time (confiança 1.0)
  2. owner_team  — time do dono do arquivo segundo o Directory (0.9)
  3. semantic    — similaridade com o centroide de cada domínio (+ LLM só no empate)
Abaixo de KC_CLASSIFY_MIN_CONFIDENCE o ativo fica `pending_review` e o dono é
consultado no Slack com um clique. Esse é o único ponto de intervenção humana.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import or_, select, text
from sqlalchemy.orm import Session

from kc.ai.providers import get_llm
from kc.connectors.base import RawDocument
from kc.db import vec_literal
from kc.models import Domain, Person, Team, TeamSource

TRUSTED_METHODS = ("source_map", "owner_team", "manual")


@dataclass
class Classification:
    team_id: int | None
    domain_id: int | None
    method: str
    confidence: float
    candidates: list[dict] | None = None


def semantic_confidence(sims: list[float]) -> float:
    """Confiança pela margem entre o 1º e o 2º domínio, penalizada se o 1º é fraco."""
    if not sims or sims[0] <= 0:
        return 0.0
    top = sims[0]
    second = max(sims[1], 0.0) if len(sims) > 1 else 0.0
    ratio = top / (top + second) if (top + second) > 0 else 1.0
    strength = min(1.0, top / 0.15)
    return round(ratio * strength, 3)


def _team_domain(session: Session, team_id: int) -> int | None:
    # sobe a hierarquia até achar um time com domínio
    seen = set()
    while team_id and team_id not in seen:
        seen.add(team_id)
        t = session.get(Team, team_id)
        if t is None:
            return None
        if t.domain_id:
            return t.domain_id
        team_id = t.parent_team_id
    return None


def classify(session: Session, doc: RawDocument, doc_vec: list[float] | None) -> Classification:
    conds = []
    if doc.drive_id:
        conds.append((TeamSource.kind == "shared_drive") & (TeamSource.ref == doc.drive_id))
    if doc.parents:
        conds.append((TeamSource.kind == "folder") & (TeamSource.ref.in_(doc.parents)))
    if conds:
        team_id = session.scalar(select(TeamSource.team_id).where(or_(*conds)).limit(1))
        if team_id:
            return Classification(team_id, _team_domain(session, team_id), "source_map", 1.0)

    if doc.owner_email:
        team_id = session.scalar(
            select(Person.team_id).where(Person.email == doc.owner_email.lower(), Person.active.is_(True))
        )
        if team_id:
            dom = _team_domain(session, team_id)
            if dom:
                return Classification(team_id, dom, "owner_team", 0.9)

    if doc_vec is None:
        return Classification(None, None, "none", 0.0)

    rows = session.execute(
        text(
            """
            SELECT d.id, d.slug, d.name, d.description,
                   1 - (d.centroid <=> CAST(:v AS vector)) AS sim,
                   (SELECT t.id FROM teams t WHERE t.domain_id = d.id ORDER BY t.id LIMIT 1) AS team_id
            FROM domains d WHERE d.centroid IS NOT NULL
            ORDER BY sim DESC LIMIT 3
            """
        ),
        {"v": vec_literal(doc_vec)},
    ).all()
    if not rows:
        return Classification(None, None, "none", 0.0)
    sims = [float(r.sim) for r in rows]
    conf = semantic_confidence(sims)
    best = rows[0]
    candidates = [{"domain_id": r.id, "slug": r.slug, "name": r.name, "sim": round(float(r.sim), 3)} for r in rows]

    llm = get_llm()
    if llm.name != "mock" and len(rows) > 1 and conf < 0.7:
        picked = llm.pick(f"{doc.title}\n{doc.owner_email or ''}", {r.slug: f"{r.name}. {r.description}" for r in rows})
        if picked:
            best = next(r for r in rows if r.slug == picked)
            conf = max(conf, 0.6)
    return Classification(best.team_id, best.id, "semantic", conf, candidates)


def refresh_domain_centroid(session: Session, domain_id: int) -> None:
    """Centroide = média dos embeddings dos ativos confiáveis do domínio (auto-aprendizado)."""
    session.execute(
        text(
            """
            UPDATE domains d SET centroid = sub.c
            FROM (
              SELECT avg(c.embedding) AS c FROM chunks c
              JOIN assets a ON a.id = c.asset_id
              JOIN asset_aspects x ON x.asset_id = a.id AND x.aspect_type = 'kc.classification'
              WHERE a.domain_id = :d AND a.status = 'active'
                AND c.meta->>'part' = 'content'
                AND x.data->>'method' = ANY(:m)
            ) sub
            WHERE d.id = :d AND sub.c IS NOT NULL
            """
        ),
        {"d": domain_id, "m": list(TRUSTED_METHODS)},
    )


def domain_by_slug(session: Session, slug: str) -> Domain | None:
    return session.scalar(select(Domain).where(Domain.slug == slug))
