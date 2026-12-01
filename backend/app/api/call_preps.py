"""Preparations API (services/playbooks/call_preps.py): how to run one sale, assigned to a contact or a meeting.

Any member of the company can create one (a rep prepares their own meeting) and every member sees the company's: a
preparation is about a customer, not about a person. Vocify builds it from what the rep loads and the call type the call
would run on (call_preps.build). 409 `not_activated` until migration 091 is applied.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from types import SimpleNamespace
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field
from supabase import Client

from app.deps import get_membership, get_supabase
from app.services.company import Membership
from app.services.copilot import live_context
from app.services.copilot.prompts import today_line
from app.services.playbooks import call_preps
from app.services.playbooks import conduct as conduct_mod
from app.services.rep_timezone import rep_timezone

# A PDF of about 15 MB in base64.
MAX_PAYLOAD = 20_000_000
logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1/preps", tags=["preps"])


class ContactIn(BaseModel):
    id: str = Field(..., min_length=1, max_length=64)
    name: Optional[str] = Field(default=None, max_length=200)


class MeetingIn(BaseModel):
    id: str = Field(..., min_length=1, max_length=200)
    title: Optional[str] = Field(default=None, max_length=300)
    start: datetime


class PrepIn(BaseModel):
    """What the rep loads about the client (a regulation, a document of theirs, notes), the way a playbook takes it:
    pasted or dictated text, or a PDF / an audio recording in base64."""

    kind: Literal["text", "pdf", "audio"] = "text"
    # Empty only with `adds_to`: the same material built again on another call type.
    payload: str = Field(default="", max_length=MAX_PAYLOAD)
    name: Optional[str] = Field(default=None, max_length=200)
    contact: Optional[ContactIn] = None
    meeting: Optional[MeetingIn] = None
    # More material for this preparation: it is built again from what it had and what is added, and replaces it.
    adds_to: Optional[str] = Field(default=None, max_length=64)
    # The call type it follows (the rep picks it: a meeting with a regulator is not the company's usual demo). Left out:
    # the one it already follows, else the one a meeting with this contact routes to.
    motion_key: Optional[str] = Field(default=None, max_length=64)


class PrepPatch(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=call_preps.MAX_NAME)
    # Sent as null: unassigned. Left out: unchanged.
    contact: Optional[ContactIn] = None
    meeting: Optional[MeetingIn] = None
    conduct: Optional[dict] = None
    steps: Optional[list[dict]] = Field(default=None, max_length=call_preps.MAX_STEPS)
    context: Optional[list[dict]] = Field(default=None, max_length=call_preps.MAX_FACTS)
    # What is not known yet about this client ({label}), edited by hand.
    qualification: Optional[list[dict]] = Field(default=None, max_length=call_preps.MAX_UNKNOWNS)
    archived: Optional[bool] = None


def _unavailable(exc: call_preps.PrepsUnavailable) -> HTTPException:
    return HTTPException(status_code=status.HTTP_409_CONFLICT, detail={"code": exc.code})


def _assignment(contact: Optional[ContactIn], meeting: Optional[MeetingIn]) -> dict:
    return {
        "contact_id": contact.id if contact else None,
        "contact_name": (contact.name or None) if contact else None,
        "calendar_event_id": meeting.id if meeting else None,
        "event_title": (meeting.title or None) if meeting else None,
        "event_start": meeting.start.isoformat() if meeting else None,
    }


@router.get("")
async def list_preps(
    contact_id: Optional[str] = None,
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    supabase: Client = Depends(get_supabase),
    membership: Membership = Depends(get_membership),
):
    """{preps: [...], more: bool}, newest first, archived ones left out."""
    store = call_preps.get_preps_store(supabase)
    try:
        rows = await run_in_threadpool(store.list, membership.company_id, contact_id=contact_id, limit=limit + 1, offset=offset)
    except call_preps.PrepsUnavailable as exc:
        raise _unavailable(exc) from exc
    return {"preps": [call_preps.public(r) for r in rows[:limit]], "more": len(rows) > limit}


async def _molde(supabase: Client, membership: Membership, contact_id: Optional[str],
                 motion_key: Optional[str] = None) -> tuple[Optional[str], str, str, str]:
    """(call type key, molde, offer, knowledge): the call type the rep picked (`motion_key`), else the one a meeting with
    this contact would run on, as the live brain would route it, with the rep's offer and the company's knowledge. A read
    that fails gives nothing for that part."""
    from app.services.copilot.context import resolve_suggest_context
    from app.services.copilot.load_grounding import load_company_knowledge, load_company_suggest_grounding
    from app.services.copilot.prompts import format_company_reference
    from app.services.extraction_context import load_product_context
    from app.services.playbooks import conduct as playbook_conduct

    def grounding():
        if motion_key:
            from app.services.playbooks.live import live_snapshot
            from app.services.copilot.load_grounding import whole_playbook

            try:
                picked = live_snapshot(supabase, membership.company_id, motion_key)
                return SimpleNamespace(playbook_snapshot=whole_playbook(supabase, membership.company_id, picked)) if picked else None
            except Exception:
                return None
        try:
            return load_company_suggest_grounding(
                supabase, company_id=membership.company_id, call_mode="meeting",
                context=resolve_suggest_context(contact_id, call_mode="meeting"), user_id=membership.user_id)
        except Exception:
            return None

    def safe(read, fallback):
        try:
            return read()
        except Exception:
            return fallback

    found, offer, knowledge = await asyncio.gather(
        run_in_threadpool(grounding),
        run_in_threadpool(safe, lambda: load_product_context(supabase, membership.user_id), ""),
        run_in_threadpool(safe, lambda: load_company_knowledge(supabase, company_id=membership.company_id), None),
    )
    snapshot = found.playbook_snapshot if found else None
    motion = (snapshot or {}).get("sales_motion_key")
    conduct = await run_in_threadpool(playbook_conduct.read_for_brain, supabase, membership.company_id, motion) if motion else None
    return motion, call_preps.molde_text(snapshot, conduct), offer or "", format_company_reference(knowledge)


async def _propose_any(supabase: Client, company_id: str, text: str, labels: dict[str, str]):
    """call_type's one-call proposal over every candidate type, whichever channel (its own listing is per channel)."""
    from app.services.copilot import call_type
    from app.services.playbooks import channel_types

    def described() -> list[dict]:
        if channel_types.enabled(supabase, company_id):
            out: dict[str, dict] = {}
            for kind in ("call", "meeting"):
                for item in call_type.channel_types_offered(supabase, company_id, kind, labels):
                    out.setdefault(item["key"], item)
            return list(out.values())
        return call_type.published_types(supabase, company_id, labels)

    try:
        types = await run_in_threadpool(described)
        if not types:
            return None
        # Picking one key from a short list needs no reasoning: with it the model thought for 48 s (6,886 tokens).
        from app.services.copilot.suggest import _resolve_model
        from app.services.llm import LLMClient

        raw = await LLMClient().chat_json(call_type.proposal_messages(text, types), model=_resolve_model(), temperature=0.0,
                                          timeout=call_type.PROPOSAL_TIMEOUT_S, max_retries=1, reasoning_effort="none")
    except Exception:
        logger.warning("preparation: type proposal failed", exc_info=True)
        return None
    return call_type.parse_proposal(raw, {item["key"] for item in types})


