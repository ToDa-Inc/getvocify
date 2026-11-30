"""Preparations: how to run ONE sale, written by the rep or the manager (migration 091, table `call_preps`).

A preparation is any text (a document, pasted notes, a dictated note) turned into a playbook of its own: steps, objections
and what to find out by the playbook import (structure.structure_source), and «Cómo trabajamos» (goal, other good
outcomes, when to stop, criteria, situations) by one model reading. It is assigned to a CRM contact, and optionally to one
calendar meeting with them.

While a call with that contact runs, the preparation REPLACES the call type's playbook for the brain (Dani, 2026-11-30):
its steps, what to find out and «Cómo trabajamos» take the type's place, its objections come first, and the company's
approved answers stay as facts (a preparation says how to run the call, not what the product costs). A preparation
assigned to a meeting applies only around that meeting's time (MEETING_BEFORE / MEETING_AFTER); one assigned to the
contact alone applies to every call with them until it is archived. The newest that applies wins.

Until the migration is applied the SQL store raises PrepsUnavailable (`not_activated`) and the brain reads none.
"""

from __future__ import annotations

import dataclasses
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Optional, Protocol

from app.services.playbooks import conduct as conduct_mod

logger = logging.getLogger(__name__)

TABLE = "call_preps"
MAX_TEXT = 20000
MAX_NAME = 80
MEETING_BEFORE = timedelta(hours=2)
MEETING_AFTER = timedelta(hours=3)
_MISSING_MARKERS = ("does not exist", "could not find", "pgrst205", "42p01")
COLUMNS = ("id,company_id,created_by,name,source_text,steps,objections,qualification,conduct,contact_id,contact_name,"
           "calendar_event_id,event_title,event_start,archived_at,created_at,updated_at")


class PrepsUnavailable(Exception):
    """Migration 091 is not applied: the `call_preps` table is not there."""

    code = "not_activated"


def _is_missing_table(exc: Exception) -> bool:
    text = str(exc).lower()
    return TABLE in text and any(marker in text for marker in _MISSING_MARKERS)


def name_from(text: str) -> str:
    """The first line of the text, without markdown marks, as the preparation's name."""
    for line in (text or "").splitlines():
        line = " ".join(line.strip().lstrip("#").strip().split())
        if line:
            return line[:MAX_NAME]
    return "Preparación"


# ---------- reading a text into a preparation ----------

CONDUCT_SYSTEM = """You turn a sales rep's PREPARATION for one sale into «Cómo trabajamos»: how Vocify's live assistant
must decide during the calls of THIS sale. Use ONLY what the preparation says; leave a field empty rather than invent.

- goal: what the call is for, in one sentence.
- also_good: other outcomes that count as a good call.
- stop_when: when to stop pursuing the goal in the call.
- criteria: at most 8 lines, each "cuando … → …", from what the preparation says to do or not to do.
- situations: moments the preparation describes, each {name, when, do, example, avoid}; example only when the
  preparation gives the words, else "".
Write in the language of the preparation. Return JSON only:
{"goal": "", "also_good": "", "stop_when": "", "criteria": [""], "situations": [{"name": "", "when": "", "do": "", "example": "", "avoid": ""}]}"""


async def read_text(text: str, *, motion_key: str = "closing", lang: str = "es", llm: Any = None) -> dict:
    """{steps, objections, qualification, conduct} for one text. The playbook import never raises; a failed «Cómo
    trabajamos» reading leaves conduct None (the steps and objections still make a preparation)."""
    import asyncio

    from app.services.playbooks.structure import structure_source

    async def conduct_of() -> Optional[dict]:
        try:
            from app.services.llm import LLMClient

            raw = await (llm or LLMClient()).chat_json(
                [{"role": "system", "content": CONDUCT_SYSTEM}, {"role": "user", "content": text}], temperature=0.0)
            return conduct_mod.normalize(raw)
        except Exception:
            logger.warning("preparation: «Cómo trabajamos» reading failed", exc_info=True)
            return None

    structured, conduct = await asyncio.gather(structure_source(text, motion_key, lang, llm=llm), conduct_of())
    return {
        "steps": [{k: s[k] for k in ("step_id", "label", "criterion") if s.get(k)} for s in structured.get("steps") or []],
        "objections": list(structured.get("objections") or []),
        "qualification": list(structured.get("qualification") or []),
        "conduct": conduct,
    }


