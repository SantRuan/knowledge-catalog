"""Testes unitários: sem banco, sem rede."""

import math

import pytest

from kc.agents.tools import AspectFilter, FilterError, compile_filters, sheet_query, tsquery_for
from kc.aspects import REGISTRY, workspace_aspects
from kc.aspects.catalog import freshness
from kc.ai.providers import MockEmbeddings, MockLLM
from kc.connectors.base import RawDocument, TeamRecord
from kc.connectors.drive import principal_from_permission
from kc.pipeline.chunk import chunk_blocks
from kc.pipeline.classify import semantic_confidence
from kc.pipeline.extract import Block, content_hash, extract
from kc.slack.blocks import review_blocks

SHEET = {
    "sheets": [
        {
            "name": "Preços",
            "columns": ["produto", "linha", "regiao", "preco_lista", "margem_pct"],
            "rows": [
                ["A", "Premium", "Sul", 100, 40.0],
                ["B", "Premium", "Sudeste", 200, 30.0],
                ["C", "Essencial", "Sul", 50, 20.0],
            ],
        }
    ]
}


def _cos(a, b):
    return sum(x * y for x, y in zip(a, b))


def test_mock_embeddings_normalized_and_semantic_enough():
    e = MockEmbeddings(256)
    a, b, c = e.embed(["margem média por linha de produto", "margens das linhas de produtos", "prazo de entrega da transportadora"])
    assert math.isclose(sum(x * x for x in a), 1.0, rel_tol=1e-6)
    assert _cos(a, b) > _cos(a, c)


def test_mock_llm_returns_fallback_and_picks_by_overlap():
    llm = MockLLM()
    assert llm.generate("s", "p", fallback="draft") == "draft"
    assert llm.pick("qual o frete no norte?", {"pricing": "preço margem", "logistica": "frete entrega"}) == "logistica"


def test_sheet_query_avg_with_filter():
    r = sheet_query(SHEET, "Qual a margem média da linha Premium?")
    assert r.op == "avg" and r.column == "margem_pct"
    assert r.filters == {"linha": "Premium"} and r.value == 35.0 and r.n_rows == 2


def test_sheet_query_max_and_count():
    r = sheet_query(SHEET, "qual o maior preço de lista no Sul?")
    assert r.op == "max" and r.value == 100 and "A" in r.label
    assert sheet_query(SHEET, "quantos produtos Essencial?").value == 1
    assert sheet_query(SHEET, "quem é o dono da tabela?") is None


def test_extract_sheet_only_content_rows():
    ex = extract(RawDocument("x", "fixtures", "sheet", "Tabela", content=SHEET))
    assert all(b.meta["part"] == "content" for b in ex.blocks)
    assert any("linha=Premium" in b.text for b in ex.blocks)
    assert "Tabela" in ex.description


def test_connector_aspects_per_kind_are_valid():
    sheet = workspace_aspects(RawDocument("x", "drive", "sheet", "Tabela", owner_email="a@acme.com", principals=["domain:acme.com"], content=SHEET))
    assert set(sheet) == {"drive.file", "drive.sharing", "sheets.schema", "sheets.data"}
    cols = {c["name"]: c for c in sheet["sheets.schema"]["sheets"][0]["columns"]}
    assert cols["margem_pct"]["type"] == "number" and cols["margem_pct"]["min"] == 20.0
    assert cols["linha"]["distinct_values"] == ["Essencial", "Premium"]
    assert sheet["drive.sharing"]["visibility"] == "domain"
    deck = workspace_aspects(RawDocument("d", "drive", "slides", "QBR", principals=["user:x@acme.com"], content={"slides": [{"title": "T", "body": "b", "notes": "n"}]}))
    assert deck["slides.deck"] == {"slide_count": 1, "titles": ["T"], "has_speaker_notes": True}
    assert deck["drive.sharing"]["visibility"] == "restricted"
    doc = workspace_aspects(RawDocument("o", "drive", "doc", "Proc", content={"sections": [{"heading": "Alçadas", "text": "a b c"}]}))
    assert doc["docs.outline"]["word_count"] == 3
    for aspects in (sheet, deck, doc):
        for slug, data in aspects.items():
            REGISTRY[slug].validate(data)
    assert "Colunas:" in REGISTRY["sheets.schema"].to_text(sheet["sheets.schema"], "Tabela")
    assert REGISTRY["sheets.data"].to_text(sheet["sheets.data"], "Tabela") is None  # pesado, não embeda


