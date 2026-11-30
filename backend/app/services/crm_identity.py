"""Who a call was with, as the CRM says it.

A call linked to a CRM contact is named after that contact and its company: the CRM spells them right,
the transcript is a model's reading of what it heard.
"""

from __future__ import annotations

import asyncio
import logging
import unicodedata
from typing import Any, Optional

from supabase import Client

logger = logging.getLogger(__name__)

# The memo is not ready until this returns, so a slow CRM must not hold it.
TIMEOUT_S = 4.0

# extraction key -> key in the CRM contact context
FIELDS = {"contactName": "contactName", "companyName": "companyName", "contactEmail": "contactEmail"}


async def _connection(supabase: Client, user_id: str) -> Optional[dict[str, Any]]:
    """The CRM the memo is written to; None when it cannot be told (the HubSpot read is tried then, as before)."""
    try:
        from app.services.memo_crm import get_memo_crm_or_none_with_hubspot_refresh

        _provider, conn = await get_memo_crm_or_none_with_hubspot_refresh(supabase, user_id)
        return conn
    except Exception:
        return None


async def _pipedrive_context(conn: dict[str, Any], person_id: str) -> dict[str, Any]:
    """The person's name, organization and email as Pipedrive has them."""
    from app.services.extraction_context import pipedrive_client
    from app.services.pipedrive.page_context import contact_from_person
    from app.services.pipedrive.search import PipedriveSearchService

    client = pipedrive_client(conn)
    if client is None:
        return {}
    search = PipedriveSearchService(client)
    contact = contact_from_person(await search.get_person(person_id) or {})
    if not contact:
        return {}
    company = contact.get("company_name")
    if not company and contact.get("company_id"):
        company = (await search.get_organization(str(contact["company_id"])) or {}).get("name")
    return {"contactName": contact.get("name"), "companyName": company, "contactEmail": contact.get("email")}


async def crm_identity(supabase: Client, user_id: str, contact_id: Optional[str]) -> dict[str, str]:
    """The contact's name, company and email from the CRM (HubSpot or Pipedrive), only those it has; {} with no
    contact or no answer."""
    if not contact_id:
        return {}
    try:
        conn = await _connection(supabase, user_id)
        if conn and str(conn.get("provider") or "").lower() == "pipedrive":
            context = await asyncio.wait_for(_pipedrive_context(conn, str(contact_id)), TIMEOUT_S)
        else:
            from app.api.crm import get_contact_context_for_extension

            context = await asyncio.wait_for(
                get_contact_context_for_extension(str(contact_id), supabase, user_id), TIMEOUT_S
            )
    except Exception as exc:
        logger.warning("CRM identity for contact %s unavailable: %s", contact_id, exc)
        return {}
    return {
        key: value.strip()
        for key, source in FIELDS.items()
        if isinstance(value := (context or {}).get(source), str) and value.strip()
    }


def with_crm_identity(extraction: dict[str, Any], identity: dict[str, str]) -> dict[str, Any]:
    """The extraction with the CRM's name, company and email over what was read from the transcript."""
    return {**extraction, **identity}


def _fold(value: Any) -> str:
    text = unicodedata.normalize("NFKD", str(value or ""))
    return " ".join("".join(ch for ch in text if not unicodedata.combining(ch)).lower().split())


def without_rep_as_contact(extraction: dict[str, Any], rep_name: Optional[str]) -> dict[str, Any]:
    """The salesperson is never the call's contact: a contact read as the rep's own name (a prospect who shares the
    rep's first name came out with the rep's surname, 2026-11-30; 6 Movertis calls in two weeks) is left empty, and so
    are the name fields mirrored from it and a decision maker of that name. The CRM's own name, applied after, wins."""
    rep = _fold(rep_name)
    if not rep or _fold(extraction.get("contactName")) != rep:
        out = dict(extraction)
    else:
        out = {**extraction, "contactName": None}
        props = out.get("contact_properties")
        if isinstance(props, dict):
            parts = set(rep.split())
            out["contact_properties"] = {
                k: (None if k in ("firstname", "lastname", "first_name", "last_name") and _fold(v) in parts | {rep} else v)
                for k, v in props.items()
            }
    if rep and isinstance(out.get("decisionMakers"), list):
        out["decisionMakers"] = [d for d in out["decisionMakers"] if _fold(d) != rep]
    return out
