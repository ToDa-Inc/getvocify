"""«Campos» of a call type and call preparations (migration 091): storage, API, and what the brain reads."""

from __future__ import annotations

import asyncio
import os
from datetime import datetime, timedelta, timezone

os.environ.setdefault("SUPABASE_URL", "https://example.supabase.co")
os.environ.setdefault("SUPABASE_SERVICE_ROLE_KEY", "test-service-role-key")
os.environ.setdefault("SUPABASE_JWT_SECRET", "test-jwt-secret-for-playbooks-32b+")
os.environ.setdefault("JWT_SECRET", "test-jwt-secret-for-playbooks-32b+")

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import call_preps as preps_api
from app.api.playbooks import router as playbooks_router
from app.deps import get_membership, get_supabase
from app.services.company import Membership
from app.services.copilot import live_brain, live_card, live_context
from app.services.playbooks import call_preps, crm_fields
from app.services.playbooks.repository import InMemoryPlaybookRepository, set_playbook_repository


@pytest.fixture(autouse=True)
def _clean():
    yield
    crm_fields.set_fields_store(None)
    call_preps.set_preps_store(None)
    set_playbook_repository(None)
    live_context.clear()


def make_client(role="owner"):
    app = FastAPI()
    app.include_router(playbooks_router)
    app.include_router(preps_api.router)
    app.dependency_overrides[get_membership] = lambda: Membership(id="m", company_id="co-1", user_id="u-1", role=role, status="active", sales_role=None)
    app.dependency_overrides[get_supabase] = lambda: object()
    set_playbook_repository(InMemoryPlaybookRepository())
    fields, preps = crm_fields.InMemoryFieldsStore(), call_preps.InMemoryPrepsStore()
    crm_fields.set_fields_store(fields)
    call_preps.set_preps_store(preps)
    client = TestClient(app)
    client.fields, client.preps = fields, preps
    return client


# ---------- «Campos» ----------


def test_fields_are_normalized_to_eight_known_objects_without_repeats():
    raw = [{"object": "contacts", "name": "jobtitle"}, {"object": "contacts", "name": "jobtitle"},
           {"object": "tickets", "name": "x"}, {"object": "deals", "name": " "}]
    raw += [{"object": "companies", "name": f"p{i}"} for i in range(12)]
    out = crm_fields.normalize(raw)
    assert out[0] == {"object": "contacts", "name": "jobtitle", "label": "jobtitle"}
    assert len(out) == crm_fields.MAX_FIELDS
    assert all(f["object"] in crm_fields.OBJECTS and f["name"].strip() for f in out)


def test_fields_api_saves_reads_and_only_a_manager_writes():
    client = make_client()
    url = "/api/v1/playbooks/closing/fields"
    assert client.get(url).json() == {"fields": []}
    sent = {"fields": [{"object": "contacts", "name": "vocify_is_decision_maker", "label": "¿Es decisor?"},
                       {"object": "companies", "name": "crm_utilizado", "label": "CRM utilizado"}]}
    assert client.put(url, json=sent).json() == sent
    assert client.get(url).json() == sent
    assert make_client(role="member").put(url, json=sent).status_code == 403
    assert client.put(url, json={"fields": [{"object": "contacts", "name": f"p{i}"} for i in range(9)]}).status_code == 422


def test_fields_api_says_not_activated_before_the_migration():
    class Missing(crm_fields.InMemoryFieldsStore):
        def get(self, company_id, key):
            raise crm_fields.FieldsUnavailable()

    client = make_client()
    crm_fields.set_fields_store(Missing())
    assert client.get("/api/v1/playbooks/closing/fields").status_code == 409
    assert crm_fields.read_for_brain(object(), "co-1", "closing") == []