async def _type_from_material(supabase: Client, company_id: str, text: str) -> Optional[str]:
    """The type the material points to, call or meeting alike (a preparation is for the next conversation with the
    contact, whatever the channel), when nothing routes one (with types by channel a conversation's type is read from
    the call, so before it there is none): the live call's own type proposal, run on what the rep loaded."""
    from app.services.copilot import call_type
    from app.services.playbooks import channel_types

    def keys() -> list[str]:
        try:
            if channel_types.enabled(supabase, company_id):
                types = channel_types._types(company_id)
                both = [*channel_types.candidates(types, "call"), *channel_types.candidates(types, "meeting")]
                return list(dict.fromkeys(both))
            return sorted(call_type.published_keys(supabase, company_id))
        except Exception:
            return []

    labels = {key: key for key in await run_in_threadpool(keys)}
    if not labels or not text.strip():
        return None
    found = await _propose_any(supabase, company_id, text[:6000], labels)
    return found[0] if found else None


@router.post("")
async def create_prep(
    body: PrepIn,
    supabase: Client = Depends(get_supabase),
    membership: Membership = Depends(get_membership),
):
    """Builds the preparation from what the rep loaded and the call type (its steps with their questions, objections,
    what to find out, «Cómo trabajamos» and the client's facts) and stores it. Nothing to follow (no steps) is 422
    `no_process`; the model out of reach is 502 `build_failed`."""
    from app.services.playbooks.api_support import StructureRequest, read_source

    store = call_preps.get_preps_store(supabase)
    try:
        # 409 before reading a file or calling a model, not after.
        previous = await run_in_threadpool(store.get, membership.company_id, body.adds_to) if body.adds_to else \
            (await run_in_threadpool(store.list, membership.company_id, limit=1) and None)
    except call_preps.PrepsUnavailable as exc:
        raise _unavailable(exc) from exc
    if body.adds_to and not previous:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail={"code": "not_found"})
    if not body.payload.strip() and not previous:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail={"code": "no_material"})
    added = (await read_source(StructureRequest(kind=body.kind, payload=body.payload, name=body.name))).strip() \
        if body.payload.strip() else ""
    # Everything loaded so far, one text (the chat is the record of what was said, message by message).
    text = "\n\n".join(part for part in ((previous or {}).get("source_text"), added) if part)[: call_preps.MAX_TEXT]
    if previous:
        contact = ContactIn(id=previous["contact_id"], name=previous.get("contact_name")) if previous.get("contact_id") else body.contact
        meeting = MeetingIn(id=previous["calendar_event_id"], title=previous.get("event_title"), start=previous["event_start"]) \
            if previous.get("calendar_event_id") else body.meeting
    else:
        contact, meeting = body.contact, body.meeting
    motion, molde, offer, knowledge = await _molde(supabase, membership, contact.id if contact else None,
                                                   body.motion_key or (previous or {}).get("motion_key"))
    if body.motion_key and motion != body.motion_key:
        # A type the company does not have (or no longer publishes): never a preparation built on no type instead.
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail={"code": "unknown_type"})
    if not motion:
        guessed = await _type_from_material(supabase, membership.company_id, text)
        if guessed:
            motion, molde, offer, knowledge = await _molde(supabase, membership, contact.id if contact else None, guessed)
    # More said about a preparation that exists, on the same type: applied to it, the rep's edits kept. Taking something
    # out or another type: built again from what is loaded.
    updating = bool(previous and added and motion == (previous or {}).get("motion_key"))
    today = today_line(await run_in_threadpool(rep_timezone, membership.user_id))
    try:
        if updating:
            built = await call_preps.update(previous, added, material=text, molde=molde, offer=offer, knowledge=knowledge,
                                            today=today)
        else:
            built = await call_preps.build(text, molde=molde, offer=offer, knowledge=knowledge, today=today)
    except Exception as exc:
        logger.warning("preparation: building failed", extra={"company_id": membership.company_id}, exc_info=True)
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail={"code": "build_failed"}) from exc
    if not built["steps"]:
        # A preparation always has its milestones: without them there is no call to run on it.
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail={"code": "no_process"})
    row = {
        "company_id": membership.company_id,
        "created_by": membership.user_id,
        "name": (previous or {}).get("name") or built.pop("name", "") or call_preps.name_from(body.name or text),
        "source_text": text,
        "motion_key": motion,
        **{k: v for k, v in built.items() if k not in ("name", "changed")},
        **_assignment(contact, meeting),
    }
    try:
        saved = await run_in_threadpool(store.insert, row)
        if previous:
            await run_in_threadpool(store.update, membership.company_id, previous["id"],
                                    {"archived_at": datetime.now().astimezone().isoformat()})
    except call_preps.PrepsUnavailable as exc:
        raise _unavailable(exc) from exc
    live_context.invalidate_preps(membership.company_id)
    return {"prep": call_preps.public(saved), "changed": built.get("changed") or []}


