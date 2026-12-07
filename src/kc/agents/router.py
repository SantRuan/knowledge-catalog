"""Roteador: decide qual(is) domínio(s) responde(m) ao prompt do usuário.

score = 0.35·sim(centroide) + 0.65·evidência(melhor trecho acessível) + bônus(menção/palavra-chave)
O LLM só entra como desempate quando os dois primeiros estão muito próximos.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from kc.agents.tools import AspectFilter, Hit, search
from kc.ai.providers import get_embeddings, get_llm
from kc.ai.text import normalize
from kc.config import get_settings
from kc.db import vec_literal
from kc.models import Domain, GlossaryTerm, Team


@dataclass
class DomainScore:
    domain_id: int
    slug: str
    name: str
    score: float
    centroid_sim: float
    evidence: float
    bonus: float


@dataclass
class Route:
    selected: list[DomainScore]
    ranking: list[DomainScore]
    hits: list[Hit]
    query_vec: list[float]


def _mentions(qn: str, term: str) -> bool:
    t = normalize(term).strip()
    return bool(t) and re.search(rf"\b{re.escape(t)}\b", qn) is not None


def route(
    session: Session,
    question: str,
    principals: list[str],
    kinds: list[str] | None = None,
    filters: list[AspectFilter] | None = None,
) -> Route:
    settings = get_settings()
    qv = get_embeddings().embed([question])[0]
    qn = normalize(question)

    domains = session.execute(
        text(
            """
            SELECT d.id, d.slug, d.name, d.keywords,
                   coalesce(1 - (d.centroid <=> CAST(:v AS vector)), 0) AS sim
            FROM domains d
            """
        ),
        {"v": vec_literal(qv)},
    ).all()
    glossary: dict[int, list[str]] = {}
    for g in session.execute(select(GlossaryTerm.domain_id, GlossaryTerm.term)):
        glossary.setdefault(g.domain_id, []).append(g.term)
    team_names: dict[int, list[str]] = {}
    for t in session.execute(select(Team.domain_id, Team.name, Team.slug)):
        if t.domain_id:
            team_names.setdefault(t.domain_id, []).extend([t.name, t.slug])

    hits = search(session, question, principals, k=40, query_vec=qv, kinds=kinds, filters=filters)
    evidence: dict[int, float] = {}
    for h in hits:
        if h.domain_id is not None:
            evidence[h.domain_id] = max(evidence.get(h.domain_id, 0.0), h.vec_sim)

    ranking: list[DomainScore] = []
    for d in domains:
        bonus = 0.0
        if any(_mentions(qn, n) for n in team_names.get(d.id, []) + [d.name]):
            bonus += 0.3  # "no time de pricing..." — menção explícita
        kw = sum(_mentions(qn, k) for k in (d.keywords or []) + glossary.get(d.id, []))
        bonus += min(0.2, 0.07 * kw)
        ev = evidence.get(d.id, 0.0)
        score = 0.35 * float(d.sim) + 0.65 * ev + bonus
        ranking.append(DomainScore(d.id, d.slug, d.name, round(score, 4), round(float(d.sim), 4), round(ev, 4), bonus))
    ranking.sort(key=lambda r: r.score, reverse=True)
    ranking = [r for r in ranking if r.score > 0]
    if not ranking:
        return Route([], [], hits, qv)

    top = ranking[0]
    selected = [r for r in ranking if top.score - r.score <= settings.router_multi_domain_margin][:3]

    llm = get_llm()
    if llm.name != "mock" and len(selected) > 1:
        names = dict(session.execute(select(Domain.slug, Domain.description).where(Domain.slug.in_([r.slug for r in selected]))).all())
        picked = llm.pick(question, names)
        if picked:
            selected = [r for r in selected if r.slug == picked]
    return Route(selected, ranking, hits, qv)
