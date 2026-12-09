"""Stream objection coaching suggestions via OpenRouter."""

from __future__ import annotations

import asyncio
import json
import logging
from contextlib import aclosing
from typing import Any, AsyncIterator, Callable, Optional

import httpx

from app.config import settings
from app.services.copilot.context import SuggestContext
from app.services.copilot.grounding import SuggestGrounding, canonical_source_id, finalize_suggest_result
from app.services.copilot.prompts import LIVE_MODES, MEETING_LINE_MAX, build_user_prompt, system_prompt_for
from app.services.llm.shared import extract_json

logger = logging.getLogger(__name__)

OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
# Live help never reasons: hidden thinking spends the small token budgets before the first word
# (Claude Haiku at "minimal" wrote nothing). Only an effort is sent, never `enabled: false`, so a
# model with mandatory reasoning (gemini-3.5-flash-lite) can still be set to "minimal" by env.
def live_reasoning() -> dict[str, Any]:
    effort = (settings.COPILOT_REASONING_EFFORT or "").strip() or "none"
    return {"reasoning": {"effort": effort}}


def live_provider() -> dict[str, Any]:
    """The provider to try first: the same model can be several times slower elsewhere."""
    name = (settings.COPILOT_PROVIDER or "").strip()
    # "only": with "order", OpenRouter kept routing to a slower provider that held the cached prompt.
    return {"provider": {"only": [name]}} if name else {"provider": {"sort": "latency"}}


def gateway_source(client: httpx.AsyncClient, payload: dict[str, Any]) -> list[tuple[str, Callable[[], AsyncIterator[str]]]]:
    """The AI Gateway as the last source of a live answer (the same model): it answers when the direct provider and
    OpenRouter both failed (OpenRouter's 402: no credit) or are slow. Nothing without its key."""
    from app.services.llm import gateway

    key = gateway.gateway_key()
    if not key:
        return []
    return [("gateway", lambda: _sse_pieces(client, gateway.GATEWAY_URL, gateway.gateway_headers(key), gateway.gateway_payload(payload)))]


def live_direct() -> Optional[tuple[str, str, str]]:
    """(url, key, model) of the direct provider for live help, when one is configured."""
    url, key, model = (
        (settings.COPILOT_DIRECT_URL or "").strip(),
        (settings.COPILOT_DIRECT_API_KEY or "").strip(),
        (settings.COPILOT_DIRECT_MODEL or "").strip(),
    )
    return (url, key, model) if url and key and model else None


async def _sse_pieces(client: httpx.AsyncClient, url: str, headers: dict, payload: dict) -> AsyncIterator[str]:
    """The text an OpenAI-compatible stream writes; an HTTP error raises."""
    async with client.stream("POST", url, headers=headers, json=payload) as resp:
        if resp.status_code >= 400:
            body = await resp.aread()
            raise RuntimeError(f"HTTP {resp.status_code}: {body[:200].decode(errors='ignore')}")
        async for line in resp.aiter_lines():
            if not line.startswith("data: "):
                continue
            data = line[6:].strip()
            if data == "[DONE]":
                break
            try:
                choices = json.loads(data).get("choices") or []
            except json.JSONDecodeError:
                continue
            delta = (choices[0].get("delta") or {}).get("content") if choices else None
            if delta:
                yield delta


async def first_writer(
    sources: list[tuple[str, Callable[[], AsyncIterator[str]]]], hedge_s: float,
) -> AsyncIterator[tuple[str, str]]:
    """(source, text) from whichever source writes first. The next source starts when none has written
    within hedge_s, or as soon as one fails; the slower ones are cancelled. All failing raises."""
    waiting = list(sources)
    running: dict[asyncio.Future, tuple[str, AsyncIterator[str]]] = {}
    errors: list[str] = []

    def start_next() -> None:
        name, start = waiting.pop(0)
        stream = start()
        running[asyncio.ensure_future(stream.__anext__())] = (name, stream)

    start_next()
    while running:
        done, _ = await asyncio.wait(running, timeout=hedge_s if waiting else None, return_when=asyncio.FIRST_COMPLETED)
        if not done:
            logger.warning("Live help: no word in %.1f s, starting the backup", hedge_s)
            start_next()
            continue
        for task in done:
            name, stream = running.pop(task)
            try:
                text = task.result()
            except StopAsyncIteration:
                errors.append(f"{name}: wrote nothing")
                continue
            except Exception as e:
                errors.append(f"{name}: {e}")
                continue
            for other in running:
                other.cancel()
            await asyncio.gather(*running, return_exceptions=True)
            for _, other_stream in running.values():
                await other_stream.aclose()
            running.clear()
            try:
                yield name, text
                async for text in stream:
                    yield name, text
            finally:
                await stream.aclose()
            return
        if waiting:
            logger.warning("Live help source failed (%s), starting the backup", errors[-1])
            start_next()
    raise RuntimeError("; ".join(errors) or "no source wrote")