# ---------- store ----------


class PrepsStore(Protocol):
    def list(self, company_id: str, *, contact_id: Optional[str] = None, limit: int = 20, offset: int = 0) -> list[dict]: ...
    def get(self, company_id: str, prep_id: str) -> Optional[dict]: ...
    def insert(self, row: dict) -> dict: ...
    def update(self, company_id: str, prep_id: str, patch: dict) -> Optional[dict]: ...
    def for_contact(self, company_id: str, contact_id: str) -> list[dict]: ...


class InMemoryPrepsStore:
    """TEST FAKE."""

    def __init__(self) -> None:
        self.rows: list[dict] = []

    def list(self, company_id, *, contact_id=None, limit=20, offset=0):
        rows = [r for r in self.rows if r["company_id"] == company_id and not r.get("archived_at")
                and (contact_id is None or r.get("contact_id") == contact_id)]
        return sorted(rows, key=lambda r: r["created_at"], reverse=True)[offset:offset + limit]

    def get(self, company_id, prep_id):
        return next((dict(r) for r in self.rows if r["company_id"] == company_id and r["id"] == prep_id), None)

    def insert(self, row):
        import uuid

        now = datetime.now(timezone.utc).isoformat()
        row = {"id": str(uuid.uuid4()), "created_at": now, "updated_at": now, "archived_at": None, **row}
        self.rows.append(row)
        return dict(row)

    def update(self, company_id, prep_id, patch):
        for r in self.rows:
            if r["company_id"] == company_id and r["id"] == prep_id:
                r.update(patch, updated_at=datetime.now(timezone.utc).isoformat())
                return dict(r)
        return None

    def for_contact(self, company_id, contact_id):
        return self.list(company_id, contact_id=contact_id, limit=20)


class SqlPrepsStore:
    """Production: table `call_preps` through the Supabase table API with the service role."""

    def __init__(self, supabase: Any) -> None:
        self.supabase = supabase

    def _run(self, build: Callable[[Any], Any]) -> list[dict]:
        try:
            result = build(self.supabase.table(TABLE)).execute()
        except Exception as exc:
            if _is_missing_table(exc):
                raise PrepsUnavailable() from exc
            raise
        return list(getattr(result, "data", None) or [])

    def list(self, company_id, *, contact_id=None, limit=20, offset=0):
        def build(t):
            q = t.select(COLUMNS).eq("company_id", company_id).is_("archived_at", "null")
            if contact_id:
                q = q.eq("contact_id", contact_id)
            return q.order("created_at", desc=True).range(offset, offset + limit - 1)
        return self._run(build)

    def get(self, company_id, prep_id):
        rows = self._run(lambda t: t.select(COLUMNS).eq("company_id", company_id).eq("id", prep_id).limit(1))
        return rows[0] if rows else None

    def insert(self, row):
        rows = self._run(lambda t: t.insert(row))
        return rows[0] if rows else row

    def update(self, company_id, prep_id, patch):
        patch = {**patch, "updated_at": datetime.now(timezone.utc).isoformat()}
        rows = self._run(lambda t: t.update(patch).eq("company_id", company_id).eq("id", prep_id))
        return rows[0] if rows else None

    def for_contact(self, company_id, contact_id):
        return self.list(company_id, contact_id=contact_id, limit=20)


_current: Optional[PrepsStore] = None


def set_preps_store(store: Optional[PrepsStore]) -> None:
    """Tests install their own store; None goes back to the SQL one."""
    global _current
    _current = store


def get_preps_store(supabase: Any) -> PrepsStore:
    return _current if _current is not None else SqlPrepsStore(supabase)


# ---------- which preparation applies to a call ----------


