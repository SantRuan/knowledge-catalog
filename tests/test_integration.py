"""Ponta a ponta: diretório -> ingestão (assets + aspects) -> classificação -> POST /search (Postgres real)."""

import json
import uuid

import pytest
from sqlalchemy import func, select

pytestmark = pytest.mark.integration


def _asset(ext):
    from kc.db import session_scope
    from kc.models import Asset, Domain
    from kc.pipeline.aspect_store import load

    with session_scope() as s:
        a = s.scalar(select(Asset).where(Asset.external_id == ext))
        d = s.get(Domain, a.domain_id) if a.domain_id else None
        return a, (d.slug if d else None), load(s, a.id)


@pytest.fixture(scope="module")
def client(catalog):
    from fastapi.testclient import TestClient

    from kc.api.app import app

    return TestClient(app)


def _search(client, **body):
    r = client.post("/search", json=body)
    assert r.status_code == 200, r.text
    return r.json()


def test_hierarchy_and_domains_created_without_manual_input(catalog):
    from kc.agents.tools import team_tree
    from kc.db import session_scope

    with session_scope() as s:
        t = team_tree(s, "pricing")
    assert t["ancestors"] == [{"slug": "comercial", "name": "Comercial"}]
    assert t["domain"]["slug"] == "pricing"
    assert t["assets"] == 4


def test_each_connector_produces_its_aspects(catalog):
    _, _, sheet = _asset("fx-pricing-tabela")
    assert {"drive.file", "drive.sharing", "sheets.schema", "sheets.data", "directory.ownership",
            "kc.classification", "kc.lineage", "kc.freshness"} == set(sheet)
    assert sheet["directory.ownership"]["team_slug"] == "pricing"
    assert sheet["directory.ownership"]["owner_title"] == "Analista de Pricing"
    _, _, deck = _asset("fx-pricing-qbr")
    assert deck["slides.deck"]["slide_count"] == 5
    assert deck["kc.lineage"]["references"] == ["fx-pricing-processo", "fx-pricing-tabela"]
    _, _, doc = _asset("fx-pricing-estrategia")
    assert doc["drive.sharing"]["visibility"] == "restricted"
    assert "docs.outline" in doc


def test_classification_rules_are_aspects(catalog):
    a, dom, x = _asset("fx-pricing-tabela")
    assert (dom, x["kc.classification"]["method"], a.status) == ("pricing", "source_map", "active")
    _, dom, x = _asset("fx-vendas-playbook")
    assert (dom, x["kc.classification"]["method"]) == ("vendas", "owner_team")
    _, dom, x = _asset("fx-orfao-frete")
    assert (dom, x["kc.classification"]["method"]) == ("logistica", "semantic")
    assert x["directory.ownership"]["owner_active"] is False
    assert x["kc.freshness"]["stale"] is True


def test_idempotent_reindex_and_incremental_update(catalog):
    from kc.db import session_scope
    from kc.models import AssetVersion, Chunk
    from kc.pipeline.index import handle_event

    a, _, _ = _asset("fx-log-runbook")
    content = lambda s: s.scalar(select(func.count()).select_from(Chunk).where(Chunk.asset_id == a.id, Chunk.meta["part"].astext == "content"))
    with session_scope() as s:
        v0, c0 = s.scalar(select(func.count()).select_from(AssetVersion)), content(s)

    r = handle_event({"kind": "file.changed", "external_id": "fx-log-runbook"}, uuid.uuid4().hex)
    assert r.startswith("unchanged") and r.endswith("aspect_chunks=0")  # nada re-embedado
    eid = uuid.uuid4().hex
    handle_event({"kind": "file.changed", "external_id": "fx-log-runbook"}, eid)
    assert handle_event({"kind": "file.changed", "external_id": "fx-log-runbook"}, eid) == "duplicate"

    path = catalog["fixtures"] / "drive" / "fx-log-runbook.json"
    d = json.loads(path.read_text())
    d["content"]["sections"].append({"heading": "Pós-incidente", "text": "Registrar causa raiz da ruptura em até 48h."})
    path.write_text(json.dumps(d, ensure_ascii=False))
    r = handle_event({"kind": "file.changed", "external_id": "fx-log-runbook"}, uuid.uuid4().hex)
    assert r.startswith("indexed") and r.endswith("aspect_chunks=1")  # só docs.outline mudou
    with session_scope() as s:
        assert s.scalar(select(func.count()).select_from(AssetVersion)) == v0 + 1
        assert content(s) == c0 + 1
    assert "Pós-incidente" in _asset("fx-log-runbook")[2]["docs.outline"]["headings"]