def test_values_show_option_labels_and_leave_empty_fields_out():
    fields = [{"object": "contacts", "name": "jobtitle"}, {"object": "contacts", "name": "vocify_is_decision_maker"},
              {"object": "companies", "name": "crm_utilizado"}, {"object": "companies", "name": "tags"}]
    records = {"contacts": {"jobtitle": "CCO", "vocify_is_decision_maker": "influencer"},
               "companies": {"crm_utilizado": "", "tags": "a;b"}}
    specs = {"contacts": {"jobtitle": {"label": "Job Title"},
                          "vocify_is_decision_maker": {"label": "¿Es decisor?", "options": [{"value": "influencer", "label": "Influencer (influye, no decide)"}]}},
             "companies": {"tags": {"label": "Tags", "options": [{"value": "a", "label": "Alfa"}, {"value": "b", "label": "Beta"}]}}}
    values = crm_fields.values_from(fields, records, specs)
    assert [(v["label"], v["value"]) for v in values] == [
        ("Job Title", "CCO"), ("¿Es decisor?", "Influencer (influye, no decide)"), ("Tags", "Alfa, Beta")]
    block = crm_fields.brain_block(values)
    assert block.startswith("CRM FIELDS OF THIS CONTACT (") and "- ¿Es decisor?: Influencer (influye, no decide)" in block
    assert crm_fields.brain_block([]) == ""


def test_a_card_can_cite_the_crm_block_and_its_numbers_are_authorized():
    block = crm_fields.brain_block([{"object": "companies", "name": "numberofemployees", "label": "Number of Employees", "value": "63"}])
    ctx = live_brain.BrainContext(snapshot=None, knowledge=None, product_context="", history=None, today="TODAY: Monday 2026-11-30",
                                  crm=block)
    sources = live_card.sources_text(ctx, None)
    assert "CRM FIELDS OF THIS CONTACT (" in sources
    assert "63" in live_card.authorized_text(sources, {"source": "crm", "source_quote": ""})
    labels = live_brain.allowed_sources(None, has_knowledge=False, has_offer=False, has_history=False, has_crm=True)
    assert labels["crm"] == "CRM"
    assert "63" in live_brain.allowed_numbers(type("R", (), {"turns": []})(), ctx)


# ---------- preparations ----------


READ = {
    "context": [{"text": "Res. 026-2021: reporte anual en los 90 días tras el cierre", "approx": True}],
    "steps": [{"step_id": "su_venta", "label": "Su venta antes", "criterion": "Cuenta su venta típica.",
               "example": "¿Cómo es hoy vuestra venta típica?"}],
    "objections": [{"id": "uso_de_zoho", "category": "custom", "label": "Uso de Zoho", "trigger": "Usamos Zoho",
                    "guidance": "Confirmar Zoho y apuntarlo para IT."}],
    "qualification": [{"criterion_id": "quien_decide", "label": "Quién decide"}],
    "conduct": {"goal": "Que Marc ponga fecha con quien decide", "also_good": "", "stop_when": "", "criteria": [], "core": [], "situations": []},
}


def fake_build(monkeypatch, result=READ, seen=None):
    async def build(text, **kwargs):
        if seen is not None:
            seen.append({"text": text, **kwargs})
        return result

    async def molde(supabase, membership, contact_id):
        return "meeting", "CALL TYPE: Reunión\nSTEPS (…)", "Vendemos X", ""

    monkeypatch.setattr(call_preps, "build", build)
    monkeypatch.setattr(preps_api, "_molde", molde)


def test_a_prep_is_built_from_the_material_and_the_call_type_and_applies_to_its_contact(monkeypatch):
    seen = []
    fake_build(monkeypatch, seen=seen)
    client = make_client(role="member")
    created = client.post("/api/v1/preps", json={"payload": "# Demo con Andrómeda\nCómo llevarla…",
                                                  "contact": {"id": "895929380028", "name": "Marc Xapelli"}}).json()["prep"]
    assert created["name"] == "Demo con Andrómeda"
    assert created["contact"] == {"id": "895929380028", "name": "Marc Xapelli"}
    assert created["context"] == READ["context"]
    assert seen[0]["molde"].startswith("CALL TYPE: Reunión") and seen[0]["offer"] == "Vendemos X"
    assert client.get("/api/v1/preps").json()["preps"][0]["id"] == created["id"]
    assert client.get("/api/v1/preps/for-contact/895929380028").json()["prep"]["id"] == created["id"]
    assert client.get("/api/v1/preps/for-contact/other").json() == {"prep": None}
    archived = client.patch(f"/api/v1/preps/{created['id']}", json={"archived": True}).json()["prep"]
    assert archived["id"] == created["id"]
    assert client.get("/api/v1/preps/for-contact/895929380028").json() == {"prep": None}


