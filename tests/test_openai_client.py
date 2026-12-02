"""
tests/test_openai_client.py — services/openai_client.py va kunlik AI limiti
uchun testlar (internet va DB SHART EMAS — OpenAI javoblari httpx.MockTransport
orqali soxtalashtiriladi).

Qamrov:
  1. max_tokens -> max_completion_tokens; reasoning_effort faqat yangi modelga.
  2. Yangi model `temperature`ni rad etsa — usiz qayta uriniladi.
  3. Asosiy model o'chirilgan (404) — zaxira modelga o'tiladi.
  4. Reasoning model "length" sababli bo'sh javob bersa — chegara kattalashadi.
  5. Hamma model ishlamasa — None.
  6. Ovoz: birinchi model 404 -> keyingisi; `language` rad etilsa — usiz.
  7. ai_quota_take: limit, ertangi kun nolga tushishi, admin cheksiz.

Ishga tushirish: python -m pytest tests/test_openai_client.py -v
"""

import json
from datetime import date

import httpx
import pytest

import budget_bot_webhook as bot
from services import openai_client as oc


def install(monkeypatch, handler):
    """openai_client ichidagi httpx.AsyncClient'ni soxta transportga ulaydi."""
    calls = []
    real = httpx.AsyncClient

    def _handler(request):
        if request.headers.get("content-type", "").startswith("application/json"):
            body = json.loads(request.content)
        else:
            body = {"_multipart": request.content.decode("latin-1")}
        calls.append(body)
        return handler(body)

    monkeypatch.setattr(oc.httpx, "AsyncClient",
                        lambda **kw: real(transport=httpx.MockTransport(_handler)))
    return calls


def ok(content, finish="stop"):
    return httpx.Response(200, json={"choices": [
        {"message": {"content": content}, "finish_reason": finish}]})


def unsupported(param):
    return httpx.Response(400, json={"error": {
        "message": f"Unsupported parameter: '{param}' is not supported with this model.",
        "type": "invalid_request_error", "param": param, "code": "unsupported_parameter"}})


@pytest.fixture(autouse=True)
def models(monkeypatch):
    monkeypatch.setattr(oc, "_rejected_params", {})
    monkeypatch.setattr(oc, "CHAT_MODEL", "gpt-6-luna")
    monkeypatch.setattr(oc, "CHAT_FALLBACK_MODEL", "gpt-4o-mini")
    monkeypatch.setattr(oc, "REASONING_EFFORT", "low")
    monkeypatch.setattr(oc, "TRANSCRIBE_MODELS", ["gpt-transcribe", "gpt-4o-transcribe"])


async def test_payload_shape(monkeypatch):
    calls = install(monkeypatch, lambda b: ok("salom"))
    out = await oc.chat_completion("k", [{"role": "user", "content": "x"}],
                                   temperature=0.5, max_tokens=300, json_mode=True)
    assert out == "salom"
    body = calls[0]
    assert body["model"] == "gpt-6-luna"
    assert body["max_completion_tokens"] == 300 and "max_tokens" not in body
    assert body["reasoning_effort"] == "low"
    assert body["response_format"] == {"type": "json_object"}


async def test_drops_rejected_temperature(monkeypatch):
    def handler(b):
        return unsupported("temperature") if "temperature" in b else ok("ok")
    calls = install(monkeypatch, handler)
    out = await oc.chat_completion("k", [{"role": "user", "content": "x"}], temperature=0.7)
    assert out == "ok"
    assert len(calls) == 2 and "temperature" not in calls[1]
    assert calls[1]["model"] == "gpt-6-luna"
    # ikkinchi so'rovda rad etilgan parametr umuman yuborilmaydi — bitta chaqiruv
    out = await oc.chat_completion("k", [{"role": "user", "content": "y"}], temperature=0.7)
    assert out == "ok" and len(calls) == 3 and "temperature" not in calls[2]


async def test_falls_back_when_model_gone(monkeypatch):
    def handler(b):
        if b["model"] == "gpt-6-luna":
            return httpx.Response(404, json={"error": {"code": "model_not_found",
                                                       "message": "gone", "param": None}})
        return ok("zaxira")
    calls = install(monkeypatch, handler)
    out = await oc.chat_completion("k", [{"role": "user", "content": "x"}], max_tokens=50)
    assert out == "zaxira"
    assert [c["model"] for c in calls] == ["gpt-6-luna", "gpt-4o-mini"]
    assert "reasoning_effort" not in calls[1]   # eski modelga yuborilmaydi


async def test_grows_budget_on_empty_length(monkeypatch):
    def handler(b):
        if b["max_completion_tokens"] < 2000:
            return ok("", finish="length")
        return ok("🚌 Transport")
    calls = install(monkeypatch, handler)
    out = await oc.chat_completion("k", [{"role": "user", "content": "x"}], max_tokens=20)
    assert out == "🚌 Transport"
    assert [c["max_completion_tokens"] for c in calls] == [20, 2000]


async def test_all_models_fail(monkeypatch):
    install(monkeypatch, lambda b: httpx.Response(500, text="boom"))
    assert await oc.chat_completion("k", [{"role": "user", "content": "x"}]) is None


async def test_transcribe_chain_and_language(monkeypatch, tmp_path):
    f = tmp_path / "v.ogg"
    f.write_bytes(b"OggS")

    def handler(b):
        mp = b["_multipart"]
        if "gpt-transcribe" in mp and "gpt-4o-transcribe" not in mp:
            return httpx.Response(404, json={"error": {"code": "model_not_found", "param": None}})
        if 'name="language"' in mp:
            return httpx.Response(400, json={"error": {
                "message": "Language 'uz' is not supported", "param": None, "code": "invalid_value"}})
        return httpx.Response(200, json={"text": "yigirma ming taksi"})
    calls = install(monkeypatch, handler)
    text, model = await oc.transcribe_file("k", str(f), prompt="p", language="uz")
    assert (text, model) == ("yigirma ming taksi", "gpt-4o-transcribe")
    assert len(calls) == 3   # gpt-transcribe 404, 4o+language 400, 4o usiz 200
    # keyingi safar gpt-4o-transcribe'ga language yuborilmaydi
    await oc.transcribe_file("k", str(f), prompt="p", language="uz")
    assert len(calls) == 5 and 'name="language"' not in calls[4]["_multipart"]


def test_ai_quota(monkeypatch):
    monkeypatch.setattr(bot, "AI_DAILY_LIMITS", {"voice": 2, "receipt": 0, "text": 5})
    monkeypatch.setattr(bot, "_ai_usage", {})
    uid = 777
    assert bot.ai_quota_take(uid, "voice") and bot.ai_quota_take(uid, "voice")
    assert not bot.ai_quota_take(uid, "voice")
    assert all(bot.ai_quota_take(uid, "receipt") for _ in range(100))   # 0 = cheksiz
    assert all(bot.ai_quota_take(bot.ADMIN_ID, "voice") for _ in range(10))
    # ertasi kun — hisoblagich yangilanadi
    bot._ai_usage[(uid, "voice")][0] = date(2000, 1, 1)
    assert bot.ai_quota_take(uid, "voice")
