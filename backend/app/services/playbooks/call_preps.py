"""Preparations: how to run ONE sale, written by the rep or the manager (migration 091, table `call_preps`).

A preparation is BUILT by Vocify from what the rep loads about one client (a regulation, a document of theirs, notes) and
the call type the call would run on (its «molde»: steps, what to find out, objections, «Cómo trabajamos»): the molde made
specific to this client, with its own steps (each with the question to ask), objections, what to find out, «Cómo
trabajamos» and `context`, the client's facts the brain may cite (source "client"). It is assigned to a CRM contact, and
optionally to one calendar meeting with them.

A preparation is CONTEXT AND INTENT, never a script (Dani, 2026-12-01: the rep runs the conversation their own way;
Vocify guides and amplifies, it does not penalise): the goal of this conversation, what is known about the client,
what is pending with them and what is not known yet. No per-client steps, questions or objection answers. While a call
with that contact runs it ADDS to the call type's playbook, never replaces it: the client's facts and pending items as
the brain's "client" source, its goal over the type's, and what is not known yet as more data to find out. A preparation
assigned to a meeting applies only around that meeting's time (MEETING_BEFORE / MEETING_AFTER); one assigned to the
contact alone applies to every call with them until it is archived. The newest that applies wins.

Until the migration is applied the SQL store raises PrepsUnavailable (`not_activated`) and the brain reads none.
"""

from __future__ import annotations

import dataclasses
import json
import logging
import re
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

BUILD_SYSTEM = """You prepare a sales rep for their NEXT CONVERSATION (call or meeting) with ONE client. Not a script: the
rep runs the conversation their own way. You give them context and intent. You get:
- MOLDE: how this company runs this kind of conversation (its call type: its steps, what to find out, its goal). It may be
  empty.
- OFFER: what the company sells.
- MATERIAL: what is known about this client (earlier conversations, CRM, what the rep loaded: notes, documents).

Never invent: a fact about the client comes only from MATERIAL. TODAY is given, and MATERIAL wrote «mañana» or «la
semana que viene» on the day of each conversation shown in its brackets. A date is written only for something concrete
still ahead of TODAY, and then as a date («el 27 de noviembre»); what already happened carries no date, and a call or
meeting set for TODAY is this conversation, never pending. Left out of every field: what is vague about the future
(«más adelante», «ya veremos») and logistics (an email address or a corrected one, audio or line problems,
rescheduling, confirming the time). Only what matters for the sale. Return JSON with:
0. name: who this is for, at most 5 words («Carlos, Chekin»).
1. goal: what a good outcome of THIS conversation is, one line, at most 20 words, from MATERIAL and the MOLDE's goal.
2. context: the facts about this client that matter for this sale, each at most 30 words, numbers and names exactly
   as MATERIAL writes them; "approx": true when MATERIAL says it is approximate or to be checked; "logistics": true for
   scheduling, contact details or how a call went (a meeting set, an email, audio problems). At most 10.
3. steps: REQUIRED, 3 to 6: the milestones of THIS conversation with this client, in a sensible order, from the MOLDE's
   way of running this kind of conversation made specific to what is known (who decides, what is pending, the goal).
   Each {step_id (snake_case), label (at most 6 words: what gets done, «Dimensionar el piloto»), criterion (when it is
   done, at most 20 words)}. A milestone, never a line to say or a question to read: the rep reaches it their own way.
4. pending: what is still open with them as of TODAY (promised, owed, agreed to do), each {text (at most 20 words),
   date ("YYYY-MM-DD" when it has a day, the day MATERIAL's words point to, else "")}. A call or meeting they agreed to
   is pending, never a fact; "logistics" as in context. At most 5. [] if none.
5. unknowns: what matters for this sale and is NOT known yet (who else decides, budget, timing, current tool...), the
   MOLDE's "what to find out" minus what MATERIAL already answers. Each a label of at most 5 words, never a question,
   never how to ask it. At most 6.
Write in the language of the MATERIAL. JSON only: {name, goal, steps, context, pending, unknowns}."""


def _slug(value: Any, fallback: str) -> str:
    import re
    import unicodedata

    plain = unicodedata.normalize("NFKD", str(value or "")).encode("ascii", "ignore").decode().lower()
    return (re.sub(r"[^a-z0-9]+", "_", plain).strip("_") or fallback)[:60]


def _text(value: Any, limit: int) -> str:
    return " ".join(str(value or "").split())[:limit]


