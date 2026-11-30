"""Preparations API (services/playbooks/call_preps.py): how to run one sale, assigned to a contact or a meeting.

Any member of the company can create one (a rep prepares their own meeting, from the dashboard or the island) and every
member sees the company's: a preparation is about a customer, not about a person. 409 `not_activated` until migration
091 is applied.
"""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field
from supabase import Client

from app.deps import get_membership, get_supabase
from app.services.company import Membership
from app.services.copilot import live_context
from app.services.playbooks import call_preps
from app.services.playbooks import conduct as conduct_mod

router = APIRouter(prefix="/api/v1/preps", tags=["preps"])


class ContactIn(BaseModel):
    id: str = Field(..., min_length=1, max_length=64)
    name: Optional[str] = Field(default=None, max_length=200)


class MeetingIn(BaseModel):
    id: str = Field(..., min_length=1, max_length=200)
    title: Optional[str] = Field(default=None, max_length=300)
    start: datetime


class PrepIn(BaseModel):
    text: str = Field(..., min_length=1, max_length=call_preps.MAX_TEXT)
    name: Optional[str] = Field(default=None, max_length=call_preps.MAX_NAME)
    contact: Optional[ContactIn] = None
    meeting: Optional[MeetingIn] = None


class PrepPatch(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=call_preps.MAX_NAME)
    # Sent as null: unassigned. Left out: unchanged.
    contact: Optional[ContactIn] = None
    meeting: Optional[MeetingIn] = None
    conduct: Optional[dict] = None
    steps: Optional[list[dict]] = Field(default=None, max_length=15)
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


@router.post("")
async def create_prep(
    body: PrepIn,
    supabase: Client = Depends(get_supabase),
    membership: Membership = Depends(get_membership),
):
    """Reads the text into steps, objections, what to find out and «Cómo trabajamos», and stores it. A text with
    nothing to follow (no steps, no objections and no «Cómo trabajamos») is 422 `no_process`."""
    text = body.text.strip()
    store = call_preps.get_preps_store(supabase)
    try:
        await run_in_threadpool(store.list, membership.company_id, limit=1)  # 409 before a model call, not after
    except call_preps.PrepsUnavailable as exc:
        raise _unavailable(exc) from exc
    read = await call_preps.read_text(text)
    if not (read["steps"] or read["objections"] or read["conduct"]):
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail={"code": "no_process"})
    row = {
        "company_id": membership.company_id,
        "created_by": membership.user_id,
        "name": (body.name or "").strip() or call_preps.name_from(text),
        "source_text": text,
        "steps": read["steps"],
        "objections": read["objections"],
        "qualification": read["qualification"],
        "conduct": read["conduct"],
        **_assignment(body.contact, body.meeting),
    }
    try:
        saved = await run_in_threadpool(store.insert, row)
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
        patch["steps"] = [
            {"step_id": str(s.get("step_id") or "").strip()[:80], "label": str(s.get("label") or "").strip()[:120],
             "criterion": str(s.get("criterion") or "").strip()[:400]}
            for s in body.steps if isinstance(s, dict) and str(s.get("step_id") or "").strip() and str(s.get("label") or "").strip()
        ]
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
