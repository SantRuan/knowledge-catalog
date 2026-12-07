"""Testes unitários: sem banco, sem rede."""

import math

from kc.agents.domain_agent import AgentAnswer, Citation
from kc.agents.tools import sheet_query, tsquery_for
from kc.ai.providers import MockEmbeddings, MockLLM
from kc.connectors.base import RawDocument, TeamRecord
from kc.connectors.drive import principal_from_permission
from kc.pipeline.chunk import chunk_blocks
from kc.pipeline.classify import semantic_confidence
from kc.pipeline.extract import Block, content_hash, extract
from kc.slack.blocks import answer_blocks, review_blocks
from kc.slack.bot import parse_command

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


def test_extract_sheet_has_schema_and_rows():
    doc = RawDocument("x", "fixtures", "sheet", "Tabela", content=SHEET)
    ex = extract(doc)
    assert "Colunas: produto, linha" in ex.blocks[0].text
    assert "margem_pct: mín 20" in ex.blocks[0].text
    assert ex.structured == SHEET
    assert any("linha=Premium" in b.text for b in ex.blocks[1:])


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


def test_slack_blocks_and_command_parsing():
    a = AgentAnswer("q", [{"slug": "pricing", "name": "Pricing"}], "resposta", [Citation(1, 1, "Tabela", "https://x", "s")])
    blocks = answer_blocks(a)
    assert "`pricing`" in blocks[0]["elements"][0]["text"] and "<https://x|Tabela>" in blocks[-1]["elements"][0]["text"]
    rb = review_blocks({"asset_id": 7, "title": "Notas", "uri": "u", "candidates": [{"slug": "logistica", "name": "Logística"}]})
    assert '"asset_id": 7' in rb[1]["elements"][0]["value"]
    assert parse_command("dominio:pricing qual a margem?") == ("pricing", "qual a margem?")
    assert parse_command("qual a margem?") == (None, "qual a margem?")
