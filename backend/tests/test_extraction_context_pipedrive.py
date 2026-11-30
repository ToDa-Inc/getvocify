"""The note knows who the call is with as Pipedrive names them: the call's person is loaded with the deal."""

from __future__ import annotations

import asyncio
import os

os.environ.setdefault("SUPABASE_URL", "https://example.supabase.co")
os.environ.setdefault("SUPABASE_SERVICE_ROLE_KEY", "test-service-role-key")

from app.services import extraction_context as ctx
from app.services.pipedrive import search as pd_search
from app.services.transcript_turns import prospect_name_from_existing

CONN = {"provider": "pipedrive", "metadata": {"api_domain": "https://movertis.pipedrive.com"}, "access_token": "t"}


def test_the_calls_person_is_loaded_with_the_deal(monkeypatch):
    async def get_deal(self, deal_id):
        return {"id": 58512, "title": "Transhermanos", "value": 0}

    async def get_person(self, person_id):
        return {"id": 79496, "name": "Ángel Expósito", "first_name": "Ángel", "last_name": "Expósito"}

    monkeypatch.setattr(pd_search.PipedriveSearchService, "get_deal", get_deal)
    monkeypatch.setattr(pd_search.PipedriveSearchService, "get_person", get_person)
    got = asyncio.run(ctx._pipedrive_existing(CONN, {"matched_deal_id": "58512", "hubspot_contact_id": "79496"}))
    assert got["contacts"] == {"firstname": "Ángel", "lastname": "Expósito"}
    assert got["deals"]["title"] == "Transhermanos"
    assert prospect_name_from_existing(got) == "Ángel Expósito"


def test_a_person_without_a_deal_still_names_the_contact_and_a_failed_read_names_nothing(monkeypatch):
    async def get_person(self, person_id):
        return {"id": 1, "name": "Marta Ruiz"}

    monkeypatch.setattr(pd_search.PipedriveSearchService, "get_person", get_person)
    got = asyncio.run(ctx._pipedrive_existing(CONN, {"hubspot_contact_id": "1"}))
    assert got == {"contacts": {"firstname": "Marta", "lastname": "Ruiz"}}

    async def down(self, person_id):
        raise RuntimeError("Pipedrive is down")

    monkeypatch.setattr(pd_search.PipedriveSearchService, "get_person", down)
    assert asyncio.run(ctx._pipedrive_existing(CONN, {"hubspot_contact_id": "1"})) == {}
    assert asyncio.run(ctx._pipedrive_existing(CONN, {})) == {}