@router.get("/for-contact/{contact_id}")
async def prep_for_contact(
    contact_id: str,
    supabase: Client = Depends(get_supabase),
    membership: Membership = Depends(get_membership),
):
    """The preparation a call with this contact runs on now (the one the brain reads): {prep} or {prep: null}, and with
    none the call type a new one would follow ("motion_key": the one a meeting with this contact routes to). Never 409:
    before the migration there is simply none."""
    prep = await run_in_threadpool(call_preps.read_for_brain, supabase, membership.company_id, contact_id)
    if prep:
        return {"prep": call_preps.public(prep), "motion_key": prep.get("motion_key")}
    return {"prep": None, "motion_key": await run_in_threadpool(_routed_motion, supabase, membership, contact_id)}


def _routed_motion(supabase: Client, membership: Membership, contact_id: str) -> Optional[str]:
    """The call type a meeting with this contact routes to for this rep; None when there is none or the read fails."""
    from app.services.copilot.context import resolve_suggest_context
    from app.services.copilot.load_grounding import load_company_suggest_grounding

    try:
        found = load_company_suggest_grounding(
            supabase, company_id=membership.company_id, call_mode="meeting",
            context=resolve_suggest_context(contact_id, call_mode="meeting"), user_id=membership.user_id)
    except Exception:
        return None
    return ((found.playbook_snapshot if found else None) or {}).get("sales_motion_key")


