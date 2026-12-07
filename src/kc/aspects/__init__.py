"""Aspects por conector. Importar este pacote registra todos os aspect types.

  drive.file, drive.sharing          <- conector Drive
  sheets.schema, sheets.data         <- conector Sheets
  slides.deck                        <- conector Slides
  docs.outline                       <- conector Docs
  directory.ownership                <- conector Directory (Admin SDK)
  kc.classification, kc.lineage, kc.freshness  <- o próprio catálogo
"""

from kc.aspects import catalog, directory, docs, drive, sheets, slides  # noqa: F401  (registro)
from kc.aspects.registry import REGISTRY, AspectType, get
from kc.connectors.base import RawDocument

KIND_BUILDERS = {"sheet": sheets.build, "slides": slides.build, "doc": docs.build}


def workspace_aspects(doc: RawDocument) -> dict[str, dict]:
    """Aspects que vêm da origem (Drive + conector específico do tipo de arquivo)."""
    out = drive.build(doc)
    builder = KIND_BUILDERS.get(doc.kind)
    if builder and doc.content:
        out.update(builder(doc.content))
    return out


__all__ = ["REGISTRY", "AspectType", "get", "workspace_aspects"]
