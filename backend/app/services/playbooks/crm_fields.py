"""«Campos»: the CRM fields a call type reads (migration 091).

The manager picks up to MAX_FIELDS fields of the contact, its company or its deal for each call type. Before and during a
live call the brain gets their current values for the call's contact: context a card can cite ("crm") and that the
type's criteria («Cómo trabajamos») can refer to by the field's name. Not versioned (a change applies to the next call),
like «Cómo trabajamos».

  fields  [{object: "contacts" | "companies" | "deals", name, label}]   label: the field's name in the CRM when it was
          picked, so the criteria editor can name it without reading the CRM's schema

Values are read from the company's connected HubSpot (else Pipedrive), with an option's label instead of its stored
value. A deal field is read only when the contact has exactly one deal: with several, which one the call is about is not
known, and a guess would put another deal's values in front of the brain. Every read is best effort: a failure, a
missing migration or a CRM without the field gives fewer values, never an error in a call.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Callable, Optional, Protocol

logger = logging.getLogger(__name__)

MAX_FIELDS = 8
OBJECTS = ("contacts", "companies", "deals")
MAX_VALUE = 300
_MISSING_MARKERS = ("does not exist", "could not find", "pgrst204", "42703")


class FieldsUnavailable(Exception):
    """Migration 091 is not applied: the `crm_fields` column is not there."""

    code = "not_activated"


def normalize(raw: Any) -> list[dict]:
    """[{object, name, label}], at most MAX_FIELDS, no repeats, unknown objects and blank names dropped."""
    out: list[dict] = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        obj = str(item.get("object") or "").strip()
        name = str(item.get("name") or "").strip()[:100]
        if obj not in OBJECTS or not name or any(f["object"] == obj and f["name"] == name for f in out):
            continue
        label = " ".join(str(item.get("label") or "").split())[:100] or name
        out.append({"object": obj, "name": name, "label": label})
        if len(out) == MAX_FIELDS:
            break
    return out


def _is_missing_column(exc: Exception) -> bool:
    text = str(exc).lower()
    return "crm_fields" in text and any(marker in text for marker in _MISSING_MARKERS)


class FieldsStore(Protocol):
    def get(self, company_id: str, key: str) -> list[dict]:
        """The type's fields, [] when none are chosen."""

    def set(self, company_id: str, key: str, fields: list[dict]) -> None:
        """Stores them; creates the type's playbook row when it has none."""


class InMemoryFieldsStore:
    """TEST FAKE."""

    def __init__(self) -> None:
        self.rows: dict[tuple[str, str], list[dict]] = {}

    def get(self, company_id, key):
        return list(self.rows.get((company_id, key)) or [])

    def set(self, company_id, key, fields):
        self.rows[(company_id, key)] = list(fields)


class SqlFieldsStore:
    """Production: the `playbooks` row of the type, through the Supabase table API with the service role."""

    def __init__(self, supabase: Any) -> None:
        self.supabase = supabase

    def _run(self, build: Callable[[Any], Any]) -> list[dict]:
        try:
            result = build(self.supabase).execute()
        except Exception as exc:
            if _is_missing_column(exc):
                raise FieldsUnavailable() from exc
            raise
        return list(getattr(result, "data", None) or [])

    def get(self, company_id, key):
        rows = self._run(lambda db: db.table("playbooks").select("crm_fields").eq("company_id", company_id)
                         .eq("sales_motion_key", key).limit(1))
        return normalize(rows[0].get("crm_fields")) if rows else []

    def set(self, company_id, key, fields):
        # The column first: before migration 091 nothing is created for a type that had no playbook row.
        self._run(lambda db: db.table("playbooks").select("crm_fields").eq("company_id", company_id).limit(1))
        self.supabase.rpc("playbook_set_meta", {"p_company": company_id, "p_motion": key, "p_meta": {}}).execute()
        self._run(lambda db: db.table("playbooks").update({"crm_fields": fields or None}).eq("company_id", company_id)
                  .eq("sales_motion_key", key))


_current: Optional[FieldsStore] = None


def set_fields_store(store: Optional[FieldsStore]) -> None:
    """Tests install their own store; None goes back to the SQL one."""
    global _current
    _current = store


def get_fields_store(supabase: Any) -> FieldsStore:
    return _current if _current is not None else SqlFieldsStore(supabase)


def read_for_brain(supabase: Any, company_id: str, key: Optional[str]) -> list[dict]:
    """The type's fields for a live reading: [] when it has none, the migration is not applied or the read fails."""
    if not key:
        return []
    try:
        return get_fields_store(supabase).get(company_id, key)
    except FieldsUnavailable:
        return []
    except Exception:
        logger.warning("live help: reading the type's CRM fields failed", extra={"company_id": company_id}, exc_info=True)
        return []


# ---------- the values for one contact ----------


