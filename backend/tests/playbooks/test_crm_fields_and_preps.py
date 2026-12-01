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
    "context": [{"text": "Res. 026-2021: reporte anual en los 90 días tras el cierre", "approx": True, "kind": "fact"},
                {"text": "Le debemos el informe y el precio", "approx": False, "kind": "pending"}],
    "qualification": [{"criterion_id": "quien_decide", "label": "Quién decide"}],
    "conduct": {"goal": "Que Marc ponga fecha con quien decide"},
    "steps": [{"step_id": "dimensionar_el_piloto", "label": "Dimensionar el piloto", "criterion": "Sabe cuántos comerciales y cuánto tiempo"}],
    "objections": [],
}


def fake_build(monkeypatch, result=READ, seen=None):
    async def build(text, **kwargs):
        if seen is not None:
            seen.append({"text": text, **kwargs})
        return result

    async def molde(supabase, membership, contact_id, motion_key=None):
        if seen is not None:
            seen.append({"motion_key": motion_key})
        key = motion_key or "meeting"
        return key, f"CALL TYPE: {key}\nSTEPS (…)", "Vendemos X", ""

    async def update(current, new, **kwargs):
        if seen is not None:
            seen.append({"current": current.get("id"), "new": new, **kwargs})
        return {**result, "changed": []}

    monkeypatch.setattr(call_preps, "build", build)
    monkeypatch.setattr(call_preps, "update", update)
    monkeypatch.setattr(preps_api, "_molde", molde)
    monkeypatch.setattr(preps_api, "_routed_motion", lambda supabase, membership, contact_id: "meeting")


def test_a_prep_is_built_from_the_material_and_the_call_type_and_applies_to_its_contact(monkeypatch):
    seen = []
    fake_build(monkeypatch, seen=seen)
    client = make_client(role="member")
    created = client.post("/api/v1/preps", json={"payload": "# Demo con Andrómeda\nCómo llevarla…",
                                                  "contact": {"id": "895929380028", "name": "Marc Xapelli"}}).json()["prep"]
    assert created["name"] == "Demo con Andrómeda"
    assert created["contact"] == {"id": "895929380028", "name": "Marc Xapelli"}
    assert created["context"] == READ["context"]
    built = [x for x in seen if "molde" in x]
    assert built[0]["molde"].startswith("CALL TYPE: meeting") and built[0]["offer"] == "Vendemos X"
    assert created["motion_key"] == "meeting"
    assert client.get("/api/v1/preps").json()["preps"][0]["id"] == created["id"]
    assert client.get("/api/v1/preps/for-contact/895929380028").json()["prep"]["id"] == created["id"]
    assert client.get("/api/v1/preps/for-contact/other").json() == {"prep": None, "motion_key": "meeting"}
    archived = client.patch(f"/api/v1/preps/{created['id']}", json={"archived": True}).json()["prep"]
    assert archived["id"] == created["id"]
    assert client.get("/api/v1/preps/for-contact/895929380028").json()["prep"] is None


def test_a_material_with_nothing_to_follow_is_refused(monkeypatch):
    # A preparation always has its milestones: without steps there is nothing to run the call on.
    fake_build(monkeypatch, result={"context": [{"text": "x", "kind": "fact"}], "steps": [], "objections": [], "qualification": [], "conduct": None})
    assert make_client().post("/api/v1/preps", json={"payload": "hola"}).status_code == 422


def test_a_model_out_of_reach_is_a_502_and_nothing_is_stored(monkeypatch):
    fake_build(monkeypatch)

    async def broken(text, **_):
        raise RuntimeError("402")
    monkeypatch.setattr(call_preps, "build", broken)
    client = make_client()
    assert client.post("/api/v1/preps", json={"payload": "Norma"}).json()["detail"] == {"code": "build_failed"}
    assert client.preps.rows == []


def test_a_preparation_is_goal_facts_pending_and_unknowns_never_a_script():
    raw = {"goal": "Cerrar el piloto", "context": [{"fact": "Reporte anual a los 90 días", "approx": False}, {"text": "Multas de 5000 dólares"}, "Trimestral"],
           "pending": ["Enviarle el informe"], "unknowns": ["Quién decide", {"label": "Presupuesto"}, "Quién decide"],
           "steps": [{"label": "Marco", "example": "¿Qué os piden?"}],
           "objections": [{"label": "Excel", "guidance": "Pregunta cuánto tiempo"}]}
    built = call_preps.normalize_built(raw, "La norma fija un reporte anual en los 90 días tras el cierre.")
    # A fact with a number the material lacks is dropped: the brain cites these as true.
    assert [(c["text"], c["kind"]) for c in built["context"]] == [
        ("Reporte anual a los 90 días", "fact"), ("Trimestral", "fact"), ("Enviarle el informe", "pending")]
    assert built["qualification"] == [{"criterion_id": "quien_decide", "label": "Quién decide"},
                                      {"criterion_id": "presupuesto", "label": "Presupuesto"}]
    assert built["conduct"] == {"goal": "Cerrar el piloto"}
    # Steps are milestones (a label and when it is done): no line to read survives, and no objection answers.
    assert built["steps"] == [{"step_id": "marco", "label": "Marco", "criterion": ""}] and built["objections"] == []
    assert call_preps.normalize_built({"name": "INDOTEL, calidad y estadística"}, "")["name"] == "INDOTEL, calidad y estadística"
    # A stored preparation read back keeps its pending lines as pending.
    assert [c["kind"] for c in call_preps.normalize_built(READ, "Res. 026-2021, 90 días")["context"]] == ["fact", "pending"]


