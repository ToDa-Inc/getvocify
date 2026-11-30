"""Preparations API (services/playbooks/call_preps.py): how to run one sale, assigned to a contact or a meeting.

Any member of the company can create one (a rep prepares their own meeting) and every member sees the company's: a
preparation is about a customer, not about a person. Vocify builds it from what the rep loads and the call type the call
would run on (call_preps.build). 409 `not_activated` until migration 091 is applied.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field
from supabase import Client

from app.deps import get_membership, get_supabase
from app.services.company import Membership
from app.services.copilot import live_context
from app.services.playbooks import call_preps
from app.services.playbooks import conduct as conduct_mod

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
    payload: str = Field(..., min_length=1, max_length=MAX_PAYLOAD)
    name: Optional[str] = Field(default=None, max_length=200)
    contact: Optional[ContactIn] = None
    meeting: Optional[MeetingIn] = None
    # More material for this preparation: it is built again from what it had and what is added, and replaces it.
    adds_to: Optional[str] = Field(default=None, max_length=64)


class PrepPatch(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=call_preps.MAX_NAME)
    # Sent as null: unassigned. Left out: unchanged.
    contact: Optional[ContactIn] = None
    meeting: Optional[MeetingIn] = None
    conduct: Optional[dict] = None
    steps: Optional[list[dict]] = Field(default=None, max_length=call_preps.MAX_STEPS)
    context: Optional[list[dict]] = Field(default=None, max_length=call_preps.MAX_FACTS)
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


async def _molde(supabase: Client, membership: Membership, contact_id: Optional[str]) -> tuple[Optional[str], str, str, str]:
    """(call type key, molde, offer, knowledge): the call type a meeting with this contact would run on, as the live brain
    would route it, with the rep's offer and the company's knowledge. A read that fails gives nothing for that part."""
    from app.services.copilot.context import resolve_suggest_context
    from app.services.copilot.load_grounding import load_company_knowledge, load_company_suggest_grounding
    from app.services.copilot.prompts import format_company_reference
    from app.services.extraction_context import load_product_context
    from app.services.playbooks import conduct as playbook_conduct

    def grounding():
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
    added = (await read_source(StructureRequest(kind=body.kind, payload=body.payload, name=body.name))).strip()
    text = "\n\n".join(part for part in ((previous or {}).get("source_text"), added) if part)[: call_preps.MAX_TEXT]
    if previous:
        contact = ContactIn(id=previous["contact_id"], name=previous.get("contact_name")) if previous.get("contact_id") else body.contact
        meeting = MeetingIn(id=previous["calendar_event_id"], title=previous.get("event_title"), start=previous["event_start"]) \
            if previous.get("calendar_event_id") else body.meeting
    else:
        contact, meeting = body.contact, body.meeting
    motion, molde, offer, knowledge = await _molde(supabase, membership, contact.id if contact else None)
    try:
        built = await call_preps.build(text, molde=molde, offer=offer, knowledge=knowledge)
    except Exception as exc:
        logger.warning("preparation: building failed", extra={"company_id": membership.company_id}, exc_info=True)
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail={"code": "build_failed"}) from exc
    if not built["steps"]:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail={"code": "no_process"})
    row = {
        "company_id": membership.company_id,
        "created_by": membership.user_id,
        "name": (previous or {}).get("name") or built.pop("name", "") or call_preps.name_from(body.name or text),
        "source_text": text,
        "motion_key": motion,
        **{k: v for k, v in built.items() if k != "name"},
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
    return {"prep": call_preps.public(saved)}


@router.get("/for-contact/{contact_id}")
async def prep_for_contact(
    contact_id: str,
    supabase: Client = Depends(get_supabase),
    membership: Membership = Depends(get_membership),
):
    """The preparation a call with this contact runs on now (the one the brain reads): {prep} or {prep: null}. Never 409:
    before the migration there is simply none."""
    prep = await run_in_threadpool(call_preps.read_for_brain, supabase, membership.company_id, contact_id)
    return {"prep": call_preps.public(prep) if prep else None}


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
        patch["steps"] = call_preps.normalize_built({"steps": body.steps}, "")["steps"]
    if "context" in sent and body.context is not None:
        # The rep's own edits: numbers they type are theirs, so the material check does not apply.
        typed = " ".join(str(c.get("text") or "") for c in body.context if isinstance(c, dict))
        patch["context"] = call_preps.normalize_built({"context": body.context}, typed)["context"]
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
