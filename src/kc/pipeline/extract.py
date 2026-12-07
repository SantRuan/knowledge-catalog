"""RawDocument -> blocos de texto do CONTEÚDO + descrição + links (linhagem).

Metadados estruturais (schema da planilha, sumário do doc, títulos dos slides...) não
são extraídos aqui: viram aspects do respectivo conector (kc.aspects.*).
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from typing import Any

from kc.connectors.base import RawDocument

ROWS_PER_BLOCK = 25
_LINK_RE = re.compile(r"docs\.google\.com/(?:spreadsheets|presentation|document)/d/([A-Za-z0-9_-]+)")


@dataclass
class Block:
    text: str
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass
class Extracted:
    blocks: list[Block]
    description: str
    links: list[str]


def content_hash(doc: RawDocument) -> str:
    payload = json.dumps({"t": doc.title, "c": doc.content}, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(payload.encode()).hexdigest()


def extract(doc: RawDocument) -> Extracted:
    c = doc.content or {}
    blocks: list[Block] = []
    desc: list[str] = []

    if doc.kind == "sheet":
        for sh in c.get("sheets", []):
            cols, rows = sh["columns"], sh["rows"]
            desc.append(f"aba {sh['name']} ({', '.join(cols)})")
            for start in range(0, len(rows), ROWS_PER_BLOCK):
                part = rows[start : start + ROWS_PER_BLOCK]
                lines = ["; ".join(f"{col}={v}" for col, v in zip(cols, r) if v not in (None, "")) for r in part]
                blocks.append(
                    Block(
                        f"Planilha '{doc.title}', aba '{sh['name']}', linhas {start + 1}-{start + len(part)}:\n" + "\n".join(lines),
                        {"sheet": sh["name"], "rows": [start + 1, start + len(part)]},
                    )
                )
    elif doc.kind == "slides":
        for i, s in enumerate(c.get("slides", []), 1):
            text = "\n".join(p for p in (s.get("title", ""), s.get("body", "")) if p)
            if s.get("notes"):
                text += f"\nNotas: {s['notes']}"
            if text.strip():
                blocks.append(Block(f"Apresentação '{doc.title}', slide {i}: {text}", {"slide": i}))
                if s.get("title"):
                    desc.append(s["title"])
    elif doc.kind == "doc":
        for s in c.get("sections", []):
            if s.get("text", "").strip():
                blocks.append(Block(f"Documento '{doc.title}' — {s.get('heading', '')}\n{s['text']}", {"section": s.get("heading", "")}))
                desc.append(s.get("heading", ""))
    if not blocks:
        blocks.append(Block(f"Arquivo '{doc.title}' ({doc.kind})", {"metadata_only": True}))

    for b in blocks:
        b.meta["part"] = "content"
    links = sorted({m for m in _LINK_RE.findall(json.dumps(c, ensure_ascii=False, default=str)) if m != doc.external_id})
    description = f"{doc.title}: " + "; ".join(p for p in desc if p)[:400]
    return Extracted(blocks=blocks, description=description, links=links)