def test_the_clients_facts_reach_the_brain_and_a_card_may_cite_them():
    base = live_brain.BrainContext(snapshot=None, knowledge=None, product_context="", history=None, today="TODAY: Monday 2026-11-30")
    ctx = call_preps.brain_context(base, {"id": "p1", **READ})
    sources = live_card.sources_text(ctx, None)
    assert "THIS CLIENT, FROM THE PREPARATION (" in sources and "(approximate)" in sources
    assert "90" in live_card.authorized_text(sources, {"source": "client", "source_quote": ""})
    assert "90" in live_brain.allowed_numbers(type("R", (), {"turns": []})(), ctx)
    assert live_brain.allowed_sources(None, has_knowledge=False, has_offer=False, has_history=False, has_client=True)["client"] == "Preparation"
    assert "PENDING WITH THEM:\n- Le debemos el informe y el precio" in sources
    assert call_preps.client_block({"context": []}) == ""


def test_the_molde_is_the_call_types_steps_goal_and_what_to_find_out_never_its_answers():
    snapshot = {"name": "Reunión con regulador", "steps": [{"step_id": "marco", "label": "Marco", "criterion": "Pregunta su marco"}],
                "qualification": [{"criterion_id": "presupuesto", "label": "Presupuesto"}],
                "entries": [{"label": "Excel", "guidance": "Cuánto tiempo"}]}
    text = call_preps.molde_text(snapshot, {"goal": "Saber qué necesita cada área", "criteria": ["x"]})
    assert "CALL TYPE: Reunión con regulador" in text and "Presupuesto" in text and "GOAL: Saber qué necesita cada área" in text
    # The milestones start from the type's steps; its objection answers stay out (the call already has them).
    assert "Marco" in text and "Excel" not in text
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


def test_the_preparation_runs_the_call_only_when_chosen_and_never_drops_the_companys_answers():
    base = live_brain.BrainContext(
        snapshot={"version_id": "v1", "steps": [{"step_id": "demo", "label": "Demo"}],
                  "entries": [{"entry_id": "objection:price", "category": "price", "guidance": "69 € por comercial al mes."}],
                  "qualification": [{"criterion_id": "presupuesto", "label": "Presupuesto"}]},
        knowledge=None, product_context="", history=None, today="", conduct={"goal": "Demo", "criteria": ["c"]},
        playbook_version_id="v1")
    # Not chosen (the rep runs the call on a type): the type's steps and goal; the client's facts and unknowns still help.
    plain = call_preps.brain_context(base, {"id": "p1", **READ})
    assert plain.snapshot["steps"] == base.snapshot["steps"] and plain.conduct == base.conduct
    assert [q["criterion_id"] for q in plain.snapshot["qualification"]] == ["presupuesto", "quien_decide"]
    assert "THIS CLIENT" in plain.client
    # Chosen in the island's selector: its milestones are the steps and its goal is the call's.
    on = call_preps.brain_context(base, {"id": "p1", **READ}, active=True)
    assert [st["step_id"] for st in on.snapshot["steps"]] == ["dimensionar_el_piloto"]
    assert on.conduct == {"goal": "Que Marc ponga fecha con quien decide", "criteria": ["c"]}
    # Either way the company's answers and the version stay.
    assert on.snapshot["entries"] == base.snapshot["entries"] and on.playbook_version_id == "v1"
    assert call_preps.brain_context(base, None, active=True) is base


def test_creating_a_prep_reaches_the_next_reading_at_once(monkeypatch):
    fake_build(monkeypatch)
    monkeypatch.setattr(live_context, "ttl_s", lambda: 60.0)
    client = make_client()
    asyncio.run(live_context.cached(("prep", "co-1", "c-1"), lambda: None))
    client.post("/api/v1/preps", json={"payload": "Prep", "contact": {"id": "c-1"}})
    assert asyncio.run(live_context.cached(("prep", "co-1", "c-1"), lambda: "read again")).value == "read again"


def test_a_preparation_adds_no_objections_the_turn_check_reads_the_types(monkeypatch):
    from app.api import copilot
    from app.services.copilot import playbook_objections

    monkeypatch.setattr(playbook_objections, "company_of", lambda user: "co-1")
    monkeypatch.setattr(call_preps, "read_for_brain", lambda sb, co, contact: {"id": "p1", **READ} if contact == "c-1" else None)
    type_own = {"objection:price": {"label": "Precio", "trigger": "", "answer": "69 €"}}
    assert list(asyncio.run(copilot._with_prep_objections(object(), "u-1", "c-1", type_own))) == ["objection:price"]
    assert asyncio.run(copilot._with_prep_objections(object(), "u-1", None, None)) is None


