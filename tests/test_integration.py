"""Ponta a ponta: diretório -> ingestão -> classificação -> agentes -> API (Postgres real)."""

import json
import uuid

import pytest
from sqlalchemy import func, select

pytestmark = pytest.mark.integration


def _asset(ext):
    from kc.db import session_scope
    from kc.models import Asset, Domain

    with session_scope() as s:
        a = s.scalar(select(Asset).where(Asset.external_id == ext))
        d = s.get(Domain, a.domain_id) if a.domain_id else None
        return a, (d.slug if d else None)


def test_hierarchy_and_domains_created_without_manual_input(catalog):
    from kc.agents.tools import team_tree
    from kc.db import session_scope

    with session_scope() as s:
        t = team_tree(s, "pricing")
    assert t["ancestors"] == [{"slug": "comercial", "name": "Comercial"}]
    assert t["domain"]["slug"] == "pricing"
    assert {p["email"] for p in t["people"]} == {"carla.souza@acme.com", "diego.alves@acme.com"}
    assert t["assets"] == 4


def test_classification_rules(catalog):
    a, dom = _asset("fx-pricing-tabela")
    assert (dom, a.classification_method, a.status) == ("pricing", "source_map", "active")
    a, dom = _asset("fx-vendas-playbook")  # "Meu Drive" do vendedor -> time do dono
    assert (dom, a.classification_method) == ("vendas", "owner_team")
    a, dom = _asset("fx-orfao-frete")  # dono desligado -> similaridade com o centroide
    assert (dom, a.classification_method) == ("logistica", "semantic")
    assert a.classification_confidence > 0


def test_lineage_from_links(catalog):
    from kc.db import session_scope
    from kc.models import LineageEdge

    a, _ = _asset("fx-pricing-qbr")
    with session_scope() as s:
        refs = set(s.scalars(select(LineageEdge.dst_external_id).where(LineageEdge.src_asset_id == a.id)))
    assert refs == {"fx-pricing-tabela", "fx-pricing-processo"}


def test_idempotent_reindex_and_incremental_update(catalog):
    from kc.db import session_scope
    from kc.models import AssetVersion, Chunk
    from kc.pipeline.index import handle_event

    a, _ = _asset("fx-log-runbook")
    with session_scope() as s:
        v0 = s.scalar(select(func.count()).select_from(AssetVersion))
        c0 = s.scalar(select(func.count()).select_from(Chunk).where(Chunk.asset_id == a.id))

    assert handle_event({"kind": "file.changed", "external_id": "fx-log-runbook"}, uuid.uuid4().hex).startswith("unchanged")
    eid = uuid.uuid4().hex
    handle_event({"kind": "file.changed", "external_id": "fx-log-runbook"}, eid)
    assert handle_event({"kind": "file.changed", "external_id": "fx-log-runbook"}, eid) == "duplicate"  # redelivery do Pub/Sub

    path = catalog["fixtures"] / "drive" / "fx-log-runbook.json"
    d = json.loads(path.read_text())
    d["content"]["sections"].append({"heading": "Pós-incidente", "text": "Registrar causa raiz da ruptura em até 48h."})
    path.write_text(json.dumps(d, ensure_ascii=False))
    assert handle_event({"kind": "file.changed", "external_id": "fx-log-runbook"}, uuid.uuid4().hex).startswith("indexed")

    with session_scope() as s:
        assert s.scalar(select(func.count()).select_from(AssetVersion)) == v0 + 1
        assert s.scalar(select(func.count()).select_from(Chunk).where(Chunk.asset_id == a.id)) == c0 + 1


def test_agent_routes_and_computes_on_sheet(catalog):
    from kc.agents.domain_agent import ask

    r = ask("Qual a margem média dos produtos da linha Premium?", "diego.alves@acme.com")
    assert r.domains[0]["slug"] == "pricing"
    assert r.tabular["value"] == pytest.approx(39.5) and r.tabular["filters"] == {"linha": "Premium"}
    assert any(c.title == "Tabela de Preços 2026" for c in r.citations)
    assert r.owner["lead"]["email"] == "carla.souza@acme.com"


def test_agent_routes_other_domain(catalog):
    from kc.agents.domain_agent import ask

    r = ask("Qual o prazo médio de entrega da transportadora no Nordeste?", "bruno.costa@acme.com")
    assert r.domains[0]["slug"] == "logistica"
    assert r.tabular["value"] == pytest.approx(5.4)


def test_acl_is_enforced(catalog):
    from kc.agents.domain_agent import ask

    q = "Qual o reajuste de preço planejado para a linha Premium em 2027?"
    analyst = ask(q, "diego.alves@acme.com")  # não está em pricing-leads
    assert all("confidencial" not in c.title for c in analyst.citations)
    lead = ask(q, "carla.souza@acme.com")
    assert any("confidencial" in c.title for c in lead.citations)
    outsider = ask(q, "alguem@outraempresa.com")
    assert outsider.citations == []


def test_api(catalog):
    from fastapi.testclient import TestClient

    from kc.api.app import app

    c = TestClient(app)
    assert c.get("/health").json()["ok"] is True
    assert {d["slug"] for d in c.get("/domains").json()} >= {"pricing", "logistica", "vendas"}
    r = c.post("/ask", json={"question": "Quem aprova desconto acima de 15%?", "user_email": "bruno.costa@acme.com"}).json()
    assert r["domains"][0]["slug"] == "pricing"
    assert "Processo de aprovação de descontos" in [x["title"] for x in r["citations"]]
    a, _ = _asset("fx-pricing-estrategia")
    assert c.get(f"/assets/{a.id}", params={"user_email": "diego.alves@acme.com"}).status_code == 404
    assert c.get(f"/assets/{a.id}", params={"user_email": "ana.lima@acme.com"}).status_code == 200
    assert c.post("/webhooks/drive", headers={"X-Goog-Channel-Token": "errado|sd"}).status_code == 403