def molde_text(snapshot: Optional[dict], conduct: Optional[dict]) -> str:
    """What a preparation takes from the call type: its name, its steps (the milestones start from them), what to find out
    and its goal. Not its objection answers (the call already has those). "" when the company has none."""
    from app.services.copilot import live_brain as brain

    goal = _text((conduct or {}).get("goal"), 300)
    parts = [f"CALL TYPE: {_text((snapshot or {}).get('name') or (snapshot or {}).get('sales_motion_key'), 80)}" if snapshot else "",
             brain.steps_block(snapshot) if snapshot else "", brain.qualification_block(snapshot) if snapshot else "",
             f"GOAL: {goal}" if goal else ""]
    return "\n\n".join(p for p in parts if p)


def _numbers_in(text: str) -> set[str]:
    import re

    return set(re.findall(r"\d+(?:[.,]\d+)?", text or ""))


MAX_PENDING = 5
MAX_UNKNOWNS = 6
MAX_PREP_STEPS = 6


def normalize_built(raw: Any, material: str, day: str = "") -> dict:
    """The model's preparation, kept to its shape and limits, in the stored columns: `context` holds the facts and the
    pending items ({text, approx, kind: "fact" | "pending"}), `qualification` what is not known yet ({criterion_id,
    label}), `conduct` the goal. No steps and no objections. A fact with a number the material does not have is dropped:
    the brain cites these facts as true. A pending item dated `day` (YYYY-MM-DD, today) or before is dropped: it already
    happened, or it is this conversation. Pure."""
    raw = raw if isinstance(raw, dict) else {}
    known = _numbers_in(material)

    def lines(items: Any, kind: str, limit: int) -> list[dict]:
        out = []
        for item in items or []:
            if isinstance(item, dict) and item.get("logistics") is True:
                continue
            text = _text(item.get("text") or item.get("fact") if isinstance(item, dict) else item, MAX_FACT)
            if text and _numbers_in(text) <= known:
                out.append({"text": text, "approx": bool(isinstance(item, dict) and item.get("approx")), "kind": kind})
        return out[:limit]

    # A stored preparation read back (`kind` on each line) or the model's answer (separate lists).
    stored = [c for c in raw.get("context") or [] if isinstance(c, dict) and c.get("kind") == "pending"]
    facts = lines([c for c in raw.get("context") or [] if not (isinstance(c, dict) and c.get("kind") == "pending")], "fact", MAX_FACTS)
    ahead = [p for p in raw.get("pending") or [] if not (day and isinstance(p, dict) and _iso_day(p.get("date")) and _iso_day(p.get("date")) <= day)]
    pending = lines([*stored, *ahead], "pending", MAX_PENDING)
    unknowns, seen = [], set()
    for i, item in enumerate([*(raw.get("unknowns") or []), *(raw.get("qualification") or [])]):
        label = _text(item.get("label") if isinstance(item, dict) else item, 60)
        cid = _slug((item.get("criterion_id") if isinstance(item, dict) else None) or label, f"dato_{i + 1}")
        if label and cid not in seen:
            seen.add(cid)
            unknowns.append({"criterion_id": cid, "label": label})
    steps, taken = [], set()
    for i, item in enumerate(raw.get("steps") or []):
        if not isinstance(item, dict) or not _text(item.get("label"), 60):
            continue
        sid = _slug(item.get("step_id") or item.get("label"), f"paso_{i + 1}")
        if sid in taken:
            continue
        taken.add(sid)
        steps.append({"step_id": sid, "label": _text(item.get("label"), 60), "criterion": _text(item.get("criterion"), 200)})
    goal = _text(raw.get("goal") or ((raw.get("conduct") or {}).get("goal") if isinstance(raw.get("conduct"), dict) else ""), 200)
    return {"name": _text(raw.get("name"), MAX_NAME), "context": facts + pending, "qualification": unknowns[:MAX_UNKNOWNS],
            "conduct": {"goal": goal} if goal else None, "steps": steps[:MAX_PREP_STEPS], "objections": []}


def _iso_day(value: Any) -> str:
    """A "YYYY-MM-DD" day out of `value` (a model's date or a TODAY line), "" when it has none."""
    found = re.search(r"\d{4}-\d{2}-\d{2}", str(value or ""))
    return found.group(0) if found else ""


