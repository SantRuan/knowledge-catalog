"""Contrato da API para consumidores LLM. As descrições aparecem no OpenAPI (/openapi.json),
que pode ser convertido diretamente em definição de ferramenta (tool/function calling)."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

Kind = Literal["sheet", "slides", "doc", "other"]


class AspectFilterIn(BaseModel):
    aspect: str = Field(..., description="Slug do aspect type (ver GET /aspect-types), ex.: 'directory.ownership'.")
    field: str | None = Field(None, description="Campo de primeiro nível do aspect, ex.: 'team_slug'. Omitir com op='exists'.")
    op: Literal["exists", "eq", "ne", "in", "contains", "gte", "lte"] = Field(
        "exists", description="exists | eq | ne | in (lista) | contains (elemento de array) | gte/lte (número ou data ISO)."
    )
    value: Any = Field(None, description="Valor de comparação.")


class SearchRequest(BaseModel):
    query: str = Field(..., min_length=2, description="Pergunta ou termos em linguagem natural (PT ou EN).")
    user_email: str | None = Field(
        None, description="E-mail do usuário final em nome de quem o LLM pesquisa. Define o que ele pode ver (ACL do Drive)."
    )
    domains: list[str] | None = Field(
        None, description="Restringe a estes domínios (slugs de GET /domains). Omitido: o roteador escolhe o(s) domínio(s)."
    )
    auto_route: bool = Field(True, description="Se false e sem `domains`, busca em todos os domínios acessíveis.")
    kinds: list[Kind] | None = Field(None, description="Filtra por tipo de asset.")
    aspect_filters: list[AspectFilterIn] = Field(default_factory=list, description="Filtros estruturados sobre aspects (AND).")
    include_aspects: list[str] | Literal["default", "all", "none"] = Field(
        "default", description="Aspects devolvidos por resultado. 'default' = todos exceto os pesados (ex.: sheets.data)."
    )
    top_k: int = Field(8, ge=1, le=50, description="Número máximo de assets no resultado.")
    snippets_per_asset: int = Field(3, ge=1, le=10)
    compute: bool = Field(True, description="Calcula agregações (média, soma, máx, mín, contagem) em planilhas quando a pergunta pede.")


class DomainRef(BaseModel):
    slug: str
    name: str
    score: float | None = None


class Scope(BaseModel):
    mode: Literal["explicit", "auto", "auto_fallback_global", "global"]
    domains: list[DomainRef]


class Match(BaseModel):
    text: str
    source: str = Field(..., description="'content' ou 'aspect:<slug>' — de onde veio o trecho.")
    score: float
    location: dict[str, Any] = Field(default_factory=dict, description="aba/linhas, slide, seção...")


class AssetRef(BaseModel):
    id: int
    title: str
    kind: str
    uri: str = Field(..., description="Link para citar ao usuário.")
    domain: str | None
    team: str | None
    status: str
    description: str


class SearchResult(BaseModel):
    asset: AssetRef
    score: float
    matches: list[Match]
    aspects: dict[str, dict[str, Any]]


class Computed(BaseModel):
    asset_id: int
    asset_title: str
    sheet: str
    op: str
    column: str | None
    filters: dict[str, str]
    value: float | int | None
    n_rows: int
    label: str | None = None


class Owner(BaseModel):
    domain: str
    team: str
    team_slug: str
    slack_channel: str | None
    lead: dict[str, Any] | None


class SearchResponse(BaseModel):
    query: str
    scope: Scope
    routing: list[dict[str, Any]] = Field(default_factory=list, description="Ranking de domínios do roteador (diagnóstico).")
    results: list[SearchResult]
    computed: list[Computed] = Field(default_factory=list, description="Agregações calculadas deterministicamente nas planilhas.")
    owners: list[Owner] = Field(default_factory=list, description="Times responsáveis pelos domínios do resultado.")
    instructions: str = Field(..., description="Orientações de uso do resultado para o LLM.")


class AspectTypeOut(BaseModel):
    slug: str
    connector: str
    description: str
    embed: bool
    heavy: bool
    json_schema: dict[str, Any]
