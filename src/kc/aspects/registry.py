"""Núcleo do modelo Asset + Aspect.

- Asset  : identidade mínima de um item do catálogo (o quê, onde, de qual domínio).
- Aspect : bloco tipado de metadados anexado ao asset, com JSON Schema próprio.
  Cada conector declara os aspect types que produz. Novos conectores = novos aspects,
  sem alterar o schema do banco.

Cada AspectType pode ser `embed=True`: o render() vira um chunk indexado, de modo que a
busca semântica encontra assets também pelos metadados (dono, colunas, títulos...).
`heavy=True` marca aspects grandes (ex.: dados de planilha) que não saem por padrão no /search.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import jsonschema


@dataclass(frozen=True)
class AspectType:
    slug: str  # "<conector>.<nome>"
    connector: str
    description: str
    schema: dict[str, Any]
    embed: bool = False
    heavy: bool = False
    render: Callable[[dict[str, Any]], str] | None = field(default=None, compare=False)

    @property
    def fields(self) -> set[str]:
        return set(self.schema.get("properties", {}))

    def validate(self, data: dict[str, Any]) -> None:
        jsonschema.validate(data, self.schema)

    def to_text(self, data: dict[str, Any], asset_title: str) -> str | None:
        if not self.embed or self.render is None:
            return None
        body = self.render(data).strip()
        return f"[{self.slug}] {asset_title}\n{body}" if body else None


REGISTRY: dict[str, AspectType] = {}


def register(*types: AspectType) -> None:
    for t in types:
        if not t.slug.startswith(f"{t.connector}."):
            raise ValueError(f"aspect {t.slug} deve começar com '{t.connector}.'")
        REGISTRY[t.slug] = t


def get(slug: str) -> AspectType:
    try:
        return REGISTRY[slug]
    except KeyError as e:
        raise KeyError(f"aspect type desconhecido: {slug}") from e


def obj(properties: dict[str, Any], required: list[str] | None = None) -> dict[str, Any]:
    """Atalho para JSON Schema de objeto."""
    return {"type": "object", "properties": properties, "required": required or [], "additionalProperties": False}


STR = {"type": "string"}
NSTR = {"type": ["string", "null"]}
NUM = {"type": "number"}
BOOL = {"type": "boolean"}
STRS = {"type": "array", "items": {"type": "string"}}