async def build(material: str, *, molde: str, offer: str, knowledge: str, today: str = "", llm: Any = None) -> dict:
    """{name, context, qualification, conduct} for one sale (goal, facts and pending, what is not known yet; no steps or
    objections): the call type (`molde`) read against what is known (`material`). Raises when the model cannot be
    reached (the caller answers 502)."""
    from app.services.llm import LLMClient

    # The company's knowledge stays out: a preparation is about this client, and it made the call ~11k tokens (42 s).
    user = f"{today or 'TODAY: (unknown)'}\n\nMOLDE:\n{molde or '(none)'}\n\nOFFER:\n{offer[:1500] or '(none)'}\n\nMATERIAL:\n{material}"
    raw = await (llm or LLMClient()).chat_json(
        [{"role": "system", "content": BUILD_SYSTEM}, {"role": "user", "content": user}], temperature=0.0, reasoning_effort="none")
    return normalize_built(raw, material, _iso_day(today))


UPDATE_SYSTEM = """You update the PREPARATION a sales rep takes into the next conversation (call or meeting) with ONE client:
context and intent, never a script. You get CURRENT (JSON: name, goal, context, pending, unknowns, with the rep's own
edits; steps are this conversation's milestones), NEW (what the rep just said, wrote or attached: new facts, or an
instruction: add, change or remove something),
and the MOLDE (the call type's goal and what to find out).

Return the WHOLE preparation, same JSON shape and limits as CURRENT, changed ONLY where NEW implies it:
- New facts go into context (each at most 30 words, numbers and names exactly as NEW writes them); something open
  with them (owed, promised, a date) into pending; an unknown that NEW answers leaves unknowns; the goal changes only
  when NEW changes what this conversation is for.
- A step (milestone) is added, changed or removed only when NEW asks for it or makes one pointless; there are always 3
  to 6, each {step_id, label (at most 6 words), criterion (when it is done)}, never a line to say or a question to read.
- An instruction is applied literally.
- TODAY is given: a date only for something concrete still ahead, written as a date, never «mañana»; something now
  past, or the conversation set for TODAY, leaves pending and carries no date; nothing vague about the future; no
  logistics. pending is a list of {text, date ("YYYY-MM-DD" when it has a day, else "")}.
- Everything else stays EXACTLY as in CURRENT, word for word. Never invent a fact.
Never add answers to objections or lines to read: the rep runs the conversation their own way.
Write in the language CURRENT is written in. JSON only."""


async def update(current: dict, new: str, *, material: str, molde: str, offer: str, knowledge: str, today: str = "",
                 llm: Any = None) -> dict:
    """The preparation with what the rep just added or asked (`new`) applied, the rest as it was (their edits kept), plus
    `changed` (the step and objection ids it touched). `material`: everything loaded so far, for the numbers check."""
    from app.services.llm import LLMClient

    lines = [c for c in current.get("context") or [] if isinstance(c, dict)]
    keep = {"name": current.get("name"), "goal": (current.get("conduct") or {}).get("goal"),
            "steps": [{k: st.get(k) for k in ("step_id", "label", "criterion")} for st in current.get("steps") or [] if isinstance(st, dict)],
            "context": [{"text": c.get("text"), "approx": c.get("approx")} for c in lines if c.get("kind") != "pending"],
            "pending": [c.get("text") for c in lines if c.get("kind") == "pending"],
            "unknowns": [q.get("label") for q in current.get("qualification") or [] if isinstance(q, dict)]}
    user = (f"{today or 'TODAY: (unknown)'}\n\nCURRENT:\n{json.dumps(keep, ensure_ascii=False)}\n\nNEW:\n{new}\n\n"
            f"MOLDE:\n{molde or '(none)'}")
    raw = await (llm or LLMClient()).chat_json(
        [{"role": "system", "content": UPDATE_SYSTEM}, {"role": "user", "content": user}], temperature=0.0, reasoning_effort="none")
    # Facts already in the preparation keep their numbers: the check reads them as material too.
    known = " ".join(str(c.get("text") or "") for c in current.get("context") or [] if isinstance(c, dict))
    out = normalize_built(raw, f"{material}\n{new}\n{known}", _iso_day(today))
    out["changed"] = changed_ids(current, out)
    return out


