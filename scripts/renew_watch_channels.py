"""Renova canais push do Drive que expiram em < 48h (Cloud Scheduler, a cada 12h).

Também publica `drive.changes` para cada drive, como rede de segurança caso
alguma notificação push tenha sido perdida.
"""

from __future__ import annotations

import time

from sqlalchemy import select

from kc.bus import get_bus
from kc.config import get_settings
from kc.connectors import get_connector
from kc.db import session_scope
from kc.models import SyncState


def main() -> None:
    s = get_settings()
    conn = get_connector()
    now_ms = int(time.time() * 1000)
    with session_scope() as sess:
        states = sess.scalars(select(SyncState).where(SyncState.key.like("drive:%"))).all()
        for st in states:
            drive_id = st.key.split(":", 1)[1]
            ch = (st.value or {}).get("channel") or {}
            if int(ch.get("expiration", 0)) - now_ms < 48 * 3600 * 1000:
                if ch.get("id"):
                    try:
                        conn.stop_channel(ch["id"], ch["resourceId"])
                    except Exception as e:  # canal já expirado
                        print("stop falhou:", e)
                token = st.value.get("page_token") or conn.start_page_token(drive_id)
                st.value = {**st.value, "channel": conn.watch_drive(drive_id, token)}
                print("renovado", drive_id)
            get_bus().publish(s.topic_changes, {"kind": "drive.changes", "drive_id": drive_id})


if __name__ == "__main__":
    main()
