"""Preparations: how to run ONE sale, written by the rep or the manager (migration 091, table `call_preps`).

A preparation is BUILT by Vocify from what the rep loads about one client (a regulation, a document of theirs, notes) and
the call type the call would run on (its «molde»: steps, what to find out, objections, «Cómo trabajamos»): the molde made
specific to this client, with its own steps (each with the question to ask), objections, what to find out, «Cómo
trabajamos» and `context`, the client's facts the brain may cite (source "client"). It is assigned to a CRM contact, and
optionally to one calendar meeting with them.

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
COLUMNS = ("id,company_id,created_by,name,source_text,context,motion_key,steps,objections,qualification,conduct,contact_id,"
           "contact_name,calendar_event_id,event_title,event_start,archived_at,created_at,updated_at")


class PrepsUnavailable(Exception):
    """Migration 091 is not applied: the `call_preps` table is not there."""

    code = "not_activated"


def _is_missing_table(exc: Exception) -> bool:
    text = str(exc).lower()
    return TABLE in text and any(marker in text for marker in _MISSING_MARKERS)


def name_from(text: str) -> str:
    """The first line of the text (or a file's name without its extension), without markdown marks, as the name."""
    import re

    for line in (text or "").splitlines():
        line = " ".join(re.sub(r"\.(pdf|txt|md|m4a|mp3|wav)$", "", line.strip(), flags=re.IGNORECASE).lstrip("#").strip().split())
        if line:
            return line[:MAX_NAME]
    return "Preparación"


# ---------- building a preparation from what the rep loads ----------

MAX_STEPS = 8
MAX_QUALIFICATION = 8
MAX_OBJECTIONS = 8
MAX_FACTS = 12
MAX_FACT = 240

BUILD_SYSTEM = """You build the PREPARATION a sales rep takes into the calls of ONE sale. You get:
- MOLDE: how this company runs this kind of call (its call type: steps, what to find out, objections and «Cómo
  trabajamos»). It may be empty.
- OFFER and COMPANY KNOWLEDGE: what the company sells and which situation calls for what.
- MATERIAL: what the rep loaded about this client (a regulation, a document of theirs, notes, the kind of organisation).

Apply the MOLDE to the MATERIAL: the molde's way of working made specific to THIS client. Never invent: a fact about the
client comes only from MATERIAL, a fact about the company only from OFFER and COMPANY KNOWLEDGE.
0. name: who this preparation is for, at most 5 words, from MATERIAL (the client's name and, when it helps, the subject:
   «INDOTEL, calidad y estadística»).
1. context: the facts of this client the assistant may cite in the call, each at most 30 words, numbers, names and dates
   exactly as MATERIAL writes them. "approx": true when MATERIAL says it is approximate, unconfirmed or to be checked.
   When MATERIAL says that of all of it («información aproximada, confirmar»), EVERY fact has "approx": true and no
   fact repeats that remark. Only facts that matter for this sale; at most 12.
2. steps: as many as THIS client needs, from 2 to 8: the molde's steps in its order, one split in two when the material
   gives each part its own weight (two regulations, two areas), one left out when the material makes it pointless.
   No molde: the steps a consultative conversation with this client needs. Each step: step_id (snake_case), label (at
   most 5 words), criterion (when the rep has done it, at most 25 words, about this client) and example: the question
   the rep asks in this step, at most 25 words, built on THIS client's material (its rules, deadlines, areas, words), a
   question about how they work, never stating a fact MATERIAL does not give. When a fact is approximate the question
   checks it. Use the form of address the molde uses (tú or usted); with no molde, tú.
3. qualification: what to find out with this client, at most 8, each {criterion_id, label (at most 5 words), good (a
   good answer for this client, at most 25 words)}.
4. objections: the molde's objections that can come up with this client, plus one the MATERIAL itself points to (a
   deadline, a change, a constraint it names), never one you imagine; at most 8,
   each {id, category ("price", "timing", "authority", "competitor", "status_quo", "trust" or "custom"), label, trigger
   (their likely words), guidance (what to do, at most 30 words)}.
5. conduct: «Cómo trabajamos» for this sale: {goal, also_good, stop_when, criteria ["cuando … → …", at most 8],
   situations [{name, when, do, example, avoid}, at most 4]}, the molde's adjusted to this client.
Write in the language of the MATERIAL. Return JSON only with keys name, context, steps, qualification, objections, conduct."""


def _slug(value: Any, fallback: str) -> str:
    import re
    import unicodedata

    plain = unicodedata.normalize("NFKD", str(value or "")).encode("ascii", "ignore").decode().lower()
    return (re.sub(r"[^a-z0-9]+", "_", plain).strip("_") or fallback)[:60]


def _text(value: Any, limit: int) -> str:
    return " ".join(str(value or "").split())[:limit]


def molde_text(snapshot: Optional[dict], conduct: Optional[dict]) -> str:
    """The call type a preparation starts from, as the builder reads it: its steps, what to find out, its own objections
    and «Cómo trabajamos». "" when the company has none."""
    from app.services.copilot import live_brain as brain

    if not snapshot:
        return conduct_mod.brain_text(conduct, "") if conduct else ""
    own = [e for e in snapshot.get("entries") or [] if isinstance(e, dict) and e.get("guidance")]
    objections = "\n".join(f"- {_text(e.get('label') or e.get('category'), 80)}: {_text(e.get('guidance'), 300)}" for e in own)
    parts = [f"CALL TYPE: {_text(snapshot.get('name') or snapshot.get('sales_motion_key'), 80)}",
             brain.steps_block(snapshot), brain.qualification_block(snapshot)]
    if objections:
        parts.append("OBJECTIONS\n" + objections)
    if conduct:
        parts.append(conduct_mod.brain_text(conduct, ""))
    return "\n\n".join(p for p in parts if p)


def _numbers_in(text: str) -> set[str]:
    import re

    return set(re.findall(r"\d+(?:[.,]\d+)?", text or ""))


def normalize_built(raw: Any, material: str) -> dict:
    """The model's preparation, kept to its shape and limits. A client fact with a number the material does not have is
    dropped: the brain cites these facts as true. Pure."""
    raw = raw if isinstance(raw, dict) else {}
    known = _numbers_in(material)
    context = []
    for item in raw.get("context") or []:
        text = _text(item.get("text") or item.get("fact") if isinstance(item, dict) else item, MAX_FACT)
        if text and _numbers_in(text) <= known:
            context.append({"text": text, "approx": bool(isinstance(item, dict) and item.get("approx"))})
    steps, seen = [], set()
    for i, item in enumerate(raw.get("steps") or []):
        if not isinstance(item, dict) or not _text(item.get("label"), 80):
            continue
        sid = _slug(item.get("step_id") or item.get("label"), f"paso_{i + 1}")
        if sid in seen:
            continue
        seen.add(sid)
        steps.append({"step_id": sid, "label": _text(item.get("label"), 80), "criterion": _text(item.get("criterion"), 400),
                      "example": _text(item.get("example"), 300)})
    qualification, seen = [], set()
    for i, item in enumerate(raw.get("qualification") or []):
        if not isinstance(item, dict) or not _text(item.get("label"), 80):
            continue
        cid = _slug(item.get("criterion_id") or item.get("label"), f"dato_{i + 1}")
        if cid in seen:
            continue
        seen.add(cid)
        qualification.append({"criterion_id": cid, "label": _text(item.get("label"), 80), "good": _text(item.get("good"), 300)})
    objections, seen = [], set()
    for i, item in enumerate(raw.get("objections") or []):
        if not isinstance(item, dict) or not _text(item.get("guidance"), 400):
            continue
        oid = _slug(item.get("id") or item.get("label"), f"objecion_{i + 1}")
        if oid in seen:
            continue
        seen.add(oid)
        category = item.get("category") if item.get("category") in ("price", "timing", "authority", "competitor", "status_quo",
                                                                     "trust") else "custom"
        objections.append({"id": oid, "category": category, "label": _text(item.get("label"), 80),
                           "trigger": _text(item.get("trigger"), 200), "guidance": _text(item.get("guidance"), 400)})
    conduct = conduct_mod.normalize(raw.get("conduct")) if isinstance(raw.get("conduct"), dict) else None
    return {"name": _text(raw.get("name"), MAX_NAME), "context": context[:MAX_FACTS], "steps": steps[:MAX_STEPS], "qualification": qualification[:MAX_QUALIFICATION],
            "objections": objections[:MAX_OBJECTIONS], "conduct": conduct}


async def build(material: str, *, molde: str, offer: str, knowledge: str, llm: Any = None) -> dict:
    """{name, context, steps, qualification, objections, conduct} for one sale: the call type (`molde`) applied to what the rep
    loaded (`material`). Raises when the model cannot be reached (the caller answers 502)."""
    from app.services.llm import LLMClient

    user = (f"MOLDE:\n{molde or '(none)'}\n\nOFFER:\n{offer or '(none)'}\n\n{knowledge or 'COMPANY KNOWLEDGE: (none)'}\n\n"
            f"MATERIAL:\n{material}")
    raw = await (llm or LLMClient()).chat_json(
        [{"role": "system", "content": BUILD_SYSTEM}, {"role": "user", "content": user}], temperature=0.0)
    return normalize_built(raw, material)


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
                               playbook_version_id=f"prep:{prep.get('id')}", client=client_block(prep))


