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
    command.upgrade(cfg, "head")

    from kc.pipeline.index import handle_event

    conn = connectors.get_connector()
    handle_event({"kind": "directory.sync"}, uuid.uuid4().hex)
    for fid in conn.all_file_ids():
        handle_event({"kind": "file.changed", "external_id": fid}, uuid.uuid4().hex)
    handle_event({"kind": "catalog.reconcile"}, uuid.uuid4().hex)
    return {"fixtures": fx}