def temperature_for(call_mode: str) -> float:
    """Live help is low: the same moment gets the same kind of line."""
    return 0.1 if call_mode in LIVE_MODES else 0.35


def _resolve_model(explicit: Optional[str] = None) -> str:
    return (
        (explicit or "").strip()
        or (settings.COPILOT_MODEL or "").strip()
        or "deepseek/deepseek-v4.1-flash"
    )


def _empty_suggestion(message: str = "") -> dict[str, Any]:
    return {
        "is_objection": False,
        "objection_type": "none",
        "urgency": "low",
        "say_this": message or "Stay with them — ask one clarifying question about their current process.",
        "why_it_works": "Keeps momentum without forcing an objection frame.",
        "next_question": "What does your process look like today when this comes up?",
        "dont_say": "Don't pitch harder if they haven't objected yet.",
    }


async def stream_objection_suggestion(
    *,
    transcript_window: str,
    latest_turn: str,
    product_context: Optional[str] = None,
    language: str = "auto",
    call_mode: str = "speakerphone",
    speaker_role: str = "unknown",
    model: Optional[str] = None,
    grounding: Optional[SuggestGrounding] = None,
    context: Optional[SuggestContext] = None,
    company_knowledge: Optional[dict[str, Any]] = None,
    contact_history: Optional[str] = None,
    objection_type: Optional[str] = None,
    entry: Optional[dict[str, Any]] = None,
    filler: Optional[str] = None,
    previous_answers: Optional[list[str]] = None,
    today: Optional[str] = None,
) -> AsyncIterator[dict[str, Any]]:
    del context  # threaded for grounding/session wiring; prompts unchanged without CRM load
    """
    Yields dict events:
      {"type": "token", "text": "..."}
      {"type": "result", "suggestion": {...}, "model": "...", "latency_ms": int}
      {"type": "error", "message": "..."}
    """
    api_key = settings.OPENROUTER_API_KEY
    if not api_key or not str(api_key).strip():
        yield {"type": "error", "message": "OPENROUTER_API_KEY is not set"}
        return

    model_used = _resolve_model(model)
    messages = [
        {"role": "system", "content": system_prompt_for(call_mode)},
        {
            "role": "user",
            "content": build_user_prompt(
                transcript_window=transcript_window,
                latest_turn=latest_turn,
                product_context=product_context,
                language=language,
                call_mode=call_mode,
                speaker_role=speaker_role,
                playbook_snapshot=grounding.playbook_snapshot if grounding else None,
                company_knowledge=company_knowledge,
                contact_history=contact_history,
                objection_type=objection_type,
                entry=entry,
                today=today,
                filler=filler,
                previous_answers=previous_answers,
            ),
        },
    ]

    payload = {
        "model": model_used,
        "messages": messages,
        "temperature": temperature_for(call_mode),
        "stream": True,
        "response_format": {"type": "json_object"},
        **live_reasoning(),
        **live_provider(),
    }

    import time

    t0 = time.perf_counter()
    assembled = ""

    direct = live_direct()
    if call_mode in LIVE_MODES and direct:
        # The direct provider writes the line; OpenRouter is the backup when it is slow to start or fails.
        url, key, direct_model = direct
        direct_payload = {
            **{k: v for k, v in payload.items() if k not in ("reasoning", "provider")},
            "model": direct_model,
            "reasoning_effort": live_reasoning()["reasoning"]["effort"],
        }
        router_headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "HTTP-Referer": settings.FRONTEND_URL,
            "X-Title": "Vocify Call Copilot",
        }
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(45.0, connect=10.0)) as client:
                sources = [
                    ("direct", lambda: _sse_pieces(client, url, {"Authorization": f"Bearer {key}"}, direct_payload)),
                    ("openrouter", lambda: _sse_pieces(client, OPENROUTER_URL, router_headers, payload)),
                    *gateway_source(client, payload),
                ]
                winner = ""
                async for winner, text in first_writer(sources, settings.COPILOT_HEDGE_MS / 1000):
                    assembled += text
                    yield {"type": "token", "text": text}
            used = f"direct:{direct_model}" if winner == "direct" else f"{winner or 'openrouter'}:{model_used}"
            yield _result_event(assembled, call_mode, grounding, latest_turn, used, t0)
        except Exception as e:
            logger.exception("Copilot suggest failed")
            yield {"type": "error", "message": str(e) or type(e).__name__}
        return

    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(45.0, connect=10.0)) as client:
            headers = {
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
                "HTTP-Referer": settings.FRONTEND_URL,
                "X-Title": "Vocify Call Copilot",
            }
            req = client.build_request("POST", OPENROUTER_URL, headers=headers, json=payload)
            resp = await client.send(req, stream=True)
            if resp.status_code >= 400 and settings.COPILOT_PROVIDER:
                # The pinned provider is down or busy: the rep still gets the line, from any provider.
                body = await resp.aread()
                await resp.aclose()
                logger.warning("Copilot pinned provider failed (%s), retrying unpinned: %s", resp.status_code, body[:200])
                payload = {key: value for key, value in payload.items() if key != "provider"}
                resp = await client.send(client.build_request("POST", OPENROUTER_URL, headers=headers, json=payload), stream=True)
            async with aclosing(resp):
                if resp.status_code == 400:
                    # Some models reject response_format — retry without stream framing once
                    body = await resp.aread()
                    logger.warning("Copilot stream 400, falling back non-stream: %s", body[:300])
                    async for event in _fallback_non_stream(
                        client=client,
                        api_key=api_key,
                        model_used=model_used,
                        messages=messages,
                        t0=t0,
                        call_mode=call_mode,
                        grounding=grounding,
                        latest_turn=latest_turn,
                    ):
                        yield event
                    return

                if resp.status_code >= 400:
                    body = await resp.aread()
                    yield {
                        "type": "error",
                        "message": f"OpenRouter {resp.status_code}: {body[:240].decode(errors='ignore')}",
                    }
                    return

                async for line in resp.aiter_lines():
                    if not line:
                        continue
                    if line.startswith(":"):
                        continue
                    if not line.startswith("data: "):
                        continue
                    data = line[6:].strip()
                    if data == "[DONE]":
                        break
                    try:
                        chunk = json.loads(data)
                    except json.JSONDecodeError:
                        continue
                    choices = chunk.get("choices") or []
                    if not choices:
                        continue
                    delta = (choices[0].get("delta") or {}).get("content")
                    if delta:
                        assembled += delta
                        yield {"type": "token", "text": delta}

        yield _result_event(assembled, call_mode, grounding, latest_turn, model_used, t0)
    except Exception as e:
        logger.exception("Copilot suggest failed")
        yield {"type": "error", "message": str(e) or type(e).__name__}


