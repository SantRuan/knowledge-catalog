"""Persistência de aspects: validação por JSON Schema, upsert e chunks pesquisáveis de aspect."""

from __future__ import annotations

from functools import lru_cache
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from kc.ai.providers import get_embeddings
from kc.aspects import REGISTRY, get
from kc.db import session_scope
from kc.models import AspectTypeRow, AssetAspect, Chunk


@lru_cache
def ensure_aspect_types() -> int:
    """Sincroniza o registro em código -> tabela aspect_types (uma vez por processo)."""
    with session_scope() as s:
        for t in REGISTRY.values():
            values = dict(connector=t.connector, description=t.description, json_schema=t.schema, embed=t.embed, heavy=t.heavy)
            s.execute(
                pg_insert(AspectTypeRow)
                .values(slug=t.slug, **values)
                .on_conflict_do_update(
                    index_elements=["slug"],
                    set_={"connector": t.connector, "description": t.description, "schema": t.schema, "embed": t.embed, "heavy": t.heavy},
                )
            )
    return len(REGISTRY)


def load(s: Session, asset_id: int, types: list[str] | None = None) -> dict[str, dict]:
    q = select(AssetAspect.aspect_type, AssetAspect.data).where(AssetAspect.asset_id == asset_id)
    if types is not None:
        q = q.where(AssetAspect.aspect_type.in_(types))
    return dict(s.execute(q).all())


def load_many(s: Session, asset_ids: list[int], types: list[str] | None) -> dict[int, dict[str, dict]]:
    out: dict[int, dict[str, dict]] = {a: {} for a in asset_ids}
    if not asset_ids or types == []:
        return out
    q = select(AssetAspect.asset_id, AssetAspect.aspect_type, AssetAspect.data).where(AssetAspect.asset_id.in_(asset_ids))
    if types is not None:
        q = q.where(AssetAspect.aspect_type.in_(types))
    for aid, t, d in s.execute(q):
        out[aid][t] = d
    return out


def save(s: Session, asset_id: int, asset_title: str, aspects: dict[str, dict[str, Any]], replace: bool = False) -> int:
    """Valida, faz upsert e mantém os chunks de aspects pesquisáveis. Retorna quantos chunks foram re-embedados.

    replace=True remove aspects do asset que não vieram em `aspects` (ex.: arquivo mudou de tipo).
    """
    for slug, data in aspects.items():
        get(slug).validate(data)
        s.execute(
            pg_insert(AssetAspect)
            .values(asset_id=asset_id, aspect_type=slug, data=data)
            .on_conflict_do_update(index_elements=["asset_id", "aspect_type"], set_={"data": data})
        )
    if replace:
        s.execute(delete(AssetAspect).where(AssetAspect.asset_id == asset_id, AssetAspect.aspect_type.not_in(list(aspects))))
    return _sync_aspect_chunks(s, asset_id, asset_title)


def _sync_aspect_chunks(s: Session, asset_id: int, asset_title: str) -> int:
    """Um chunk por aspect `embed=True`. Só re-embeda quando o texto renderizado muda."""
    current = load(s, asset_id, [t.slug for t in REGISTRY.values() if t.embed])
    wanted = {}
    for slug, data in current.items():
        text = get(slug).to_text(data, asset_title) if slug in REGISTRY else None
        if text:
            wanted[slug] = text
    existing = {
        c.meta["aspect"]: c
        for c in s.scalars(select(Chunk).where(Chunk.asset_id == asset_id, Chunk.meta["part"].astext == "aspect"))
    }
    for slug, c in existing.items():
        if slug not in wanted:
            s.delete(c)
    todo = [(slug, t) for slug, t in wanted.items() if slug not in existing or existing[slug].text != t]
    if not todo:
        return 0
    vecs = get_embeddings().embed([t for _, t in todo])
    for (slug, text), v in zip(todo, vecs):
        if slug in existing:
            existing[slug].text, existing[slug].embedding = text, v
        else:
            s.add(Chunk(asset_id=asset_id, ord=10_000 + len(existing), text=text, embedding=v, meta={"part": "aspect", "aspect": slug}))
    return len(todo)