def _when(value: Any) -> Optional[datetime]:
    try:
        when = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return when if when.tzinfo else when.replace(tzinfo=timezone.utc)


def applies_now(row: dict, now: datetime) -> bool:
    """A preparation for the contact applies always; one for a meeting, only around that meeting's start. Pure."""
    if row.get("archived_at"):
        return False
    if not row.get("calendar_event_id"):
        return True
    start = _when(row.get("event_start"))
    return bool(start and start - MEETING_BEFORE <= now <= start + MEETING_AFTER)


def pick(rows: list[dict], now: datetime) -> Optional[dict]:
    """The preparation a call with this contact runs on: a meeting's, when one applies now, before the contact's; the
    newest of each. Pure."""
    live = [r for r in rows if applies_now(r, now)]
    if not live:
        return None
    return sorted(live, key=lambda r: (bool(r.get("calendar_event_id")), str(r.get("created_at") or "")), reverse=True)[0]


def active_for(supabase: Any, company_id: str, contact_id: Optional[str], now: Optional[datetime] = None) -> Optional[dict]:
    """The preparation that applies to a call with this contact now; None when there is none. Raises on a failed read
    (the caller decides), PrepsUnavailable before the migration."""
    if not contact_id:
        return None
    return pick(get_preps_store(supabase).for_contact(company_id, contact_id), now or datetime.now(timezone.utc))


def read_for_brain(supabase: Any, company_id: str, contact_id: Optional[str]) -> Optional[dict]:
    """active_for for a live reading: never raises (no preparation on any failure)."""
    try:
        return active_for(supabase, company_id, contact_id)
    except PrepsUnavailable:
        return None
    except Exception:
        logger.warning("live help: reading the call's preparation failed", extra={"company_id": company_id}, exc_info=True)
        return None


# ---------- the preparation in the brain ----------


def entry_id(objection: dict) -> str:
    return f"prep:{objection.get('id') or objection.get('category') or 'other'}"


def snapshot(base: Optional[dict], prep: dict) -> dict:
    """The call's playbook: the preparation's steps and what to find out, its objections first, the company's approved
    answers after (they are the product's facts). Pure."""
    entries = [
        {"entry_id": entry_id(o), "category": o.get("category") or "custom", "label": o.get("label") or "",
         "trigger": o.get("trigger") or "", "guidance": o.get("guidance") or ""}
        for o in prep.get("objections") or [] if isinstance(o, dict) and str(o.get("guidance") or "").strip()
    ]
    return {
        **{k: v for k, v in (base or {}).items() if k not in ("steps", "entries", "qualification", "version_id")},
        "sales_motion_key": "prep",
        "version_id": f"prep:{prep.get('id')}",
        "steps": [dict(s) for s in prep.get("steps") or [] if isinstance(s, dict) and s.get("step_id")],
        "qualification": [dict(q) for q in prep.get("qualification") or [] if isinstance(q, dict) and q.get("criterion_id")],
        "entries": entries + list((base or {}).get("entries") or []),
    }


def brain_context(base: Any, prep: Optional[dict]) -> Any:
    """The reading's context with the preparation in place of the type's playbook; `base` unchanged without one."""
    if not prep:
        return base
    return dataclasses.replace(base, snapshot=snapshot(base.snapshot, prep), conduct=prep.get("conduct") or None,
                               playbook_version_id=f"prep:{prep.get('id')}")


def public(row: dict) -> dict:
    """A row as the API returns it."""
    return {
        "id": row.get("id"), "name": row.get("name"), "text": row.get("source_text"),
        "steps": row.get("steps") or [], "objections": row.get("objections") or [],
        "qualification": row.get("qualification") or [], "conduct": row.get("conduct"),
        "contact": {"id": row["contact_id"], "name": row.get("contact_name")} if row.get("contact_id") else None,
        "meeting": {"id": row["calendar_event_id"], "title": row.get("event_title"), "start": row.get("event_start")}
        if row.get("calendar_event_id") else None,
        "created_by": row.get("created_by"), "created_at": row.get("created_at"), "updated_at": row.get("updated_at"),
    }
