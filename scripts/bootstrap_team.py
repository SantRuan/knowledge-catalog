"""Onboarding de um time real (modo google). Executado uma única vez por time.

  python scripts/bootstrap_team.py --team pricing --shared-drive 0ABCdEfGhIjK --slack-channel "#time-pricing"

1. garante que o diretório foi sincronizado (o time vem da OU do Workspace)
2. mapeia o Shared Drive -> time (regra de classificação nº 1)
3. abre o canal push do Drive (changes.watch) e grava o page token
4. enfileira o backfill de todos os arquivos do drive
Depois disso, toda edição no Drive chega sozinha ao catálogo.
"""

from __future__ import annotations

import argparse

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from kc.bus import get_bus
from kc.config import get_settings
from kc.connectors import get_connector
from kc.db import session_scope
from kc.models import SyncState, Team, TeamSource
from kc.pipeline.index import sync_directory


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--team", required=True, help="slug do time (derivado do nome da OU)")
    ap.add_argument("--shared-drive", action="append", default=[], help="id do Shared Drive (repetível)")
    ap.add_argument("--folder", action="append", default=[], help="id de pasta (repetível)")
    ap.add_argument("--slack-channel")
    args = ap.parse_args()

    s = get_settings()
    conn = get_connector()
    print("diretório:", sync_directory())

    with session_scope() as sess:
        team = sess.scalar(select(Team).where(Team.slug == args.team))
        if team is None:
            raise SystemExit(f"time '{args.team}' não encontrado nas OUs do Workspace")
        if args.slack_channel:
            team.slack_channel = args.slack_channel
        for kind, refs in (("shared_drive", args.shared_drive), ("folder", args.folder)):
            for ref in refs:
                sess.execute(
                    pg_insert(TeamSource).values(team_id=team.id, kind=kind, ref=ref)
                    .on_conflict_do_update(index_elements=["kind", "ref"], set_={"team_id": team.id})
                )

    bus = get_bus()
    for drive_id in args.shared_drive:
        token = conn.start_page_token(drive_id)
        channel = conn.watch_drive(drive_id, token) if s.drive_webhook_url else {}
        with session_scope() as sess:
            sess.merge(SyncState(key=f"drive:{drive_id}", value={"page_token": token, "channel": channel}))
        files = conn.list_files(drive_id)
        for fid in files:
            bus.publish(s.topic_changes, {"kind": "file.changed", "source": conn.source, "external_id": fid})
        print(f"drive {drive_id}: canal={channel.get('id', '-')} backfill={len(files)} arquivos")


if __name__ == "__main__":
    main()
