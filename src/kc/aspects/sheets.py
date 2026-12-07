"""Aspects do conector Google Sheets: schema/estatísticas (pesquisável) e dados (sob demanda)."""

from __future__ import annotations

import statistics
from typing import Any

from kc.aspects.registry import NUM, STR, AspectType, obj, register

_COLUMN = {
    "type": "object",
    "properties": {
        "name": STR,
        "type": {"type": "string", "enum": ["number", "text", "mixed", "empty"]},
        "min": NUM,
        "max": NUM,
        "mean": NUM,
        "distinct_values": {"type": "array", "items": STR},
    },
    "required": ["name", "type"],
}


def _render_schema(d: dict) -> str:
    out = []
    for sh in d["sheets"]:
        cols = []
        for c in sh["columns"]:
            if c["type"] == "number":
                cols.append(f"{c['name']} (número, {c['min']:g}–{c['max']:g}, média {c['mean']:.2f})")
            elif c.get("distinct_values"):
                cols.append(f"{c['name']} ({', '.join(c['distinct_values'])})")
            else:
                cols.append(c["name"])
        out.append(f"Aba '{sh['name']}' com {sh['row_count']} linhas. Colunas: " + "; ".join(cols))
    return "\n".join(out)


SHEETS_SCHEMA = AspectType(
    slug="sheets.schema",
    connector="sheets",
    description="Estrutura da planilha: abas, colunas, tipos, estatísticas e valores categóricos.",
    schema=obj(
        {
            "sheets": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {"name": STR, "row_count": {"type": "integer"}, "columns": {"type": "array", "items": _COLUMN}},
                    "required": ["name", "row_count", "columns"],
                },
            },
            "sheet_count": {"type": "integer"},
        },
        ["sheets"],
    ),
    embed=True,
    render=_render_schema,
)

SHEETS_DATA = AspectType(
    slug="sheets.data",
    connector="sheets",
    description="Linhas da planilha (até 5.000 por aba). Usado para cálculos; pesado, só retornado sob demanda.",
    schema=obj(
        {
            "sheets": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {"name": STR, "columns": {"type": "array", "items": STR}, "rows": {"type": "array"}},
                    "required": ["name", "columns", "rows"],
                },
            }
        },
        ["sheets"],
    ),
    heavy=True,
)

register(SHEETS_SCHEMA, SHEETS_DATA)


def _is_num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _column(name: str, vals: list[Any]) -> dict:
    if not vals:
        return {"name": name, "type": "empty"}
    nums = [v for v in vals if _is_num(v)]
    if len(nums) == len(vals):
        return {"name": name, "type": "number", "min": min(nums), "max": max(nums), "mean": round(statistics.fmean(nums), 4)}
    distinct = sorted({str(v) for v in vals})
    col = {"name": name, "type": "mixed" if nums else "text"}
    if len(distinct) <= 20:
        col["distinct_values"] = distinct
    return col


def build(content: dict) -> dict[str, dict]:
    sheets = content.get("sheets", [])
    schema = []
    for sh in sheets:
        cols, rows = sh["columns"], sh["rows"]
        schema.append(
            {
                "name": sh["name"],
                "row_count": len(rows),
                "columns": [_column(c, [r[i] for r in rows if i < len(r) and r[i] not in (None, "")]) for i, c in enumerate(cols)],
            }
        )
    return {
        SHEETS_SCHEMA.slug: {"sheets": schema, "sheet_count": len(schema)},
        SHEETS_DATA.slug: {"sheets": [{"name": s["name"], "columns": s["columns"], "rows": s["rows"]} for s in sheets]},
    }