def changed_ids(before: dict, after: dict) -> list[str]:
    """What `after` adds or rewrites compared with `before`: "goal", "fact:<text>" for a new fact or pending line, and the
    criterion_id of a new unknown. Pure."""
    out: list[str] = []
    if ((after.get("conduct") or {}).get("goal") or "") != ((before.get("conduct") or {}).get("goal") or ""):
        out.append("goal")
    had = {" ".join(str(c.get("text") or "").split()) for c in before.get("context") or [] if isinstance(c, dict)}
    out += [f"fact:{c.get('text')}" for c in after.get("context") or [] if isinstance(c, dict)
            and " ".join(str(c.get("text") or "").split()) not in had]
    steps = {st.get("step_id"): (st.get("label"), st.get("criterion")) for st in before.get("steps") or [] if isinstance(st, dict)}
    out += [str(st.get("step_id")) for st in after.get("steps") or [] if isinstance(st, dict)
            and steps.get(st.get("step_id")) != (st.get("label"), st.get("criterion"))]
    asked = {q.get("criterion_id") for q in before.get("qualification") or [] if isinstance(q, dict)}
    out += [str(q.get("criterion_id")) for q in after.get("qualification") or [] if isinstance(q, dict)
            and q.get("criterion_id") not in asked]
    return out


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


def snapshot(base: Optional[dict], prep: dict, active: bool = False) -> dict:
    """The call's playbook with the preparation. `active` (the rep runs the call on the preparation, the island's type
    selector): its milestones are the call's steps. Either way the type's answers and version stay, and what is not
    known yet about this client joins what to find out. Pure."""
    base = dict(base or {})
    have = {str(q.get("label") or "").strip().lower() for q in base.get("qualification") or [] if isinstance(q, dict)}
    extra = [dict(q) for q in prep.get("qualification") or []
             if isinstance(q, dict) and q.get("criterion_id") and str(q.get("label") or "").strip().lower() not in have]
    out = {**base, "qualification": [*(base.get("qualification") or []), *extra]}
    steps = [dict(st) for st in prep.get("steps") or [] if isinstance(st, dict) and st.get("step_id")]
    if active and steps:
        out["steps"] = steps
    return out


def brain_context(base: Any, prep: Optional[dict], active: bool = False) -> Any:
    """The reading's context with the preparation: the client's facts and pending items as the "client" source and what is
    not known yet, always; on a call run on the preparation (`active`), its goal and its milestones as the steps. The
    type's answers and version stay. `base` unchanged without one."""
    if not prep:
        return base
    goal = ((prep.get("conduct") or {}).get("goal") or "").strip()
    conduct = {**(base.conduct or {}), "goal": goal} if active and goal else base.conduct
    return dataclasses.replace(base, snapshot=snapshot(base.snapshot, prep, active), conduct=conduct, client=client_block(prep))


CLIENT_HEADER = ("THIS CLIENT, FROM THE PREPARATION (what is known about this client before the call. When what they say "
                 "now touches one of these lines (a pain they already named, their tool, who decides, something pending), "
                 "build the read and the line on that link instead of a generic question, and cite it with source id "
                 '"client"; never say they said it in this call; a line marked approximate is to be checked, not stated):')


def client_block(prep: dict) -> str:
    """The preparation's client facts and pending items as the brain's source block; "" when it has none. Pure."""
    lines = [c for c in prep.get("context") or [] if isinstance(c, dict) and _text(c.get("text"), MAX_FACT)]
    facts = [f"- {_text(c.get('text'), MAX_FACT)}" + (" (approximate)" if c.get("approx") else "")
             for c in lines if c.get("kind") != "pending"]
    pending = [f"- {_text(c.get('text'), MAX_FACT)}" for c in lines if c.get("kind") == "pending"]
    unknown = [_text(q.get("label"), 60) for q in prep.get("qualification") or [] if isinstance(q, dict) and q.get("label")]
    if not facts and not pending:
        return ""
    return "\n".join([CLIENT_HEADER, *facts, *(["PENDING WITH THEM:", *pending] if pending else []),
                      *([f"NOT KNOWN YET (worth finding out when the conversation opens it): {', '.join(unknown)}"] if unknown else [])])


def public(row: dict) -> dict:
    """A row as the API returns it."""
    return {
        "id": row.get("id"), "name": row.get("name"), "text": row.get("source_text"), "context": row.get("context") or [],
        "steps": row.get("steps") or [], "objections": row.get("objections") or [],
        "qualification": row.get("qualification") or [], "conduct": row.get("conduct"),
        "contact": {"id": row["contact_id"], "name": row.get("contact_name")} if row.get("contact_id") else None,
        "meeting": {"id": row["calendar_event_id"], "title": row.get("event_title"), "start": row.get("event_start")}
        if row.get("calendar_event_id") else None,
        "motion_key": row.get("motion_key"),
        "created_by": row.get("created_by"), "created_at": row.get("created_at"), "updated_at": row.get("updated_at"),
    }
