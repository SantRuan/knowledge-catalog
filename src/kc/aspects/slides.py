"""Aspects do conector Google Slides."""

from __future__ import annotations

from kc.aspects.registry import BOOL, STRS, AspectType, obj, register

SLIDES_DECK = AspectType(
    slug="slides.deck",
    connector="slides",
    description="Estrutura da apresentação: quantidade de slides, títulos e presença de notas do apresentador.",
    schema=obj({"slide_count": {"type": "integer"}, "titles": STRS, "has_speaker_notes": BOOL}, ["slide_count", "titles"]),
    embed=True,
    render=lambda d: f"Apresentação com {d['slide_count']} slides. Títulos: " + " | ".join(t for t in d["titles"] if t),
)

register(SLIDES_DECK)


def build(content: dict) -> dict[str, dict]:
    slides = content.get("slides", [])
    return {
        SLIDES_DECK.slug: {
            "slide_count": len(slides),
            "titles": [s.get("title", "") for s in slides],
            "has_speaker_notes": any(s.get("notes") for s in slides),
        }
    }
