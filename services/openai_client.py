"""
services/openai_client.py — OpenAI chaqiruvlari uchun yagona markaz.

NEGA KERAK:
  OpenAI eski modellarni o'chiradi: gpt-4o-mini — 2027-01-14,
  gpt-4o-transcribe / gpt-4o-mini-transcribe / whisper-1 — 2027-02-26.
  Avval model nomlari kodning 6 ta joyiga qattiq yozilgan edi. Endi hammasi
  shu yerdan o'tadi va Railway Variables orqali kodga tegmasdan almashtiriladi.

MUHIT O'ZGARUVCHILARI (hammasi ixtiyoriy):
  OPENAI_CHAT_MODEL           asosiy chat/vision modeli   (standart: gpt-6-luna)
  OPENAI_CHAT_FALLBACK_MODEL  zaxira model, bo'sh = yo'q  (standart: gpt-4o-mini)
  OPENAI_TRANSCRIBE_MODELS    ovoz modellari zanjiri, vergul bilan
                              (standart: gpt-transcribe,gpt-4o-transcribe,whisper-1)
  OPENAI_REASONING_EFFORT     reasoning modellar uchun, bo'sh = yuborilmaydi
                              (standart: low)

MOSLASHUVCHANLIK:
  Yangi modellar eski parametrlarni qabul qilmasligi mumkin (masalan reasoning
  modellar `temperature`ni rad etadi). OpenAI 400 javobida `param` maydonida
  aynan qaysi parametr yoqmaganini aytadi — shu parametr olib tashlanib, o'sha
  model bilan qayta uriniladi. Model umuman ishlamasa (o'chirilgan, nomi
  noto'g'ri, server xatosi) — zaxira modelga o'tiladi.
"""

import logging
import os

import httpx

logger = logging.getLogger(__name__)

CHAT_URL = "https://api.openai.com/v1/chat/completions"
TRANSCRIBE_URL = "https://api.openai.com/v1/audio/transcriptions"

CHAT_MODEL = os.environ.get("OPENAI_CHAT_MODEL", "gpt-6-luna").strip()
CHAT_FALLBACK_MODEL = os.environ.get("OPENAI_CHAT_FALLBACK_MODEL", "gpt-4o-mini").strip()
TRANSCRIBE_MODELS = [
    m.strip() for m in os.environ.get(
        "OPENAI_TRANSCRIBE_MODELS", "gpt-transcribe,gpt-4o-transcribe,whisper-1"
    ).split(",") if m.strip()
]
REASONING_EFFORT = os.environ.get("OPENAI_REASONING_EFFORT", "low").strip()

# Bir modelga ketma-ket nechta "parametrni olib tashlab qayta urinish" mumkin
_MAX_PARAM_RETRIES = 4

# Model rad etgan parametrlar xotirasi: {model: {param, ...}}. Birinchi rad
# etilishdan keyin o'sha parametr shu modelga boshqa yuborilmaydi — aks holda
# har so'rov oldin bitta keraksiz 400 javob olib, ~1 soniya yo'qotardi.
# Jarayon qayta ishga tushganda tozalanadi (model yangilansa qayta o'rganiladi).
_rejected_params: dict = {}


def _remember_rejected(model: str, param: str) -> None:
    _rejected_params.setdefault(model, set()).add(param)


def _drop_known_rejected(model: str, payload: dict) -> dict:
    for p in _rejected_params.get(model, ()):
        payload.pop(p, None)
    return payload


def chat_models() -> list:
    """Urinish tartibidagi chat modellari (takrorlarsiz)."""
    models = [CHAT_MODEL]
    if CHAT_FALLBACK_MODEL and CHAT_FALLBACK_MODEL not in models:
        models.append(CHAT_FALLBACK_MODEL)
    return [m for m in models if m]


def _is_legacy_model(model: str) -> bool:
    """reasoning_effort'ni bilmaydigan eski modellar — ularga yubormaymiz."""
    return model.startswith(("gpt-4", "gpt-3.5"))


def _build_payload(model: str, messages: list, temperature, max_tokens, json_mode) -> dict:
    payload = {"model": model, "messages": messages}
    if temperature is not None:
        payload["temperature"] = temperature
    if max_tokens is not None:
        # max_tokens eskirgan; max_completion_tokens eski va yangi modellarda ishlaydi
        payload["max_completion_tokens"] = max_tokens
    if json_mode:
        payload["response_format"] = {"type": "json_object"}
    if REASONING_EFFORT and not _is_legacy_model(model):
        payload["reasoning_effort"] = REASONING_EFFORT
    return payload


