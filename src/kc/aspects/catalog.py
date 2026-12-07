"""Aspects produzidos pelo próprio catálogo (conector 'kc'): classificação, linhagem e frescor."""

from __future__ import annotations

from datetime import datetime, timezone

from kc.aspects.registry import BOOL, NSTR, NUM, STR, STRS, AspectType, obj, register

KC_CLASSIFICATION = AspectType(
    slug="kc.classification",
    connector="kc",
    description="Como o asset foi atribuído ao domínio: source_map | owner_team | semantic | manual | none.",
    schema=obj(
        {
            "method": {"type": "string", "enum": ["source_map", "owner_team", "semantic", "manual", "none"]},
            "confidence": NUM,
            "candidates": {"type": "array", "items": {"type": "object"}},
            "confirmed_by": NSTR,
        },
        ["method", "confidence"],
    ),
)

KC_LINEAGE = AspectType(
    slug="kc.lineage",
    connector="kc",
    description="Outros arquivos referenciados por este asset (links do Drive encontrados no conteúdo).",
    schema=obj({"references": STRS}, ["references"]),
)

KC_FRESHNESS = AspectType(
    slug="kc.freshness",
    connector="kc",
    description="Frescor do conteúdo: última modificação na origem, idade em dias e se está desatualizado.",
    schema=obj(
        {"source_modified_at": NSTR, "indexed_at": STR, "age_days": {"type": ["number", "null"]}, "stale": BOOL},
        ["indexed_at", "stale"],
    ),
)

register(KC_CLASSIFICATION, KC_LINEAGE, KC_FRESHNESS)


def classification(method: str, confidence: float, candidates: list | None = None, confirmed_by: str | None = None) -> dict:
    d: dict = {"method": method, "confidence": round(float(confidence), 4)}
    if candidates:
        d["candidates"] = candidates
    if confirmed_by:
        d["confirmed_by"] = confirmed_by
    return {KC_CLASSIFICATION.slug: d}


def lineage(references: list[str]) -> dict:
    return {KC_LINEAGE.slug: {"references": sorted(set(references))}}


def freshness(modified_at: datetime | None, stale_after_days: int, indexed_at: datetime | None = None) -> dict:
    now = datetime.now(timezone.utc)
    age = round((now - modified_at).total_seconds() / 86400, 1) if modified_at else None
    return {
        KC_FRESHNESS.slug: {
            "source_modified_at": modified_at.isoformat() if modified_at else None,
            "indexed_at": (indexed_at or now).isoformat(),
            "age_days": age,
            "stale": age is not None and age > stale_after_days,
        }
    }
