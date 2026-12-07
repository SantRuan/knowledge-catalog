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
    Person,
    SyncState,
    Team,
    TeamSource,
)
from kc.aspects import catalog as kc_aspects
from kc.aspects import directory as dir_aspects
from kc.pipeline import aspect_store
from kc.pipeline.chunk import chunk_blocks
from kc.pipeline.classify import TRUSTED_METHODS, classify, refresh_domain_centroid
from kc.pipeline.extract import content_hash, extract

log = logging.getLogger(__name__)


# --------------------------------------------------------------------------- entrada
def handle_event(event: dict[str, Any], event_id: str) -> str:
    kind = event.get("kind", "")
    aspect_store.ensure_aspect_types()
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
    v = s.execute(
        text("SELECT avg(embedding)::text FROM chunks WHERE asset_id = :a AND meta->>'part' = 'content'"), {"a": asset_id}
    ).scalar()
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
    """Asset (identidade) + aspects (conector, diretório, catálogo) + chunks (conteúdo e aspects)."""
    settings = get_settings()
    conn = get_connector()
    sha = content_hash(doc)
    with session_scope() as s:
        asset = s.scalar(select(Asset).where(Asset.source == doc.source, Asset.external_id == doc.external_id))
        if asset is None:
            asset = Asset(source=doc.source, external_id=doc.external_id, kind=doc.kind, title=doc.title)
            s.add(asset)
            s.flush()
        changed = asset.content_sha256 != sha or asset.status == "deleted"
        previous = aspect_store.load(s, asset.id, ["kc.classification", "kc.lineage"])

        # 1) conteúdo: só re-embeda quando o hash muda
        if changed:
            extracted = extract(doc)
            pieces = chunk_blocks(extracted.blocks)
            vecs = get_embeddings().embed([p.text for p in pieces])
            doc_vec = _mean(vecs)
        else:
            doc_vec = _doc_vec_from_db(s, asset.id)

        # 2) classificação (decisão humana prevalece)
        prev_cls = previous.get("kc.classification", {})
        prev_domain = asset.domain_id
        if prev_cls.get("method") == "manual":
            cls_aspect = {"kc.classification": prev_cls}
            team_id, domain_id, conf, method, candidates = asset.team_id, asset.domain_id, 1.0, "manual", None
        else:
            c = classify(s, doc, doc_vec)
            team_id, domain_id, conf, method, candidates = c.team_id, c.domain_id, c.confidence, c.method, c.candidates
            cls_aspect = kc_aspects.classification(method, conf, candidates)

        asset.kind, asset.title, asset.uri = doc.kind, doc.title, doc.uri
        asset.team_id, asset.domain_id = team_id, domain_id
        asset.status = "active" if conf >= settings.classify_min_confidence else "pending_review"
        if changed:
            asset.content_sha256 = sha
            asset.description = extracted.description
            asset.indexed_at = datetime.now(timezone.utc)
            s.execute(delete(Chunk).where(Chunk.asset_id == asset.id, Chunk.meta["part"].astext == "content"))
            s.add_all(Chunk(asset_id=asset.id, ord=i, text=p.text, embedding=v, meta=p.meta) for i, (p, v) in enumerate(zip(pieces, vecs)))
            s.add(AssetVersion(asset_id=asset.id, content_sha256=sha, source_modified_at=doc.modified_at))
        s.flush()

        # 3) aspects: conector (drive/sheets/slides/docs) + directory + catálogo
        aspects = conn.aspects(doc)
        aspects |= dir_aspects.build(s, doc.owner_email)
        aspects |= cls_aspect
        aspects |= kc_aspects.lineage(extracted.links) if changed else {"kc.lineage": previous.get("kc.lineage", {"references": []})}
        aspects |= kc_aspects.freshness(doc.modified_at, settings.stale_after_days, asset.indexed_at)
        reembedded = aspect_store.save(s, asset.id, asset.title, aspects, replace=True)

        # 4) ACL é sempre sincronizada (barato): mudanças de compartilhamento refletem na hora
        s.execute(delete(AssetAcl).where(AssetAcl.asset_id == asset.id))
        s.add_all(AssetAcl(asset_id=asset.id, principal=p) for p in sorted(set(doc.principals)))
        s.flush()

        if (changed or prev_domain != domain_id) and method in TRUSTED_METHODS and asset.status == "active":
            for d in {domain_id, prev_domain} - {None}:
                refresh_domain_centroid(s, d)
        asset_id, status = asset.id, asset.status

    if status == "pending_review":
        _notify({"kind": "asset.needs_review", "asset_id": asset_id, "title": doc.title, "owner_email": doc.owner_email, "uri": doc.uri, "candidates": candidates})
    elif changed:
        _notify({"kind": "asset.indexed", "asset_id": asset_id, "title": doc.title, "domain_id": domain_id})
    return ("indexed" if changed else "unchanged") + f":{method}:{conf}:aspect_chunks={reembedded}"


