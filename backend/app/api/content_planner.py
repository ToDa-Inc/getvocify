"""The team's short-form content board at getvocify.com/contenido: what to record, what is recorded, what is out.

Each card is its own JSON file in a private bucket, read and written only through here, behind one code the team
shares (only its SHA-256 lives in the code). A save writes only its own card and never reads the board first, so
two saves at the same moment (two people, or two API processes) can never drop each other's cards.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, status
from pydantic import BaseModel, Field
from supabase import Client

from app.deps import get_supabase

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/content-planner", tags=["content-planner"])

BUCKET = "content-planner"
CARDS_DIR = "cards"
CODE_SHA256 = "979bec6343451879225f090964309d0f3b7360c340d8464b4f992f8907e59382"


class Card(BaseModel):
    id: str = Field(..., min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    status: Literal["ideas", "por-grabar", "grabado", "editando", "publicado"]
    position: float = 0
    title: str = Field("", max_length=300)
    duration: str = Field("", max_length=40)
    hook: str = Field("", max_length=4000)
    body: str = Field("", max_length=12000)
    close: str = Field("", max_length=4000)
    tags: list[Annotated[str, Field(max_length=40)]] = Field(default_factory=list, max_length=12)
    premise: str = Field("", max_length=8000)
    trigger: str = Field("", max_length=8000)
    editing: str = Field("", max_length=8000)
    application: str = Field("", max_length=8000)
    sources: str = Field("", max_length=8000)
    notes: str = Field("", max_length=12000)
    updated_at: str = Field("", max_length=40)


def require_code(x_planner_code: str = Header("", alias="X-Planner-Code")) -> None:
    given = hashlib.sha256(x_planner_code.encode("utf-8")).hexdigest()
    if not hmac.compare_digest(given, CODE_SHA256):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Wrong code")


def _card_path(card_id: str) -> str:
    return f"{CARDS_DIR}/{card_id}.json"


async def _read(supabase: Client) -> list[dict]:
    bucket = supabase.storage.from_(BUCKET)
    try:
        files = await asyncio.to_thread(bucket.list, CARDS_DIR, {"limit": 1000})
        names = [f["name"] for f in files if f.get("name", "").endswith(".json")]
    except Exception as exc:
        logger.exception("Content board not read")
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Board not available") from exc

    async def one(name: str) -> dict | None:
        # A card deleted between the listing and this read is simply not on the board.
        try:
            return json.loads(await asyncio.to_thread(bucket.download, f"{CARDS_DIR}/{name}"))
        except Exception:
            logger.warning("Content card %s not read", name)
            return None

    return [c for c in await asyncio.gather(*(one(n) for n in names)) if c]


@router.get("", dependencies=[Depends(require_code)])
async def get_board(supabase: Client = Depends(get_supabase)) -> dict:
    return {"cards": await _read(supabase)}


@router.put("/cards/{card_id}", dependencies=[Depends(require_code)])
async def save_card(card_id: str, card: Card, supabase: Client = Depends(get_supabase)) -> Card:
    if card.id != card_id:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Card id does not match the path")
    await asyncio.to_thread(
        supabase.storage.from_(BUCKET).upload,
        path=_card_path(card_id),
        file=json.dumps(card.model_dump(), ensure_ascii=False).encode("utf-8"),
        file_options={"content-type": "application/json", "upsert": "true", "cache-control": "no-cache"},
    )
    return card


@router.delete("/cards/{card_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=[Depends(require_code)])
async def delete_card(card_id: str, supabase: Client = Depends(get_supabase)) -> None:
    await asyncio.to_thread(supabase.storage.from_(BUCKET).remove, [_card_path(card_id)])