def test_every_aspect_belongs_to_a_connector():
    assert {t.connector for t in REGISTRY.values()} == {"drive", "sheets", "slides", "docs", "directory", "kc"}
    with pytest.raises(Exception):
        REGISTRY["kc.classification"].validate({"method": "chute", "confidence": 1})


def test_freshness_marks_stale():
    from datetime import datetime, timedelta, timezone

    old = freshness(datetime.now(timezone.utc) - timedelta(days=200), 90)["kc.freshness"]
    assert old["stale"] and old["age_days"] >= 199
    assert not freshness(None, 90)["kc.freshness"]["stale"]


def test_compile_filters_is_whitelisted_and_parametrized():
    sql, params = compile_filters([AspectFilter("directory.ownership", "team_slug", "eq", "pricing"), AspectFilter("sheets.schema")])
    assert sql.count("EXISTS") == 2 and "pricing" not in sql and params["fv0"] == "pricing"
    with pytest.raises(FilterError):
        compile_filters([AspectFilter("drive.file", "owner_email; DROP TABLE x", "eq", "a")])
    with pytest.raises(FilterError):
        compile_filters([AspectFilter("nao.existe")])


def test_extract_links_build_lineage():
    doc = RawDocument("deck", "fixtures", "slides", "QBR", content={"slides": [{"title": "t", "body": "b", "notes": "https://docs.google.com/spreadsheets/d/abc123"}]})
    assert extract(doc).links == ["abc123"]


def test_content_hash_ignores_acl_but_tracks_content():
    a = RawDocument("x", "s", "doc", "T", principals=["anyone"], content={"sections": [{"heading": "h", "text": "1"}]})
    b = RawDocument("x", "s", "doc", "T", principals=["domain:acme.com"], content={"sections": [{"heading": "h", "text": "1"}]})
    c = RawDocument("x", "s", "doc", "T", content={"sections": [{"heading": "h", "text": "2"}]})
    assert content_hash(a) == content_hash(b) != content_hash(c)


def test_chunking_windows_with_overlap():
    long = "Cabeçalho\n" + ". ".join(f"frase {i} sobre margem" for i in range(400))
    out = chunk_blocks([Block(long, {"section": "s"})], max_chars=500, overlap=50)
    assert len(out) > 5
    assert all(len(b.text) <= 500 + 230 for b in out)
    assert out[1].text.startswith("Cabeçalho (cont.)")


def test_semantic_confidence():
    assert semantic_confidence([]) == 0
    assert semantic_confidence([0.4, 0.05]) > 0.85
    assert semantic_confidence([0.30, 0.29]) < 0.55
    assert semantic_confidence([0.03, 0.0]) < 0.55  # match fraco não é confiável


def test_principals_and_team_slug():
    assert principal_from_permission({"type": "user", "emailAddress": "A@x.com"}) == "user:a@x.com"
    assert principal_from_permission({"type": "domain", "domain": "acme.com"}) == "domain:acme.com"
    assert principal_from_permission({"type": "anyone"}) == "anyone"
    t = TeamRecord("/Operacoes/Logística", "Logística")
    assert t.slug == "logistica" and t.parent_path == "/Operacoes"
    assert TeamRecord("/Comercial", "Comercial").parent_path is None


def test_tsquery_is_safe():
    assert tsquery_for("margem'; DROP TABLE x; --") == "drop:* | margem:* | table:*"


def test_slack_review_blocks():
    rb = review_blocks({"asset_id": 7, "title": "Notas", "uri": "u", "candidates": [{"slug": "logistica", "name": "Logística"}]})
    assert '"asset_id": 7' in rb[1]["elements"][0]["value"]
