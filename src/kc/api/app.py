"""API HTTP (Cloud Run). Também recebe webhooks do Drive, push do Pub/Sub e eventos do Slack."""

from __future__ import annotations

import base64
import json
import logging

from fastapi import FastAPI, Header, HTTPException, Request, Response
from pydantic import BaseModel
from sqlalchemy import func, select

from kc.agents.domain_agent import ask
from kc.agents.tools import can_read, search, team_tree, user_principals
from kc.bus import get_bus
from kc.config import get_settings
from kc.db import session_scope
from kc.models import Asset, Domain, LineageEdge, Team
from kc.pipeline.index import handle_event
from kc.slack.bot import build_app, handle_update, slack_enabled

logging.basicConfig(level=logging.INFO)
app = FastAPI(title="Knowledge Catalog", version="0.1.0")


def _caller(user_email: str | None, iap_email: str | None) -> str | None:
    """Em produção a identidade vem do IAP (header assinado); o parâmetro é só para a POC."""
    if iap_email:
        return iap_email.split(":", 1)[-1]
    return user_email


class AskBody(BaseModel):
    question: str
    user_email: str | None = None
    domain: str | None = None


@app.get("/health")
def health() -> dict:
    with session_scope() as s:
        n = s.scalar(select(func.count()).select_from(Asset))
    return {"ok": True, "assets": n}


@app.post("/ask")
def ask_endpoint(body: AskBody, x_goog_authenticated_user_email: str | None = Header(default=None)) -> dict:
    return ask(body.question, _caller(body.user_email, x_goog_authenticated_user_email), body.domain).to_dict()


@app.get("/search")
def search_endpoint(
    q: str,
    user_email: str | None = None,
    domain: str | None = None,
    k: int = 10,
    x_goog_authenticated_user_email: str | None = Header(default=None),
) -> list[dict]:
    with session_scope() as s:
        principals = user_principals(s, _caller(user_email, x_goog_authenticated_user_email))
        ids = None
        if domain:
            d = s.scalar(select(Domain.id).where(Domain.slug == domain))
            if d is None:
                raise HTTPException(404, "domínio inexistente")
            ids = [d]
        hits = search(s, q, principals, domain_ids=ids, k=k)
    return [
        {"asset_id": h.asset_id, "title": h.title, "uri": h.uri, "kind": h.kind, "score": round(h.score, 5), "text": h.text[:400]}
        for h in hits
    ]


@app.get("/domains")
def domains() -> list[dict]:
    with session_scope() as s:
        rows = s.execute(
            select(Domain.slug, Domain.name, Domain.description, func.count(Asset.id))
            .outerjoin(Asset, (Asset.domain_id == Domain.id) & (Asset.status != "deleted"))
            .group_by(Domain.id)
            .order_by(Domain.slug)
        ).all()
    return [{"slug": r[0], "name": r[1], "description": r[2], "assets": r[3]} for r in rows]


@app.get("/teams/{slug}/tree")
def tree(slug: str) -> dict:
    with session_scope() as s:
        t = team_tree(s, slug)
    if t is None:
        raise HTTPException(404, "time inexistente")
    return t


@app.get("/assets/{asset_id}")
def asset(asset_id: int, user_email: str | None = None, x_goog_authenticated_user_email: str | None = Header(default=None)) -> dict:
    with session_scope() as s:
        a = s.get(Asset, asset_id)
        if a is None or a.status == "deleted" or not can_read(s, asset_id, user_principals(s, _caller(user_email, x_goog_authenticated_user_email))):
            raise HTTPException(404, "não encontrado")  # 404 também p/ sem permissão: não vaza existência
        team = s.get(Team, a.team_id) if a.team_id else None
        dom = s.get(Domain, a.domain_id) if a.domain_id else None
        refs = s.scalars(select(LineageEdge.dst_external_id).where(LineageEdge.src_asset_id == a.id)).all()
        return {
            "id": a.id, "title": a.title, "kind": a.kind, "uri": a.uri, "owner": a.owner_email,
            "team": team.slug if team else None, "domain": dom.slug if dom else None,
            "classification": {"method": a.classification_method, "confidence": a.classification_confidence},
            "status": a.status, "summary": a.summary, "references": refs,
            "modified_at": a.source_modified_at, "indexed_at": a.indexed_at,
        }


# ----------------------------------------------------------------------- integrações
@app.post("/webhooks/drive")
def drive_webhook(
    x_goog_resource_state: str = Header(default=""),
    x_goog_channel_token: str = Header(default=""),
) -> Response:
    """Notificação push do Drive: responde rápido e enfileira a leitura do delta."""
    secret, _, drive_id = x_goog_channel_token.partition("|")
    if not drive_id or secret != get_settings().drive_webhook_token:
        raise HTTPException(403, "token inválido")
    if x_goog_resource_state != "sync":  # 'sync' é só o handshake do canal
        get_bus().publish(get_settings().topic_changes, {"kind": "drive.changes", "drive_id": drive_id})
    return Response(status_code=204)


def _verify_pubsub(authorization: str | None) -> None:
    s = get_settings()
    if not s.pubsub_verify_oidc:
        return
    from google.auth.transport import requests as greq
    from google.oauth2 import id_token

    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(401, "sem token")
    try:
        id_token.verify_oauth2_token(authorization[7:], greq.Request(), audience=s.pubsub_push_audience)
    except ValueError as e:
        raise HTTPException(401, "token inválido") from e


def _decode_push(envelope: dict) -> tuple[dict, str]:
    msg = envelope.get("message") or {}
    data = json.loads(base64.b64decode(msg.get("data", "")).decode() or "{}")
    return data, msg.get("messageId") or msg.get("message_id", "")


@app.post("/pubsub/push")
async def pubsub_push(request: Request, authorization: str | None = Header(default=None)) -> Response:
    """Assinatura push do tópico kc-change-events (Cloud Run 'indexer')."""
    _verify_pubsub(authorization)
    event, mid = _decode_push(await request.json())
    handle_event(event, mid)  # exceção -> 500 -> Pub/Sub reentrega (e DLQ após N tentativas)
    return Response(status_code=204)


@app.post("/pubsub/notify")
async def pubsub_notify(request: Request, authorization: str | None = Header(default=None)) -> Response:
    """Assinatura push do tópico kc-catalog-updates (notificações no Slack)."""
    _verify_pubsub(authorization)
    event, mid = _decode_push(await request.json())
    handle_update(event, mid)
    return Response(status_code=204)


if slack_enabled():
    from slack_bolt.adapter.fastapi import SlackRequestHandler

    _slack_handler = SlackRequestHandler(build_app())

    @app.post("/slack/events")
    async def slack_events(request: Request):
        return await _slack_handler.handle(request)