def _shown(value: Any, options: list[dict]) -> str:
    """What a person reads: an option's label instead of its stored value; a multi-select's labels joined."""
    if value is None or value == "" or value == []:
        return ""
    by_value = {str(o.get("value")): str(o.get("label") or o.get("value")) for o in options or [] if isinstance(o, dict)}
    if isinstance(value, list):
        parts = [by_value.get(str(v), str(v)) for v in value if v not in (None, "")]
    elif by_value and ";" in str(value):  # HubSpot multi-select: "a;b"
        parts = [by_value.get(v, v) for v in str(value).split(";") if v]
    elif isinstance(value, dict):  # Pipedrive money/address objects
        parts = [str(value.get("value") or value.get("formatted_address") or "")]
    else:
        parts = [by_value.get(str(value), str(value))]
    text = ", ".join(p for p in (" ".join(str(x).split()) for x in parts) if p)
    return text if len(text) <= MAX_VALUE else text[: MAX_VALUE - 1].rstrip() + "…"


def values_from(fields: list[dict], records: dict[str, dict], specs: dict[str, dict[str, dict]]) -> list[dict]:
    """[{object, name, label, value}] in the type's order, only the fields with a value. Pure."""
    out = []
    for f in fields:
        spec = (specs.get(f["object"]) or {}).get(f["name"]) or {}
        value = _shown((records.get(f["object"]) or {}).get(f["name"]), spec.get("options") or [])
        if value:
            out.append({"object": f["object"], "name": f["name"], "label": str(spec.get("label") or f["name"]), "value": value})
    return out


async def _hubspot(provider: Any, contact_id: str, fields: list[dict]) -> tuple[dict, dict]:
    client = provider._client
    schema = provider._schema_service()
    names = {o: [f["name"] for f in fields if f["object"] == o] for o in OBJECTS}
    records: dict[str, dict] = {}
    contact = await client.get(f"/crm/v3/objects/contacts/{contact_id}", params={
        "properties": ",".join(names["contacts"] or ["firstname"]), "associations": "companies,deals"})
    records["contacts"] = (contact or {}).get("properties") or {}
    assoc = (contact or {}).get("associations") or {}
    ids = {o: [a.get("id") for a in ((assoc.get(o) or {}).get("results") or []) if a.get("id")] for o in ("companies", "deals")}

    async def one(obj: str, oid: str) -> dict:
        got = await client.get(f"/crm/v3/objects/{obj}/{oid}", params={"properties": ",".join(names[obj])})
        return (got or {}).get("properties") or {}

    reads = []
    if names["companies"] and ids["companies"]:
        reads.append(("companies", one("companies", ids["companies"][0])))
    if names["deals"] and len(set(ids["deals"])) == 1:
        reads.append(("deals", one("deals", ids["deals"][0])))
    for (obj, _), got in zip(reads, await asyncio.gather(*(r for _, r in reads), return_exceptions=True)):
        records[obj] = got if isinstance(got, dict) else {}
    specs = {}
    for obj in OBJECTS:
        if names[obj]:
            try:
                specs[obj] = {s["name"]: s for s in await schema.get_curated_field_specs(obj, names[obj])}
            except Exception:
                specs[obj] = {}
    return records, specs


async def _pipedrive(provider: Any, person_id: str, fields: list[dict]) -> tuple[dict, dict]:
    from app.services.pipedrive.schema import flatten_record

    search = provider._search()
    schema = provider._schema()
    names = {o: [f["name"] for f in fields if f["object"] == o] for o in OBJECTS}
    person = flatten_record(await search.get_person(person_id))
    records: dict[str, dict] = {"contacts": person}
    org = person.get("org_id")
    org_id = org.get("value") if isinstance(org, dict) else org
    if names["companies"] and org_id:
        records["companies"] = flatten_record(await search.get_organization(str(org_id)))
    if names["deals"]:
        deals = await search.deals_for_person(person_id, limit=2)
        if len(deals) == 1:
            records["deals"] = flatten_record(deals[0])
    specs = {}
    for obj in OBJECTS:
        if names[obj]:
            try:
                specs[obj] = {s["name"]: s for s in await schema.get_curated_field_specs(names[obj], obj)}
            except Exception:
                specs[obj] = {}
    return records, specs


async def read_values(supabase: Any, company_id: str, contact_id: str, fields: list[dict]) -> list[dict]:
    """The current values of `fields` for one CRM contact of the company. [] when there is nothing to read; a failed
    read raises, so a caller that keeps the result never keeps a failure."""
    if not fields or not contact_id:
        return []
    from app.services.crm_providers import build_crm_provider
    from app.services.playbooks.routing import crm_connection

    connection = await asyncio.to_thread(crm_connection, supabase, company_id)
    if not connection:
        return []
    provider = build_crm_provider(supabase, connection)
    kind = str(connection.get("provider") or "").lower()
    if kind == "hubspot":
        records, specs = await _hubspot(provider, contact_id, fields)
    elif kind == "pipedrive":
        records, specs = await _pipedrive(provider, contact_id, fields)
    else:
        return []
    return values_from(fields, records, specs)


def brain_block(values: list[dict]) -> str:
    """The block the brain reads. Its header is a source block of the card (live_card.SOURCE_BLOCKS)."""
    if not values:
        return ""
    return (CRM_HEADER + "\n" + "\n".join(f"- {v['label']}: {v['value']}" for v in values))


CRM_HEADER = ("CRM FIELDS OF THIS CONTACT (their current values in the company's CRM, read before the call; source id "
              "\"crm\"; the company's criteria may name them):")
