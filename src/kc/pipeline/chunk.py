"""Quebra blocos longos em janelas com sobreposição, preservando metadados."""

from kc.pipeline.extract import Block

MAX_CHARS = 1200
OVERLAP = 150


def chunk_blocks(blocks: list[Block], max_chars: int = MAX_CHARS, overlap: int = OVERLAP) -> list[Block]:
    out: list[Block] = []
    for b in blocks:
        text = b.text.strip()
        if len(text) <= max_chars:
            out.append(b)
            continue
        header = text.split("\n", 1)[0][:200]  # repete o cabeçalho para dar contexto à janela
        start = 0
        while start < len(text):
            end = min(len(text), start + max_chars)
            if end < len(text):  # corta em fronteira de linha/frase quando possível
                cut = max(text.rfind("\n", start, end), text.rfind(". ", start, end))
                if cut > start + max_chars // 2:
                    end = cut + 1
            piece = text[start:end].strip()
            if start > 0:
                piece = f"{header} (cont.)\n{piece}"
            out.append(Block(piece, {**b.meta, "window": len(out)}))
            if end >= len(text):
                break
            start = max(end - overlap, start + 1)
    return out
