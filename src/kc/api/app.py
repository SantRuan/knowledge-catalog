"""API HTTP (Cloud Run) consumida por LLMs.

Consulta:  POST /search  — busca semântica (rota principal dos agentes)
Apoio:     GET /aspect-types, GET /domains, GET /assets/{id}, GET /teams/{slug}/tree
Ingestão:  POST /webhooks/drive, POST /pubsub/push, POST /pubsub/notify, POST /slack/events
"""

from __future__ import annotations

import base64
import json
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Header, HTTPException, Query, Request, Response
from sqlalchemy import func, select

from kc.agents.search_service import _aspect_selection, semantic_search
from kc.agents.tools import FilterError, can_read, team_tree, user_principals
from kc.api.schemas import AspectTypeOut, SearchRequest, SearchResponse
from kc.aspects import REGISTRY
from kc.bus import get_bus
from kc.config import get_settings
from kc.db import session_scope
from kc.models import Asset, Domain, Team
from kc.pipeline import aspect_store
from kc.pipeline.index import handle_event
from kc.slack.bot import build_app, handle_update, slack_enabled

logging.basicConfig(level=logging.INFO)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    try:
        aspect_store.ensure_aspect_types()
    except Exception:  # banco ainda sem migrations: o worker/handler tenta de novo
        logging.getLogger(__name__).warning("aspect_types não sincronizados no startup")
    yield


app = FastAPI(
    title="Knowledge Catalog",
    version="0.2.0",
    description="Catálogo de conhecimento por time/domínio (Assets + Aspects) para consumo por LLMs. "
    "Use POST /search para recuperar evidências com citações, respeitando as permissões do usuário final.",
    lifespan=lifespan,
)


def _caller(user_email: str | None, iap_email: str | None) -> str | None:
    """Em produção a identidade vem do IAP (header assinado); o parâmetro serve à POC e a agentes confiáveis."""
    if iap_email:
        return iap_email.split(":", 1)[-1]
    return user_email


@app.get("/health", include_in_schema=False)
def health() -> dict:
    with session_scope() as s:
        n = s.scalar(select(func.count()).select_from(Asset))
    return {"ok": True, "assets": n}


@app.post("/search", response_model=SearchResponse, operation_id="search_catalog", tags=["llm"])
def search_endpoint(body: SearchRequest, x_goog_authenticated_user_email: str | None = Header(default=None)) -> SearchResponse:
    """Busca semântica híbrida (vetorial + lexical) sobre conteúdo e aspects dos assets.

    O roteador escolhe o(s) domínio(s) do prompt; resultados vêm agrupados por asset, com trechos,
    aspects, cálculos sobre planilhas e o time responsável. Só retorna o que o usuário pode ler.
    """
    try:
        return semantic_search(body, _caller(body.user_email, x_goog_authenticated_user_email))
    except FilterError as e:
        raise HTTPException(422, str(e)) from e


@app.get("/aspect-types", response_model=list[AspectTypeOut], operation_id="list_aspect_types", tags=["llm"])
def aspect_types() -> list[AspectTypeOut]:
    """Aspect types disponíveis (por conector) com JSON Schema: use para montar `aspect_filters`."""
    return [
        AspectTypeOut(slug=t.slug, connector=t.connector, description=t.description, embed=t.embed, heavy=t.heavy, json_schema=t.schema)
        for t in sorted(REGISTRY.values(), key=lambda t: t.slug)
    ]


@app.get("/domains", operation_id="list_domains", tags=["llm"])
def domains() -> list[dict]:
    """Domínios (um por time, derivados das OUs do Workspace) com contagem de assets."""
    with session_scope() as s:
        rows = s.execute(
            select(Domain.slug, Domain.name, Domain.description, func.count(Asset.id))
            .outerjoin(Asset, (Asset.domain_id == Domain.id) & (Asset.status != "deleted"))
            .group_by(Domain.id)
            .order_by(Domain.slug)
        ).all()
    return [{"slug": r[0], "name": r[1], "description": r[2], "assets": r[3]} for r in rows]


@app.get("/teams/{slug}/tree", operation_id="team_tree", tags=["llm"])
def tree(slug: str) -> dict:
    """Hierarquia do time: ancestrais, subtimes, pessoas e domínio."""
    with session_scope() as s:
        t = team_tree(s, slug)
    if t is None:
        raise HTTPException(404, "time inexistente")
    return t


@app.get("/assets/{asset_id}", operation_id="get_asset", tags=["llm"])
def asset(
    asset_id: int,
    user_email: str | None = None,
    aspects: str = Query("all", description="'all', 'default', 'none' ou lista separada por vírgula (ex.: sheets.data)"),
    x_goog_authenticated_user_email: str | None = Header(default=None),
) -> dict:
    """Asset completo com seus aspects (inclui os pesados, como sheets.data, quando pedidos)."""
    include = aspects if aspects in ("all", "default", "none") else [a.strip() for a in aspects.split(",") if a.strip()]
    try:
        selection = _aspect_selection(include)
    except FilterError as e:
        raise HTTPException(422, str(e)) from e
    with session_scope() as s:
        a = s.get(Asset, asset_id)
        principals = user_principals(s, _caller(user_email, x_goog_authenticated_user_email))
        if a is None or a.status == "deleted" or not can_read(s, asset_id, principals):
            raise HTTPException(404, "não encontrado")  # 404 também sem permissão: não vaza existência
        team = s.get(Team, a.team_id) if a.team_id else None
        dom = s.get(Domain, a.domain_id) if a.domain_id else None
        return {
            "id": a.id, "source": a.source, "external_id": a.external_id, "title": a.title, "kind": a.kind,
            "uri": a.uri, "description": a.description, "status": a.status,
            "team": team.slug if team else None, "domain": dom.slug if dom else None,
            "indexed_at": a.indexed_at, "aspects": aspect_store.load(s, a.id, selection),
        }


# ----------------------------------------------------------------------- ingestão
@app.post("/webhooks/drive", include_in_schema=False)
def drive_webhook(x_goog_resource_state: str = Header(default=""), x_goog_channel_token: str = Header(default="")) -> Response:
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


@app.post("/pubsub/push", include_in_schema=False)
async def pubsub_push(request: Request, authorization: str | None = Header(default=None)) -> Response:
    """Assinatura push do tópico kc-change-events (Cloud Run 'indexer')."""
    _verify_pubsub(authorization)
    event, mid = _decode_push(await request.json())
    handle_event(event, mid)  # exceção -> 500 -> Pub/Sub reentrega (e DLQ após N tentativas)
    return Response(status_code=204)


@app.post("/pubsub/notify", include_in_schema=False)
async def pubsub_notify(request: Request, authorization: str | None = Header(default=None)) -> Response:
    """Assinatura push do tópico kc-catalog-updates (revisão e alertas no Slack)."""
    _verify_pubsub(authorization)
    event, mid = _decode_push(await request.json())
    handle_update(event, mid)
    return Response(status_code=204)


if slack_enabled():
    from slack_bolt.adapter.fastapi import SlackRequestHandler

    _slack_handler = SlackRequestHandler(build_app())

    @app.post("/slack/events", include_in_schema=False)
    async def slack_events(request: Request):
        return await _slack_handler.handle(request)
