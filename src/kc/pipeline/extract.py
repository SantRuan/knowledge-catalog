"""RawDocument -> blocos de texto + dados estruturados + links (linhagem)."""

from __future__ import annotations

import hashlib
import json
import re
import statistics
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
    structured: dict | None
    summary: str
    links: list[str]


def content_hash(doc: RawDocument) -> str:
    payload = json.dumps({"t": doc.title, "c": doc.content}, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(payload.encode()).hexdigest()


def _is_num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _sheet_blocks(title: str, content: dict) -> tuple[list[Block], list[str]]:
    blocks, summary = [], []
    for sh in content.get("sheets", []):
        cols, rows = sh["columns"], sh["rows"]
        stats, cats = [], []
        for i, c in enumerate(cols):
            vals = [r[i] for r in rows if i < len(r) and r[i] is not None]
            nums = [v for v in vals if _is_num(v)]
            if nums and len(nums) >= len(vals) * 0.8:
                stats.append(f"{c}: mín {min(nums):g}, média {statistics.fmean(nums):.2f}, máx {max(nums):g}")
            else:
                distinct = sorted({str(v) for v in vals})
                if 0 < len(distinct) <= 20:
                    cats.append(f"{c} ∈ {{{', '.join(distinct)}}}")
        schema = (
            f"Planilha '{title}', aba '{sh['name']}': {len(rows)} linhas. Colunas: {', '.join(cols)}.\n"
            + ("Estatísticas: " + "; ".join(stats) + ".\n" if stats else "")
            + ("Valores: " + "; ".join(cats) + "." if cats else "")
        )
        blocks.append(Block(schema, {"sheet": sh["name"], "part": "schema"}))
        summary.append(f"aba {sh['name']} ({', '.join(cols)})")
        for start in range(0, len(rows), ROWS_PER_BLOCK):
            part = rows[start : start + ROWS_PER_BLOCK]
            lines = ["; ".join(f"{c}={v}" for c, v in zip(cols, r) if v not in (None, "")) for r in part]
            blocks.append(
                Block(
                    f"Planilha '{title}', aba '{sh['name']}', linhas {start + 1}-{start + len(part)}:\n" + "\n".join(lines),
                    {"sheet": sh["name"], "rows": [start + 1, start + len(part)]},
                )
            )
    return blocks, summary


def extract(doc: RawDocument) -> Extracted:
    c = doc.content or {}
    blocks: list[Block] = []
    summary_parts: list[str] = []
    structured = None

    if doc.kind == "sheet":
        blocks, summary_parts = _sheet_blocks(doc.title, c)
        structured = c
    elif doc.kind == "slides":
        for i, s in enumerate(c.get("slides", []), 1):
            text = "\n".join(p for p in (s.get("title", ""), s.get("body", "")) if p)
            if s.get("notes"):
                text += f"\nNotas: {s['notes']}"
            if text.strip():
                blocks.append(Block(f"Apresentação '{doc.title}', slide {i}: {text}", {"slide": i}))
                if s.get("title"):
                    summary_parts.append(s["title"])
    elif doc.kind == "doc":
        for s in c.get("sections", []):
            if s.get("text", "").strip():
                blocks.append(Block(f"Documento '{doc.title}' — {s.get('heading', '')}\n{s['text']}", {"section": s.get("heading", "")}))
                summary_parts.append(s.get("heading", ""))
    if not blocks:  # arquivos sem conteúdo extraível ainda são catalogados por metadados
        blocks.append(Block(f"Arquivo '{doc.title}' ({doc.kind})", {"part": "metadata"}))

    raw_text = json.dumps(c, ensure_ascii=False, default=str)
    links = sorted({m for m in _LINK_RE.findall(raw_text) if m != doc.external_id})
    summary = f"{doc.title}: " + "; ".join(p for p in summary_parts if p)[:400]
    return Extracted(blocks=blocks, structured=structured, summary=summary, links=links)
