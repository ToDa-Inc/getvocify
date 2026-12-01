"""Demo buyer for sales demos (owner/admin of a company with DEMO_BUYER_ENABLED): a scenario per prospect and free replies."""

from __future__ import annotations

from typing import Annotated, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from app.deps import get_membership, get_supabase, require_company_role
from app.services import demo_buyer, demo_profile
from app.services.company import Membership
from app.services.feature_flags import is_enabled

router = APIRouter(prefix="/api/v1/demo", tags=["demo"])

Language = Literal["es", "en"]
DEMO_FLAG = "DEMO_BUYER_ENABLED"


def require_demo_buyer(
    membership: Membership = Depends(require_company_role("owner", "admin")),
    supabase=Depends(get_supabase),
) -> Membership:
    # Off means the route does not exist for this company: same body as an unknown path.
    if not is_enabled(supabase, membership.company_id, DEMO_FLAG):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not Found")
    return membership


class ScenarioRequest(BaseModel):
    offer: str = Field(..., min_length=3, max_length=600)
    niche: str = Field(..., min_length=2, max_length=200)
    company: str | None = Field(default=None, max_length=120)
    prospect_name: str | None = Field(default=None, max_length=80)
    # The company being demoed, as read from its website: live help answers as it.
    seller_company: str | None = Field(default=None, max_length=120)
    knowledge: dict | None = None
    facts: list[str] = Field(default_factory=list, max_length=12)
    language: Language = "es"
    voice: str | None = Field(default=None, max_length=40)


class Turn(BaseModel):
    role: Literal["buyer", "seller"]
    text: str = Field(..., max_length=1200)


class Persona(BaseModel):
    name: str = Field(..., max_length=120)
    gender: Literal["male", "female"] = "female"
    role: str = Field(..., max_length=160)
    company: str = Field(..., max_length=160)
    background: str = Field(..., max_length=600)


class ReplyRequest(BaseModel):
    persona: Persona
    language: Language = "es"
    voice: str = Field(default=demo_buyer.VOICES["female"], max_length=40)
    history: list[Turn] = Field(default_factory=list, max_length=40)
    seller_text: str = Field(..., min_length=1, max_length=1200)


class AnalyzeUrlRequest(BaseModel):
    url: str = Field(..., min_length=4, max_length=500)


def _upstream_failure(exc: demo_buyer.DemoBuyerError) -> HTTPException:
    return HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc))


def _unavailable(exc: demo_profile.DemoProfileError) -> HTTPException:
    return HTTPException(status_code=status.HTTP_409_CONFLICT, detail={"code": "not_activated", "message": str(exc)})


def _without_audio(scenario: dict) -> dict:
    """The scenario as stored: the lines without their audio (megabytes; the page keeps the audio it just made)."""
    def clip(c: dict) -> dict:
        return {k: v for k, v in c.items() if k != "audio_b64"}

    return {**{k: v for k, v in scenario.items() if k not in ("opening", "objections")},
            "opening": clip(scenario["opening"]), "objections": [clip(o) for o in scenario["objections"]]}


@router.post("/scenario")
async def create_scenario(
    body: ScenarioRequest,
    membership: Membership = Depends(require_demo_buyer),
    supabase=Depends(get_supabase),
):
    """A new demo buyer, switched on: the scenario to play (with its audio) and `buyer` (what the list shows). The
    rep then picks it for a call in the island; until then no call answers as it."""
    try:
        scenario = await demo_buyer.build_scenario(body.model_dump())
    except demo_buyer.DemoBuyerError as exc:
        raise _upstream_failure(exc) from exc
    profile = scenario.pop("profile")
    persona = scenario["persona"]
    try:
        row = await run_in_threadpool(
            lambda: demo_profile.create(
                supabase, company_id=membership.company_id, user_id=membership.user_id,
                name=body.seller_company or profile.get("company") or body.offer[:60],
                prospect=f"{persona['name']} · {persona['company']}", profile=profile, scenario=_without_audio(scenario),
            )
        )
    except demo_profile.DemoProfileError as exc:
        raise _unavailable(exc) from exc
    return {**scenario, "buyer": demo_profile.public(row)}


