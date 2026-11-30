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
    "steps": [{"step_id": "su_venta", "label": "Su venta antes", "criterion": "Cuenta su venta típica."}],
    "objections": [{"id": "uso_de_zoho", "category": "custom", "label": "Uso de Zoho", "trigger": "Usamos Zoho",
                    "guidance": "Confirmar Zoho y apuntarlo para IT."}],
    "qualification": [{"criterion_id": "quien_decide", "label": "Quién decide"}],
    "conduct": {"goal": "Que Marc ponga fecha con quien decide", "also_good": "", "stop_when": "", "criteria": [], "core": [], "situations": []},
}


def test_a_prep_is_created_from_text_listed_and_applies_to_its_contact(monkeypatch):
    async def read(text, **_):
        return READ
    monkeypatch.setattr(call_preps, "read_text", read)
    client = make_client(role="member")
    created = client.post("/api/v1/preps", json={"text": "# Demo con Andrómeda\nCómo llevarla…",
                                                  "contact": {"id": "895929380028", "name": "Marc Xapelli"}}).json()["prep"]
    assert created["name"] == "Demo con Andrómeda"
    assert created["contact"] == {"id": "895929380028", "name": "Marc Xapelli"}
    assert client.get("/api/v1/preps").json()["preps"][0]["id"] == created["id"]
    assert client.get("/api/v1/preps/for-contact/895929380028").json()["prep"]["id"] == created["id"]
    assert client.get("/api/v1/preps/for-contact/other").json() == {"prep": None}
    archived = client.patch(f"/api/v1/preps/{created['id']}", json={"archived": True}).json()["prep"]
    assert archived["id"] == created["id"]
    assert client.get("/api/v1/preps/for-contact/895929380028").json() == {"prep": None}


def test_a_text_with_nothing_to_follow_is_refused(monkeypatch):
    async def read(text, **_):
        return {"steps": [], "objections": [], "qualification": [], "conduct": None}
    monkeypatch.setattr(call_preps, "read_text", read)
    assert make_client().post("/api/v1/preps", json={"text": "hola"}).status_code == 422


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
    async def read(text, **_):
        return READ
    monkeypatch.setattr(call_preps, "read_text", read)
    monkeypatch.setattr(live_context, "ttl_s", lambda: 60.0)
    client = make_client()
    asyncio.run(live_context.cached(("prep", "co-1", "c-1"), lambda: None))
    client.post("/api/v1/preps", json={"text": "Prep", "contact": {"id": "c-1"}})
    assert asyncio.run(live_context.cached(("prep", "co-1", "c-1"), lambda: "read again")).value == "read again"
