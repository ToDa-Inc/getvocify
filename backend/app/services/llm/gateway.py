"""Vercel AI Gateway: where a model request goes when OpenRouter refuses it for lack of credit (402).

The Gateway is OpenAI-compatible and names the same models the same way (deepseek/deepseek-v4.1-flash,
google/gemini-3.1-flash-lite, ...); it accepts OpenRouter's "reasoning" and "usage" and ignores what it does not know.
Only OpenRouter's "provider" routing is dropped. Another account with its own balance: a prepaid OpenRouter balance that
runs out no longer stops notes, live help or the demo buyer (checked 2026-12-09). Live transcription has had its own
backup there since before (openrouter_stt, LIVE_STT_STREAM_BACKUP).
"""

from __future__ import annotations

from typing import Any, Optional

from app.config import settings

GATEWAY_URL = "https://ai-gateway.vercel.sh/v1/chat/completions"
PROVIDER_NAME = "ai_gateway"
CREDIT_REFUSED = 402


def gateway_key() -> Optional[str]:
    key = (settings.AI_GATEWAY_API_KEY or "").strip()
    return key or None


def gateway_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """The same request for the Gateway: everything but OpenRouter's provider routing."""
    return {k: v for k, v in payload.items() if k != "provider"}


def gateway_headers(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