@router.get("/context/{contact_id}")
async def prep_context(
    contact_id: str,
    supabase: Client = Depends(get_supabase),
    membership: Membership = Depends(get_membership),
):
    """What Vocify already knows about this contact before the call, as the live brain reads it: the CRM record (name,
    title, company, deals and their stage) and what earlier conversations left (the island's brief lines). HubSpot; a
    part that cannot be read is left out, never an error."""
    from app.api import contact_activity
    from app.api.crm import get_hubspot_client_from_connection
    from app.api.playbook_rules import get_deal_stages

    async def record() -> tuple[dict, list[dict]]:
        client = await run_in_threadpool(get_hubspot_client_from_connection, membership.user_id, supabase)
        row = await client.get(f"/crm/v3/objects/contacts/{contact_id}",
                               params={"properties": "firstname,lastname,jobtitle,email,phone", "associations": "deals"}) or {}
        ids = [str(a.get("id")) for a in (((row.get("associations") or {}).get("deals") or {}).get("results") or [])][:5]
        deals: list[dict] = []
        if ids:
            batch = await client.post("/crm/v3/objects/deals/batch/read", data={
                "inputs": [{"id": i} for i in dict.fromkeys(ids)],
                "properties": ["dealname", "dealstage", "amount", "closedate", "hs_is_closed"]}) or {}
            deals = [r.get("properties") or {} for r in batch.get("results") or []]
        return row.get("properties") or {}, deals

    async def safe(coro, fallback):
        try:
            return await coro
        except Exception:
            logger.info("preparation context: a part could not be read", exc_info=True)
            return fallback

    (props, deals), activity, stages = await asyncio.gather(
        safe(record(), ({}, [])),
        safe(contact_activity.get_recent_activity(contact_id=contact_id, connection_id="hubspot", summary=True,
                                                  membership=membership, supabase=supabase), {}),
        safe(get_deal_stages(supabase=supabase, membership=membership), {"stages": []}),
    )
    labels = {str(st["id"]): str(st["label"]).split(" · ")[-1] for st in (stages or {}).get("stages") or []}
    summary = (activity or {}).get("summary") or {}
    name = " ".join(p for p in (props.get("firstname"), props.get("lastname")) if p).strip()
    return {
        "contact": {"id": contact_id, "name": name or None, "title": props.get("jobtitle") or None,
                    "email": props.get("email") or None, "phone": props.get("phone") or None,
                    "company": ((activity or {}).get("company") or {}).get("name")},
        "deals": [{"name": d.get("dealname") or "", "stage": labels.get(str(d.get("dealstage")), d.get("dealstage")),
                   "amount": d.get("amount") or None, "closed": str(d.get("hs_is_closed")).lower() == "true"}
                  for d in deals],
        "known": [{"text": line.get("text"), "at": line.get("occurred_at")}
                  for line in [*(summary.get("lines") or []), *(summary.get("company_lines") or [])] if line.get("text")],
    }


@router.get("/{prep_id}")
async def get_prep(
    prep_id: str,
    supabase: Client = Depends(get_supabase),
    membership: Membership = Depends(get_membership),
):
    try:
        row = await run_in_threadpool(call_preps.get_preps_store(supabase).get, membership.company_id, prep_id)
    except call_preps.PrepsUnavailable as exc:
        raise _unavailable(exc) from exc
    if not row:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail={"code": "not_found"})
    return {"prep": call_preps.public(row)}


@router.patch("/{prep_id}")
async def update_prep(
    prep_id: str,
    body: PrepPatch,
    supabase: Client = Depends(get_supabase),
    membership: Membership = Depends(get_membership),
):
    """Renames, (re)assigns, edits «Cómo trabajamos» or the steps, or archives. Only the parts sent change."""
    sent = body.model_dump(exclude_unset=True)
    patch: dict = {}
    if "name" in sent and body.name:
        patch["name"] = body.name.strip()
    if "contact" in sent or "meeting" in sent:
        assigned = _assignment(body.contact, body.meeting)
        if "contact" in sent:
            patch.update({k: assigned[k] for k in ("contact_id", "contact_name")})
        if "meeting" in sent:
            patch.update({k: assigned[k] for k in ("calendar_event_id", "event_title", "event_start")})
    if "conduct" in sent:
        patch["conduct"] = conduct_mod.normalize(body.conduct)
    if "steps" in sent and body.steps is not None:
        steps = call_preps.normalize_built({"steps": body.steps}, "")["steps"]
        if not steps:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail={"code": "no_steps"})
        patch["steps"] = steps
    if "context" in sent and body.context is not None:
        # The rep's own edits: numbers they type are theirs, so the material check does not apply.
        typed = " ".join(str(c.get("text") or "") for c in body.context if isinstance(c, dict))
        patch["context"] = call_preps.normalize_built({"context": body.context}, typed)["context"]
    if "qualification" in sent and body.qualification is not None:
        patch["qualification"] = call_preps.normalize_built({"unknowns": body.qualification}, "")["qualification"]
    if "archived" in sent:
        patch["archived_at"] = datetime.now().astimezone().isoformat() if body.archived else None
    store = call_preps.get_preps_store(supabase)
    try:
        row = await run_in_threadpool(store.update, membership.company_id, prep_id, patch) if patch else \
            await run_in_threadpool(store.get, membership.company_id, prep_id)
    except call_preps.PrepsUnavailable as exc:
        raise _unavailable(exc) from exc
    if not row:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail={"code": "not_found"})
    live_context.invalidate_preps(membership.company_id)
    return {"prep": call_preps.public(row)}
