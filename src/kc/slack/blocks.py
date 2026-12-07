"""Montagem de mensagens Block Kit (funções puras, testáveis sem Slack)."""

from __future__ import annotations

import json

from kc.agents.domain_agent import AgentAnswer


def answer_blocks(a: AgentAnswer) -> list[dict]:
    domains = ", ".join(f"`{d['slug']}`" for d in a.domains) or "_nenhum_"
    blocks: list[dict] = [
        {"type": "context", "elements": [{"type": "mrkdwn", "text": f":compass: Domínio(s): {domains}"}]},
        {"type": "section", "text": {"type": "mrkdwn", "text": a.answer[:2900]}},
    ]
    if a.citations:
        links = "\n".join(f"[{c.n}] <{c.uri}|{c.title}>" for c in a.citations)
        blocks.append({"type": "context", "elements": [{"type": "mrkdwn", "text": f"Fontes:\n{links}"[:2900]}]})
    return blocks


def review_blocks(event: dict) -> list[dict]:
    """Pede ao dono que confirme o domínio de um ativo com baixa confiança (1 clique)."""
    cands = event.get("candidates") or []
    buttons = [
        {
            "type": "button",
            "text": {"type": "plain_text", "text": c["name"][:70]},
            "action_id": f"kc_confirm_domain_{i}",
            "value": json.dumps({"asset_id": event["asset_id"], "slug": c["slug"]}),
            **({"style": "primary"} if i == 0 else {}),
        }
        for i, c in enumerate(cands[:4])
    ]
    blocks: list[dict] = [
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": f":label: Não tenho certeza de qual time é dono de <{event.get('uri', '')}|{event.get('title', 'arquivo')}>. "
                "A qual domínio ele pertence?",
            },
        }
    ]
    if buttons:
        blocks.append({"type": "actions", "elements": buttons})
    return blocks


def hygiene_text(event: dict) -> str:
    title, uri = event.get("title", "arquivo"), event.get("uri", "")
    if event["kind"] == "asset.stale":
        return f":hourglass: <{uri}|{title}> não é atualizado há muito tempo. Ainda está válido?"
    if event["kind"] == "asset.orphan_owner":
        return f":ghost: <{uri}|{title}> pertence a {event.get('owner_email')}, que não está mais ativo. Quem assume?"
    return title
