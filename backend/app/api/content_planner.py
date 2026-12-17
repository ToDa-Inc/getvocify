"""The team's short-form content board at getvocify.com/contenido: what to record, what is recorded, what is out.

The whole board is one JSON file in a private bucket, read and written only through here, behind one code the
team shares (only its SHA-256 lives in the code). The page saves one card at a time, so two people editing
different cards never overwrite each other.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
from typing import Literal

from fastapi import APIRouter, Depends, Header, HTTPException, status
from pydantic import BaseModel, Field
from supabase import Client

from app.deps import get_supabase

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/content-planner", tags=["content-planner"])

BUCKET = "content-planner"
BOARD_PATH = "board.json"
CODE_SHA256 = "3fb7f56c47c79d3bb496a203ef30743194ff77f58987906fc8dfef3761afe46d"
MAX_CARDS = 500

# One process serves the API, so this lock keeps two saves from reading the same board and losing one card.
_board_lock = asyncio.Lock()


class Card(BaseModel):
    id: str = Field(..., min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    status: Literal["ideas", "por-grabar", "grabado", "editando", "publicado"]
    position: float = 0
    title: str = Field("", max_length=300)
    duration: str = Field("", max_length=40)
    hook: str = Field("", max_length=4000)
    body: str = Field("", max_length=12000)
    close: str = Field("", max_length=4000)
    notes: str = Field("", max_length=12000)
    updated_at: str = Field("", max_length=40)


def require_code(x_planner_code: str = Header("", alias="X-Planner-Code")) -> None:
    given = hashlib.sha256(x_planner_code.encode("utf-8")).hexdigest()
    if not hmac.compare_digest(given, CODE_SHA256):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Wrong code")


def _is_missing(exc: Exception) -> bool:
    return str(getattr(exc, "status", "")) == "404" or getattr(exc, "code", "") in ("not_found", "NoSuchKey")


async def _read(supabase: Client) -> list[dict]:
    try:
        raw = await asyncio.to_thread(supabase.storage.from_(BUCKET).download, BOARD_PATH)
    except Exception as exc:
        if _is_missing(exc):
            return []
        logger.exception("Content board not read")
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Board not available") from exc
    return json.loads(raw).get("cards", [])


async def _write(supabase: Client, cards: list[dict]) -> None:
    await asyncio.to_thread(
        supabase.storage.from_(BUCKET).upload,
        path=BOARD_PATH,
        file=json.dumps({"cards": cards}, ensure_ascii=False).encode("utf-8"),
        file_options={"content-type": "application/json", "upsert": "true", "cache-control": "no-cache"},
    )


@router.get("", dependencies=[Depends(require_code)])
async def get_board(supabase: Client = Depends(get_supabase)) -> dict:
    return {"cards": await _read(supabase)}


@router.put("/cards/{card_id}", dependencies=[Depends(require_code)])
async def save_card(card_id: str, card: Card, supabase: Client = Depends(get_supabase)) -> Card:
    if card.id != card_id:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Card id does not match the path")
    async with _board_lock:
        cards = [c for c in await _read(supabase) if c.get("id") != card_id]
        if len(cards) >= MAX_CARDS:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Board is full")
        cards.append(card.model_dump())
        await _write(supabase, cards)
    return card


@router.delete("/cards/{card_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=[Depends(require_code)])
async def delete_card(card_id: str, supabase: Client = Depends(get_supabase)) -> None:
    async with _board_lock:
        cards = await _read(supabase)
        kept = [c for c in cards if c.get("id") != card_id]
        if len(kept) != len(cards):
            await _write(supabase, kept)