def _unsupported_param(response: httpx.Response, payload: dict):
    """400 javobida rad etilgan parametr nomi (payload'da bo'lsa), aks holda None."""
    if response.status_code != 400:
        return None
    try:
        err = response.json().get("error") or {}
    except Exception:
        return None
    param = err.get("param")
    code = (err.get("code") or "").lower()
    if param in payload and param not in ("model", "messages") and (
        "unsupported" in code or "unsupported" in (err.get("message") or "").lower()
    ):
        return param
    return None


async def chat_completion(api_key: str, messages: list, *, temperature=None,
                          max_tokens=None, json_mode: bool = False,
                          timeout: float = 30, purpose: str = "chat") -> "str | None":
    """Chat javobining matnini qaytaradi yoki None (hamma modellar xato bersa).

    max_tokens — javob uchun taxminiy chegara. Reasoning modellarda bu chegara
    "o'ylash" tokenlarini ham o'z ichiga oladi; javob shu sababli bo'sh qolsa
    (finish_reason=length), chegara kattalashtirilib bir marta qayta so'raladi.
    """
    for model in chat_models():
        payload = _drop_known_rejected(
            model, _build_payload(model, messages, temperature, max_tokens, json_mode))
        grew_budget = False
        for _ in range(_MAX_PARAM_RETRIES + 2):
            try:
                async with httpx.AsyncClient(timeout=timeout) as client:
                    resp = await client.post(
                        CHAT_URL,
                        headers={"Authorization": f"Bearer {api_key}",
                                 "Content-Type": "application/json"},
                        json=payload,
                    )
            except Exception as e:
                logger.warning(f"[openai:{purpose}] {model} so'rov xatosi: {e}")
                break  # tarmoq/timeout — keyingi modelga

            if resp.status_code == 200:
                try:
                    choice = resp.json()["choices"][0]
                    content = (choice.get("message") or {}).get("content") or ""
                except Exception as e:
                    logger.warning(f"[openai:{purpose}] {model} javobini o'qib bo'lmadi: {e}")
                    break
                if content.strip():
                    if model != CHAT_MODEL:
                        logger.warning(f"[openai:{purpose}] zaxira model ishladi: {model}")
                    return content
                if (choice.get("finish_reason") == "length"
                        and "max_completion_tokens" in payload and not grew_budget):
                    payload["max_completion_tokens"] = max(payload["max_completion_tokens"] * 4, 2000)
                    grew_budget = True
                    continue
                logger.warning(f"[openai:{purpose}] {model} bo'sh javob qaytardi")
                break

            bad = _unsupported_param(resp, payload)
            if bad:
                logger.info(f"[openai:{purpose}] {model} '{bad}' parametrini qo'llamaydi — olib tashlab qayta urinaman")
                payload.pop(bad, None)
                _remember_rejected(model, bad)
                continue

            logger.warning(f"[openai:{purpose}] {model} xato {resp.status_code}: {resp.text[:300]}")
            break  # boshqa xato — keyingi modelga
    return None


async def transcribe_file(api_key: str, file_path: str, prompt: str,
                          language: str = "uz", timeout: float = 30) -> "tuple[str, str]":
    """Ovozni matnga aylantiradi: (matn, ishlagan_model). Hech biri ishlamasa ("", "").

    Har model avval `language` bilan, u rad etilsa — usiz (prompt orqali til
    maslahati) sinab ko'riladi. Rad etilgan boshqa parametrlar (prompt,
    temperature) ham olib tashlanib qayta uriniladi.
    """
    for model in TRANSCRIBE_MODELS:
        data = {"model": model, "prompt": prompt, "temperature": "0"}
        if language:
            data["language"] = language
        _drop_known_rejected(model, data)
        for _ in range(_MAX_PARAM_RETRIES + 1):
            try:
                async with httpx.AsyncClient(timeout=timeout) as client:
                    with open(file_path, "rb") as f:
                        resp = await client.post(
                            TRANSCRIBE_URL,
                            headers={"Authorization": f"Bearer {api_key}"},
                            files={"file": ("voice.ogg", f, "audio/ogg")},
                            data=data,
                        )
            except Exception as e:
                logger.warning(f"[openai:transcribe] {model} so'rov xatosi: {e}")
                break

            if resp.status_code == 200:
                text = (resp.json().get("text") or "").strip()
                logger.info(f"🎤 {model} (lang={'language' in data}): '{text}'")
                if len(text) > 3:
                    return text, model
                break  # bo'sh/juda qisqa — keyingi model

            bad = _unsupported_param(resp, data)
            if not bad and "language" in data and "language" in resp.text.lower():
                bad = "language"
            if bad:
                logger.info(f"[openai:transcribe] {model} '{bad}' ni qo'llamaydi — usiz qayta urinaman")
                data.pop(bad, None)
                _remember_rejected(model, bad)
                continue

            logger.warning(f"[openai:transcribe] {model} xato {resp.status_code}: {resp.text[:300]}")
            break
    logger.error("Transcribe: barcha modellar muvaffaqiyatsiz")
    return "", ""
