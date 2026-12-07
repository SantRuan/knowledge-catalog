"""Handler único de eventos do tópico kc-change-events (idempotente).

Eventos:
  directory.sync     — sincroniza OUs, pessoas e grupos (Cloud Scheduler, diário)
  drive.changes      — vindo do webhook: lê o delta do Shared Drive e publica file.changed
  file.changed       — (re)indexa um arquivo; não refaz embeddings se o hash não mudou
  file.deleted       — remove do catálogo
  catalog.reconcile  — reclassifica semânticos/pendentes, alerta ativos velhos ou órfãos
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import delete, func, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from kc.ai.providers import get_embeddings
from kc.bus import get_bus
from kc.config import get_settings
from kc.connectors import get_connector
from kc.connectors.base import RawDocument
from kc.db import parse_vec, session_scope
from kc.models import (
    Asset,
    AssetAcl,
    AssetVersion,
    Chunk,
    Domain,
    EventLog,
    GlossaryTerm,
    LineageEdge,
    Person,
    SyncState,
    Team,
    TeamSource,
)
from kc.pipeline.chunk import chunk_blocks
from kc.pipeline.classify import TRUSTED_METHODS, classify, refresh_domain_centroid
from kc.pipeline.extract import content_hash, extract

log = logging.getLogger(__name__)


# --------------------------------------------------------------------------- entrada
def handle_event(event: dict[str, Any], event_id: str) -> str:
    kind = event.get("kind", "")
    with session_scope() as s:
        row = s.execute(
            pg_insert(EventLog)
            .values(event_id=event_id, kind=kind, payload=event, status="processing")
            .on_conflict_do_nothing(index_elements=["event_id"])
            .returning(EventLog.id)
        ).first()
    if row is None:
        return "duplicate"
    try:
        detail = _dispatch(event)
    except Exception as exc:
        # remove o registro para que o redelivery do Pub/Sub tente de novo (e vá à DLQ após N falhas)
        with session_scope() as s:
            s.execute(delete(EventLog).where(EventLog.event_id == event_id))
        log.exception("evento %s falhou: %s", event_id, exc)
        raise
    with session_scope() as s:
        s.execute(update(EventLog).where(EventLog.event_id == event_id).values(status="done", detail=detail))
    return detail


def _dispatch(event: dict[str, Any]) -> str:
    kind = event.get("kind")
    if kind == "directory.sync":
        return sync_directory()
    if kind == "drive.changes":
        return expand_drive_changes(event["drive_id"])
    if kind == "file.changed":
        return index_file(event["external_id"])
    if kind == "file.deleted":
        return delete_file(event.get("source", get_connector().source), event["external_id"])
    if kind == "catalog.reconcile":
        return reconcile()
    return f"ignored:{kind}"


def _notify(event: dict[str, Any]) -> None:
    try:
        get_bus().publish(get_settings().topic_updates, event)
    except Exception:  # notificação nunca deve derrubar a indexação
        log.exception("falha ao publicar atualização")


# --------------------------------------------------------------------------- diretório
def sync_directory() -> str:
    conn = get_connector()
    snap = conn.directory_snapshot()
    emb = get_embeddings()
    with session_scope() as s:
        by_path: dict[str, Team] = {}
        for t in sorted(snap.teams, key=lambda t: t.org_unit_path.count("/")):
            if t.org_unit_path in ("", "/"):
                continue
            team = s.scalar(select(Team).where(Team.org_unit_path == t.org_unit_path))
            if team is None:
                team = Team(slug=t.slug, name=t.name, org_unit_path=t.org_unit_path)
                s.add(team)
            team.name = t.name
            if t.slack_channel:
                team.slack_channel = t.slack_channel
            parent = by_path.get(t.parent_path or "")
            team.parent_team_id = parent.id if parent else None
            s.flush()
            by_path[t.org_unit_path] = team
            if team.domain_id is None:  # um domínio por time, criado automaticamente
                dom = s.scalar(select(Domain).where(Domain.slug == team.slug))
                if dom is None:
                    dom = Domain(slug=team.slug, name=team.name, description=f"Domínio do time {team.name} ({t.org_unit_path})", keywords=[])
                    s.add(dom)
                    s.flush()
                team.domain_id = dom.id

        for h in conn.domain_hints():
            dom = s.scalar(select(Domain).where(Domain.slug == h.team_slug))
            if dom is None:
                continue
            dom.description = h.description or dom.description
            dom.keywords = h.keywords or dom.keywords
            for term, definition in h.glossary.items():
                s.execute(
                    pg_insert(GlossaryTerm)
                    .values(domain_id=dom.id, term=term, definition=definition)
                    .on_conflict_do_update(index_elements=["domain_id", "term"], set_={"definition": definition})
                )
        s.flush()
        # centroide inicial (antes de existir conteúdo) vem da descrição + glossário
        for dom in s.scalars(select(Domain).where(Domain.centroid.is_(None))):
            terms = s.scalars(select(GlossaryTerm.term).where(GlossaryTerm.domain_id == dom.id)).all()
            dom.centroid = emb.embed([f"{dom.name}. {dom.description}. {' '.join(dom.keywords)} {' '.join(terms)}"])[0]

        seen = set()
        for p in snap.people:
            seen.add(p.email.lower())
            team = by_path.get(p.org_unit_path)
            values = dict(
                name=p.name,
                title=p.title,
                team_id=team.id if team else None,
                manager_email=p.manager_email,
                groups=[g.lower() for g in p.groups],
                active=True,
            )
            s.execute(
                pg_insert(Person).values(email=p.email.lower(), **values).on_conflict_do_update(index_elements=["email"], set_=values)
            )
        if seen:
            s.execute(update(Person).where(Person.email.not_in(seen)).values(active=False))

        # mapeamentos de origem declarados nas fixtures (em produção: scripts/bootstrap_team.py)
        for ts in getattr(conn, "team_sources", lambda: [])():
            team = s.scalar(select(Team).where(Team.slug == ts["team"]))
            if team:
                s.execute(
                    pg_insert(TeamSource)
                    .values(team_id=team.id, kind=ts["kind"], ref=ts["ref"])
                    .on_conflict_do_update(index_elements=["kind", "ref"], set_={"team_id": team.id})
                )
    return f"teams={len(by_path)} people={len(snap.people)}"


# --------------------------------------------------------------------------- drive delta
def expand_drive_changes(drive_id: str) -> str:
    conn = get_connector()
    key = f"drive:{drive_id}"
    with session_scope() as s:
        state = s.get(SyncState, key)
        token = (state.value or {}).get("page_token") if state else None
    if not token:
        token = conn.start_page_token(drive_id)
    changes, new_token = conn.list_changes(drive_id, token)
    bus, topic = get_bus(), get_settings().topic_changes
    for c in changes:
        kind = "file.deleted" if c["removed"] else "file.changed"
        bus.publish(topic, {"kind": kind, "source": conn.source, "external_id": c["file_id"]})
    with session_scope() as s:
        state = s.get(SyncState, key) or SyncState(key=key, value={})
        state.value = {**(state.value or {}), "page_token": new_token}
        s.merge(state)
    return f"changes={len(changes)}"


# --------------------------------------------------------------------------- arquivos
def delete_file(source: str, external_id: str) -> str:
    with session_scope() as s:
        asset = s.scalar(select(Asset).where(Asset.source == source, Asset.external_id == external_id))
        if asset is None:
            return "absent"
        asset.status = "deleted"
        s.execute(delete(Chunk).where(Chunk.asset_id == asset.id))
        s.execute(delete(AssetAcl).where(AssetAcl.asset_id == asset.id))
        if asset.domain_id:
            refresh_domain_centroid(s, asset.domain_id)
    return "deleted"


def _doc_vec_from_db(s: Session, asset_id: int) -> list[float] | None:
    v = s.execute(text("SELECT avg(embedding)::text FROM chunks WHERE asset_id = :a"), {"a": asset_id}).scalar()
    return parse_vec(v)


def _mean(vecs: list[list[float]]) -> list[float]:
    n = len(vecs)
    return [sum(col) / n for col in zip(*vecs)]


def index_file(external_id: str) -> str:
    conn = get_connector()
    doc = conn.fetch(external_id)
    if doc is None or doc.deleted:
        return delete_file(conn.source, external_id)
    return index_document(doc)


def index_document(doc: RawDocument) -> str:
    settings = get_settings()
    sha = content_hash(doc)
    with session_scope() as s:
        asset = s.scalar(select(Asset).where(Asset.source == doc.source, Asset.external_id == doc.external_id))
        is_new = asset is None
        if is_new:
            asset = Asset(source=doc.source, external_id=doc.external_id, kind=doc.kind, title=doc.title)
            s.add(asset)
            s.flush()
        changed = is_new or asset.content_sha256 != sha or asset.status == "deleted"

        extracted = extract(doc) if changed else None
        if changed:
            pieces = chunk_blocks(extracted.blocks)
            vecs = get_embeddings().embed([p.text for p in pieces])
            doc_vec = _mean(vecs)
        else:
            doc_vec = _doc_vec_from_db(s, asset.id)

        prev_domain = asset.domain_id
        if asset.classification_method == "manual":  # decisão humana prevalece
            cls_method, conf = "manual", 1.0
            team_id, domain_id, candidates = asset.team_id, asset.domain_id, None
        else:
            c = classify(s, doc, doc_vec)
            cls_method, conf, team_id, domain_id, candidates = c.method, c.confidence, c.team_id, c.domain_id, c.candidates

        asset.kind, asset.title, asset.uri = doc.kind, doc.title, doc.uri
        asset.owner_email = doc.owner_email
        asset.parents, asset.drive_id = doc.parents, doc.drive_id
        asset.source_modified_at = doc.modified_at
        asset.team_id, asset.domain_id = team_id, domain_id
        asset.classification_method, asset.classification_confidence = cls_method, conf
        asset.status = "active" if conf >= settings.classify_min_confidence else "pending_review"
        asset.metadata_ = {**(asset.metadata_ or {}), "candidates": candidates} if candidates else (asset.metadata_ or {})

        if changed:
            asset.content_sha256 = sha
            asset.structured = extracted.structured
            asset.summary = extracted.summary
            asset.indexed_at = datetime.now(timezone.utc)
            s.execute(delete(Chunk).where(Chunk.asset_id == asset.id))
            s.add_all(
                Chunk(asset_id=asset.id, ord=i, text=p.text, embedding=v, meta=p.meta)
                for i, (p, v) in enumerate(zip(pieces, vecs))
            )
            s.add(AssetVersion(asset_id=asset.id, content_sha256=sha, source_modified_at=doc.modified_at))
            s.execute(delete(LineageEdge).where(LineageEdge.src_asset_id == asset.id))
            s.add_all(LineageEdge(src_asset_id=asset.id, dst_external_id=l, relation="references") for l in extracted.links)

        # ACL é sempre sincronizada (barato) — mudanças de compartilhamento refletem na hora
        s.execute(delete(AssetAcl).where(AssetAcl.asset_id == asset.id))
        s.add_all(AssetAcl(asset_id=asset.id, principal=p) for p in sorted(set(doc.principals)))
        s.flush()

        if (changed or prev_domain != domain_id) and cls_method in TRUSTED_METHODS and asset.status == "active":
            for d in {domain_id, prev_domain} - {None}:
                refresh_domain_centroid(s, d)
        asset_id, status = asset.id, asset.status

    if status == "pending_review":
        _notify({"kind": "asset.needs_review", "asset_id": asset_id, "title": doc.title, "owner_email": doc.owner_email, "uri": doc.uri, "candidates": candidates})
    elif changed:
        _notify({"kind": "asset.indexed", "asset_id": asset_id, "title": doc.title, "domain_id": domain_id})
    return ("indexed" if changed else "unchanged") + f":{cls_method}:{conf}"


# --------------------------------------------------------------------------- reconciliação
def reconcile() -> str:
    """Reclassifica ativos semânticos/pendentes (centroides evoluem) e emite alertas de higiene."""
    s_ = get_settings()
    conn = get_connector()
    with session_scope() as s:
        ids = s.scalars(
            select(Asset.external_id).where(
                Asset.status != "deleted",
                Asset.classification_method.not_in(TRUSTED_METHODS),
            )
        ).all()
    for ext in ids:
        doc = conn.fetch(ext)
        if doc is not None:
            index_document(doc)

    stale_before = datetime.now(timezone.utc) - timedelta(days=s_.stale_after_days)
    with session_scope() as s:
        stale = s.execute(
            select(Asset.id, Asset.title, Asset.owner_email, Asset.uri).where(
                Asset.status == "active", Asset.source_modified_at < stale_before
            )
        ).all()
        orphans = s.execute(
            select(Asset.id, Asset.title, Asset.owner_email, Asset.uri)
            .outerjoin(Person, (Person.email == Asset.owner_email) & Person.active.is_(True))
            .where(Asset.status != "deleted", Person.id.is_(None))
        ).all()
        pending = s.scalar(select(func.count()).select_from(Asset).where(Asset.status == "pending_review"))
    for r in stale:
        _notify({"kind": "asset.stale", "asset_id": r.id, "title": r.title, "owner_email": r.owner_email, "uri": r.uri})
    for r in orphans:
        _notify({"kind": "asset.orphan_owner", "asset_id": r.id, "title": r.title, "owner_email": r.owner_email, "uri": r.uri})
    return f"reclassified={len(ids)} stale={len(stale)} orphans={len(orphans)} pending={pending}"


def confirm_domain(asset_id: int, domain_slug: str, by_email: str) -> bool:
    """Confirmação humana (botão do Slack). Vira classificação `manual` e alimenta o centroide."""
    with session_scope() as s:
        asset = s.get(Asset, asset_id)
        dom = s.scalar(select(Domain).where(Domain.slug == domain_slug))
        if asset is None or dom is None:
            return False
        team_id = s.scalar(select(Team.id).where(Team.domain_id == dom.id).order_by(Team.id).limit(1))
        asset.domain_id, asset.team_id = dom.id, team_id
        asset.classification_method, asset.classification_confidence = "manual", 1.0
        asset.status = "active"
        asset.metadata_ = {**(asset.metadata_ or {}), "confirmed_by": by_email}
        s.flush()
        refresh_domain_centroid(s, dom.id)
    return True
