"""When OpenRouter refuses a request for lack of credit (402), the same model answers through the Vercel AI Gateway,
with no retries on OpenRouter first. Other errors are not sent there."""

import json

import httpx
import pytest
import respx

from app.config import settings
from app.services.copilot import live_card
from app.services.llm.gateway import GATEWAY_URL
from app.services.llm.providers.openrouter import OPENROUTER_URL, TOGETHER_URL, OpenRouterProvider

MODEL = "deepseek/deepseek-v4.1-flash"
NO_CREDIT = httpx.Response(402, json={"error": {"message": "Insufficient credits"}})


def _reply(content):
    return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": content}}], "model": MODEL,
                                     "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}})


@pytest.fixture(autouse=True)
def _keys(monkeypatch):
    monkeypatch.setattr(settings, "AI_GATEWAY_API_KEY", "gw-key")
    monkeypatch.setattr(settings, "TOGETHER_API_KEY", "tg-key")
    monkeypatch.setattr(settings, "TOGETHER_FALLBACKS", {"deepseek-ai/DeepSeek-V4.1-Flash": MODEL})


@respx.mock
@pytest.mark.asyncio
async def test_no_credit_on_openrouter_answers_through_the_gateway_at_once():
    router = respx.post(OPENROUTER_URL).mock(return_value=NO_CREDIT)
    gateway = respx.post(GATEWAY_URL).mock(return_value=_reply('{"ok": true}'))
    provider = OpenRouterProvider(api_key="or-key")
    assert await provider.chat_json([{"role": "user", "content": "hola"}], model=MODEL) == {"ok": True}
    assert router.call_count == 1  # a 402 is not retried
    assert gateway.calls[0].request.headers["Authorization"] == "Bearer gw-key"
    assert json.loads(gateway.calls[0].request.content)["model"] == MODEL


@respx.mock
@pytest.mark.asyncio
async def test_together_down_and_openrouter_without_credit_still_answers():
    respx.post(TOGETHER_URL).mock(return_value=httpx.Response(503, json={"error": {"message": "busy"}}))
    respx.post(OPENROUTER_URL).mock(return_value=NO_CREDIT)
    gateway = respx.post(GATEWAY_URL).mock(return_value=_reply('{"ok": true}'))
    provider = OpenRouterProvider(api_key="or-key")
    out = await provider.chat_json([{"role": "user", "content": "hola"}], model="together/deepseek-ai/DeepSeek-V4.1-Flash", max_retries=0)
    assert out == {"ok": True}
    assert "provider" not in json.loads(gateway.calls[0].request.content)


@respx.mock
@pytest.mark.asyncio
async def test_other_openrouter_errors_do_not_go_to_the_gateway():
    respx.post(OPENROUTER_URL).mock(return_value=httpx.Response(500, json={"error": {"message": "boom"}}))
    gateway = respx.post(GATEWAY_URL).mock(return_value=_reply('{"ok": true}'))
    with pytest.raises(Exception):
        await OpenRouterProvider(api_key="or-key").chat_json([{"role": "user", "content": "hola"}], model=MODEL, max_retries=0)
    assert gateway.call_count == 0


@respx.mock
@pytest.mark.asyncio
async def test_the_live_card_is_answered_by_the_gateway_when_the_others_fail(monkeypatch):
    monkeypatch.setattr(settings, "COPILOT_DIRECT_URL", "https://direct.example/v1/chat/completions")
    monkeypatch.setattr(settings, "COPILOT_DIRECT_API_KEY", "d-key")
    monkeypatch.setattr(settings, "COPILOT_DIRECT_MODEL", "direct-model")
    monkeypatch.setattr(settings, "OPENROUTER_API_KEY", "or-key")
    respx.post("https://direct.example/v1/chat/completions").mock(return_value=httpx.Response(503, text="down"))
    respx.post(OPENROUTER_URL).mock(return_value=NO_CREDIT)
    respx.post(GATEWAY_URL).mock(return_value=_reply('{"x": 1}'))
    parsed, meta = await live_card.ask("s", "u", {"type": "object"}, max_tokens=50, temperature=0.1, hedge_s=0.05)
    assert parsed == {"x": 1}
    assert meta["model"].startswith("gateway:")
