"""Serviço por trás de POST /search: roteamento por domínio + busca híbrida + aspects + cálculo.

A API não gera texto: devolve evidências estruturadas para o LLM consumidor raciocinar e citar.
"""

from __future__ import annotations

from dataclasses import asdict

from sqlalchemy import select

from kc.agents.router import route
from kc.agents.tools import AspectFilter, FilterError, Hit, search, sheet_query, user_principals, who_owns
from kc.api.schemas import SearchRequest, SearchResponse
from kc.aspects import REGISTRY
from kc.db import session_scope
from kc.models import Asset, Domain, Team
from kc.pipeline import aspect_store

INSTRUCTIONS = (
    "Responda somente com base em `results` e `computed`. Cite cada afirmação com `asset.uri`. "
    "Valores em `computed` foram calculados deterministicamente sobre a planilha: prefira-os a fazer contas. "
    "Use `owners` para indicar quem procurar. Se `results` estiver vazio, o conteúdo pode não existir "
    "ou o usuário pode não ter permissão: diga isso, sem especular."
)


def _aspect_selection(include) -> list[str]:
    if include == "none":
        return []
    if include == "all":
        return list(REGISTRY)
    if include == "default":
        return [s for s, t in REGISTRY.items() if not t.heavy]
    unknown = [s for s in include if s not in REGISTRY]
    if unknown:
        raise FilterError(f"aspects desconhecidos: {unknown}")
    return list(include)


def _group(hits: list[Hit], top_k: int, per_asset: int) -> list[tuple[int, float, list[Hit]]]:
    groups: dict[int, list[Hit]] = {}
    for h in hits:
        groups.setdefault(h.asset_id, []).append(h)
    ranked = [(aid, sum(x.score for x in hs[:3]), hs[:per_asset]) for aid, hs in groups.items()]
    ranked.sort(key=lambda t: t[1], reverse=True)
    return ranked[:top_k]


def semantic_search(req: SearchRequest, caller_email: str | None) -> SearchResponse:
    filters = [AspectFilter(f.aspect, f.field, f.op, f.value) for f in req.aspect_filters]
    selection = _aspect_selection(req.include_aspects)
    pool = req.top_k * 5

    with session_scope() as s:
        principals = user_principals(s, caller_email)
        domains = {d.id: d for d in s.scalars(select(Domain))}
        teams = {t.id: t.slug for t in s.scalars(select(Team))}
        routing: list[dict] = []

        if req.domains:
            by_slug = {d.slug: d for d in domains.values()}
            unknown = [x for x in req.domains if x not in by_slug]
            if unknown:
                raise FilterError(f"domínios desconhecidos: {unknown}")
            ids = [by_slug[x].id for x in req.domains]
            mode, scope = "explicit", [{"slug": x, "name": by_slug[x].name} for x in req.domains]
            hits = search(s, req.query, principals, ids, pool, kinds=req.kinds, filters=filters)
        elif req.auto_route:
            r = route(s, req.query, principals, req.kinds, filters)
            routing = [asdict(d) for d in r.ranking[:5]]
            ids = [d.domain_id for d in r.selected]
            scope = [{"slug": d.slug, "name": d.name, "score": d.score} for d in r.selected]
            hits = [h for h in r.hits if h.domain_id in ids]
            if ids and len({h.asset_id for h in hits}) < req.top_k:
                hits = search(s, req.query, principals, ids, pool, query_vec=r.query_vec, kinds=req.kinds, filters=filters)
            mode = "auto"
            if not hits:  # roteador não achou nada acessível no domínio: busca global
                hits, mode, scope = r.hits, "auto_fallback_global", []
        else:
            mode, scope = "global", []
            hits = search(s, req.query, principals, None, pool, kinds=req.kinds, filters=filters)

        grouped = _group(hits, req.top_k, req.snippets_per_asset)
        asset_ids = [aid for aid, _, _ in grouped]
        assets = {a.id: a for a in s.scalars(select(Asset).where(Asset.id.in_(asset_ids)))} if asset_ids else {}
        aspects = aspect_store.load_many(s, asset_ids, selection)

        results = []
        for aid, score, hs in grouped:
            a = assets[aid]
            results.append(
                {
                    "asset": {
                        "id": a.id, "title": a.title, "kind": a.kind, "uri": a.uri,
                        "domain": domains[a.domain_id].slug if a.domain_id in domains else None,
                        "team": teams.get(a.team_id), "status": a.status, "description": a.description,
                    },
                    "score": round(score, 6),
                    "matches": [
                        {
                            "text": h.text,
                            "source": f"aspect:{h.meta.get('aspect')}" if h.meta.get("part") == "aspect" else "content",
                            "score": round(h.score, 6),
                            "location": {k: v for k, v in h.meta.items() if k not in ("part", "aspect")},
                        }
                        for h in hs
                    ],
                    "aspects": aspects.get(aid, {}),
                }
            )

        computed = []
        if req.compute:
            for aid in [aid for aid in asset_ids if assets[aid].kind == "sheet"][:3]:
                data = aspect_store.load(s, aid, ["sheets.data"]).get("sheets.data")
                t = sheet_query(data, req.query)
                if t is not None:
                    computed.append({"asset_id": aid, "asset_title": assets[aid].title, **asdict(t)})
                    computed[-1].pop("extras", None)

        owner_domains = [d["slug"] for d in scope] or list(dict.fromkeys(r["asset"]["domain"] for r in results if r["asset"]["domain"]))
        owners = []
        for slug in owner_domains[:3]:
            dom = next((d for d in domains.values() if d.slug == slug), None)
            o = who_owns(s, dom.id) if dom else None
            if o:
                owners.append({"domain": slug, "team": o["team"], "team_slug": o["team_slug"], "slack_channel": o["slack_channel"], "lead": o["lead"]})

    return SearchResponse(
        query=req.query,
        scope={"mode": mode, "domains": scope},
        routing=routing,
        results=results,
        computed=computed,
        owners=owners,
        instructions=INSTRUCTIONS,
    )
