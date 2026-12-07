"""Normalização de texto compartilhada (PT/EN)."""

import re
import unicodedata

STOPWORDS = {
    "a", "o", "as", "os", "de", "da", "do", "das", "dos", "e", "em", "no", "na", "nos", "nas",
    "um", "uma", "uns", "umas", "para", "por", "com", "sem", "que", "qual", "quais", "quem",
    "como", "onde", "quando", "se", "ao", "aos", "ou", "mais", "menos", "muito", "sobre",
    "entre", "este", "esta", "isso", "esse", "essa", "meu", "minha", "nosso", "nossa", "sao",
    "ser", "foi", "tem", "ha", "eh", "the", "of", "and", "to", "in", "is", "for", "on", "what",
    "which", "who", "how", "me", "diga", "mostre", "time", "equipe",
}

_TOKEN_RE = re.compile(r"[a-z0-9]+")


def strip_accents(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c))


def normalize(s: str) -> str:
    return strip_accents(s).lower()


def tokens(s: str) -> list[str]:
    return [t for t in _TOKEN_RE.findall(normalize(s)) if len(t) > 1 and t not in STOPWORDS]


def stem(t: str) -> str:
    """Stemming leve: prefixo de 6 chars agrupa flexões (margem/margens, preco/precos)."""
    if t.isdigit():
        return t
    return t[:6]