def _result_event(
    assembled: str, call_mode: str, grounding: Optional[SuggestGrounding], latest_turn: str, model: str, t0: float,
) -> dict[str, Any]:
    import time

    suggestion = _suggestion_for_mode(assembled, call_mode)
    if suggestion.get("source_id"):
        suggestion = {**suggestion, "source_id": canonical_source_id(suggestion["source_id"], grounding.playbook_snapshot if grounding else None)}
    finalized = finalize_suggest_result(
        call_mode=call_mode,
        suggestion=suggestion,
        grounding=grounding,
        latest_turn=latest_turn,
    )
    return {"type": "result", "model": model, "latency_ms": int((time.perf_counter() - t0) * 1000), **finalized}


async def _fallback_non_stream(
    *,
    client: httpx.AsyncClient,
    api_key: str,
    model_used: str,
    messages: list[dict],
    t0: float,
    call_mode: str,
    grounding: Optional[SuggestGrounding] = None,
    latest_turn: str = "",
) -> AsyncIterator[dict[str, Any]]:
    import time

    payload = {
        "model": model_used,
        "messages": messages,
        "temperature": temperature_for(call_mode),
        **live_reasoning(),
        **live_provider(),
    }
    resp = await client.post(
        OPENROUTER_URL,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "HTTP-Referer": settings.FRONTEND_URL,
            "X-Title": "Vocify Call Copilot",
        },
        json=payload,
    )
    if resp.status_code >= 400:
        yield {"type": "error", "message": f"OpenRouter {resp.status_code}: {resp.text[:240]}"}
        return
    data = resp.json()
    content = data["choices"][0]["message"]["content"] or ""
    if content:
        yield {"type": "token", "text": content}
    suggestion = _suggestion_for_mode(content, call_mode)
    finalized = finalize_suggest_result(
        call_mode=call_mode,
        suggestion=suggestion,
        grounding=grounding,
        latest_turn=latest_turn,
    )
    yield {
        "type": "result",
        "model": model_used,
        "latency_ms": int((time.perf_counter() - t0) * 1000),
        **finalized,
    }


