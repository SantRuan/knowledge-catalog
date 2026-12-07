"""Worker em modo pull (local/emulador). Em produção o mesmo código roda via push no Cloud Run."""

from __future__ import annotations

import logging
import os
import time

from kc.bus import PubSubBus, get_bus
from kc.config import get_settings
from kc.pipeline.index import handle_event
from kc.slack.bot import handle_update

log = logging.getLogger("kc.worker")


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    s = get_settings()
    bus = get_bus()
    if not isinstance(bus, PubSubBus):
        raise SystemExit("o worker requer KC_BUS=pubsub")
    if os.getenv("PUBSUB_EMULATOR_HOST"):
        for attempt in range(30):  # emulador pode demorar a subir
            try:
                bus.ensure_topology()
                break
            except Exception:
                time.sleep(2)

    def on_change(event: dict, mid: str) -> None:
        log.info("evento %s %s -> %s", mid, event.get("kind"), handle_event(event, mid))

    futures = [
        bus.subscribe(s.sub_indexer, on_change, max_messages=4),
        bus.subscribe(s.sub_notifier, handle_update),
    ]
    log.info("worker ouvindo %s e %s", s.sub_indexer, s.sub_notifier)
    try:
        futures[0].result()
    except KeyboardInterrupt:
        for f in futures:
            f.cancel()


if __name__ == "__main__":
    main()
