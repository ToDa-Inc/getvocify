"""The companies a sales demo plays for: demo buyers (migration 092, table `demo_buyers`).

In a demo the rep sells the product of the company being demoed, to a buyer from its typical customers. A company
keeps several demo buyers, each switched on or off by hand. The rep picks one for a call in the island's call menu
(only switched-on ones are offered); for that call only, live help answers as that company: its offer, what it knows
(from its website) and one approved answer per objection the buyer raises, in place of the company's own playbook.
A call with no buyer picked is the company's own. Only companies with DEMO_BUYER_ENABLED ever read one.
"""

from __future__ import annotations

import logging
import re
import threading
import time
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Optional

from app.services.feature_flags import is_enabled

logger = logging.getLogger(__name__)

FLAG = "DEMO_BUYER_ENABLED"
TABLE = "demo_buyers"
COLUMNS = "id,company_id,created_by,name,prospect,profile,scenario,active,created_at,updated_at"
CACHE_SECONDS = 20.0
# The objection kinds live help has one approved answer for each: `objection:<kind>`.
FIXED_KINDS = ("price", "timing", "authority", "competitor", "status_quo", "trust")

_cache: dict[str, tuple[float, Optional["DemoOverrides"]]] = {}
_lock = threading.Lock()


class DemoProfileError(Exception):
    """The demo buyers could not be read or stored (typically migration 092 is not applied yet)."""


@dataclass(frozen=True)
class DemoOverrides:
    product_context: str
    knowledge: dict
    snapshot: dict
    custom: dict[str, dict[str, str]]


def _clean(value: Any) -> str:
    return " ".join(str(value or "").split())


def _slug(text: str) -> str:
    plain = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^a-z0-9]+", "_", plain.lower()).strip("_")[:48] or "objecion"


def entries_from_objections(objections: list[dict]) -> list[dict]:
    """Playbook entries for the demo's objections. The first of each fixed kind takes that kind's own id (the
    objection check files it there); every other one is the team's own, matched by what the buyer says."""
    used: set[str] = set()
    taken: set[str] = set()
    entries: list[dict] = []
    for item in objections:
        label, trigger, guidance = _clean(item.get("label")), _clean(item.get("line")), _clean(item.get("guidance"))
        if not (label and guidance):
            continue
        kind = _clean(item.get("category"))
        if kind in FIXED_KINDS and kind not in used:
            used.add(kind)
            entry_id, category = f"objection:{kind}", kind
        else:
            base = f"objection:custom:{_slug(label)}"
            entry_id, n = base, 2
            while entry_id in taken:
                entry_id, n = f"{base}_{n}", n + 1
            category = "custom"
        taken.add(entry_id)
        entries.append(
            {"entry_id": entry_id, "category": category, "label": label, "trigger": trigger, "guidance": guidance, "source_ref": "demo"}
        )
    return entries


def profile_from(*, company: str, offer: str, knowledge: dict, objections: list[dict]) -> dict:
    return {"company": _clean(company), "offer": _clean(offer), "knowledge": knowledge or {}, "entries": entries_from_objections(objections)}


def overrides_for(profile: dict) -> DemoOverrides:
    entries = [e for e in profile.get("entries") or [] if isinstance(e, dict)]
    company, offer = _clean(profile.get("company")), _clean(profile.get("offer"))
    context = f"{company}: {offer}" if company and offer else (offer or company)
    return DemoOverrides(
        product_context=context,
        knowledge=profile.get("knowledge") if isinstance(profile.get("knowledge"), dict) else {},
        snapshot={"sales_motion_key": "demo", "playbook_id": None, "version_id": None, "steps": [], "entries": entries},
        custom={e["entry_id"]: {"label": e["label"], "trigger": e["trigger"]} for e in entries if e.get("category") == "custom"},
    )


def _forget(buyer_id: str) -> None:
    with _lock:
        _cache.pop(buyer_id, None)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _run(build):
    try:
        return build().execute().data or []
    except Exception as exc:
        logger.warning("demo buyers: query failed", exc_info=True)
        raise DemoProfileError("No se pudieron leer los compradores demo: ¿está aplicada la migración 092?") from exc


def public(row: dict) -> dict:
    """A buyer as the API returns it: no profile (it is only for live help)."""
    return {
        "id": row.get("id"), "name": row.get("name"), "prospect": row.get("prospect"), "active": bool(row.get("active")),
        "scenario": row.get("scenario"), "created_at": row.get("created_at"),
    }


def create(supabase: Any, *, company_id: str, user_id: str, name: str, prospect: str, profile: dict, scenario: dict) -> dict:
    row = {"company_id": company_id, "created_by": user_id, "name": (_clean(name) or "Demo")[:120],
           "prospect": _clean(prospect)[:200] or None, "profile": profile, "scenario": scenario, "active": True}
    return _run(lambda: supabase.table(TABLE).insert(row))[0]


def list_for(supabase: Any, company_id: str, *, only_active: bool = False) -> list[dict]:
    def build():
        query = supabase.table(TABLE).select(COLUMNS).eq("company_id", company_id)
        if only_active:
            query = query.eq("active", True)
        return query.order("created_at", desc=True).limit(50)

    return _run(build)


def get(supabase: Any, company_id: str, buyer_id: str) -> Optional[dict]:
    rows = _run(lambda: supabase.table(TABLE).select(COLUMNS).eq("company_id", company_id).eq("id", buyer_id).limit(1))
    return rows[0] if rows else None


def update(supabase: Any, company_id: str, buyer_id: str, patch: dict) -> Optional[dict]:
    """Switches a buyer on or off (`active`) or replaces its scenario (`scenario`: what the buyer knows)."""
    rows = _run(lambda: supabase.table(TABLE).update({**patch, "updated_at": _now()})
                .eq("company_id", company_id).eq("id", buyer_id))
    _forget(buyer_id)
    return rows[0] if rows else None


def set_active(supabase: Any, company_id: str, buyer_id: str, active: bool) -> Optional[dict]:
    return update(supabase, company_id, buyer_id, {"active": active})


def delete(supabase: Any, company_id: str, buyer_id: str) -> bool:
    rows = _run(lambda: supabase.table(TABLE).delete().eq("company_id", company_id).eq("id", buyer_id))
    _forget(buyer_id)
    return bool(rows)


def for_call(supabase: Any, company_id: Optional[str], buyer_id: Optional[str]) -> Optional[DemoOverrides]:
    """What live help answers with when the rep picked this buyer for the call: None without a pick, for another
    company's buyer, one switched off, or with the flag off. Blocking: run it in a thread. Kept for a few seconds (live
    help asks on every pause). A failed read is no buyer, never an error in the middle of a call."""
    if not buyer_id or not company_id:
        return None
    now = time.monotonic()
    with _lock:
        hit = _cache.get(buyer_id)
    if hit and now - hit[0] < CACHE_SECONDS:
        return hit[1]
    found: Optional[DemoOverrides] = None
    try:
        rows = supabase.table(TABLE).select("company_id,profile,active").eq("id", buyer_id).limit(1).execute().data or []
        row = rows[0] if rows else None
        if row and row.get("active") and str(row["company_id"]) == str(company_id) and is_enabled(supabase, str(company_id), FLAG):
            found = overrides_for(row["profile"])
    except Exception:
        logger.warning("demo buyer: read failed", exc_info=True)
        return None
    with _lock:
        _cache[buyer_id] = (now, found)
    return found
