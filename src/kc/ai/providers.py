"""Camada de IA plugável.

- EmbeddingProvider: mock (hashing determinístico, offline) | vertex (text-embedding-005)
- LLMProvider:       mock (devolve o rascunho extrativo) | vertex (Gemini) | anthropic (Claude)

Trocar de provedor = trocar KC_AI_PROVIDER / KC_EMBED_PROVIDER. Nada mais muda.
"""

from __future__ import annotations

import hashlib
import math
from functools import lru_cache
from typing import Protocol

from kc.ai.text import stem, tokens
from kc.config import get_settings


class EmbeddingProvider(Protocol):
    dim: int

    def embed(self, texts: list[str]) -> list[list[float]]: ...


class LLMProvider(Protocol):
    name: str

    def generate(self, system: str, prompt: str, fallback: str = "") -> str: ...

    def pick(self, question: str, options: dict[str, str]) -> str | None:
        """Escolhe uma chave de `options` (desempate de domínio)."""
        ...


# --------------------------------------------------------------------------- mock
class MockEmbeddings:
    """Feature hashing de unigramas e bigramas com stemming leve.

    Não é semântico como um modelo neural, mas é determinístico, grátis e
    suficiente para validar roteamento, ACL e o pipeline ponta a ponta.
    """

    def __init__(self, dim: int) -> None:
        self.dim = dim

    def _vec(self, text: str) -> list[float]:
        v = [0.0] * self.dim
        toks = [stem(t) for t in tokens(text)]
        feats = [(t, 1.0) for t in toks] + [(f"{a}_{b}", 0.5) for a, b in zip(toks, toks[1:])]
        for f, w in feats:
            h = hashlib.blake2b(f.encode(), digest_size=8).digest()
            idx = int.from_bytes(h[:4], "little") % self.dim
            sign = 1.0 if h[4] & 1 else -1.0
            v[idx] += sign * w
        n = math.sqrt(sum(x * x for x in v)) or 1.0
        return [x / n for x in v]

    def embed(self, texts: list[str]) -> list[list[float]]:
        return [self._vec(t) for t in texts]


class MockLLM:
    name = "mock"

    def generate(self, system: str, prompt: str, fallback: str = "") -> str:
        return fallback

    def pick(self, question: str, options: dict[str, str]) -> str | None:
        q = {stem(t) for t in tokens(question)}
        best, best_score = None, 0
        for key, desc in options.items():
            score = len(q & {stem(t) for t in tokens(desc)})
            if score > best_score:
                best, best_score = key, score
        return best


# --------------------------------------------------------------------------- vertex
class VertexEmbeddings:
    def __init__(self, dim: int) -> None:
        from google import genai

        s = get_settings()
        self.dim = dim
        self.model = s.vertex_embed_model
        self.client = genai.Client(vertexai=True, project=s.gcp_project, location=s.vertex_location)

    def embed(self, texts: list[str]) -> list[list[float]]:
        from google.genai import types

        out: list[list[float]] = []
        for i in range(0, len(texts), 100):
            resp = self.client.models.embed_content(
                model=self.model,
                contents=texts[i : i + 100],
                config=types.EmbedContentConfig(output_dimensionality=self.dim),
            )
            out.extend(e.values for e in resp.embeddings)
        return out


class VertexLLM:
    name = "vertex"

    def __init__(self) -> None:
        from google import genai

        s = get_settings()
        self.model = s.vertex_llm_model
        self.client = genai.Client(vertexai=True, project=s.gcp_project, location=s.vertex_location)

    def generate(self, system: str, prompt: str, fallback: str = "") -> str:
        from google.genai import types

        resp = self.client.models.generate_content(
            model=self.model,
            contents=prompt,
            config=types.GenerateContentConfig(system_instruction=system, temperature=0.1),
        )
        return resp.text or fallback

    def pick(self, question: str, options: dict[str, str]) -> str | None:
        return _pick_with_llm(self, question, options)


# --------------------------------------------------------------------------- anthropic
class AnthropicLLM:
    name = "anthropic"

    def __init__(self) -> None:
        import anthropic

        self.model = get_settings().anthropic_model
        self.client = anthropic.Anthropic()  # ANTHROPIC_API_KEY via Secret Manager

    def generate(self, system: str, prompt: str, fallback: str = "") -> str:
        msg = self.client.messages.create(
            model=self.model,
            max_tokens=1024,
            system=system,
            messages=[{"role": "user", "content": prompt}],
        )
        text = "".join(b.text for b in msg.content if getattr(b, "type", "") == "text")
        return text or fallback

    def pick(self, question: str, options: dict[str, str]) -> str | None:
        return _pick_with_llm(self, question, options)


def _pick_with_llm(llm: LLMProvider, question: str, options: dict[str, str]) -> str | None:
    listing = "\n".join(f"- {k}: {v}" for k, v in options.items())
    answer = llm.generate(
        "Você classifica perguntas/documentos em domínios de negócio. Responda só com a chave.",
        f"Domínios:\n{listing}\n\nTexto:\n{question}\n\nChave do domínio:",
    ).strip().split()[0:1]
    key = answer[0].strip("`.-:") if answer else ""
    return key if key in options else None


# --------------------------------------------------------------------------- factory
@lru_cache
def get_embeddings() -> EmbeddingProvider:
    s = get_settings()
    if s.embed_provider == "vertex":
        return VertexEmbeddings(s.embed_dim)
    return MockEmbeddings(s.embed_dim)


@lru_cache
def get_llm() -> LLMProvider:
    s = get_settings()
    if s.ai_provider == "vertex":
        return VertexLLM()
    if s.ai_provider == "anthropic":
        return AnthropicLLM()
    return MockLLM()
