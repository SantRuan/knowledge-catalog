"""Agente de domínio: roteia, recupera com ACL, consulta planilhas e responde com citações."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field

from sqlalchemy import select

from kc.agents.router import route
from kc.agents.tools import Hit, TabularResult, search, sheet_query, user_principals, who_owns
from kc.ai.providers import get_llm
from kc.db import session_scope
from kc.models import Asset, Domain

OP_LABEL = {"avg": "média", "sum": "soma", "max": "máximo", "min": "mínimo", "count": "contagem"}

SYSTEM = (
    "Você é o agente de conhecimento do domínio {domain} da empresa. "
    "Responda em português, de forma objetiva, usando APENAS o contexto fornecido. "
    "Cite as fontes no formato [n]. Se o contexto não bastar, diga o que falta e quem procurar."
)


@dataclass
class Citation:
    n: int
    asset_id: int
    title: str
    uri: str
    snippet: str


@dataclass
class AgentAnswer:
    question: str
    domains: list[dict]
    answer: str
    citations: list[Citation] = field(default_factory=list)
    tabular: dict | None = None
    owner: dict | None = None
    routing: list[dict] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


def _fmt_tabular(t: TabularResult, title: str) -> str:
    filt = ", ".join(f"{k} = {v}" for k, v in t.filters.items()) or "todas as linhas"
    what = OP_LABEL[t.op] + (f" de {t.column}" if t.column else "")
    extra = f" ({t.label})" if t.label else ""
    return f"{what} para {filt}: **{t.value}**{extra} — {t.n_rows} linha(s) da aba '{t.sheet}' de '{title}'."


def _citations(hits: list[Hit], limit: int = 5) -> list[Citation]:
    out, seen = [], set()
    for h in hits:
        if h.asset_id in seen:
            continue
        seen.add(h.asset_id)
        snippet = " ".join(h.text.split())[:240]
        out.append(Citation(len(out) + 1, h.asset_id, h.title, h.uri, snippet))
        if len(out) == limit:
            break
    return out


def ask(question: str, user_email: str | None, domain_slug: str | None = None) -> AgentAnswer:
    with session_scope() as s:
        principals = user_principals(s, user_email)
        if domain_slug:
            dom = s.scalar(select(Domain).where(Domain.slug == domain_slug))
            if dom is None:
                return AgentAnswer(question, [], f"Domínio '{domain_slug}' não existe.")
            selected = [{"slug": dom.slug, "name": dom.name, "domain_id": dom.id, "score": 1.0}]
            hits = search(s, question, principals, domain_ids=[dom.id], k=8)
            routing: list[dict] = []
        else:
            r = route(s, question, principals)
            selected = [{"slug": d.slug, "name": d.name, "domain_id": d.domain_id, "score": d.score} for d in r.selected]
            routing = [asdict(d) for d in r.ranking[:5]]
            ids = [d["domain_id"] for d in selected]
            hits = [h for h in r.hits if h.domain_id in ids][:8] if ids else []
            if ids and len(hits) < 3:  # complementa dentro do(s) domínio(s) escolhido(s)
                hits = search(s, question, principals, domain_ids=ids, k=8, query_vec=r.query_vec)

        if not hits:
            return AgentAnswer(
                question,
                selected,
                "Não encontrei conteúdo acessível a você sobre isso no catálogo. "
                "Pode ser que o material não exista, ainda não esteja indexado ou você não tenha permissão.",
                routing=routing,
            )

        # ferramenta tabular: tenta nas planilhas que apareceram na recuperação
        tabular, tab_title = None, None
        sheet_ids = list(dict.fromkeys(h.asset_id for h in hits if h.kind == "sheet"))[:3]
        for aid in sheet_ids:
            a = s.get(Asset, aid)
            t = sheet_query(a.structured, question)
            if t is not None:
                tabular, tab_title = t, a.title
                break

        owner = who_owns(s, selected[0]["domain_id"]) if selected else None
        cits = _citations(hits)

    domain_names = ", ".join(d["name"] for d in selected) or "geral"
    draft_lines = []
    if tabular:
        draft_lines.append("Resultado calculado na planilha: " + _fmt_tabular(tabular, tab_title))
    draft_lines.append("Trechos mais relevantes:")
    draft_lines += [f"[{c.n}] {c.title}: {c.snippet}" for c in cits[:3]]
    if owner:
        lead = f", liderado por {owner['lead']['name']}" if owner.get("lead") else ""
        chan = f" ({owner['slack_channel']})" if owner.get("slack_channel") else ""
        draft_lines.append(f"Responsável pelo domínio: time {owner['team']}{chan}{lead}.")
    draft = "\n".join(draft_lines)

    context = "\n\n".join(f"[{c.n}] {c.title} ({c.uri})\n{c.snippet}" for c in cits)
    if tabular:
        context += "\n\nRESULTADO_TABULAR: " + _fmt_tabular(tabular, tab_title)
    prompt = f"Contexto:\n{context}\n\nPergunta: {question}"
    answer = get_llm().generate(SYSTEM.format(domain=domain_names), prompt, fallback=draft)

    return AgentAnswer(
        question=question,
        domains=selected,
        answer=answer,
        citations=cits,
        tabular=asdict(tabular) | {"asset_title": tab_title} if tabular else None,
        owner=owner,
        routing=routing,
    )
