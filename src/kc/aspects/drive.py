"""Aspects do conector Google Drive (também emitidos pelo conector de fixtures, que o simula)."""

from __future__ import annotations

from kc.aspects.registry import NSTR, STR, STRS, AspectType, obj, register
from kc.connectors.base import RawDocument

MIME = {
    "sheet": "application/vnd.google-apps.spreadsheet",
    "slides": "application/vnd.google-apps.presentation",
    "doc": "application/vnd.google-apps.document",
}

DRIVE_FILE = AspectType(
    slug="drive.file",
    connector="drive",
    description="Metadados do arquivo no Drive: dono, pastas, Shared Drive, última modificação.",
    schema=obj(
        {
            "mime_type": STR,
            "owner_email": NSTR,
            "parents": STRS,
            "drive_id": NSTR,
            "modified_at": NSTR,
            "web_view_link": STR,
        },
        ["mime_type", "parents"],
    ),
)

DRIVE_SHARING = AspectType(
    slug="drive.sharing",
    connector="drive",
    description="Compartilhamento espelhado do Drive. visibility: restricted | domain | public.",
    schema=obj(
        {
            "visibility": {"type": "string", "enum": ["restricted", "domain", "public"]},
            "principals": STRS,
            "principal_count": {"type": "integer"},
        },
        ["visibility", "principals"],
    ),
    embed=True,
    render=lambda d: f"Visibilidade: {d['visibility']}",
)

register(DRIVE_FILE, DRIVE_SHARING)


def build(doc: RawDocument) -> dict[str, dict]:
    p = sorted(set(doc.principals))
    visibility = "public" if "anyone" in p else "domain" if any(x.startswith("domain:") for x in p) else "restricted"
    return {
        DRIVE_FILE.slug: {
            "mime_type": MIME.get(doc.kind, "application/octet-stream"),
            "owner_email": doc.owner_email,
            "parents": list(doc.parents),
            "drive_id": doc.drive_id,
            "modified_at": doc.modified_at.isoformat() if doc.modified_at else None,
            "web_view_link": doc.uri,
        },
        DRIVE_SHARING.slug: {"visibility": visibility, "principals": p, "principal_count": len(p)},
    }
