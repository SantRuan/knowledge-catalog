"""Conector real do Google Workspace (Drive + Sheets + Slides + Docs + Directory).

Atualização sem intervenção humana:
  1. `watch_drive()` abre um canal push (changes.watch) por Shared Drive.
  2. O Drive chama POST /webhooks/drive a cada mudança; o gateway lê só o delta
     via changes.list(pageToken) e publica `file.changed` no Pub/Sub.
  3. scripts/renew_watch_channels.py (Cloud Scheduler) renova os canais antes de expirarem.
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from kc.config import get_settings
from kc.connectors.base import DirectorySnapshot, DomainHint, RawDocument
from kc.connectors.docs import read_document
from kc.connectors.directory import read_directory
from kc.connectors.google_auth import service
from kc.connectors.sheets import read_spreadsheet
from kc.connectors.slides import read_presentation

MIME_KIND = {
    "application/vnd.google-apps.spreadsheet": "sheet",
    "application/vnd.google-apps.presentation": "slides",
    "application/vnd.google-apps.document": "doc",
}
FILE_FIELDS = "id,name,mimeType,webViewLink,owners(emailAddress),modifiedTime,parents,driveId,trashed"


def principal_from_permission(p: dict) -> str | None:
    t = p.get("type")
    if t in ("user", "group") and p.get("emailAddress"):
        return f"{t}:{p['emailAddress'].lower()}"
    if t == "domain" and p.get("domain"):
        return f"domain:{p['domain'].lower()}"
    if t == "anyone":
        return "anyone"
    return None


class GoogleWorkspaceConnector:
    source = "drive"

    @property
    def drive(self):
        return service("drive", "v3")

    def fetch(self, external_id: str) -> RawDocument | None:
        from googleapiclient.errors import HttpError

        try:
            f = self.drive.files().get(fileId=external_id, fields=FILE_FIELDS, supportsAllDrives=True).execute()
        except HttpError as e:
            if e.resp.status == 404:
                return None
            raise
        kind = MIME_KIND.get(f["mimeType"], "other")
        perms = self.drive.permissions().list(
            fileId=external_id,
            supportsAllDrives=True,
            fields="permissions(type,emailAddress,domain,role)",
        ).execute()
        principals = [p for p in map(principal_from_permission, perms.get("permissions", [])) if p]
        owners = f.get("owners") or []
        doc = RawDocument(
            external_id=f["id"],
            source=self.source,
            kind=kind,
            title=f["name"],
            uri=f.get("webViewLink", ""),
            owner_email=owners[0]["emailAddress"].lower() if owners else None,
            modified_at=datetime.fromisoformat(f["modifiedTime"].replace("Z", "+00:00")),
            parents=f.get("parents", []),
            drive_id=f.get("driveId"),
            principals=principals,
            deleted=bool(f.get("trashed")),
        )
        if doc.deleted:
            return doc
        if kind == "sheet":
            doc.content = read_spreadsheet(service("sheets", "v4"), external_id)
        elif kind == "slides":
            doc.content = read_presentation(service("slides", "v1"), external_id)
        elif kind == "doc":
            doc.content = read_document(service("docs", "v1"), external_id)
        return doc

    def aspects(self, doc: RawDocument) -> dict[str, dict]:
        """drive.file + drive.sharing + aspects do tipo (sheets.*, slides.deck, docs.outline)."""
        from kc.aspects import workspace_aspects

        return workspace_aspects(doc)

    def list_files(self, drive_id: str) -> list[str]:
        ids, token = [], None
        while True:
            resp = self.drive.files().list(
                corpora="drive",
                driveId=drive_id,
                includeItemsFromAllDrives=True,
                supportsAllDrives=True,
                q="trashed = false and mimeType != 'application/vnd.google-apps.folder'",
                fields="nextPageToken,files(id)",
                pageSize=1000,
                pageToken=token,
            ).execute()
            ids += [f["id"] for f in resp.get("files", [])]
            token = resp.get("nextPageToken")
            if not token:
                return ids

    # --- delta de mudanças -------------------------------------------------
    def start_page_token(self, drive_id: str) -> str:
        return self.drive.changes().getStartPageToken(driveId=drive_id, supportsAllDrives=True).execute()[
            "startPageToken"
        ]

    def list_changes(self, drive_id: str, page_token: str) -> tuple[list[dict], str]:
        """Retorna ([{file_id, removed}], novo page token)."""
        changes, token = [], page_token
        while True:
            resp = self.drive.changes().list(
                pageToken=token,
                driveId=drive_id,
                includeItemsFromAllDrives=True,
                supportsAllDrives=True,
                fields="nextPageToken,newStartPageToken,changes(fileId,removed,file(trashed,mimeType))",
            ).execute()
            for c in resp.get("changes", []):
                f = c.get("file") or {}
                if f.get("mimeType") == "application/vnd.google-apps.folder":
                    continue
                changes.append({"file_id": c["fileId"], "removed": c.get("removed") or f.get("trashed", False)})
            if "newStartPageToken" in resp:
                return changes, resp["newStartPageToken"]
            token = resp["nextPageToken"]

    def watch_drive(self, drive_id: str, page_token: str) -> dict:
        s = get_settings()
        expiration = datetime.now(timezone.utc) + timedelta(days=6)
        body = {
            "id": f"kc-{drive_id}-{uuid.uuid4().hex[:8]}",
            "type": "web_hook",
            "address": s.drive_webhook_url,
            "token": f"{s.drive_webhook_token}|{drive_id}",
            "expiration": int(expiration.timestamp() * 1000),
        }
        return self.drive.changes().watch(
            pageToken=page_token, driveId=drive_id, supportsAllDrives=True, includeItemsFromAllDrives=True, body=body
        ).execute()

    def stop_channel(self, channel_id: str, resource_id: str) -> None:
        self.drive.channels().stop(body={"id": channel_id, "resourceId": resource_id}).execute()

    # --- diretório ---------------------------------------------------------
    def directory_snapshot(self) -> DirectorySnapshot:
        return read_directory(service("admin", "directory_v1", as_admin=True), get_settings().google_customer)

    def domain_hints(self) -> list[DomainHint]:
        path = Path(get_settings().fixtures_dir) / "domains.json"
        if not path.exists():
            return []
        return [DomainHint(**h) for h in json.loads(path.read_text(encoding="utf-8"))]