def test_search_routes_and_computes(client):
    r = _search(client, query="Qual a margem média dos produtos da linha Premium?", user_email="diego.alves@acme.com")
    assert r["scope"]["mode"] == "auto" and r["scope"]["domains"][0]["slug"] == "pricing"
    assert r["computed"][0]["value"] == pytest.approx(39.5) and r["computed"][0]["filters"] == {"linha": "Premium"}
    top = r["results"][0]
    assert top["asset"]["title"] == "Tabela de Preços 2026" and top["asset"]["uri"]
    assert "sheets.schema" in top["aspects"] and "sheets.data" not in top["aspects"]  # pesado fica de fora
    assert r["owners"][0]["lead"]["email"] == "carla.souza@acme.com"
    assert r["instructions"]


def test_search_other_domain(client):
    r = _search(client, query="Qual o prazo médio de entrega da transportadora no Nordeste?", user_email="bruno.costa@acme.com")
    assert r["scope"]["domains"][0]["slug"] == "logistica"
    assert r["computed"][0]["value"] == pytest.approx(5.4)


def test_search_finds_assets_by_aspect_metadata(client):
    # "Carla" não aparece no conteúdo da tabela: vem do aspect directory.ownership
    r = _search(client, query="arquivos da Carla Souza gerente de pricing", user_email="ana.lima@acme.com", auto_route=False)
    sources = {m["source"] for res in r["results"] for m in res["matches"]}
    assert "aspect:directory.ownership" in sources


def test_search_aspect_filters_kinds_and_explicit_domain(client):
    r = _search(
        client, query="margem", user_email="ana.lima@acme.com", domains=["pricing"], kinds=["sheet", "slides"],
        aspect_filters=[{"aspect": "directory.ownership", "field": "owner_email", "op": "eq", "value": "carla.souza@acme.com"}],
        include_aspects=["kc.classification"],
    )
    assert r["scope"]["mode"] == "explicit"
    assert [x["asset"]["title"] for x in r["results"]] == ["QBR Pricing Q3 2026"]
    assert set(r["results"][0]["aspects"]) == {"kc.classification"}
    r = _search(client, query="estoque", user_email="ana.lima@acme.com", auto_route=False,
                aspect_filters=[{"aspect": "kc.freshness", "field": "stale", "op": "eq", "value": True}])
    assert {x["asset"]["title"] for x in r["results"]} <= {"Runbook de ruptura de estoque", "Notas sobre frete e transportadoras"}
    bad = client.post("/search", json={"query": "x y", "aspect_filters": [{"aspect": "drive.file", "field": "nope", "op": "eq", "value": 1}]})
    assert bad.status_code == 422


def test_acl_is_enforced(client):
    q = "Qual o reajuste de preço planejado para a linha Premium em 2027?"
    titles = lambda r: {x["asset"]["title"] for x in r["results"]}
    assert "Estratégia de preços 2027 (confidencial)" not in titles(_search(client, query=q, user_email="diego.alves@acme.com"))
    assert "Estratégia de preços 2027 (confidencial)" in titles(_search(client, query=q, user_email="carla.souza@acme.com"))
    assert _search(client, query=q, user_email="alguem@outraempresa.com")["results"] == []


def test_supporting_routes(client):
    from kc.pipeline.index import confirm_domain

    assert client.get("/health").json()["ok"] is True
    types = {t["slug"]: t for t in client.get("/aspect-types").json()}
    assert types["sheets.data"]["heavy"] and "properties" in types["drive.file"]["json_schema"]
    assert {d["slug"] for d in client.get("/domains").json()} >= {"pricing", "logistica", "vendas"}
    a, _, _ = _asset("fx-pricing-tabela")
    full = client.get(f"/assets/{a.id}", params={"user_email": "diego.alves@acme.com", "aspects": "sheets.data"}).json()
    assert len(full["aspects"]["sheets.data"]["sheets"][0]["rows"]) == 12
    secret, _, _ = _asset("fx-pricing-estrategia")
    assert client.get(f"/assets/{secret.id}", params={"user_email": "diego.alves@acme.com"}).status_code == 404
    assert client.post("/webhooks/drive", headers={"X-Goog-Channel-Token": "errado|sd"}).status_code == 403
    assert "/search" in client.get("/openapi.json").json()["paths"]

    orphan, _, _ = _asset("fx-orfao-frete")
    assert confirm_domain(orphan.id, "logistica", "elisa.rocha@acme.com")
    x = _asset("fx-orfao-frete")[2]["kc.classification"]
    assert x["method"] == "manual" and x["confirmed_by"] == "elisa.rocha@acme.com"