def test_more_material_is_applied_to_the_preparation_and_replaces_it(monkeypatch):
    seen = []
    fake_build(monkeypatch, seen=seen)
    client = make_client()
    first = client.post("/api/v1/preps", json={"payload": "Norma 016-15", "name": "Norma INDOTEL.pdf", "contact": {"id": "c-1", "name": "Ramón"}}).json()["prep"]
    assert first["name"] == "Norma INDOTEL"
    second = client.post("/api/v1/preps", json={"payload": "Notas de la llamada", "adds_to": first["id"]}).json()["prep"]
    # Applied on top of the preparation as it is (the rep's edits kept), with everything loaded for the numbers check.
    applied = [x for x in seen if "new" in x][-1]
    assert applied["current"] == first["id"] and applied["new"] == "Notas de la llamada"
    assert applied["material"] == "Norma 016-15\n\nNotas de la llamada"
    assert second["text"] == "Norma 016-15\n\nNotas de la llamada"
    assert second["contact"] == {"id": "c-1", "name": "Ramón"} and second["name"] == "Norma INDOTEL"
    assert [p["id"] for p in client.get("/api/v1/preps").json()["preps"]] == [second["id"]]
    assert client.post("/api/v1/preps", json={"payload": "x", "adds_to": "nope"}).status_code == 404


def test_the_rep_picks_the_call_type_and_another_type_rebuilds_the_same_material(monkeypatch):
    seen = []
    fake_build(monkeypatch, seen=seen)
    client = make_client()
    first = client.post("/api/v1/preps", json={"payload": "Norma 016-15", "contact": {"id": "c-1", "name": "Ramón"},
                                                "motion_key": "regulador"}).json()["prep"]
    assert first["motion_key"] == "regulador" and seen[0] == {"motion_key": "regulador"}
    # More material keeps the type it follows.
    second = client.post("/api/v1/preps", json={"payload": "Notas", "adds_to": first["id"]}).json()["prep"]
    assert second["motion_key"] == "regulador"
    # Another type with no new material: the same material on that type.
    third = client.post("/api/v1/preps", json={"adds_to": second["id"], "motion_key": "demo"}).json()["prep"]
    assert third["motion_key"] == "demo" and [x for x in seen if "text" in x][-1]["text"] == "Norma 016-15\n\nNotas"
    assert client.get("/api/v1/preps/for-contact/c-1").json() == {"prep": third, "motion_key": "demo"}
    # A new preparation needs material.
    assert client.post("/api/v1/preps", json={"contact": {"id": "c-2"}}).json()["detail"] == {"code": "no_material"}


def test_an_unreadable_pdf_is_refused_before_any_model_call(monkeypatch):
    seen = []
    fake_build(monkeypatch, seen=seen)
    response = make_client().post("/api/v1/preps", json={"kind": "pdf", "payload": "bm90IGEgcGRm"})
    assert response.status_code == 422 and response.json()["detail"]["code"] == "pdf_has_no_text"
    assert seen == []


def test_an_update_reports_the_goal_facts_and_unknowns_it_added():
    before = {"conduct": {"goal": "Demo"}, "context": [{"text": "Usan HubSpot", "kind": "fact"}],
              "qualification": [{"criterion_id": "presupuesto", "label": "Presupuesto"}]}
    after = {"conduct": {"goal": "Cerrar piloto"},
             "context": [{"text": "Usan HubSpot", "kind": "fact"}, {"text": "Decide Jorge, el CEO", "kind": "fact"}],
             "steps": [{"step_id": "piloto", "label": "Dimensionar el piloto", "criterion": "x"}],
             "qualification": [{"criterion_id": "presupuesto", "label": "Presupuesto"}, {"criterion_id": "fecha", "label": "Fecha"}]}
    assert call_preps.changed_ids(before, after) == ["goal", "fact:Decide Jorge, el CEO", "piloto", "fecha"]
    assert call_preps.changed_ids(before, before) == []


def test_a_preparation_leaves_out_what_already_happened_and_logistics():
    raw = {"context": [{"text": "Equipo de 6 SDR"}, {"text": "Correo: carlos@embat.io", "logistics": True}],
           "pending": [{"text": "Demo de 15 minutos", "date": "2026-11-27"}, {"text": "Envío de la propuesta", "date": "2026-11-20"},
                       {"text": "Piloto con su equipo", "date": "2026-12-03"}, {"text": "Revisar el contrato", "date": ""}]}
    built = call_preps.normalize_built(raw, "Equipo de 6 SDR", "2026-11-27")
    assert [(c["kind"], c["text"]) for c in built["context"]] == [
        ("fact", "Equipo de 6 SDR"), ("pending", "Piloto con su equipo"), ("pending", "Revisar el contrato")]