class BuyerPatch(BaseModel):
    active: Optional[bool] = None
    # What the buyer knows about their own work, told only when asked (the live voice's brief): one line each.
    brief: Optional[list[Annotated[str, Field(max_length=400)]]] = Field(default=None, max_length=12)


@router.get("/buyers")
async def list_buyers(
    active: bool = False,
    membership: Membership = Depends(get_membership),
    supabase=Depends(get_supabase),
):
    """The company's demo buyers, newest first; `active=true`: only the switched-on ones (the island's call menu, for
    any member). Empty for a company without DEMO_BUYER_ENABLED."""
    if not await run_in_threadpool(is_enabled, supabase, membership.company_id, DEMO_FLAG):
        return {"buyers": []}
    if not active and membership.role not in ("owner", "admin"):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Forbidden")
    try:
        rows = await run_in_threadpool(demo_profile.list_for, supabase, membership.company_id, only_active=active)
    except demo_profile.DemoProfileError as exc:
        raise _unavailable(exc) from exc
    return {"buyers": [demo_profile.public(r) for r in rows]}


@router.patch("/buyers/{buyer_id}")
async def patch_buyer(
    buyer_id: str,
    body: BuyerPatch,
    membership: Membership = Depends(require_demo_buyer),
    supabase=Depends(get_supabase),
):
    """Switches a buyer on (offered in the island's call menu) or off (never offered; a call that picked it goes back
    to the company's own live help within seconds), or edits what it knows (`brief`)."""
    patch: dict = {}
    if body.active is not None:
        patch["active"] = body.active
    try:
        if body.brief is not None:
            current = await run_in_threadpool(demo_profile.get, supabase, membership.company_id, buyer_id)
            if not current:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not Found")
            patch["scenario"] = {**(current.get("scenario") or {}), "brief": [b.strip() for b in body.brief if b.strip()]}
        row = await run_in_threadpool(demo_profile.update, supabase, membership.company_id, buyer_id, patch) if patch else \
            await run_in_threadpool(demo_profile.get, supabase, membership.company_id, buyer_id)
    except demo_profile.DemoProfileError as exc:
        raise _unavailable(exc) from exc
    if not row:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not Found")
    return {"buyer": demo_profile.public(row)}


@router.post("/buyers/{buyer_id}/live")
async def live_voice(
    buyer_id: str,
    membership: Membership = Depends(require_demo_buyer),
    supabase=Depends(get_supabase),
):
    """A short-lived token for this buyer's live voice (Gemini Live): the page connects with it and the buyer listens
    and answers out loud, with the prompt locked into the token."""
    try:
        row = await run_in_threadpool(demo_profile.get, supabase, membership.company_id, buyer_id)
    except demo_profile.DemoProfileError as exc:
        raise _unavailable(exc) from exc
    if not row or not row.get("scenario"):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not Found")
    try:
        return await run_in_threadpool(demo_buyer.live_token, row["scenario"], row.get("name") or "")
    except demo_buyer.DemoBuyerError as exc:
        raise _upstream_failure(exc) from exc


@router.delete("/buyers/{buyer_id}")
async def delete_buyer(
    buyer_id: str,
    membership: Membership = Depends(require_demo_buyer),
    supabase=Depends(get_supabase),
):
    try:
        gone = await run_in_threadpool(demo_profile.delete, supabase, membership.company_id, buyer_id)
    except demo_profile.DemoProfileError as exc:
        raise _unavailable(exc) from exc
    if not gone:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not Found")
    return {"ok": True}


@router.post("/reply")
async def create_reply(
    body: ReplyRequest,
    _membership: Membership = Depends(require_demo_buyer),
):
    try:
        return await demo_buyer.buyer_reply(
            body.persona.model_dump(),
            body.language,
            body.voice,
            [t.model_dump() for t in body.history],
            body.seller_text,
        )
    except demo_buyer.DemoBuyerError as exc:
        raise _upstream_failure(exc) from exc


@router.post("/analyze-url")
async def analyze_url(
    body: AnalyzeUrlRequest,
    _membership: Membership = Depends(require_demo_buyer),
):
    try:
        return await demo_buyer.analyze_url(body.url)
    except demo_buyer.DemoBuyerError as exc:
        raise _upstream_failure(exc) from exc
