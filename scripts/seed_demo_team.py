"""Carrega o time de exemplo (fixtures) no catálogo.

  python scripts/seed_demo_team.py            # via Pub/Sub (worker processa)
  python scripts/seed_demo_team.py --direct   # chama o handler direto (sem Pub/Sub)
  python scripts/seed_demo_team.py --only fx-pricing-tabela   # republica um arquivo
"""

from __future__ import annotations

import argparse
import time
import uuid

from sqlalchemy import func, select

from kc.bus import PubSubBus, get_bus
from kc.config import get_settings
from kc.connectors import get_connector
from kc.db import session_scope
from kc.models import Asset, Team
from kc.pipeline.index import handle_event


def _wait(pred, what: str, timeout: int = 60) -> None:
    t0 = time.time()
    while time.time() - t0 < timeout:
        if pred():
            return
        time.sleep(1)
    raise SystemExit(f"timeout esperando {what}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--direct", action="store_true")
    ap.add_argument("--only", nargs="*", help="ids de arquivos a republicar")
    args = ap.parse_args()

    s = get_settings()
    conn = get_connector()
    files = args.only or conn.all_file_ids()

    if args.direct:
        def emit(ev: dict) -> None:
            print(ev["kind"], ev.get("external_id", ""), "->", handle_event(ev, uuid.uuid4().hex))
    else:
        bus = get_bus()
        if isinstance(bus, PubSubBus):
            bus.ensure_topology()

        def emit(ev: dict) -> None:
            print("publicado", ev["kind"], ev.get("external_id", ""), bus.publish(s.topic_changes, ev))

    if not args.only:
        emit({"kind": "directory.sync", "source": conn.source})
        if not args.direct:
            _wait(lambda: _count(Team) > 0, "sync do diretório")

    for fid in files:
        emit({"kind": "file.changed", "source": conn.source, "external_id": fid})

    if not args.only:
        if not args.direct:
            _wait(lambda: _count(Asset) >= len(files), "indexação dos arquivos")
        emit({"kind": "catalog.reconcile"})


def _count(model) -> int:
    with session_scope() as sess:
        return sess.scalar(select(func.count()).select_from(model))


if __name__ == "__main__":
    main()