def test_a_material_with_nothing_to_follow_is_refused(monkeypatch):
    fake_build(monkeypatch, result={"context": [], "steps": [], "objections": [], "qualification": [], "conduct": None})
    assert make_client().post("/api/v1/preps", json={"payload": "hola"}).status_code == 422


def test_a_model_out_of_reach_is_a_502_and_nothing_is_stored(monkeypatch):
    fake_build(monkeypatch)

    async def broken(text, **_):
        raise RuntimeError("402")
    monkeypatch.setattr(call_preps, "build", broken)
    client = make_client()
    assert client.post("/api/v1/preps", json={"payload": "Norma"}).json()["detail"] == {"code": "build_failed"}
    assert client.preps.rows == []


def test_a_built_fact_with_a_number_the_material_lacks_is_dropped():
    raw = {"context": [{"fact": "Reporte anual a los 90 días", "approx": False}, {"text": "Multas de 5000 dólares"}, "Trimestral"],
           "steps": [{"label": "Marco", "example": "¿Qué os piden?"}, {"label": "Marco"}, {"label": ""}],
           "objections": [{"label": "Excel", "category": "nope", "guidance": "Pregunta cuánto tiempo"}, {"label": "x"}],
           "qualification": [{"label": "Formato"}]}
    built = call_preps.normalize_built(raw, "La norma fija un reporte anual en los 90 días tras el cierre.")
    assert [c["text"] for c in built["context"]] == ["Reporte anual a los 90 días", "Trimestral"]
    assert [(s["step_id"], s["example"]) for s in built["steps"]] == [("marco", "¿Qué os piden?")]
    assert [(o["id"], o["category"]) for o in built["objections"]] == [("excel", "custom")]
    assert built["qualification"] == [{"criterion_id": "formato", "label": "Formato", "good": ""}]
    assert built["conduct"] is None and built["name"] == ""
    assert call_preps.normalize_built({"name": "INDOTEL, calidad y estadística"}, "")["name"] == "INDOTEL, calidad y estadística"


def test_the_clients_facts_reach_the_brain_and_a_card_may_cite_them():
    base = live_brain.BrainContext(snapshot=None, knowledge=None, product_context="", history=None, today="TODAY: Monday 2026-11-30")
    ctx = call_preps.brain_context(base, {"id": "p1", **READ})
    sources = live_card.sources_text(ctx, None)
    assert "THIS CLIENT, FROM THE PREPARATION (" in sources and "(approximate)" in sources
    assert "90" in live_card.authorized_text(sources, {"source": "client", "source_quote": ""})
    assert "90" in live_brain.allowed_numbers(type("R", (), {"turns": []})(), ctx)
    assert live_brain.allowed_sources(None, has_knowledge=False, has_offer=False, has_history=False, has_client=True)["client"] == "Preparation"
    assert "¿Cómo es hoy vuestra venta típica?" in sources  # the step's question is the brain's example
    assert call_preps.client_block({"context": []}) == ""


def test_the_molde_is_the_call_types_steps_objections_and_conduct():
    snapshot = {"name": "Reunión con regulador", "steps": [{"step_id": "marco", "label": "Marco", "criterion": "Pregunta su marco"}],
                "qualification": [], "entries": [{"label": "Excel", "guidance": "Cuánto tiempo"}, {"label": "sin guía"}]}
    text = call_preps.molde_text(snapshot, {"goal": "Saber qué necesita cada área"})
    assert "CALL TYPE: Reunión con regulador" in text and "marco · Marco" in text
    assert "- Excel: Cuánto tiempo" in text and "sin guía" not in text
    assert "Saber qué necesita cada área" in text
    assert call_preps.molde_text(None, None) == ""


def test_a_meeting_prep_applies_only_around_its_meeting_and_wins_over_the_contacts():
    now = datetime(2026, 12, 1, 10, tzinfo=timezone.utc)
    contact = {"id": "a", "created_at": "2026-11-30T09:00:00+00:00"}
    meeting = {"id": "b", "created_at": "2026-11-29T09:00:00+00:00", "calendar_event_id": "ev", "event_start": (now + timedelta(hours=1)).isoformat()}
    later = {**meeting, "id": "c", "event_start": (now + timedelta(days=2)).isoformat()}
    assert call_preps.pick([contact, meeting], now)["id"] == "b"
    assert call_preps.pick([contact, later], now)["id"] == "a"
    assert call_preps.pick([later], now) is None
    assert call_preps.pick([{**contact, "archived_at": "2026-11-30"}], now) is None


