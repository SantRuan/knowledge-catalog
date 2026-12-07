"""Conector offline: lê o mesmo formato normalizado de arquivos JSON em fixtures/.

Permite rodar a POC ponta a ponta sem credenciais do Workspace. Editar um JSON e
republicar o evento simula uma edição no Drive.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from kc.connectors.base import DirectorySnapshot, DomainHint, PersonRecord, RawDocument, TeamRecord


class FixtureConnector:
    source = "fixtures"

    def __init__(self, root: str) -> None:
        self.root = Path(root)

    def _files(self) -> dict[str, Path]:
        return {p.stem: p for p in sorted((self.root / "drive").glob("*.json"))}

    def fetch(self, external_id: str) -> RawDocument | None:
        path = self._files().get(external_id)
        if path is None:
            return None
        d = json.loads(path.read_text(encoding="utf-8"))
        modified = d.get("modified_at")
        return RawDocument(
            external_id=external_id,
            source=self.source,
            kind=d["kind"],
            title=d["title"],
            uri=d.get("uri") or f"https://docs.google.com/{_uri_kind(d['kind'])}/d/{external_id}",
            owner_email=d.get("owner_email"),
            modified_at=datetime.fromisoformat(modified) if modified else None,
            parents=d.get("parents", []),
            drive_id=d.get("drive_id"),
            principals=d.get("principals", []),
            content=d.get("content", {}),
            deleted=d.get("deleted", False),
        )

    def aspects(self, doc: RawDocument) -> dict[str, dict]:
        from kc.aspects import workspace_aspects  # mesmo contrato do conector real

        return workspace_aspects(doc)

    def list_files(self, drive_id: str) -> list[str]:
        out = []
        for fid, path in self._files().items():
            if json.loads(path.read_text(encoding="utf-8")).get("drive_id") == drive_id:
                out.append(fid)
        return out

    def all_file_ids(self) -> list[str]:
        return list(self._files())

    def directory_snapshot(self) -> DirectorySnapshot:
        org = json.loads((self.root / "org.json").read_text(encoding="utf-8"))
        teams = [TeamRecord(**t) for t in org["org_units"]]
        people = [PersonRecord(**p) for p in org["people"]]
        return DirectorySnapshot(teams=teams, people=people)

    def domain_hints(self) -> list[DomainHint]:
        path = self.root / "domains.json"
        if not path.exists():
            return []
        return [DomainHint(**h) for h in json.loads(path.read_text(encoding="utf-8"))]

    def team_sources(self) -> list[dict]:
        path = self.root / "team_sources.json"
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else []


def _uri_kind(kind: str) -> str:
    return {"sheet": "spreadsheets", "slides": "presentation", "doc": "document"}.get(kind, "file")
