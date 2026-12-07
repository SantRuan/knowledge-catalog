"""Slack como canal humano do catálogo (as consultas são feitas por LLMs via POST /search).

- DM ao dono para confirmar o domínio de assets com baixa confiança (1 clique);
- alertas de higiene: asset desatualizado e dono desligado.

Escopos do app: chat:write, im:write, users:read, users:read.email
"""

from __future__ import annotations

import json
import logging
import re
from functools import lru_cache

from kc.config import get_settings
from kc.pipeline.index import confirm_domain
from kc.slack.blocks import hygiene_text, review_blocks

log = logging.getLogger(__name__)


def slack_enabled() -> bool:
    s = get_settings()
    return bool(s.slack_bot_token and s.slack_signing_secret)


def _email_of(client, user_id: str) -> str | None:
    try:
        return client.users_info(user=user_id)["user"]["profile"].get("email")
    except Exception:
        log.exception("users.info falhou para %s", user_id)
        return None


@lru_cache
def build_app():
    from slack_bolt import App

    s = get_settings()
    app = App(token=s.slack_bot_token, signing_secret=s.slack_signing_secret)

    @app.action({"action_id": re.compile(r"kc_confirm_domain_\d+")})
    def on_confirm(ack, body, respond, client):
        ack()
        value = json.loads(body["actions"][0]["value"])
        email = _email_of(client, body["user"]["id"]) or body["user"]["id"]
        ok = confirm_domain(int(value["asset_id"]), value["slug"], email)
        respond(
            replace_original=True,
            text=f":white_check_mark: Domínio `{value['slug']}` confirmado. Obrigado!" if ok else "Não consegui confirmar.",
        )

    return app


# ------------------------------------------------------------------ notificações (tópico kc-catalog-updates)
def handle_update(event: dict, _event_id: str = "") -> None:
    if not slack_enabled():
        return
    kind = event.get("kind")
    if kind not in ("asset.needs_review", "asset.stale", "asset.orphan_owner"):
        return
    client = build_app().client
    channel = None
    owner = event.get("owner_email")
    if owner and kind != "asset.orphan_owner":
        try:
            channel = client.users_lookupByEmail(email=owner)["user"]["id"]  # DM ao dono
        except Exception:
            channel = None
    channel = channel or get_settings().slack_review_channel
    if not channel:
        return
    if kind == "asset.needs_review":
        client.chat_postMessage(channel=channel, blocks=review_blocks(event), text="Confirme o domínio do arquivo")
    else:
        client.chat_postMessage(channel=channel, text=hygiene_text(event))