# --------------------------------------------------------------------------- reconciliação
def _assets_by_aspect(where_sql: str, params: dict | None = None) -> list:
    with session_scope() as s:
        return s.execute(
            text(
                f"""
                SELECT a.id, a.external_id, a.title, a.uri, x.data
                FROM assets a JOIN asset_aspects x ON x.asset_id = a.id
                WHERE a.status <> 'deleted' AND {where_sql}
                """
            ),
            params or {},
        ).all()


def reconcile() -> str:
    """Reclassifica ativos não confiáveis, recalcula frescor/dono e emite alertas de higiene."""
    settings = get_settings()
    conn = get_connector()
    weak = _assets_by_aspect("x.aspect_type = 'kc.classification' AND NOT (x.data->>'method' = ANY(:m))", {"m": list(TRUSTED_METHODS)})
    for r in weak:
        doc = conn.fetch(r.external_id)
        if doc is not None:
            index_document(doc)

    # aspects derivados de outras fontes mudam sem o arquivo mudar: diretório e idade
    refreshed = 0
    for r in _assets_by_aspect("x.aspect_type = 'drive.file'"):
        with session_scope() as s:
            fresh = kc_aspects.freshness(
                datetime.fromisoformat(r.data["modified_at"]) if r.data.get("modified_at") else None,
                settings.stale_after_days,
                s.scalar(select(Asset.indexed_at).where(Asset.id == r.id)),
            )
            refreshed += aspect_store.save(s, r.id, r.title, dir_aspects.build(s, r.data.get("owner_email")) | fresh)

    stale = _assets_by_aspect("x.aspect_type = 'kc.freshness' AND (x.data->>'stale')::boolean")
    orphans = _assets_by_aspect("x.aspect_type = 'directory.ownership' AND NOT (x.data->>'owner_active')::boolean")
    owners = {r.id: r.data.get("owner_email") for r in _assets_by_aspect("x.aspect_type = 'drive.file'")}
    with session_scope() as s:
        pending = s.scalar(select(func.count()).select_from(Asset).where(Asset.status == "pending_review"))
    for kind, rows in (("asset.stale", stale), ("asset.orphan_owner", orphans)):
        for r in rows:
            _notify({"kind": kind, "asset_id": r.id, "title": r.title, "owner_email": owners.get(r.id), "uri": r.uri})
    return f"reclassified={len(weak)} aspect_chunks={refreshed} stale={len(stale)} orphans={len(orphans)} pending={pending}"


def confirm_domain(asset_id: int, domain_slug: str, by_email: str) -> bool:
    """Confirmação humana (botão do Slack). Vira classificação `manual` e alimenta o centroide."""
    with session_scope() as s:
        asset = s.get(Asset, asset_id)
        dom = s.scalar(select(Domain).where(Domain.slug == domain_slug))
        if asset is None or dom is None:
            return False
        team_id = s.scalar(select(Team.id).where(Team.domain_id == dom.id).order_by(Team.id).limit(1))
        asset.domain_id, asset.team_id, asset.status = dom.id, team_id, "active"
        aspect_store.save(s, asset.id, asset.title, kc_aspects.classification("manual", 1.0, confirmed_by=by_email))
        s.flush()
        refresh_domain_centroid(s, dom.id)
    return True