def _parse_suggestion(raw: str) -> dict[str, Any]:
    if not raw or not raw.strip():
        return _empty_suggestion()
    try:
        parsed = extract_json(raw)
    except ValueError:
        return _empty_suggestion(raw.strip()[:280])

    return {
        "is_objection": bool(parsed.get("is_objection", False)),
        "objection_type": str(parsed.get("objection_type") or "none"),
        "urgency": str(parsed.get("urgency") or "low"),
        "say_this": str(parsed.get("say_this") or "").strip()
        or _empty_suggestion()["say_this"],
        "why_it_works": str(parsed.get("why_it_works") or "").strip(),
        "next_question": str(parsed.get("next_question") or "").strip(),
        "dont_say": str(parsed.get("dont_say") or "").strip(),
        "evidence_refs": _parse_evidence_refs(parsed.get("evidence_refs")),
        "source_id": str(parsed.get("source_id") or "").strip() or None,
    }


# The model is asked for MEETING_LINE_MAX characters; a line tied to the call runs a little
# longer, and silencing it withdrew a card the rep was already reading. Only rambling is dropped.
MEETING_LINE_SHOW_MAX = 160

MEETING_OBJECTION_TYPES = {"price", "timing", "authority", "competitor", "status_quo", "trust", "question", "other"}


def silent_suggestion() -> dict[str, Any]:
    """No help: what live help answers when there is nothing worth saying."""
    return {
        "is_objection": False,
        "objection_type": "none",
        "urgency": "low",
        "say_this": "",
        "why_it_works": "",
        "next_question": "",
        "dont_say": "",
        "evidence_refs": [],
        "source_id": None,
    }


def meeting_suggestion(raw: str) -> dict[str, Any]:
    """Meetings show help only for a clear objection with one short line; anything else stays silent."""
    try:
        parsed = extract_json(raw) if raw and raw.strip() else None
    except ValueError:
        parsed = None
    if not isinstance(parsed, dict) or parsed.get("is_objection") is not True:
        return silent_suggestion()
    objection_type = str(parsed.get("objection_type") or "").strip()
    say_this = " ".join(str(parsed.get("say_this") or "").split())
    if objection_type not in MEETING_OBJECTION_TYPES or not say_this or len(say_this) > MEETING_LINE_SHOW_MAX:
        return silent_suggestion()
    # One line, nothing else: a follow-up or advice pulls the rep's eyes off the call.
    return {
        **silent_suggestion(),
        "is_objection": True,
        "objection_type": objection_type,
        "say_this": say_this,
        "source_id": str(parsed.get("source_id") or "").strip() or None,
    }


def _suggestion_for_mode(raw: str, call_mode: str) -> dict[str, Any]:
    return meeting_suggestion(raw) if call_mode in LIVE_MODES else _parse_suggestion(raw)


def _parse_evidence_refs(raw: Any) -> list[str]:
    if not isinstance(raw, list):
        return []
    refs: list[str] = []
    for item in raw:
        text = str(item or "").strip()
        if text:
            refs.append(text)
    return refs