def test_the_prep_replaces_the_playbook_and_keeps_the_companys_answers():
    base = live_brain.BrainContext(
        snapshot={"version_id": "v1", "steps": [{"step_id": "demo", "label": "Demo"}],
                  "entries": [{"entry_id": "objection:price", "category": "price", "guidance": "69 € por comercial al mes."}],
                  "qualification": [{"criterion_id": "presupuesto", "label": "Presupuesto"}]},
        knowledge=None, product_context="", history=None, today="", conduct={"goal": "Demo"})
    ctx = call_preps.brain_context(base, {"id": "p1", **READ})
    assert [s["step_id"] for s in ctx.snapshot["steps"]] == ["su_venta"]
    assert [q["criterion_id"] for q in ctx.snapshot["qualification"]] == ["quien_decide"]
    assert [e["entry_id"] for e in ctx.snapshot["entries"]] == ["prep:uso_de_zoho", "objection:price"]
    assert ctx.conduct["goal"] == "Que Marc ponga fecha con quien decide"
    assert ctx.playbook_version_id == "prep:p1"
    assert call_preps.brain_context(base, None) is base


def test_creating_a_prep_reaches_the_next_reading_at_once(monkeypatch):
    fake_build(monkeypatch)
    monkeypatch.setattr(live_context, "ttl_s", lambda: 60.0)
    client = make_client()
    asyncio.run(live_context.cached(("prep", "co-1", "c-1"), lambda: None))
    client.post("/api/v1/preps", json={"payload": "Prep", "contact": {"id": "c-1"}})
    assert asyncio.run(live_context.cached(("prep", "co-1", "c-1"), lambda: "read again")).value == "read again"


def test_the_turn_check_matches_the_preparations_objections_first(monkeypatch):
    from app.api import copilot
    from app.services.copilot import playbook_objections

    monkeypatch.setattr(playbook_objections, "company_of", lambda user: "co-1")
    monkeypatch.setattr(call_preps, "read_for_brain", lambda sb, co, contact: {"id": "p1", **READ} if contact == "c-1" else None)
    type_own = {"objection:price": {"label": "Precio", "trigger": "", "answer": "69 €"}}
    merged = asyncio.run(copilot._with_prep_objections(object(), "u-1", "c-1", type_own))
    assert list(merged) == ["prep:uso_de_zoho", "objection:price"]
    assert asyncio.run(copilot._with_prep_objections(object(), "u-1", "other", type_own)) == type_own
    assert asyncio.run(copilot._with_prep_objections(object(), "u-1", None, None)) is None


def test_more_material_rebuilds_the_preparation_and_replaces_it(monkeypatch):
    seen = []
    fake_build(monkeypatch, seen=seen)
    client = make_client()
    first = client.post("/api/v1/preps", json={"payload": "Norma 016-15", "name": "Norma INDOTEL.pdf", "contact": {"id": "c-1", "name": "Ramón"}}).json()["prep"]
    assert first["name"] == "Norma INDOTEL"
    second = client.post("/api/v1/preps", json={"payload": "Notas de la llamada", "adds_to": first["id"]}).json()["prep"]
    assert seen[-1]["text"] == "Norma 016-15\n\nNotas de la llamada"
    assert second["contact"] == {"id": "c-1", "name": "Ramón"} and second["name"] == "Norma INDOTEL"
    assert [p["id"] for p in client.get("/api/v1/preps").json()["preps"]] == [second["id"]]
    assert client.post("/api/v1/preps", json={"payload": "x", "adds_to": "nope"}).status_code == 404


def test_an_unreadable_pdf_is_refused_before_any_model_call(monkeypatch):
    seen = []
    fake_build(monkeypatch, seen=seen)
    response = make_client().post("/api/v1/preps", json={"kind": "pdf", "payload": "bm90IGEgcGRm"})
    assert response.status_code == 422 and response.json()["detail"]["code"] == "pdf_has_no_text"
    assert seen == []
