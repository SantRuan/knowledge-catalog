"""Mensageria: Pub/Sub (real ou emulador) com fallback em memória para testes."""

from __future__ import annotations

import json
import logging
import uuid
from collections import defaultdict
from collections.abc import Callable
from functools import lru_cache
from typing import Any, Protocol

from kc.config import get_settings

log = logging.getLogger(__name__)

Handler = Callable[[dict[str, Any], str], None]  # (evento, event_id)


class Bus(Protocol):
    def publish(self, topic: str, event: dict[str, Any]) -> str: ...


class MemoryBus:
    def __init__(self) -> None:
        self.messages: dict[str, list[tuple[str, dict[str, Any]]]] = defaultdict(list)

    def publish(self, topic: str, event: dict[str, Any]) -> str:
        mid = uuid.uuid4().hex
        self.messages[topic].append((mid, event))
        return mid

    def drain(self, topic: str, handler: Handler) -> int:
        n = 0
        while self.messages[topic]:
            mid, ev = self.messages[topic].pop(0)
            handler(ev, mid)
            n += 1
        return n


class PubSubBus:
    """Usa PUBSUB_EMULATOR_HOST automaticamente quando definido (local)."""

    def __init__(self, project: str) -> None:
        from google.cloud import pubsub_v1

        self.project = project
        self.publisher = pubsub_v1.PublisherClient()
        self._pubsub_v1 = pubsub_v1

    def topic_path(self, topic: str) -> str:
        return self.publisher.topic_path(self.project, topic)

    def publish(self, topic: str, event: dict[str, Any]) -> str:
        data = json.dumps(event, default=str).encode()
        attrs = {"kind": str(event.get("kind", "")), "source": str(event.get("source", ""))}
        return self.publisher.publish(self.topic_path(topic), data, **attrs).result(timeout=30)

    def ensure_topology(self) -> None:
        """Cria tópicos e assinaturas (uso local/emulador; em produção é Terraform)."""
        from google.api_core.exceptions import AlreadyExists

        s = get_settings()
        subscriber = self._pubsub_v1.SubscriberClient()
        for topic, sub in ((s.topic_changes, s.sub_indexer), (s.topic_updates, s.sub_notifier)):
            try:
                self.publisher.create_topic(name=self.topic_path(topic))
            except AlreadyExists:
                pass
            try:
                subscriber.create_subscription(
                    name=subscriber.subscription_path(self.project, sub),
                    topic=self.topic_path(topic),
                    ack_deadline_seconds=120,
                )
            except AlreadyExists:
                pass

    def subscribe(self, subscription: str, handler: Handler, max_messages: int = 10):
        """Pull streaming; ack só depois do handler concluir (at-least-once)."""
        subscriber = self._pubsub_v1.SubscriberClient()
        path = subscriber.subscription_path(self.project, subscription)

        def _cb(message) -> None:
            try:
                handler(json.loads(message.data), message.message_id)
                message.ack()
            except Exception:
                log.exception("falha ao processar mensagem %s", message.message_id)
                message.nack()

        flow = self._pubsub_v1.types.FlowControl(max_messages=max_messages)
        return subscriber.subscribe(path, callback=_cb, flow_control=flow)


@lru_cache
def get_bus() -> Bus:
    s = get_settings()
    if s.bus == "memory":
        return MemoryBus()
    return PubSubBus(s.gcp_project)
