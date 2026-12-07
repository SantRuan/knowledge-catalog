import os
import shutil
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _db_up(url: str) -> bool:
    try:
        from sqlalchemy import create_engine, text

        with create_engine(url).connect() as c:
            c.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


@pytest.fixture(scope="session")
def catalog(tmp_path_factory):
    """Banco migrado do zero + fixtures copiadas (mutáveis) + seed direto, sem Pub/Sub."""
    url = os.environ.get("KC_DATABASE_URL", "postgresql+psycopg://kc:kc@localhost:5432/kc")
    if not _db_up(url):
        pytest.skip("Postgres indisponível (rode via docker compose)")

    fx = tmp_path_factory.mktemp("fixtures")
    shutil.copytree(ROOT / "fixtures", fx, dirs_exist_ok=True)
    os.environ.update(KC_DATABASE_URL=url, KC_BUS="memory", KC_SOURCE_MODE="fixtures", KC_FIXTURES_DIR=str(fx), KC_AI_PROVIDER="mock")

    from kc import bus, config, connectors, db
    from kc.ai import providers

    for f in (config.get_settings, connectors.get_connector, bus.get_bus, db.get_engine, db._session_factory, providers.get_embeddings, providers.get_llm):
        f.cache_clear()

    from alembic import command
    from alembic.config import Config

    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "alembic"))
    command.downgrade(cfg, "base")
    command.upgrade(cfg, "0001_init")
    _check_data_migration(cfg, url)  # 0001 (colunas) -> 0002 (aspects) com dados reais

    from kc.pipeline.aspect_store import ensure_aspect_types
    from kc.pipeline.index import handle_event

    ensure_aspect_types.cache_clear()

    conn = connectors.get_connector()
    handle_event({"kind": "directory.sync"}, uuid.uuid4().hex)
    for fid in conn.all_file_ids():
        handle_event({"kind": "file.changed", "external_id": fid}, uuid.uuid4().hex)
    handle_event({"kind": "catalog.reconcile"}, uuid.uuid4().hex)
    return {"fixtures": fx}


def _check_data_migration(cfg, url: str) -> None:
    from alembic import command
    from sqlalchemy import create_engine, text

    eng = create_engine(url)
    with eng.begin() as c:
        aid = c.execute(
            text(
                """INSERT INTO assets (source, external_id, kind, title, uri, owner_email, classification_method,
                   classification_confidence, structured, summary, parents, drive_id, metadata, source_modified_at)
                   VALUES ('legacy', 'old-1', 'sheet', 'Antiga', 'u', 'x@acme.com', 'semantic', 0.7,
                   '{"sheets": [{"name": "A", "columns": ["c"], "rows": [[1]]}]}', 'resumo', '{p1}', 'sd', '{"candidates": []}',
                   '2026-01-01T00:00:00Z') RETURNING id"""
            )
        ).scalar()
        c.execute(text("INSERT INTO lineage_edges (src_asset_id, dst_external_id) VALUES (:a, 'ref-1')"), {"a": aid})
    command.upgrade(cfg, "head")
    with eng.begin() as c:
        got = dict(c.execute(text("SELECT aspect_type, data FROM asset_aspects WHERE asset_id = :a"), {"a": aid}).all())
        desc = c.execute(text("SELECT description FROM assets WHERE id = :a"), {"a": aid}).scalar()
        c.execute(text("DELETE FROM assets WHERE id = :a"), {"a": aid})
    assert got["drive.file"]["owner_email"] == "x@acme.com" and got["drive.file"]["parents"] == ["p1"]
    assert got["kc.classification"] == {"method": "semantic", "confidence": 0.7, "candidates": []}
    assert got["kc.lineage"] == {"references": ["ref-1"]}
    assert got["sheets.data"]["sheets"][0]["rows"] == [[1]]
    assert got["drive.file"]["modified_at"].startswith("2026-01-01T00:00:00")
    assert desc == "resumo"