CLIENT_HEADER = ("THIS CLIENT, FROM THE PREPARATION (what the rep loaded about this client before the call; cite it with "
                 'source id "client"; never say they said it in this call; a line marked approximate is to be checked, '
                 "not stated):")


def client_block(prep: dict) -> str:
    """The preparation's client facts as the brain's source block; "" when it has none. Pure."""
    rows = [f"- {_text(c.get('text'), MAX_FACT)}" + (" (approximate)" if c.get("approx") else "")
            for c in prep.get("context") or [] if isinstance(c, dict) and _text(c.get("text"), MAX_FACT)]
    return CLIENT_HEADER + "\n" + "\n".join(rows) if rows else ""


def public(row: dict) -> dict:
    """A row as the API returns it."""
    return {
        "id": row.get("id"), "name": row.get("name"), "text": row.get("source_text"), "context": row.get("context") or [],
        "steps": row.get("steps") or [], "objections": row.get("objections") or [],
        "qualification": row.get("qualification") or [], "conduct": row.get("conduct"),
        "contact": {"id": row["contact_id"], "name": row.get("contact_name")} if row.get("contact_id") else None,
        "meeting": {"id": row["calendar_event_id"], "title": row.get("event_title"), "start": row.get("event_start")}
        if row.get("calendar_event_id") else None,
        "created_by": row.get("created_by"), "created_at": row.get("created_at"), "updated_at": row.get("updated_at"),
    }
