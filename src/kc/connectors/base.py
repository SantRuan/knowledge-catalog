"""Contratos dos conectores. Todo conector entrega o mesmo formato normalizado.

content por tipo:
  sheet  -> {"sheets": [{"name": str, "columns": [str], "rows": [[...]]}]}
  slides -> {"slides": [{"title": str, "body": str, "notes": str}]}
  doc    -> {"sections": [{"heading": str, "text": str}]}
  other  -> {}
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol


@dataclass
class RawDocument:
    external_id: str
    source: str
    kind: str
    title: str
    uri: str = ""
    owner_email: str | None = None
    modified_at: datetime | None = None
    parents: list[str] = field(default_factory=list)
    drive_id: str | None = None
    principals: list[str] = field(default_factory=list)  # user:x group:x domain:x anyone
    content: dict[str, Any] = field(default_factory=dict)
    deleted: bool = False


@dataclass
class TeamRecord:
    org_unit_path: str  # ex.: /Comercial/Pricing
    name: str
    slack_channel: str | None = None

    @property
    def slug(self) -> str:
        from kc.ai.text import normalize

        leaf = self.org_unit_path.rstrip("/").split("/")[-1] or "root"
        return "-".join(normalize(leaf).split())

    @property
    def parent_path(self) -> str | None:
        parts = self.org_unit_path.rstrip("/").split("/")
        return "/".join(parts[:-1]) if len(parts) > 2 else None


@dataclass
class PersonRecord:
    email: str
    name: str
    org_unit_path: str
    title: str = ""
    manager_email: str | None = None
    groups: list[str] = field(default_factory=list)


@dataclass
class DirectorySnapshot:
    teams: list[TeamRecord]
    people: list[PersonRecord]


@dataclass
class DomainHint:
    """Enriquecimento opcional de um domínio (descrição, palavras-chave, glossário)."""

    team_slug: str
    description: str = ""
    keywords: list[str] = field(default_factory=list)
    glossary: dict[str, str] = field(default_factory=dict)


class SourceConnector(Protocol):
    source: str

    def fetch(self, external_id: str) -> RawDocument | None: ...

    def directory_snapshot(self) -> DirectorySnapshot: ...

    def domain_hints(self) -> list[DomainHint]: ...

    def list_files(self, drive_id: str) -> list[str]: ...

    def aspects(self, doc: RawDocument) -> dict[str, dict]:
        """Aspects que o conector produz para o documento (slug -> dados validados por JSON Schema)."""
        ...
