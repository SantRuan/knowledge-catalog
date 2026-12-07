"""Aspects do conector Google Docs."""

from __future__ import annotations

from kc.aspects.registry import STRS, AspectType, obj, register

DOCS_OUTLINE = AspectType(
    slug="docs.outline",
    connector="docs",
    description="Sumário do documento: títulos de seção, número de seções e de palavras.",
    schema=obj({"headings": STRS, "section_count": {"type": "integer"}, "word_count": {"type": "integer"}}, ["headings"]),
    embed=True,
    render=lambda d: f"Documento com {d['section_count']} seções ({d['word_count']} palavras): " + " | ".join(d["headings"]),
)

register(DOCS_OUTLINE)


def build(content: dict) -> dict[str, dict]:
    sections = content.get("sections", [])
    return {
        DOCS_OUTLINE.slug: {
            "headings": [s.get("heading", "") for s in sections if s.get("heading")],
            "section_count": len(sections),
            "word_count": sum(len(s.get("text", "").split()) for s in sections),
        }
    }
