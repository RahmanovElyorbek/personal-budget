"""
💰 Oson Byudjet Telegram Bot — v6 (Tranzaksiyani tahrirlash/o'chirish qo'shildi)
=======================================================
- Supabase PostgreSQL database
- 7 kunlik bepul sinov
- To'lov tizimi
- Qarzlar ro'yxati
- Balanslar nazorati (tranzaksiya bilan bog'langan!)
- Ovoz orqali kiritish (OpenAI Whisper) — BIR NECHTA amaliyot bir ovozda
- Chek rasm tahlili (GPT-4o-mini Vision)
- PDF hisobot
- Tranzaksiyani tahrirlash va o'chirish (balans avtomatik tiklanadi)  ← YANGI
"""

import logging
import os
import sys
import time
import statistics
import asyncio
import asyncpg
import tempfile
import io
import csv
from types import SimpleNamespace
import base64
import hashlib
import re
import hmac
import html
import json
import secrets
from urllib.parse import quote
import calendar as cal_module
from datetime import datetime, timedelta, date
from aiohttp import web
from services.classifier import classify_transactions
from services.openai_client import chat_completion, transcribe_file
from services.tg_webapp_auth import validate_init_data, InitDataError
from telegram import (
    Update, InlineKeyboardButton, InlineKeyboardMarkup,
    ReplyKeyboardMarkup, KeyboardButton, LabeledPrice,
    WebAppInfo, MenuButtonWebApp,
)
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    PreCheckoutQueryHandler,
    filters,
    ContextTypes,
)
from telegram.error import Forbidden, BadRequest, RetryAfter
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import cm
from apscheduler.schedulers.asyncio import AsyncIOScheduler
import pytz

try:
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    _MPL_OK = True
except ImportError:
    _MPL_OK = False

# ===================== SOZLAMALAR =====================
BOT_TOKEN      = os.environ.get("BOT_TOKEN", "")
# Ochiq (public) manzil. Ustuvorlik: WEBHOOK_URL qo'lda berilgan bo'lsa — shu;
# aks holda Railway avtomatik beradigan RAILWAY_PUBLIC_DOMAIN (sxemasiz domen)
# yoki Render'ning RENDER_EXTERNAL_URL'i ishlatiladi. Oxiridagi "/" olib
# tashlanadi — aks holda "{WEBHOOK_URL}/mcp" kabi manzillarda "//" paydo bo'ladi.
def _resolve_public_url() -> str:
    url = os.environ.get("WEBHOOK_URL", "").strip()
    if not url:
        domain = os.environ.get("RAILWAY_PUBLIC_DOMAIN", "").strip()
        if domain:
            url = f"https://{domain}"
    if not url:
        url = os.environ.get("RENDER_EXTERNAL_URL", "").strip()
    url = url.rstrip("/")
    # Variable'ga domen "https://"siz yozilsa ham ishlasin: Telegram webhook'ni
    # kechiradi, lekin Mini App (web_app) tugmalari faqat https bilan ishlaydi.
    if url and not url.startswith(("http://", "https://")):
        url = "https://" + url
    return url

WEBHOOK_URL    = _resolve_public_url()
PORT           = int(os.environ.get("PORT", 8080))
DATABASE_URL   = os.environ.get("DATABASE_URL", "")
ADMIN_ID       = int(os.environ.get("ADMIN_ID", "8008645253"))
OPENAI_API_KEY = os.environ.get("OPENAI_API_KEY", "")

# Chat pastidagi Mini App menyu tugmasi yozuvi (Railway'da MINIAPP_MENU_TEXT
# orqali o'zgartirish mumkin)
MINIAPP_MENU_TEXT = os.environ.get("MINIAPP_MENU_TEXT", "Oson Byudjet AI").strip() or "Oson Byudjet AI"

def miniapp_url(tab: str = "") -> str:
    """Mini App manzili (bot servisining o'zida, /app). tab: home|tx|rep|pro."""
    return f"{WEBHOOK_URL}/app" + (f"#{tab}" if tab else "")

def miniapp_button(text: str = "📊 Hisobot ilovasi", tab: str = "rep") -> InlineKeyboardButton:
    """Mini App'ni ochuvchi tugma. Telegram web_app tugmasi faqat https
    manzil bilan ishlaydi — mahalliy sinovda (WEBHOOK_URL yo'q) oddiy
    callback tugmaga aylanadi."""
    if WEBHOOK_URL.startswith("https://"):
        return InlineKeyboardButton(text, web_app=WebAppInfo(url=miniapp_url(tab)))
    return InlineKeyboardButton(text, callback_data="web_cabinet")

# Qo'llanma videosi (file_id /getfile komandasi orqali olinadi)
GUIDE_VIDEO_FILE_ID = os.environ.get("GUIDE_VIDEO_FILE_ID", "")

PRICE_MONTHLY   = 25000
PRICE_QUARTERLY = 60000
PRICE_YEARLY    = 199000

# Karta orqali to'lov rekvizitlari — kodda EMAS, hosting env'ida saqlanadi
# (repo ochiq). CARD_NUMBER bo'sh bo'lsa, karta varianti ko'rsatilmaydi va
# faqat Telegram Stars qoladi.
CARD_NUMBER = os.environ.get("CARD_NUMBER", "").strip()
CARD_OWNER  = os.environ.get("CARD_OWNER", "").strip()

# Telegram Stars narxlari (XTR). Raqamli xizmatlar uchun Telegram rasmiy
# talab qiladigan to'lov usuli. Env orqali o'zgartirish mumkin.
STARS_MONTHLY   = int(os.environ.get("STARS_MONTHLY", "100"))
STARS_QUARTERLY = int(os.environ.get("STARS_QUARTERLY", "240"))
STARS_YEARLY    = int(os.environ.get("STARS_YEARLY", "800"))

# Yagona tariflar jadvali — callback'lar ("pay_monthly" va h.k.) shu
# kalitlarga bog'lanadi.
PLANS = {
    "monthly":   {"name": "Oylik",   "price": PRICE_MONTHLY,   "days": 30,  "stars": STARS_MONTHLY},
    "quarterly": {"name": "3 Oylik", "price": PRICE_QUARTERLY, "days": 90,  "stars": STARS_QUARTERLY},
    "yearly":    {"name": "Yillik",  "price": PRICE_YEARLY,    "days": 365, "stars": STARS_YEARLY},
}

# Kunlik AI limitlari (bitta foydalanuvchiga). Oddiy foydalanuvchi sezmaydi,
# lekin skript bilan spam qilinsa OpenAI hisobini himoya qiladi. 0 = cheksiz.
AI_DAILY_LIMITS = {
    "voice":   int(os.environ.get("AI_VOICE_DAILY_LIMIT", "50")),
    "receipt": int(os.environ.get("AI_RECEIPT_DAILY_LIMIT", "20")),
    "text":    int(os.environ.get("AI_TEXT_DAILY_LIMIT", "200")),
}
AI_LIMIT_NAMES = {"voice": "ovozli xabar", "receipt": "chek skaneri", "text": "AI matn tahlili"}

# (telegram_id, kind) -> [sana (Toshkent), soni]. Xotirada — bitta worker
# (WEB_CONCURRENCY=1); restartda nolga tushadi, bu xavfsiz tomonga xato.
_ai_usage: dict = {}

def ai_quota_take(telegram_id: int, kind: str) -> bool:
    """Limit ichida bo'lsa hisoblagichni oshirib True, aks holda False.
    Admin uchun limit yo'q."""
    limit = AI_DAILY_LIMITS.get(kind, 0)
    if limit <= 0 or telegram_id == ADMIN_ID:
        return True
    today = datetime.now(pytz.timezone("Asia/Tashkent")).date()
    entry = _ai_usage.get((telegram_id, kind))
    if not entry or entry[0] != today:
        entry = [today, 0]
        _ai_usage[(telegram_id, kind)] = entry
    if entry[1] >= limit:
        return False
    entry[1] += 1
    return True

def ai_limit_text(kind: str) -> str:
    return (
        f"⏳ <b>Bugungi limit tugadi</b>\n\n"
        f"{AI_LIMIT_NAMES.get(kind, 'AI')}: kuniga {AI_DAILY_LIMITS.get(kind)} ta.\n"
        f"Ertaga yana ishlaydi. Hozircha menyudagi ➕ Daromad / ➖ Xarajat "
        f"tugmalari orqali qo'lda kiritishingiz mumkin."
    )

def build_stars_payload(plan_key: str, telegram_id: int) -> str:
    return f"premium:{plan_key}:{telegram_id}"

def parse_stars_payload(payload: str):
    """'premium:<plan>:<telegram_id>' -> (plan_key, telegram_id) yoki None."""
    parts = (payload or "").split(":")
    if len(parts) != 3 or parts[0] != "premium" or parts[1] not in PLANS:
        return None
    if not parts[2].isdigit():
        return None
    return parts[1], int(parts[2])

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
    stream=sys.stderr,
)
logger = logging.getLogger(__name__)
# httpx har bir Telegram so'rovini INFO darajasida TO'LIQ URL bilan yozadi —
# URL ichida BOT_TOKEN bor ("api.telegram.org/bot<TOKEN>/getMe"), ya'ni token
# hosting log'larida ochiq qoladi. WARNING'gacha ko'taramiz.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)

# ===================== KATEGORIYALAR =====================
EXPENSE_CATEGORIES = [
    "🍔 Oziq-ovqat", "🚌 Transport", "🏠 Uy-joy", "💊 Salomatlik",
    "🎮 Ko'ngil ochar", "👗 Kiyim-kechak", "📚 Ta'lim", "💡 Kommunal",
    "📱 Aloqa", "🎁 Sovg'alar", "🏋️ Sport", "✈️ Sayohat", "📦 Boshqa"
]
INCOME_CATEGORIES = [
    "💼 Maosh", "💻 Freelance", "📈 Investitsiya", "🎁 Sovg'a",
    "🏦 Bank foizi", "🛒 Sotish", "📦 Boshqa daromad"
]

BALANCE_TYPES = {
    "cash":    "💵 Naqd pul",
    "card":    "💳 Karta",
    "bank":    "🏦 Bank hisobi",
    "savings": "🎯 Jamg'arma",
    "other":   "📦 Boshqa",
}

MONTH_NAMES = {
    1: "Yanvar", 2: "Fevral", 3: "Mart", 4: "Aprel",
    5: "May", 6: "Iyun", 7: "Iyul", 8: "Avgust",
    9: "Sentabr", 10: "Oktabr", 11: "Noyabr", 12: "Dekabr"
}

async def transcribe_voice(file_path: str) -> str:
    """Ovozni matnga aylantiradi. Standart zanjir: gpt-transcribe ->
    gpt-4o-transcribe -> whisper-1 (oxirgi ikkisi 2027-02-26 da o'chadi)."""

    whisper_prompt = (
        "Bu o'zbek tilida aytilgan moliyaviy ovoz xabari. Foydalanuvchi kunlik "
        "xarajat, daromad yoki qarz haqida o'zbek tilida gapiradi. Raqamlar "
        "so'zma-so'z aytiladi.\n"
        "Misollar: 'Bozordan olti yuz ming so'mga bozorlik qildim.' "
        "'Sardorga to'rt yuz ming so'm qarz berdim.' "
        "'Mashinaga o'n besh ming so'mlik benzin quydim.' "
        "'Qizimga o'n ming so'm berdim.' "
        "'Oyligimni oldim, uch million besh yuz ming so'm.'"
    )

    # Modellar zanjiri va parametr moslashuvi services/openai_client.py'da
    # (OPENAI_TRANSCRIBE_MODELS env orqali boshqariladi).
    text, _model = await transcribe_file(OPENAI_API_KEY, file_path, whisper_prompt,
                                         language="uz")
    return text

async def parse_voice_transactions(text: str) -> list:
    """Matndan tranzaksiya ajratadi. Ovoz VA yozma xabar — ikkalasi ham shu
    yerga keladi (voice_handler ovozni transkripsiya qilgandan keyin ham,
    message_handler foydalanuvchi terib yozgan matn uchun ham shu funksiyani
    chaqiradi — 2242-qatordagi _process_parsed_text() orqali).

    Haqiqiy klassifikatsiya (3 qatlamli: kalit so'z lug'ati + AI + validatsiya)
    services/classifier.py modulida — bu yerda faqat chaqiruv bor, chunki
    boshqa kod (message_handler, voice_handler) shu funksiya nomiga bog'liq.

    Har biri: income / expense / debt_gave / debt_took. Har birida endi
    'date' maydoni ham bor (kecha/bugun/ertaga kabi signallar hisobga
    olinadi, mahalliy Asia/Tashkent sanasidan hisoblanadi)."""
    today = datetime.now(pytz.timezone("Asia/Tashkent")).date()
    return await classify_transactions(text, OPENAI_API_KEY, today=today)


async def analyze_receipt_image(image_bytes: bytes) -> dict:
    """Chek rasmini Vision modeli (OPENAI_CHAT_MODEL) orqali tahlil qiladi.
    type, amount, category, note qaytaradi."""

    image_b64 = base64.b64encode(image_bytes).decode("utf-8")

    expense_cats = ", ".join(EXPENSE_CATEGORIES)

    system_prompt = (
        "Sen Oson Byudjet ilovasi uchun chek rasmini tahlil qiluvchi yordamchisan.\n\n"
        "Chek rasmidan quyidagi ma'lumotlarni aniqlab, FAQAT JSON formatida qaytar:\n\n"
        "1. amount: chekning UMUMIY summasi (raqam, so'mda)\n"
        "2. category: quyidagilardan ANIQ BIRINI tanlang:\n"
        f"   {expense_cats}\n"
        "3. merchant: savdo joyining nomi (masalan: Korzinka, Makro, Havas, Lola Bozori)\n"
        "4. note: qisqa izoh (savdo nomi + asosiy mahsulotlar, 5-10 so'z)\n"
        "5. confidence: 'high', 'medium' yoki 'low'\n\n"
        "QOIDALAR:\n"
        "- Chek rasmi emas bo'lsa: {\"error\": \"not_a_receipt\"}\n"
        "- Summa o'qib bo'lmasa: amount=0\n"
        "- Ruscha mahsulot nomlarini o'zbekchaga tarjima qil:\n"
        "  Хлеб→Non, Молоко→Sut, Яблоки→Olma, Мясо→Go'sht, Сахар→Shakar\n"
        "- Savdo turi:\n"
        "  • Supermarket/do'kon/bozor → '🍔 Oziq-ovqat'\n"
        "  • Dorixona/klinika → '💊 Salomatlik'\n"
        "  • Yoqilg'i/taksi → '🚌 Transport'\n"
        "  • Restoran/kafe → '🎮 Ko'ngil ochar'\n"
        "  • Kommunal to'lov → '💡 Kommunal'\n"
        "  • Aniqlanmasa → '📦 Boshqa'\n\n"
        "Misol javob: {\"amount\":247500,\"category\":\"🍔 Oziq-ovqat\","
        "\"merchant\":\"Korzinka Yunusobod\",\"note\":\"Korzinka: non, sut, olma\","
        "\"confidence\":\"high\"}"
    )

    try:
        content = await chat_completion(
            OPENAI_API_KEY,
            [
                {"role": "system", "content": system_prompt},
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "Bu chekni tahlil qil va JSON qaytar."},
                        {"type": "image_url",
                         "image_url": {"url": f"data:image/jpeg;base64,{image_b64}"}},
                    ],
                },
            ],
            temperature=0.1, max_tokens=500, json_mode=True, timeout=60,
            purpose="receipt",
        )
        if content is None:
            return {"success": False, "error": "api_error"}
        logger.info(f"📸 GPT receipt response: {content}")

        parsed = json.loads(content)

        if "error" in parsed:
            return {"success": False, "error": parsed["error"]}

        amount = float(parsed.get("amount", 0))
        if amount <= 0:
            return {"success": False, "error": "amount_not_detected"}

        category = parsed.get("category", "📦 Boshqa")
        if category not in EXPENSE_CATEGORIES:
            logger.warning(f"Invalid category from GPT: {category}")
            category = "📦 Boshqa"

        return {
            "success": True,
            "type": "expense",
            "amount": amount,
            "category": category,
            "merchant": parsed.get("merchant", ""),
            "note": parsed.get("note", "")[:200],
            "confidence": parsed.get("confidence", "medium"),
        }

    except Exception as e:
        logger.error(f"Receipt analysis error: {e}")
        return {"success": False, "error": f"exception: {str(e)}"}


# ===================== DATABASE =====================
db_pool = None

async def init_db():
    global db_pool
    db_pool = await asyncpg.create_pool(
        DATABASE_URL,
        min_size=1,
        max_size=5,
        timeout=30,
        command_timeout=60,
        # Sessiya vaqt zonasini aniq UTC qilib belgilaymiz — bu bazaning
        # server-level sozlamasidan qat'i nazar, NOW() defaultidan
        # to'ldiriladigan naive TIMESTAMP ustunlar (transactions.date,
        # users.registered_at va h.k.) doim UTC devor vaqtini saqlashini
        # kafolatlaydi. _tz_col() butun kod bazasida aynan shu konvensiyaga
        # tayanadi (avval sessiya tz sozlanmagan edi — Supabase loyihasi
        # UTC'dan boshqa tz'da bo'lsa, yozuvlar "kelajakdagi" vaqt bilan
        # saqlanib qolishi mumkin edi).
        server_settings={"timezone": "UTC"},
    )
    async with db_pool.acquire() as conn:
        # DDL migrations uchun server-side statement timeout o'chiriladi
        await conn.execute("SET statement_timeout = 0")
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS users (
                telegram_id   BIGINT PRIMARY KEY,
                name          TEXT DEFAULT '',
                budget        NUMERIC DEFAULT 0,
                registered_at TIMESTAMP DEFAULT NOW(),
                premium_until TIMESTAMP DEFAULT NULL,
                is_premium    BOOLEAN DEFAULT FALSE
            )
        """)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS balances (
                id          SERIAL PRIMARY KEY,
                telegram_id BIGINT REFERENCES users(telegram_id) ON DELETE CASCADE,
                name        TEXT NOT NULL,
                type        TEXT NOT NULL,
                amount      NUMERIC DEFAULT 0,
                created_at  TIMESTAMP DEFAULT NOW()
            )
        """)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS transactions (
                id          SERIAL PRIMARY KEY,
                telegram_id BIGINT REFERENCES users(telegram_id) ON DELETE CASCADE,
                type        TEXT NOT NULL,
                amount      NUMERIC NOT NULL,
                category    TEXT DEFAULT 'Boshqa',
                note        TEXT DEFAULT '',
                balance_id  INTEGER REFERENCES balances(id) ON DELETE SET NULL,
                date        TIMESTAMP DEFAULT NOW()
            )
        """)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS debts (
                id          SERIAL PRIMARY KEY,
                telegram_id BIGINT REFERENCES users(telegram_id) ON DELETE CASCADE,
                person_name TEXT NOT NULL,
                amount      NUMERIC NOT NULL,
                direction   TEXT NOT NULL,
                due_date    DATE DEFAULT NULL,
                is_paid     BOOLEAN DEFAULT FALSE,
                note        TEXT DEFAULT '',
                created_at  TIMESTAMP DEFAULT NOW()
            )
        """)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS mcp_tokens (
                id         SERIAL PRIMARY KEY,
                user_id    BIGINT REFERENCES users(telegram_id) ON DELETE CASCADE,
                token      TEXT UNIQUE NOT NULL,
                expires_at TIMESTAMP NOT NULL,
                created_at TIMESTAMP DEFAULT NOW()
            )
        """)
        # P0: bitta /mcp manzili + har akkaunt uchun doimiy (muddatsiz,
        # faqat qo'lda bekor qilinadigan) token — /mcp_ulash orqali olinadi.
        # Ochiq token saqlanmaydi, faqat SHA-256 hash (mcp_api_tokens.token_hash).
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS mcp_api_tokens (
                id           SERIAL PRIMARY KEY,
                user_id      BIGINT REFERENCES users(telegram_id) ON DELETE CASCADE,
                token_hash   TEXT UNIQUE NOT NULL,
                label        TEXT NOT NULL,
                created_at   TIMESTAMP DEFAULT NOW(),
                last_used_at TIMESTAMP,
                revoked_at   TIMESTAMP DEFAULT NULL
            )
        """)
        # MCP orqali qilingan har bir chaqiruvning auditi (xavfsizlik va
        # nosozlikni aniqlash uchun). user_id'ga qasddan FK qo'yilmagan —
        # muvaffaqiyatsiz/unauthorized urinishlar ham (user aniqlanmasa
        # NULL bilan) va foydalanuvchi o'chirilgan taqdirda ham audit
        # tarixi saqlanib qolishi kerak.
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS mcp_audit_log (
                id          SERIAL PRIMARY KEY,
                user_id     BIGINT,
                token_ref   TEXT,
                auth_method TEXT,
                tool_name   TEXT,
                params_hash TEXT,
                status      TEXT NOT NULL,
                duration_ms INTEGER,
                ts          TIMESTAMP DEFAULT NOW()
            )
        """)
        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_mcp_audit_log_user_id_ts
                ON mcp_audit_log(user_id, ts DESC)
        """)
        # ── OAuth 2.1 (MCP Authorization) — Claude va boshqa MCP mijozlar
        # uchun "bitta manzil joylashtirib ulash" tajribasi (PKCE, dynamic
        # client registration, refresh token). mcp_tokens (yuqorida) — eski
        # qo'lda /mcp_token orqali olinadigan statik token, orqaga
        # moslik uchun saqlanadi.
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS oauth_clients (
                client_id     TEXT PRIMARY KEY,
                client_name   TEXT,
                redirect_uris TEXT NOT NULL,
                created_at    TIMESTAMP DEFAULT NOW()
            )
        """)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS oauth_link_codes (
                code       TEXT PRIMARY KEY,
                user_id    BIGINT REFERENCES users(telegram_id) ON DELETE CASCADE,
                used       BOOLEAN DEFAULT FALSE,
                expires_at TIMESTAMP NOT NULL,
                created_at TIMESTAMP DEFAULT NOW()
            )
        """)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS oauth_auth_codes (
                code                  TEXT PRIMARY KEY,
                client_id             TEXT NOT NULL,
                user_id               BIGINT REFERENCES users(telegram_id) ON DELETE CASCADE,
                redirect_uri          TEXT NOT NULL,
                code_challenge        TEXT NOT NULL,
                code_challenge_method TEXT NOT NULL,
                used                  BOOLEAN DEFAULT FALSE,
                expires_at            TIMESTAMP NOT NULL,
                created_at            TIMESTAMP DEFAULT NOW()
            )
        """)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS oauth_access_tokens (
                token      TEXT PRIMARY KEY,
                client_id  TEXT NOT NULL,
                user_id    BIGINT REFERENCES users(telegram_id) ON DELETE CASCADE,
                expires_at TIMESTAMP NOT NULL,
                created_at TIMESTAMP DEFAULT NOW()
            )
        """)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS oauth_refresh_tokens (
                token      TEXT PRIMARY KEY,
                client_id  TEXT NOT NULL,
                user_id    BIGINT REFERENCES users(telegram_id) ON DELETE CASCADE,
                revoked    BOOLEAN DEFAULT FALSE,
                expires_at TIMESTAMP NOT NULL,
                created_at TIMESTAMP DEFAULT NOW()
            )
        """)
        try:
            await conn.execute("""
                ALTER TABLE debts ADD COLUMN IF NOT EXISTS
                    balance_id INTEGER REFERENCES balances(id) ON DELETE SET NULL
            """)
        except Exception as e:
            logger.warning(f"ALTER TABLE debts (balance_id): {e}")
        try:
            await conn.execute("""
                ALTER TABLE balances ADD COLUMN IF NOT EXISTS
                    target_amount NUMERIC DEFAULT NULL
            """)
        except Exception as e:
            logger.warning(f"ALTER TABLE balances (target_amount): {e}")
        # Telegram Stars to'lovlari. charge_id UNIQUE — Telegram bir xil
        # successful_payment'ni qayta yuborsa, premium ikki marta qo'shilmaydi;
        # qaytarish (refund) kerak bo'lsa ham shu ID kerak bo'ladi.
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS star_payments (
                id          SERIAL PRIMARY KEY,
                telegram_id BIGINT NOT NULL,
                plan        TEXT NOT NULL,
                days        INTEGER NOT NULL,
                stars       INTEGER NOT NULL,
                charge_id   TEXT NOT NULL UNIQUE,
                created_at  TIMESTAMP DEFAULT NOW()
            )
        """)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS user_streaks (
                telegram_id      BIGINT PRIMARY KEY REFERENCES users(telegram_id) ON DELETE CASCADE,
                current_streak   INTEGER NOT NULL DEFAULT 0,
                longest_streak   INTEGER NOT NULL DEFAULT 0,
                last_closed_date DATE,
                freezes_left     INTEGER NOT NULL DEFAULT 2,
                freeze_month     TEXT
            )
        """)
        try:
            await conn.execute("""
                ALTER TABLE users ADD COLUMN IF NOT EXISTS
                    reminder_hour INTEGER DEFAULT 20
            """)
            await conn.execute("""
                ALTER TABLE users ADD COLUMN IF NOT EXISTS
                    reminder_miss_streak INTEGER NOT NULL DEFAULT 0
            """)
        except Exception as e:
            logger.warning(f"ALTER TABLE users (reminder_*): {e}")
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS smart_alerts_log (
                id          SERIAL PRIMARY KEY,
                telegram_id BIGINT REFERENCES users(telegram_id) ON DELETE CASCADE,
                category    TEXT NOT NULL,
                sent_at     TIMESTAMP DEFAULT NOW()
            )
        """)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS notification_log (
                id          SERIAL PRIMARY KEY,
                user_id     BIGINT REFERENCES users(telegram_id) ON DELETE CASCADE,
                type        TEXT NOT NULL,
                sent_at     TIMESTAMP DEFAULT NOW(),
                blocked     BOOLEAN NOT NULL DEFAULT FALSE
            )
        """)
        await conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_notification_log_user_id ON notification_log(user_id)"
        )
        # ---- 001_add_classifier_fields migratsiyasi (klassifikator: source,
        # is_deleted, currency, category_corrections) — batafsili va rollback
        # migrations/001_add_classifier_fields.py faylida ----
        try:
            await conn.execute("""
                ALTER TABLE transactions ADD COLUMN IF NOT EXISTS
                    currency TEXT NOT NULL DEFAULT 'UZS'
            """)
            await conn.execute("""
                ALTER TABLE transactions ADD COLUMN IF NOT EXISTS
                    source TEXT DEFAULT 'ai'
            """)
            await conn.execute("""
                ALTER TABLE transactions ADD COLUMN IF NOT EXISTS
                    is_deleted BOOLEAN NOT NULL DEFAULT FALSE
            """)
            # VAZIFA 2 (sana): 'date' endi tranzaksiya SODIR BO'LGAN kunni
            # ('kecha' va h.k.) bildiradi, yozuv haqiqatda QACHON
            # YARATILGANini emas. "Yangi saqlangan" 15 daqiqalik tekshiruv
            # esa yaratilish vaqtiga muhtoj — shuning uchun alohida ustun.
            await conn.execute("""
                ALTER TABLE transactions ADD COLUMN IF NOT EXISTS
                    created_at TIMESTAMP DEFAULT NOW()
            """)
        except Exception as e:
            logger.warning(f"ALTER TABLE transactions (currency/source/is_deleted/created_at): {e}")
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS category_corrections (
                id                  SERIAL PRIMARY KEY,
                telegram_id         BIGINT REFERENCES users(telegram_id) ON DELETE CASCADE,
                original_text       TEXT NOT NULL,
                ai_category         TEXT,
                corrected_category  TEXT NOT NULL,
                created_at          TIMESTAMP DEFAULT NOW()
            )
        """)
        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_category_corrections_telegram_id
                ON category_corrections(telegram_id)
        """)
        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_transactions_is_deleted
                ON transactions(is_deleted) WHERE is_deleted = FALSE
        """)
        # ---- 002_add_reply_kb_shown migratsiyasi (VAZIFA 6: doimiy pastki
        # menyu ko'rsatilganini DB'da saqlash — batafsili va rollback
        # migrations/002_add_reply_kb_shown.py faylida) ----
        try:
            await conn.execute("""
                ALTER TABLE users ADD COLUMN IF NOT EXISTS
                    reply_kb_shown BOOLEAN NOT NULL DEFAULT FALSE
            """)
        except Exception as e:
            logger.warning(f"ALTER TABLE users (reply_kb_shown): {e}")
        # ---- 003_add_categories_table migratsiyasi (MCP Bosqich 1: kategoriyalar
        # endi ID'ga ega DB jadvali, hardcoded matn ro'yxati emas — batafsili va
        # rollback migrations/003_add_categories_table.py faylida) ----
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS categories (
                id          SERIAL PRIMARY KEY,
                telegram_id BIGINT REFERENCES users(telegram_id) ON DELETE CASCADE,
                name        TEXT NOT NULL,
                emoji       TEXT DEFAULT '',
                type        TEXT NOT NULL,
                parent_id   INTEGER REFERENCES categories(id) ON DELETE SET NULL,
                is_hidden   BOOLEAN NOT NULL DEFAULT FALSE,
                created_at  TIMESTAMP DEFAULT NOW()
            )
        """)
        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_categories_telegram_id ON categories(telegram_id)
        """)
        # Tizim kategoriyalari (telegram_id IS NULL) — EXPENSE_CATEGORIES/
        # INCOME_CATEGORIES ro'yxatlaridan bir martalik ko'chirish. Idempotent:
        # NOT EXISTS tekshiruvi tufayli har deployda qayta ishga tushsa ham
        # dublikat yaratmaydi.
        for cat_type, cat_list in (("expense", EXPENSE_CATEGORIES), ("income", INCOME_CATEGORIES)):
            for full_name in cat_list:
                emoji, name = full_name.split(" ", 1) if " " in full_name else ("", full_name)
                await conn.execute("""
                    INSERT INTO categories (telegram_id, name, emoji, type)
                    SELECT NULL, $1, $2, $3
                    WHERE NOT EXISTS (
                        SELECT 1 FROM categories
                        WHERE telegram_id IS NULL AND name = $1 AND type = $3
                    )
                """, name, emoji, cat_type)
        # transactions.category (matn) → category_id (FK) — eski ustun 1 oy
        # backward-compat uchun saqlanadi (BOSQICH 2'da olib tashlanadi).
        try:
            await conn.execute("""
                ALTER TABLE transactions ADD COLUMN IF NOT EXISTS
                    category_id INTEGER REFERENCES categories(id) ON DELETE SET NULL
            """)
        except Exception as e:
            logger.warning(f"ALTER TABLE transactions (category_id): {e}")
        # Orqaga qarab to'ldirish — faqat category_id hali NULL bo'lgan
        # qatorlarga tegadi, shuning uchun har startupda xavfsiz qayta ishlaydi.
        await conn.execute("""
            UPDATE transactions t
            SET category_id = c.id
            FROM categories c
            WHERE t.category_id IS NULL
              AND c.telegram_id IS NULL
              AND t.category = (CASE WHEN c.emoji <> '' THEN c.emoji || ' ' || c.name ELSE c.name END)
        """)
        # ---- 004_category_management migratsiyasi (MCP Bosqich 5:
        # create_category/update_category/delete_category) ----
        try:
            await conn.execute("""
                ALTER TABLE categories ADD COLUMN IF NOT EXISTS color TEXT DEFAULT NULL
            """)
        except Exception as e:
            logger.warning(f"ALTER TABLE categories (color): {e}")
        # Tizim kategoriyasini "o'chirish" — haqiqatda o'chirilmaydi (boshqa
        # foydalanuvchilarga ta'sir qilmasligi uchun), faqat SHU foydalanuvchi
        # uchun shu jadvalga yozib berkitiladi.
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS hidden_categories (
                telegram_id BIGINT REFERENCES users(telegram_id) ON DELETE CASCADE,
                category_id INTEGER REFERENCES categories(id) ON DELETE CASCADE,
                hidden_at   TIMESTAMP DEFAULT NOW(),
                PRIMARY KEY (telegram_id, category_id)
            )
        """)
    logger.info("✅ Database tayyor!")

async def is_new_user(telegram_id: int) -> bool:
    async with db_pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT telegram_id FROM users WHERE telegram_id = $1", telegram_id
        )
        return row is None

async def ensure_user(telegram_id: int, name: str = ""):
    async with db_pool.acquire() as conn:
        was_new = await conn.fetchrow(
            "SELECT telegram_id FROM users WHERE telegram_id = $1", telegram_id
        )
        await conn.execute("""
            INSERT INTO users (telegram_id, name, registered_at)
            VALUES ($1, $2, NOW())
            ON CONFLICT (telegram_id) DO UPDATE SET name = $2
        """, telegram_id, name)

        if was_new is None:
            await conn.execute("""
                INSERT INTO balances (telegram_id, name, type, amount)
                VALUES ($1, $2, $3, 0), ($1, $4, $5, 0)
            """, telegram_id, "Naqd", "cash", "Karta", "card")

async def is_reply_kb_shown(telegram_id: int) -> bool:
    """VAZIFA 6: doimiy pastki menyu (ReplyKeyboard) bu foydalanuvchiga
    allaqachon ko'rsatilganmi — DB'da saqlanadi.
    MUHIM: avval bu bayroq faqat context.user_data'da (RAM'da) saqlanardi.
    Bot Render'da qayta ishga tushganda (deploy, uyquga ketib uyg'onish,
    xotira yetishmasligi) barcha context.user_data tozalanadi — bayroq
    "ko'rsatilmagan" holatga qaytadi va foydalanuvchi keyingi safar
    "🏠 Bosh menyu" tugmasini bossa (yoki boshqa gate'lardan o'tsa) menyu
    yana qayta yuboriladi. Aynan shu SABABDAN foydalanuvchi "Bosh menyu
    bir necha marta ketma-ket takrorlandi" muammosini ko'rgan. DB'ga
    ko'chirish bu muammoni butunlay bartaraf etadi, chunki jarayon qayta
    ishga tushishidan qat'iy nazar ma'lumot saqlanib qoladi."""
    async with db_pool.acquire() as conn:
        val = await conn.fetchval(
            "SELECT reply_kb_shown FROM users WHERE telegram_id = $1", telegram_id)
    return bool(val)

async def mark_reply_kb_shown(telegram_id: int):
    """is_reply_kb_shown() bilan bir juftlikda ishlaydi — DB'ga yozadi."""
    async with db_pool.acquire() as conn:
        await conn.execute(
            "UPDATE users SET reply_kb_shown = TRUE WHERE telegram_id = $1",
            telegram_id)

# ===================== STREAK (BOSQICH 4) =====================
# "Kun yopish" — tranzaksiya kiritish EMAS, kunni sanaydi. Kun yopilgan
# hisoblanadi: kamida 1 ta tranzaksiya kiritilsa YOKI "Bugun xarajat
# bo'lmadi" tugmasi bosilsa. Har oyga 2 ta muzlatish kuni beriladi.

STREAK_MILESTONES = (7, 30, 100)

async def _get_or_create_streak_row(conn, telegram_id: int):
    row = await conn.fetchrow(
        "SELECT * FROM user_streaks WHERE telegram_id = $1", telegram_id)
    if row is None:
        row = await conn.fetchrow("""
            INSERT INTO user_streaks (telegram_id, current_streak, longest_streak, freezes_left)
            VALUES ($1, 0, 0, 2)
            RETURNING *
        """, telegram_id)
    return row

async def close_streak_day(telegram_id: int) -> dict:
    """Bugungi kunni 'yopilgan' deb belgilaydi (idempotent — kuniga bir marta
    real o'zgarish qiladi). Qaytaradi:
    {"changed": bool, "streak": int, "freeze_used": int, "milestone": int|None,
     "broken": bool, "freezes_left": int}
    """
    tz = pytz.timezone("Asia/Tashkent")
    today = datetime.now(tz).date()
    this_month = today.strftime("%Y-%m")

    async with db_pool.acquire() as conn:
        async with conn.transaction():
            row = await _get_or_create_streak_row(conn, telegram_id)

            if row["last_closed_date"] == today:
                return {
                    "changed": False, "streak": row["current_streak"],
                    "freeze_used": 0, "milestone": None, "broken": False,
                    "freezes_left": row["freezes_left"],
                }

            freezes_left = row["freezes_left"]
            freeze_month = row["freeze_month"]
            if freeze_month != this_month:
                freezes_left = 2
                freeze_month = this_month

            freeze_used = 0
            broken = False

            if row["last_closed_date"] is None:
                new_streak = 1
            else:
                gap_days = (today - row["last_closed_date"]).days - 1  # o'tkazib yuborilgan kunlar
                if gap_days <= 0:
                    new_streak = row["current_streak"] + 1
                elif gap_days <= freezes_left:
                    freeze_used = gap_days
                    freezes_left -= gap_days
                    new_streak = row["current_streak"] + 1
                else:
                    broken = True
                    new_streak = 1

            longest = max(row["longest_streak"], new_streak)
            milestone = new_streak if new_streak in STREAK_MILESTONES else None

            await conn.execute("""
                UPDATE user_streaks
                SET current_streak = $1, longest_streak = $2, last_closed_date = $3,
                    freezes_left = $4, freeze_month = $5
                WHERE telegram_id = $6
            """, new_streak, longest, today, freezes_left, freeze_month, telegram_id)

            # Kun yopildi — eslatma javobsizlik hisoblagichini nolga tushiramiz
            await conn.execute(
                "UPDATE users SET reminder_miss_streak = 0 WHERE telegram_id = $1",
                telegram_id)

            return {
                "changed": True, "streak": new_streak, "freeze_used": freeze_used,
                "milestone": milestone, "broken": broken, "freezes_left": freezes_left,
            }

async def get_current_streak(telegram_id: int) -> int:
    """/start ekrani uchun — hech narsani YOZMASDAN joriy streakni hisoblaydi.
    close_streak_day() bilan bir xil bo'shliq+muzlatish mantig'ini qo'llaydi,
    lekin faqat o'qiydi (DB'ga yozmaydi — haqiqiy yopilish faqat foydalanuvchi
    biror amal qilganda close_streak_day() orqali qayd etiladi)."""
    async with db_pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT current_streak, last_closed_date, freezes_left, freeze_month "
            "FROM user_streaks WHERE telegram_id = $1", telegram_id)
        if not row or row["last_closed_date"] is None:
            return 0

        tz = pytz.timezone("Asia/Tashkent")
        today = datetime.now(tz).date()
        this_month = today.strftime("%Y-%m")

        if row["last_closed_date"] == today:
            return row["current_streak"]

        gap_days = (today - row["last_closed_date"]).days - 1
        if gap_days <= 0:
            return row["current_streak"]

        freezes_left = row["freezes_left"] if row["freeze_month"] == this_month else 2
        return row["current_streak"] if gap_days <= freezes_left else 0

async def notify_streak_result(bot, telegram_id: int, result: dict):
    """Faqat e'tiborga molik holatlarda (muzlatish ishlatildi yoki yubileyga
    yetdi) alohida xabar yuboradi — har kuni spam qilmaslik uchun."""
    if not result["changed"]:
        return
    try:
        if result["freeze_used"] > 0:
            kun = "kun" if result["freeze_used"] == 1 else "kun"
            await bot.send_message(
                chat_id=telegram_id,
                text=(
                    f"🧊 {result['freeze_used']} {kun} yozuv kiritmadingiz, "
                    f"lekin muzlatish ishlatildi.\n"
                    f"🔥 Seriya davom etmoqda: {result['streak']} kun\n"
                    f"Qolgan muzlatish: {result['freezes_left']}"
                )
            )
        elif result["milestone"]:
            await bot.send_message(
                chat_id=telegram_id,
                text=(
                    f"🎉 Tabriklaymiz! Siz {result['milestone']} kun ketma-ket "
                    f"moliyangizni kuzatib bordingiz! 🔥"
                )
            )
    except Exception as e:
        logger.warning(f"Streak xabari yuborilmadi ({telegram_id}): {e}")

async def is_user_premium(telegram_id: int) -> bool:
    async with db_pool.acquire() as conn:
        row = await conn.fetchrow("""
            SELECT registered_at, premium_until, is_premium
            FROM users WHERE telegram_id = $1
        """, telegram_id)
        if not row:
            return False
        if row["is_premium"] and row["premium_until"]:
            if row["premium_until"] > datetime.now():
                return True
        trial_end = row["registered_at"] + timedelta(days=7)
        return datetime.now() < trial_end

async def get_trial_days_left(telegram_id: int) -> int:
    async with db_pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT registered_at FROM users WHERE telegram_id = $1", telegram_id
        )
        if not row:
            return 0
        trial_end = row["registered_at"] + timedelta(days=7)
        delta = trial_end - datetime.now()
        return max(0, delta.days)

async def activate_premium(telegram_id: int, days: int):
    """Premiumni `days` kunga uzaytiradi. Faol premium bo'lsa — qolgan
    muddat ustiga qo'shiladi (avval NOW()'dan hisoblanib, muddatidan oldin
    to'lagan foydalanuvchi qolgan kunlarini yo'qotardi). Yangi
    premium_until'ni qaytaradi."""
    async with db_pool.acquire() as conn:
        return await conn.fetchval("""
            UPDATE users
            SET is_premium = TRUE,
                premium_until = (CASE
                    WHEN is_premium AND premium_until > NOW() THEN premium_until
                    ELSE NOW()
                END) + ($1 || ' days')::INTERVAL
            WHERE telegram_id = $2
            RETURNING premium_until
        """, str(days), telegram_id)

async def get_budget(telegram_id: int) -> float:
    async with db_pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT budget FROM users WHERE telegram_id = $1", telegram_id
        )
        return float(row["budget"]) if row else 0.0

async def set_budget(telegram_id: int, amount: float):
    async with db_pool.acquire() as conn:
        await conn.execute(
            "UPDATE users SET budget = $1 WHERE telegram_id = $2",
            amount, telegram_id
        )

async def add_transaction(telegram_id: int, txn_type: str,
                          amount: float, category: str, note: str,
                          balance_id: int = None, date: "datetime | None" = None,
                          category_id: int = None) -> int:
    """Tranzaksiya qo'shish + balansni yangilash. id qaytaradi.
    date berilsa (masalan 'kecha' kabi nisbiy sana aniqlangan bo'lsa) —
    tranzaksiya shu sana bilan yoziladi, aks holda hozirgi vaqt (NOW()).
    category_id — MCP Bosqich 2 (add_transaction v2) uchun; berilmasa
    (eski chaqiruvchilar, hali category_id'ga o'tmagan) NULL qoladi,
    transactions.category (matn) ustuni har doim to'ldiriladi."""
    async with db_pool.acquire() as conn:
        async with conn.transaction():
            if date is not None:
                tx_id = await conn.fetchval("""
                    INSERT INTO transactions (telegram_id, type, amount, category, category_id, note, balance_id, date)
                    VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
                    RETURNING id
                """, telegram_id, txn_type, amount, category, category_id, note, balance_id, date)
            else:
                tx_id = await conn.fetchval("""
                    INSERT INTO transactions (telegram_id, type, amount, category, category_id, note, balance_id)
                    VALUES ($1, $2, $3, $4, $5, $6, $7)
                    RETURNING id
                """, telegram_id, txn_type, amount, category, category_id, note, balance_id)

            if balance_id:
                # AND telegram_id = $3 — xavfsizlik: balance_id foydalanuvchi
                # terisidagi tugma callback_data'sidan keladi, u esa Telegram
                # tomonidan hech qanday egalikka bog'lanmagan (soxta callback_data
                # yuborib boshqa foydalanuvchining balansini o'zgartirib
                # bo'lmasligi uchun filtr shart).
                if txn_type == "income":
                    await conn.execute(
                        "UPDATE balances SET amount = amount + $1 WHERE id = $2 AND telegram_id = $3",
                        amount, balance_id, telegram_id)
                else:
                    await conn.execute(
                        "UPDATE balances SET amount = amount - $1 WHERE id = $2 AND telegram_id = $3",
                        amount, balance_id, telegram_id)
            invalidate_start_cache(telegram_id)
            return tx_id

async def get_transaction(telegram_id: int, tx_id: int):
    async with db_pool.acquire() as conn:
        return await conn.fetchrow(
            "SELECT id, type, amount, category, category_id, note, balance_id, date, created_at "
            "FROM transactions WHERE id = $1 AND telegram_id = $2 AND is_deleted = FALSE",
            tx_id, telegram_id)

async def count_transactions(telegram_id: int) -> int:
    async with db_pool.acquire() as conn:
        return await conn.fetchval(
            "SELECT COUNT(*) FROM transactions WHERE telegram_id = $1", telegram_id)

async def get_today_transactions(telegram_id: int) -> list:
    async with db_pool.acquire() as conn:
        rows = await conn.fetch(f"""
            SELECT type, amount, category, note, date
            FROM transactions
            WHERE telegram_id = $1
              AND is_deleted = FALSE
              AND DATE({_tz_col('date')}) = DATE(NOW() AT TIME ZONE 'Asia/Tashkent')
            ORDER BY date DESC
        """, telegram_id)
        return [dict(r) for r in rows]

async def delete_transaction(telegram_id: int, tx_id: int) -> bool:
    async with db_pool.acquire() as conn:
        async with conn.transaction():
            tx = await conn.fetchrow(
                "SELECT type, amount, balance_id FROM transactions "
                "WHERE id = $1 AND telegram_id = $2", tx_id, telegram_id)
            if not tx:
                return False
            # balans effektini orqaga qaytaramiz (AND telegram_id — pastga qarang)
            if tx["balance_id"]:
                if tx["type"] == "income":
                    await conn.execute(
                        "UPDATE balances SET amount = amount - $1 WHERE id = $2 AND telegram_id = $3",
                        tx["amount"], tx["balance_id"], telegram_id)
                else:
                    await conn.execute(
                        "UPDATE balances SET amount = amount + $1 WHERE id = $2 AND telegram_id = $3",
                        tx["amount"], tx["balance_id"], telegram_id)
            await conn.execute("DELETE FROM transactions WHERE id = $1 AND telegram_id = $2",
                               tx_id, telegram_id)
            invalidate_start_cache(telegram_id)
            return True

async def update_transaction(telegram_id: int, tx_id: int,
                             new_amount=None, new_type=None, new_category=None,
                             new_category_id=None, new_note=None, new_date=None) -> bool:
    """Faqat berilgan maydonlar yangilanadi. Balans (balance_id) BU YERDA
    o'zgartirilmaydi — balans/hisob almashtirish kerak bo'lsa
    replace_transaction() dan foydalaning (MCP Bosqich 2)."""
    async with db_pool.acquire() as conn:
        async with conn.transaction():
            tx = await conn.fetchrow(
                "SELECT type, amount, category, category_id, balance_id FROM transactions "
                "WHERE id = $1 AND telegram_id = $2 AND is_deleted = FALSE", tx_id, telegram_id)
            if not tx:
                return False

            old_type, old_amt, bal_id = tx["type"], float(tx["amount"]), tx["balance_id"]
            f_type    = new_type or old_type
            f_amt     = float(new_amount) if new_amount is not None else old_amt
            f_cat     = new_category if new_category is not None else tx["category"]
            f_cat_id  = new_category_id if new_category_id is not None else tx["category_id"]

            if bal_id:
                # eski effektni qaytar (AND telegram_id — pastga qarang)
                if old_type == "income":
                    await conn.execute(
                        "UPDATE balances SET amount = amount - $1 WHERE id = $2 AND telegram_id = $3",
                        old_amt, bal_id, telegram_id)
                else:
                    await conn.execute(
                        "UPDATE balances SET amount = amount + $1 WHERE id = $2 AND telegram_id = $3",
                        old_amt, bal_id, telegram_id)
                # yangi effektni qo'lla
                if f_type == "income":
                    await conn.execute(
                        "UPDATE balances SET amount = amount + $1 WHERE id = $2 AND telegram_id = $3",
                        f_amt, bal_id, telegram_id)
                else:
                    await conn.execute(
                        "UPDATE balances SET amount = amount - $1 WHERE id = $2 AND telegram_id = $3",
                        f_amt, bal_id, telegram_id)

            if new_note is not None and new_date is not None:
                await conn.execute(
                    "UPDATE transactions SET type = $1, amount = $2, category = $3, "
                    "category_id = $4, note = $5, date = $6 WHERE id = $7 AND telegram_id = $8",
                    f_type, f_amt, f_cat, f_cat_id, new_note, new_date, tx_id, telegram_id)
            elif new_note is not None:
                await conn.execute(
                    "UPDATE transactions SET type = $1, amount = $2, category = $3, "
                    "category_id = $4, note = $5 WHERE id = $6 AND telegram_id = $7",
                    f_type, f_amt, f_cat, f_cat_id, new_note, tx_id, telegram_id)
            elif new_date is not None:
                await conn.execute(
                    "UPDATE transactions SET type = $1, amount = $2, category = $3, "
                    "category_id = $4, date = $5 WHERE id = $6 AND telegram_id = $7",
                    f_type, f_amt, f_cat, f_cat_id, new_date, tx_id, telegram_id)
            else:
                await conn.execute(
                    "UPDATE transactions SET type = $1, amount = $2, category = $3, "
                    "category_id = $4 WHERE id = $5 AND telegram_id = $6",
                    f_type, f_amt, f_cat, f_cat_id, tx_id, telegram_id)
            invalidate_start_cache(telegram_id)
            return True

async def soft_delete_transaction(telegram_id: int, tx_id: int) -> bool:
    """MCP delete_transaction uchun — qator FIZIK o'chirilmaydi
    (is_deleted = TRUE), balans effekti esa qaytariladi. Telegram
    botning o'z 'O'chirish' tugmasi hamon delete_transaction() (fizik
    o'chirish + 15 soniyalik undo-kesh) orqali ishlaydi — bu yerga
    tegishli emas."""
    async with db_pool.acquire() as conn:
        async with conn.transaction():
            tx = await conn.fetchrow(
                "SELECT type, amount, balance_id FROM transactions "
                "WHERE id = $1 AND telegram_id = $2 AND is_deleted = FALSE", tx_id, telegram_id)
            if not tx:
                return False
            if tx["balance_id"]:
                if tx["type"] == "income":
                    await conn.execute(
                        "UPDATE balances SET amount = amount - $1 WHERE id = $2 AND telegram_id = $3",
                        tx["amount"], tx["balance_id"], telegram_id)
                else:
                    await conn.execute(
                        "UPDATE balances SET amount = amount + $1 WHERE id = $2 AND telegram_id = $3",
                        tx["amount"], tx["balance_id"], telegram_id)
            await conn.execute(
                "UPDATE transactions SET is_deleted = TRUE WHERE id = $1 AND telegram_id = $2",
                tx_id, telegram_id)
            invalidate_start_cache(telegram_id)
            return True

async def replace_transaction(telegram_id: int, tx_id: int, txn_type: str, amount: float,
                              category: str, category_id: "int | None", note: str,
                              balance_id: "int | None", tx_date: "datetime | None" = None) -> "int | None":
    """Eskisini soft-delete qiladi (balans effekti qaytariladi) va bitta
    DB tranzaksiyasi ichida yangisini yaratadi (balans/hisob va boshqa
    barcha maydonlar butunlay almashtiriladi). Yangi tranzaksiya id'sini
    qaytaradi, eskisi topilmasa None."""
    async with db_pool.acquire() as conn:
        async with conn.transaction():
            old = await conn.fetchrow(
                "SELECT type, amount, balance_id FROM transactions "
                "WHERE id = $1 AND telegram_id = $2 AND is_deleted = FALSE", tx_id, telegram_id)
            if not old:
                return None
            if old["balance_id"]:
                if old["type"] == "income":
                    await conn.execute(
                        "UPDATE balances SET amount = amount - $1 WHERE id = $2 AND telegram_id = $3",
                        old["amount"], old["balance_id"], telegram_id)
                else:
                    await conn.execute(
                        "UPDATE balances SET amount = amount + $1 WHERE id = $2 AND telegram_id = $3",
                        old["amount"], old["balance_id"], telegram_id)
            await conn.execute(
                "UPDATE transactions SET is_deleted = TRUE WHERE id = $1 AND telegram_id = $2",
                tx_id, telegram_id)

            if tx_date is not None:
                new_id = await conn.fetchval("""
                    INSERT INTO transactions (telegram_id, type, amount, category, category_id, note, balance_id, date)
                    VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
                    RETURNING id
                """, telegram_id, txn_type, amount, category, category_id, note, balance_id, tx_date)
            else:
                new_id = await conn.fetchval("""
                    INSERT INTO transactions (telegram_id, type, amount, category, category_id, note, balance_id)
                    VALUES ($1, $2, $3, $4, $5, $6, $7)
                    RETURNING id
                """, telegram_id, txn_type, amount, category, category_id, note, balance_id)

            if balance_id:
                if txn_type == "income":
                    await conn.execute(
                        "UPDATE balances SET amount = amount + $1 WHERE id = $2 AND telegram_id = $3",
                        amount, balance_id, telegram_id)
                else:
                    await conn.execute(
                        "UPDATE balances SET amount = amount - $1 WHERE id = $2 AND telegram_id = $3",
                        amount, balance_id, telegram_id)
            invalidate_start_cache(telegram_id)
            return new_id

async def log_category_correction(telegram_id: int, original_text: str,
                                    ai_category: str, corrected_category: str):
    """VAZIFA 3: foydalanuvchi tranzaksiya kategoriyasini qo'lda tuzatganda
    shu yerga yoziladi — kelajakda lug'atni/promptni kengaytirish uchun
    manba bo'ladi. Xatolik bo'lsa ham asosiy oqimni to'xtatmaydi."""
    try:
        async with db_pool.acquire() as conn:
            await conn.execute(
                "INSERT INTO category_corrections "
                "(telegram_id, original_text, ai_category, corrected_category) "
                "VALUES ($1, $2, $3, $4)",
                telegram_id, original_text or "", ai_category, corrected_category
            )
    except Exception as e:
        logger.warning(f"category_corrections yozib bo'lmadi: {e}")

async def get_recent_transactions(telegram_id: int, limit: int = 8):
    async with db_pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT id, type, amount, category, note, date FROM transactions "
            "WHERE telegram_id = $1 AND is_deleted = FALSE ORDER BY date DESC LIMIT $2",
            telegram_id, limit)
        return [dict(r) for r in rows]

async def get_month_transactions(telegram_id: int) -> list:
    async with db_pool.acquire() as conn:
        rows = await conn.fetch(f"""
            SELECT t.id, t.type, t.amount, t.category, t.category_id, t.note, t.date, b.name AS balance_name
            FROM transactions t
            LEFT JOIN balances b ON t.balance_id = b.id
            WHERE t.telegram_id = $1
              AND t.is_deleted = FALSE
              AND DATE_TRUNC('month', {_tz_col('t.date')}) = DATE_TRUNC('month', NOW() AT TIME ZONE 'Asia/Tashkent')
            ORDER BY t.date DESC
        """, telegram_id)
        return [dict(r) for r in rows]

async def get_transactions_by_month(telegram_id: int, year: int, month: int) -> list:
    async with db_pool.acquire() as conn:
        rows = await conn.fetch(f"""
            SELECT t.id, t.type, t.amount, t.category, t.category_id, t.note, t.date, b.name AS balance_name
            FROM transactions t
            LEFT JOIN balances b ON t.balance_id = b.id
            WHERE t.telegram_id = $1
              AND t.is_deleted = FALSE
              AND EXTRACT(YEAR FROM {_tz_col('t.date')}) = $2
              AND EXTRACT(MONTH FROM {_tz_col('t.date')}) = $3
            ORDER BY t.date DESC
        """, telegram_id, year, month)
        return [dict(r) for r in rows]

async def get_available_months(telegram_id: int) -> list:
    async with db_pool.acquire() as conn:
        rows = await conn.fetch("""
            SELECT DISTINCT
                EXTRACT(YEAR FROM date)::int AS year,
                EXTRACT(MONTH FROM date)::int AS month
            FROM transactions
            WHERE telegram_id = $1
              AND date >= NOW() - INTERVAL '6 months'
            ORDER BY year DESC, month DESC
        """, telegram_id)
        return [dict(r) for r in rows]

async def get_transactions_by_date_range(telegram_id: int, start_date, end_date) -> list:
    async with db_pool.acquire() as conn:
        rows = await conn.fetch(f"""
            SELECT t.id, t.type, t.amount, t.category, t.category_id, t.note, t.date, b.name AS balance_name
            FROM transactions t
            LEFT JOIN balances b ON t.balance_id = b.id
            WHERE t.telegram_id = $1
              AND t.is_deleted = FALSE
              AND DATE({_tz_col('t.date')}) >= $2
              AND DATE({_tz_col('t.date')}) <= $3
            ORDER BY t.date DESC
        """, telegram_id, start_date, end_date)
        return [dict(r) for r in rows]

async def clear_month_transactions(telegram_id: int):
    async with db_pool.acquire() as conn:
        await conn.execute(f"""
            DELETE FROM transactions
            WHERE telegram_id = $1
              AND DATE_TRUNC('month', {_tz_col('date')}) = DATE_TRUNC('month', NOW() AT TIME ZONE 'Asia/Tashkent')
        """, telegram_id)

async def add_debt(telegram_id: int, person_name: str, amount: float,
                   direction: str, due_date=None, note: str = "", balance_id: int = None):
    async with db_pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute("""
                INSERT INTO debts (telegram_id, person_name, amount, direction, due_date, note, balance_id)
                VALUES ($1, $2, $3, $4, $5, $6, $7)
            """, telegram_id, person_name, amount, direction, due_date, note, balance_id)
            if balance_id:
                delta = -amount if direction == "gave" else amount
                await conn.execute(
                    "UPDATE balances SET amount = amount + $1 WHERE id = $2 AND telegram_id = $3",
                    delta, balance_id, telegram_id
                )

async def get_debts(telegram_id: int) -> list:
    async with db_pool.acquire() as conn:
        rows = await conn.fetch("""
            SELECT id, person_name, amount, direction, due_date, is_paid, note, created_at, balance_id
            FROM debts
            WHERE telegram_id = $1 AND is_paid = FALSE
            ORDER BY due_date ASC NULLS LAST, created_at DESC
        """, telegram_id)
        return [dict(r) for r in rows]

async def build_debts_screen(telegram_id: int):
    """Qarzlar ro'yxati matni + tugmalari (callback va ReplyKeyboard yo'lidan
    bir xilda qayta ishlatiladi)."""
    debts = await get_debts(telegram_id)
    gave  = [d for d in debts if d["direction"] == "gave"]
    took  = [d for d in debts if d["direction"] == "took"]

    msg = "💸 <b>Qarzlar ro'yxati</b>\n\n"
    if gave:
        total_gave = sum(float(d["amount"]) for d in gave)
        msg += f"🔴 <b>Men berganlar</b>:\n"
        msg += f"Jami: <b>{format_money(total_gave)}</b>\n\n"
        for d in gave:
            due = f" | 📅 {d['due_date'].strftime('%d.%m.%Y')}" if d["due_date"] else ""
            msg += f"👤 {d['person_name']} — <b>{format_money(float(d['amount']))}</b>{due}\n"
        msg += "\n"
    if took:
        total_took = sum(float(d["amount"]) for d in took)
        msg += f"🟢 <b>Men olganlar</b>:\n"
        msg += f"Jami: <b>{format_money(total_took)}</b>\n\n"
        for d in took:
            due = f" | 📅 {d['due_date'].strftime('%d.%m.%Y')}" if d["due_date"] else ""
            msg += f"👤 {d['person_name']} — <b>{format_money(float(d['amount']))}</b>{due}\n"
    if not debts:
        msg += "✅ Hozircha qarz yo'q!"

    markup = InlineKeyboardMarkup([
        [InlineKeyboardButton("➕ Yangi qarz", callback_data="add_debt")],
        [InlineKeyboardButton("✅ Qarz to'landi", callback_data="debt_paid_list")],
        [InlineKeyboardButton("🔙 Bosh menyu", callback_data="back_main")],
    ])
    return msg, markup

async def build_debts_report_section(telegram_id: int) -> str:
    """VAZIFA 4: hisobot ekranlariga qo'shiladigan '🤝 Oldi-berdilar' bo'limi.
    Qarz — chiqim EMAS, shuning uchun statistikaga aralashtirilmaydi, lekin
    foydalanuvchi buni ko'rishi kerak. Ochiq qarz umuman bo'lmasa — bo'sh
    matn qaytaradi (bo'lim ko'rsatilmaydi)."""
    debts = await get_debts(telegram_id)
    if not debts:
        return ""
    gave = [d for d in debts if d["direction"] == "gave"]
    took = [d for d in debts if d["direction"] == "took"]
    gave_total = sum(float(d["amount"]) for d in gave)
    took_total = sum(float(d["amount"]) for d in took)
    gave_people = len({d["person_name"] for d in gave})
    took_people = len({d["person_name"] for d in took})

    lines = ["\n🤝 <b>Oldi-berdilar</b>"]
    if gave:
        lines.append(f"  Berilgan qarzlar: {format_money(gave_total)} ({gave_people} kishiga)")
    if took:
        lines.append(f"  Olingan qarzlar: {format_money(took_total)} ({took_people} kishidan)")
    return "\n".join(lines) + "\n"


async def mark_debt_paid(telegram_id: int, debt_id: int, return_balance_id: int = None) -> bool:
    """telegram_id majburiy — debt_id va return_balance_id ikkalasi ham
    Telegram callback_data'dan keladi (egalikka bog'lanmagan, soxta
    callback_data yuborish orqali boshqa foydalanuvchining qarzi/balansini
    o'zgartirishning oldini olish uchun har ikkalasi ham shu user'ga tegishli
    ekani SQL darajasida tekshiriladi). Qarz topilmasa/boshqaga tegishli
    bo'lsa False qaytaradi."""
    async with db_pool.acquire() as conn:
        async with conn.transaction():
            debt = await conn.fetchrow(
                "SELECT amount, direction FROM debts WHERE id = $1 AND telegram_id = $2",
                debt_id, telegram_id
            )
            if not debt:
                return False
            await conn.execute(
                "UPDATE debts SET is_paid = TRUE WHERE id = $1 AND telegram_id = $2",
                debt_id, telegram_id
            )
            if return_balance_id:
                # "gave" → they return → I receive → add; "took" → I return → I pay → deduct
                delta = float(debt["amount"]) if debt["direction"] == "gave" else -float(debt["amount"])
                await conn.execute(
                    "UPDATE balances SET amount = amount + $1 WHERE id = $2 AND telegram_id = $3",
                    delta, return_balance_id, telegram_id
                )
            return True

async def partial_return_debt(telegram_id: int, debt_id: int, amount: float,
                               return_balance_id: int = None) -> "dict | None":
    """Qarzning bir qismini yopadi. amount qolgan summadan katta/teng bo'lsa
    — to'liq yopiladi (is_paid=TRUE). Aks holda debts.amount kamayadi,
    is_paid FALSE qoladi. Qaytaradi: {"applied", "remaining", "fully_paid"}
    yoki qarz topilmasa/yopilgan bo'lsa None."""
    async with db_pool.acquire() as conn:
        async with conn.transaction():
            debt = await conn.fetchrow(
                "SELECT amount, direction FROM debts "
                "WHERE id = $1 AND telegram_id = $2 AND is_paid = FALSE",
                debt_id, telegram_id)
            if not debt:
                return None

            remaining     = float(debt["amount"])
            applied       = min(amount, remaining)
            new_remaining = remaining - applied
            fully_paid    = new_remaining <= 0.0000001

            if fully_paid:
                await conn.execute(
                    "UPDATE debts SET amount = 0, is_paid = TRUE WHERE id = $1 AND telegram_id = $2",
                    debt_id, telegram_id)
                new_remaining = 0.0
            else:
                await conn.execute(
                    "UPDATE debts SET amount = $1 WHERE id = $2 AND telegram_id = $3",
                    new_remaining, debt_id, telegram_id)

            if return_balance_id:
                # "gave" → ular qisman qaytardi → men oldim → qo'shiladi;
                # "took" → men qisman qaytardim → men to'ladim → yechiladi
                delta = applied if debt["direction"] == "gave" else -applied
                await conn.execute(
                    "UPDATE balances SET amount = amount + $1 WHERE id = $2 AND telegram_id = $3",
                    delta, return_balance_id, telegram_id)

            return {"applied": applied, "remaining": new_remaining, "fully_paid": fully_paid}

def _match_debts_by_person(debts: list, person: "str | None") -> list:
    """Ism berilgan bo'lsa — FAQAT o'sha odamning ochiq qarzlarini qaytaradi
    (katta-kichik harfga sezgir emas). Mos kelmasa — bo'sh ro'yxat (chaqiruvchi
    buni 'bu odam uchun ochiq qarz yo'q' deb talqin qiladi).
    Ism berilmasa — barcha ochiq qarzlarni qaytaradi."""
    if not person:
        return debts
    person_norm = person.strip().lower()
    return [d for d in debts if d["person_name"].strip().lower() == person_norm]


def debt_pick_keyboard(debts: list, back_callback: str = "debts") -> InlineKeyboardMarkup:
    """Bir nechta qarzdan birini tanlash klaviaturasi (VAZIFA 4: debt_repay
    bir nechta nomzodga mos kelganda ham, qo'lda 'Qarz to'landi' ro'yxatida
    ham ishlatiladi)."""
    buttons = []
    for d in debts:
        direction = "🔴" if d["direction"] == "gave" else "🟢"
        label = f"{direction} {d['person_name']} — {format_money(float(d['amount']))}"
        buttons.append([InlineKeyboardButton(label, callback_data=f"mark_paid_{d['id']}")])
    buttons.append([InlineKeyboardButton("🔙 Orqaga", callback_data=back_callback)])
    return InlineKeyboardMarkup(buttons)


def debt_balance_prompt(debt: dict, balances: list) -> "tuple[str, InlineKeyboardMarkup]":
    """Bitta qarzni yopishdan oldin 'qaysi balansga' so'rovi (matn+tugmalar)."""
    direction = debt["direction"]
    amount    = float(debt["amount"])
    person    = debt["person_name"]
    debt_id   = debt["id"]
    emoji     = "🔴" if direction == "gave" else "🟢"
    question  = ("💰 Pul <b>qaysi hisobga tushdi</b>?" if direction == "gave"
                 else "💳 <b>Qaysi hisobdan</b> qaytardingiz?")

    msg = (
        f"{emoji} <b>{html.escape(str(person))}</b> — <b>{format_money(amount)}</b>\n\n"
        f"{question}"
    )
    buttons = []
    for b in balances:
        type_emoji = BALANCE_TYPES.get(b["type"], "📦").split()[0]
        label = f"{type_emoji} {b['name']} — {format_money(float(b['amount']))}"
        buttons.append([InlineKeyboardButton(label, callback_data=f"debt_ret_bal_{debt_id}_{b['id']}")])
    buttons.append([InlineKeyboardButton("⏭️ Hisobga yozilmasin", callback_data=f"debt_ret_no_bal_{debt_id}")])
    buttons.append([InlineKeyboardButton("🔙 Orqaga", callback_data="debt_paid_list")])
    return msg, InlineKeyboardMarkup(buttons)


async def check_due_debts(telegram_id: int) -> list:
    """/start ekranida qarz eslatmasi ko'rsatish uchun.
    30 kun ichida yoki kechikkan qarzlarni qaytaradi."""
    async with db_pool.acquire() as conn:
        rows = await conn.fetch("""
            SELECT id, person_name, amount, direction, due_date,
                   (due_date - CURRENT_DATE) AS days_left
            FROM debts
            WHERE telegram_id = $1
              AND is_paid = FALSE
              AND due_date IS NOT NULL
              AND (
                  (due_date - CURRENT_DATE) <= 30
              )
            ORDER BY due_date ASC
        """, telegram_id)
        return [dict(r) for r in rows]

async def get_balances(telegram_id: int) -> list:
    async with db_pool.acquire() as conn:
        rows = await conn.fetch("""
            SELECT id, name, type, amount, target_amount
            FROM balances
            WHERE telegram_id = $1
            ORDER BY created_at ASC
        """, telegram_id)
        return [dict(r) for r in rows]

def _savings_progress_bar(amount: float, target: float, width: int = 10) -> str:
    """Jamg'arma progress-barini Unicode bloklar bilan chizadi (masalan
    "▓▓▓▓▓▓░░░░ 62%"). target <= 0 bo'lsa bo'sh qator qaytaradi."""
    if not target or target <= 0:
        return ""
    pct = max(0.0, min(amount / target, 1.0))
    filled = round(pct * width)
    bar = "▓" * filled + "░" * (width - filled)
    return f"{bar} {round(pct * 100)}%"

# ===================== OYLIK PROGNOZ (BOSQICH 3, deterministik) =====================

def _forecast_local_day(tx: dict) -> int:
    tz = pytz.timezone("Asia/Tashkent")
    return tx["date"].astimezone(tz).day

def _forecast_find_match(cands: list, ttype: str, category: str, amount: float):
    """Tur+kategoriya bir xil va summa ±20% ichida bo'lgan birinchi nomzodni topadi."""
    if amount == 0:
        return None
    for c in cands:
        if c["type"] != ttype or c["category"] != category:
            continue
        camt = float(c["amount"])
        if abs(camt - amount) / amount <= 0.20:
            return c
    return None

async def calculate_monthly_forecast(telegram_id: int) -> dict:
    """Oy oxiri balans prognozini hisoblaydi — TO'LIQ deterministik (Python),
    LLM ishlatilmaydi. Qaytadi:
    {"available": False, "reason": "too_early"|"not_enough_history"} yoki
    {"available": True, "low": .., "high": .., "daily_median": .., "remaining_days": ..}
    """
    tz = pytz.timezone("Asia/Tashkent")
    today = datetime.now(tz).date()

    if today.day <= 10:
        return {"available": False, "reason": "too_early"}

    available_months = await get_available_months(telegram_id)
    if len(available_months) < 2:
        return {"available": False, "reason": "not_enough_history"}

    # Oxirgi 3 to'liq oy (joriy oy kirmaydi): months[0] = eng so'nggisi (M-1)
    months = []
    y, m = today.year, today.month
    for _ in range(3):
        m -= 1
        if m == 0:
            m = 12
            y -= 1
        months.append((y, m))

    m1_txns = await get_transactions_by_month(telegram_id, *months[0])
    m2_txns = await get_transactions_by_month(telegram_id, *months[1])
    m3_txns = await get_transactions_by_month(telegram_id, *months[2])

    # 1) Takrorlanuvchi tranzaksiyalarni aniqlash: M-1 dagi har bir amaliyot
    # uchun M-2 va M-3 da (±20% summa, ±5 kun) mos tushuvchi juftlik izlaymiz.
    recurring = []
    for t in m1_txns:
        ttype, cat, amt = t["type"], t["category"], float(t["amount"])
        if amt == 0:
            continue
        match2 = _forecast_find_match(m2_txns, ttype, cat, amt)
        match3 = _forecast_find_match(m3_txns, ttype, cat, amt)
        if not match2 or not match3:
            continue
        d1, d2, d3 = _forecast_local_day(t), _forecast_local_day(match2), _forecast_local_day(match3)
        if abs(d1 - d2) <= 5 and abs(d1 - d3) <= 5:
            recurring.append({"type": ttype, "category": cat, "amount": amt, "target_day": d1})

    # Dublikatlarni olib tashlash (bir xil tur+kategoriya+summa oralig'i)
    seen = set()
    unique_recurring = []
    for r in recurring:
        key = (r["type"], r["category"], round(r["amount"] / 1000))
        if key in seen:
            continue
        seen.add(key)
        unique_recurring.append(r)

    # 2) Joriy oyda takrorlanuvchilar allaqachon sodir bo'lganmi tekshiramiz;
    # bo'lmagan va kutilayotgan kuni hali kelmagan bo'lsa — prognozga qo'shamiz.
    cur_txns = await get_month_transactions(telegram_id)
    days_in_month = cal_module.monthrange(today.year, today.month)[1]

    matched_current_ids = set()
    remaining_income = 0.0
    remaining_expense = 0.0
    for r in unique_recurring:
        match_cur = _forecast_find_match(cur_txns, r["type"], r["category"], r["amount"])
        if match_cur:
            matched_current_ids.add(id(match_cur))
            continue
        target_day = min(r["target_day"], days_in_month)
        if target_day >= today.day:
            if r["type"] == "income":
                remaining_income += r["amount"]
            else:
                remaining_expense += r["amount"]

    # 3) Kunlik oqim: takrorlanuvchilardan tashqari xarajatlar, kun bo'yicha
    daily_totals = {}
    for t in cur_txns:
        if t["type"] != "expense" or id(t) in matched_current_ids:
            continue
        d = _forecast_local_day(t)
        daily_totals[d] = daily_totals.get(d, 0.0) + float(t["amount"])

    series = [daily_totals.get(d, 0.0) for d in range(1, today.day + 1)]
    daily_median = statistics.median(series) if series else 0.0
    daily_stdev  = statistics.stdev(series) if len(series) >= 2 else 0.0

    remaining_days = days_in_month - today.day

    bals = await get_balances(telegram_id)
    total_balance = sum(float(b["amount"]) for b in bals)

    forecast_mid = (
        total_balance + remaining_income - remaining_expense
        - (daily_median * remaining_days)
    )
    margin = daily_stdev * (remaining_days ** 0.5)
    low, high = forecast_mid - margin, forecast_mid + margin
    if low > high:
        low, high = high, low

    return {
        "available": True,
        "low": low,
        "high": high,
        "daily_median": daily_median,
        "remaining_days": remaining_days,
    }

# ===================== AI HEALTH SCORE (BOSQICH 5) =====================
# MUHIM: ball to'liq Python'da deterministik formula bilan hisoblanadi.
# AI FAQAT tayyor raqamlarga asoslanib tushuntirish matnini yozadi —
# ball hech qachon LLM'dan kelmaydi (barqarorlik va ishonchlilik uchun).
#
# ESLATMA: spec "Budjet limitiga rioya" mezonini kategoriya-bo'yicha
# limitlar asosida so'ragan edi, lekin botda faqat BITTA umumiy oylik
# budjet bor (users.budget). Shu sababli bu mezon "umumiy budjetga
# rioya qilish"ga moslashtirildi — foydalanuvchi bilan kelishilgan.

def _clamp(x, lo, hi):
    return max(lo, min(x, hi))

def _health_saving_score(income: float, expense: float) -> float:
    if income <= 0:
        return 0.0
    rate = (income - expense) / income
    return _clamp(rate / 0.30, 0, 1) * 100

def _health_budget_score(expense: float, budget: float):
    """None qaytaradi — budjet o'rnatilmagan bo'lsa (25 ball qolganlarga
    proporsional taqsimlanadi)."""
    if budget <= 0:
        return None
    if expense <= budget:
        return 100.0
    over_pct = (expense - budget) / budget
    return _clamp(100 - over_pct * 100, 0, 100)

def _health_regularity_score(days_with_txn: int, days_elapsed: int) -> float:
    if days_elapsed <= 0:
        return 0.0
    return _clamp(days_with_txn / days_elapsed, 0, 1) * 100

def _health_stability_score(current_expense: float, prev_expenses: list) -> float:
    valid_prev = [e for e in prev_expenses if e > 0]
    if not valid_prev:
        return 100.0  # solishtirish uchun tarix yo'q — neytral yuqori ball
    median_prev = statistics.median(valid_prev)
    if median_prev == 0:
        return 100.0
    deviation = abs(current_expense - median_prev) / median_prev
    return _clamp(100 - (deviation / 0.50) * 100, 0, 100)

def _health_weighted_total(saving: float, budget, regularity: float, stability: float) -> int:
    W_SAVING, W_BUDGET, W_REGULARITY, W_STABILITY = 35, 25, 20, 20
    if budget is None:
        total_other = W_SAVING + W_REGULARITY + W_STABILITY
        w_saving     = W_SAVING     + W_SAVING     / total_other * W_BUDGET
        w_regularity = W_REGULARITY + W_REGULARITY / total_other * W_BUDGET
        w_stability  = W_STABILITY  + W_STABILITY  / total_other * W_BUDGET
        score = (saving * w_saving + regularity * w_regularity + stability * w_stability) / 100
    else:
        score = (
            saving * W_SAVING + budget * W_BUDGET +
            regularity * W_REGULARITY + stability * W_STABILITY
        ) / 100
    return round(_clamp(score, 0, 100))

def _health_distinct_txn_days(txns: list) -> int:
    tz = pytz.timezone("Asia/Tashkent")
    return len({t["date"].astimezone(tz).day for t in txns})

async def _health_trailing_3month_expenses(telegram_id: int, year: int, month: int) -> list:
    """Berilgan oydan OLDINGI 3 oyning jami xarajatlari (median uchun)."""
    results = []
    y, m = year, month
    for _ in range(3):
        m -= 1
        if m == 0:
            m = 12
            y -= 1
        txns = await get_transactions_by_month(telegram_id, y, m)
        results.append(sum(float(t["amount"]) for t in txns if t["type"] == "expense"))
    return results

async def calculate_health_score_for_month(telegram_id: int, year: int, month: int,
                                            days_elapsed: int = None) -> dict:
    """Berilgan oy uchun Health Score'ni hisoblaydi. days_elapsed berilmasa
    oyning to'liq kunlar soni ishlatiladi (o'tgan oylar uchun)."""
    txns = await get_transactions_by_month(telegram_id, year, month)
    income  = sum(float(t["amount"]) for t in txns if t["type"] == "income")
    expense = sum(float(t["amount"]) for t in txns if t["type"] == "expense")

    if days_elapsed is None:
        days_elapsed = cal_module.monthrange(year, month)[1]

    budget = await get_budget(telegram_id)
    prev_expenses = await _health_trailing_3month_expenses(telegram_id, year, month)

    saving     = _health_saving_score(income, expense)
    budget_sc  = _health_budget_score(expense, budget)
    regularity = _health_regularity_score(_health_distinct_txn_days(txns), days_elapsed)
    stability  = _health_stability_score(expense, prev_expenses)

    total = _health_weighted_total(saving, budget_sc, regularity, stability)

    return {
        "total": total,
        "saving": round(saving),
        "budget": round(budget_sc) if budget_sc is not None else None,
        "regularity": round(regularity),
        "stability": round(stability),
        "income": income,
        "expense": expense,
        "txns": txns,
    }

def _health_category_totals(txns: list) -> dict:
    totals = {}
    for t in txns:
        if t["type"] != "expense":
            continue
        cat = t.get("category") or "📦 Boshqa"
        totals[cat] = totals.get(cat, 0) + float(t["amount"])
    return totals

def _health_top_growth_category(cur_txns: list, prev_txns: list):
    """Eng ko'p (% da) oshgan xarajat kategoriyasini topadi.
    (category, growth_pct, growth_amount) yoki (None, 0, 0) qaytaradi."""
    cur_totals  = _health_category_totals(cur_txns)
    prev_totals = _health_category_totals(prev_txns)
    best_cat, best_pct, best_diff = None, 0.0, 0.0
    for cat, cur_amt in cur_totals.items():
        prev_amt = prev_totals.get(cat, 0.0)
        if prev_amt > 0:
            pct = (cur_amt - prev_amt) / prev_amt * 100
        elif cur_amt > 0:
            pct = 100.0
        else:
            continue
        if pct > best_pct:
            best_cat, best_pct, best_diff = cat, pct, cur_amt - prev_amt
    return best_cat, best_pct, best_diff

async def get_health_score_explanation(scores_now: dict, scores_prev: dict,
                                       top_growth_cat, top_growth_pct: float) -> str:
    """Faqat tayyor raqamlarga asoslanib 3 jumlali tushuntirish yozadi.
    Ballni GPT hisoblamaydi — faqat matn yozadi."""

    def _delta(now_val, prev_val):
        if now_val is None or prev_val is None:
            return 0
        return now_val - prev_val

    saving_delta     = _delta(scores_now["saving"], scores_prev["saving"] if scores_prev else scores_now["saving"])
    budget_delta     = _delta(scores_now["budget"], scores_prev["budget"] if scores_prev else scores_now["budget"])
    regularity_delta = _delta(scores_now["regularity"], scores_prev["regularity"] if scores_prev else scores_now["regularity"])
    stability_delta  = _delta(scores_now["stability"], scores_prev["stability"] if scores_prev else scores_now["stability"])

    budget_line = (
        f"- Budjet rioyasi: {scores_now['budget']}/100 ({budget_delta:+d})"
        if scores_now["budget"] is not None
        else "- Budjet rioyasi: budjet o'rnatilmagan (bu mezon boshqalarga taqsimlangan)"
    )
    growth_line = (
        f"Eng ko'p oshgan kategoriya: {top_growth_cat} ({top_growth_pct:.0f}%)"
        if top_growth_cat else "Eng ko'p oshgan kategoriya: aniqlanmadi"
    )

    prompt = (
        f"Foydalanuvchining moliyaviy ballari (o'zgarish o'tgan oyga nisbatan):\n"
        f"- Jamg'arma: {scores_now['saving']}/100 ({saving_delta:+d})\n"
        f"{budget_line}\n"
        f"- Muntazamlik: {scores_now['regularity']}/100 ({regularity_delta:+d})\n"
        f"- Barqarorlik: {scores_now['stability']}/100 ({stability_delta:+d})\n\n"
        f"{growth_line}\n\n"
        f"3 ta qisqa jumla yoz o'zbek tilida:\n"
        f"1) Nima yaxshi\n"
        f"2) Nima yomonlashdi va aniq raqam bilan sabab\n"
        f"3) Kelasi oy uchun 1 ta aniq amaliy tavsiya (summa bilan)\n"
        f"Raqamlarni o'zing o'ylab topma, faqat berilganlarini ishlat.\n"
        f"FAQAT shu 3 jumlani yoz (har biri alohida qatorda), boshqa hech narsa qo'shma."
    )

    content = await chat_completion(
        OPENAI_API_KEY, [{"role": "user", "content": prompt}],
        temperature=0.5, max_tokens=300, purpose="health_score",
    )
    return content.strip() if content else None

async def add_balance(telegram_id: int, name: str, bal_type: str, amount: float,
                       target_amount: "float | None" = None):
    async with db_pool.acquire() as conn:
        await conn.execute("""
            INSERT INTO balances (telegram_id, name, type, amount, target_amount)
            VALUES ($1, $2, $3, $4, $5)
        """, telegram_id, name, bal_type, amount, target_amount)

async def update_balance(telegram_id: int, balance_id: int, amount: float) -> bool:
    async with db_pool.acquire() as conn:
        result = await conn.execute(
            "UPDATE balances SET amount = $1 WHERE id = $2 AND telegram_id = $3",
            amount, balance_id, telegram_id
        )
    return int(result.split()[-1]) > 0

async def delete_balance(telegram_id: int, balance_id: int) -> bool:
    async with db_pool.acquire() as conn:
        result = await conn.execute(
            "DELETE FROM balances WHERE id = $1 AND telegram_id = $2", balance_id, telegram_id
        )
    return int(result.split()[-1]) > 0

async def create_mcp_token(telegram_id: int) -> str:
    token      = secrets.token_urlsafe(32)
    expires_at = datetime.utcnow() + timedelta(hours=24)
    async with db_pool.acquire() as conn:
        # Clean up expired tokens for this user first
        await conn.execute(
            "DELETE FROM mcp_tokens WHERE user_id = $1 AND expires_at <= NOW()",
            telegram_id
        )
        await conn.execute(
            "INSERT INTO mcp_tokens (user_id, token, expires_at) VALUES ($1, $2, $3)",
            telegram_id, token, expires_at
        )
    return token

def _sha256_hex(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()

async def create_mcp_api_token(telegram_id: int, label: str) -> str:
    """P0: /mcp_ulash — muddatsiz (faqat qo'lda bekor qilinadigan) token.
    Ochiq qiymat faqat shu funksiyadan qaytariladi va HECH QAYERDA
    saqlanmaydi — bazada faqat SHA-256 hash turadi."""
    token      = secrets.token_urlsafe(32)
    token_hash = _sha256_hex(token)
    async with db_pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO mcp_api_tokens (user_id, token_hash, label) VALUES ($1, $2, $3)",
            telegram_id, token_hash, label,
        )
    return token

async def list_mcp_api_tokens(telegram_id: int) -> list:
    async with db_pool.acquire() as conn:
        rows = await conn.fetch("""
            SELECT id, label, created_at, last_used_at
            FROM mcp_api_tokens
            WHERE user_id = $1 AND revoked_at IS NULL
            ORDER BY created_at ASC
        """, telegram_id)
    return [dict(r) for r in rows]

async def revoke_mcp_api_token(telegram_id: int, label: str) -> bool:
    async with db_pool.acquire() as conn:
        result = await conn.execute("""
            UPDATE mcp_api_tokens SET revoked_at = NOW()
            WHERE user_id = $1 AND label = $2 AND revoked_at IS NULL
        """, telegram_id, label.strip())
    affected = int(result.split()[-1])
    return affected > 0

async def _validate_mcp_api_token(token: str) -> "tuple[int, str] | None":
    """(user_id, token_ref) qaytaradi, topilmasa None. token_ref — audit
    uchun mcp_api_tokens.id (matn ko'rinishida)."""
    token_hash = _sha256_hex(token)
    async with db_pool.acquire() as conn:
        row = await conn.fetchrow("""
            SELECT id, user_id, token_hash FROM mcp_api_tokens
            WHERE token_hash = $1 AND revoked_at IS NULL
        """, token_hash)
        if not row or not hmac.compare_digest(row["token_hash"], token_hash):
            return None
        await conn.execute(
            "UPDATE mcp_api_tokens SET last_used_at = NOW() WHERE id = $1", row["id"]
        )
    return row["user_id"], f"api_token:{row['id']}"

async def resolve_mcp_auth(token: str) -> "dict | None":
    """MCP so'rovidagi Bearer token'ni uchta manba bo'yicha (OAuth access
    token → doimiy /mcp_ulash tokeni → eski 24 soatlik /mcp_token) tekshiradi
    va {"user_id", "auth_method", "token_ref"} qaytaradi — audit_log va
    rate-limit shu ma'lumotdan foydalanadi. Hech biriga mos kelmasa None."""
    user_id = await validate_oauth_access_token(token)
    if user_id:
        return {"user_id": user_id, "auth_method": "oauth", "token_ref": _sha256_hex(token)[:16]}

    api_result = await _validate_mcp_api_token(token)
    if api_result:
        user_id, token_ref = api_result
        return {"user_id": user_id, "auth_method": "api_token", "token_ref": token_ref}

    async with db_pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT user_id FROM mcp_tokens WHERE token = $1 AND expires_at > NOW()",
            token
        )
    if row:
        return {"user_id": row["user_id"], "auth_method": "legacy_mcp_token",
                "token_ref": _sha256_hex(token)[:16]}
    return None

# ===================== OAuth 2.1 (MCP Authorization) =====================
# Claude/boshqa MCP mijozlar uchun "bitta manzil joylashtirib ulash"
# tajribasi: PKCE (S256) bilan authorization-code oqimi + refresh token.

OAUTH_ACCESS_TOKEN_TTL  = timedelta(hours=1)
OAUTH_REFRESH_TOKEN_TTL = timedelta(days=180)
OAUTH_AUTH_CODE_TTL     = timedelta(minutes=5)
OAUTH_LINK_CODE_TTL     = timedelta(minutes=10)

def _pkce_challenge_from_verifier(code_verifier: str) -> str:
    digest = hashlib.sha256(code_verifier.encode()).digest()
    return base64.urlsafe_b64encode(digest).decode().rstrip("=")

async def oauth_register_client(client_name: str, redirect_uris: list) -> dict:
    """Dynamic Client Registration (RFC 7591) — Claude ulanishda o'zi
    chaqiradi, client_secret shart emas (PKCE'li public client)."""
    client_id = "mcp_" + secrets.token_urlsafe(16)
    async with db_pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO oauth_clients (client_id, client_name, redirect_uris) VALUES ($1, $2, $3)",
            client_id, client_name or "MCP Client", json.dumps(redirect_uris),
        )
    return {"client_id": client_id, "client_name": client_name or "MCP Client",
            "redirect_uris": redirect_uris}

async def oauth_get_client(client_id: str) -> "dict | None":
    async with db_pool.acquire() as conn:
        row = await conn.fetchrow("SELECT * FROM oauth_clients WHERE client_id = $1", client_id)
    if not row:
        return None
    d = dict(row)
    d["redirect_uris"] = json.loads(d["redirect_uris"])
    return d

async def create_oauth_link_code(telegram_id: int) -> str:
    """Foydalanuvchi Telegram'da /mcp_login orqali oladigan, ulanish
    sahifasiga (browser) kiritiladigan bir martalik kod."""
    code = secrets.token_urlsafe(6)
    expires_at = datetime.now() + OAUTH_LINK_CODE_TTL
    async with db_pool.acquire() as conn:
        await conn.execute(
            "DELETE FROM oauth_link_codes WHERE user_id = $1 AND used = FALSE", telegram_id
        )
        await conn.execute(
            "INSERT INTO oauth_link_codes (code, user_id, expires_at) VALUES ($1, $2, $3)",
            code, telegram_id, expires_at,
        )
    return code

async def consume_oauth_link_code(code: str) -> "int | None":
    async with db_pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT user_id FROM oauth_link_codes "
            "WHERE code = $1 AND used = FALSE AND expires_at > NOW()", code
        )
        if not row:
            return None
        await conn.execute("UPDATE oauth_link_codes SET used = TRUE WHERE code = $1", code)
    return row["user_id"]

async def oauth_create_auth_code(client_id, user_id, redirect_uri, code_challenge,
                                  code_challenge_method) -> str:
    code = secrets.token_urlsafe(32)
    expires_at = datetime.now() + OAUTH_AUTH_CODE_TTL
    async with db_pool.acquire() as conn:
        await conn.execute("""
            INSERT INTO oauth_auth_codes
                (code, client_id, user_id, redirect_uri, code_challenge, code_challenge_method, expires_at)
            VALUES ($1, $2, $3, $4, $5, $6, $7)
        """, code, client_id, user_id, redirect_uri, code_challenge, code_challenge_method, expires_at)
    return code

async def oauth_consume_auth_code(code, client_id, redirect_uri, code_verifier) -> "int | None":
    async with db_pool.acquire() as conn:
        row = await conn.fetchrow("""
            SELECT * FROM oauth_auth_codes
            WHERE code = $1 AND client_id = $2 AND redirect_uri = $3
              AND used = FALSE AND expires_at > NOW()
        """, code, client_id, redirect_uri)
        if not row:
            return None
        if _pkce_challenge_from_verifier(code_verifier or "") != row["code_challenge"]:
            return None
        await conn.execute("UPDATE oauth_auth_codes SET used = TRUE WHERE code = $1", code)
    return row["user_id"]

async def oauth_issue_tokens(client_id: str, user_id: int):
    access_token  = secrets.token_urlsafe(32)
    refresh_token = secrets.token_urlsafe(32)
    now = datetime.now()
    async with db_pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO oauth_access_tokens (token, client_id, user_id, expires_at) VALUES ($1, $2, $3, $4)",
            access_token, client_id, user_id, now + OAUTH_ACCESS_TOKEN_TTL,
        )
        await conn.execute(
            "INSERT INTO oauth_refresh_tokens (token, client_id, user_id, expires_at) VALUES ($1, $2, $3, $4)",
            refresh_token, client_id, user_id, now + OAUTH_REFRESH_TOKEN_TTL,
        )
    return access_token, refresh_token, int(OAUTH_ACCESS_TOKEN_TTL.total_seconds())

async def oauth_refresh_access_token(refresh_token: str, client_id: str):
    """Eski refresh tokenni bekor qilib (rotation), yangi access+refresh
    tokenlar juftligini qaytaradi — foydalanuvchi qatnashuvisiz."""
    async with db_pool.acquire() as conn:
        row = await conn.fetchrow("""
            SELECT * FROM oauth_refresh_tokens
            WHERE token = $1 AND client_id = $2 AND revoked = FALSE AND expires_at > NOW()
        """, refresh_token, client_id)
        if not row:
            return None
        await conn.execute("UPDATE oauth_refresh_tokens SET revoked = TRUE WHERE token = $1", refresh_token)
    return await oauth_issue_tokens(client_id, row["user_id"])

async def validate_oauth_access_token(token: str) -> "int | None":
    async with db_pool.acquire() as conn:
        return await conn.fetchval(
            "SELECT user_id FROM oauth_access_tokens WHERE token = $1 AND expires_at > NOW()", token
        )

# ===================== DONUT CHART =====================

def _apportion_percentages(amounts: list) -> list:
    """VAZIFA 5: har bir summaning foizini yig'indisi ANIQ 100% bo'ladigan
    qilib hisoblaydi ("eng katta qoldiq" — largest remainder — usuli).
    Oddiy int(amt/total*100) bilan har birini alohida pastga yaxlitlash
    umumiy yig'indini 100%dan kamroq qilib qo'yishi mumkin edi (masalan
    71%+28%=99%) — bu funksiya buni tuzatadi: avval har biri pastga
    yaxlitlanadi, so'ng yetishmayotgan ballar eng katta kasr qoldiqqa ega
    ulushlarga birma-bir qo'shiladi."""
    total = sum(amounts)
    if total <= 0 or not amounts:
        return [0] * len(amounts)
    raw       = [a / total * 100 for a in amounts]
    floors    = [int(r) for r in raw]
    remainder = 100 - sum(floors)
    order     = sorted(range(len(raw)), key=lambda i: raw[i] - floors[i], reverse=True)
    for i in range(max(remainder, 0)):
        floors[order[i % len(order)]] += 1
    return floors


def generate_donut_chart(
    cat_stats: dict,
    total_expenses: float,
    total_income: float,
    period_label: str = "",
) -> "io.BytesIO | None":
    if not _MPL_OK or not cat_stats or total_expenses <= 0:
        return None

    PALETTE = [
        '#FF6B6B', '#4ECDC4', '#45B7D1', '#A8E6CF', '#FFD93D',
        '#C3A6FF', '#FF9A9E', '#A1C4FD', '#96E6A1', '#FFECD2',
        '#FD7F6F', '#B2E4FF',
    ]
    BG, FG, SUB = '#111827', '#FFFFFF', '#9CA3AF'

    sorted_cats = sorted(cat_stats.items(), key=lambda x: -x[1])

    # VAZIFA 5: 2% dan kichik ulushlarni "Boshqalar" guruhiga birlashtiramiz
    # — legenda va diagramma toza bo'lishi uchun (qarz bu yerga umuman
    # kelmaydi — cat_stats faqat "expense" tranzaksiyalardan tuziladi).
    MERGE_THRESHOLD_PCT = 2.0
    big_cats, small_total = [], 0.0
    for cat, amt in sorted_cats:
        pct_raw = (amt / total_expenses * 100) if total_expenses else 0
        if pct_raw < MERGE_THRESHOLD_PCT:
            small_total += amt
        else:
            big_cats.append((cat, amt))
    if small_total > 0:
        big_cats.append(("🔹 Boshqalar", small_total))
    sorted_cats = big_cats

    sizes       = [c[1] for c in sorted_cats]
    n           = len(sorted_cats)
    colors      = PALETTE[:n]
    grand_total = sum(sizes)
    # Foizlar yig'indisi aniq 100% bo'lishi kafolatlanadi (VAZIFA 5)
    percentages = _apportion_percentages(sizes)

    donut_h  = 4.0
    legend_h = 0.42 * n
    total_h  = donut_h + legend_h

    fig = plt.figure(figsize=(5.5, total_h), facecolor=BG)
    leg_frac   = legend_h / total_h
    donut_frac = donut_h  / total_h

    # ── Donut ─────────────────────────────────────────
    ax = fig.add_axes([0.05, leg_frac, 0.9, donut_frac])
    ax.set_facecolor(BG)
    ax.pie(
        sizes,
        colors=colors,
        startangle=90,
        wedgeprops=dict(width=0.50, edgecolor=BG, linewidth=3),
        counterclock=False,
    )
    # VAZIFA 5: markazda MUSBAT raqam + izoh (avval "-845,000 / UZS" kabi
    # manfiy va tushunarsiz chiqardi — chiqim manfiy bo'lishi mantiqsiz edi)
    ax.text(0,  0.10, f"{grand_total:,.0f}",
            ha='center', va='center', fontsize=14, fontweight='bold', color=FG)
    ax.text(0, -0.20, "so'm · chiqim",
            ha='center', va='center', fontsize=9, color=SUB)
    if period_label:
        ax.text(0.5, 1.0, period_label,
                ha='center', va='bottom', fontsize=8, color=SUB,
                transform=ax.transAxes)
    ax.axis('off')

    # ── Legend ────────────────────────────────────────
    ax_l = fig.add_axes([0.0, 0.0, 1.0, leg_frac])
    ax_l.set_facecolor(BG)
    ax_l.set_xlim(0, 1)
    ax_l.set_ylim(0, 1)
    ax_l.axis('off')

    for i, (cat, amt) in enumerate(sorted_cats):
        pct = percentages[i]
        yc  = 1.0 - (i + 0.5) / n
        ax_l.plot([0.04], [yc], 'o',
                  color=colors[i], markersize=9,
                  transform=ax_l.transAxes, markeredgewidth=0)
        cat_text = cat.split(' ', 1)[-1] if ' ' in cat else cat
        ax_l.text(0.09, yc, cat_text,
                  ha='left', va='center', fontsize=8, color=FG,
                  transform=ax_l.transAxes)
        ax_l.text(0.97, yc, f"{amt:,.0f} UZS ({pct}%)",
                  ha='right', va='center', fontsize=8, color=FG,
                  transform=ax_l.transAxes)

    buf = io.BytesIO()
    fig.savefig(buf, format='png', dpi=150, bbox_inches='tight', facecolor=BG)
    buf.seek(0)
    plt.close(fig)
    return buf


# ===================== AI MASLAHAT =====================

async def get_ai_financial_advice(transactions: list, period_name: str, user_name: str) -> str:
    if not transactions:
        return None

    income   = sum(float(t["amount"]) for t in transactions if t["type"] == "income")
    expenses = sum(float(t["amount"]) for t in transactions if t["type"] == "expense")
    balance  = income - expenses

    cat_stats = {}
    for t in transactions:
        if t["type"] == "expense":
            cat = t.get("category", "Boshqa")
            cat_stats[cat] = cat_stats.get(cat, 0) + float(t["amount"])

    cat_lines = "\n".join(
        f"  - {cat}: {format_money(amt)} ({int(amt / expenses * 100) if expenses else 0}%)"
        for cat, amt in sorted(cat_stats.items(), key=lambda x: -x[1])
    ) if cat_stats else "  - Xarajatlar yo'q"

    exp_count = sum(1 for t in transactions if t["type"] == "expense")
    inc_count = len(transactions) - exp_count

    prompt = (
        f"Sen moliyaviy maslahatchi assistantsan. "
        f"Foydalanuvchining quyidagi moliyaviy ma'lumotlarini tahlil qilib, o'zbek tilida foydali maslahat ber.\n\n"
        f"Foydalanuvchi: {user_name}\n"
        f"Davr: {period_name}\n\n"
        f"MOLIYAVIY KO'RSATKICHLAR:\n"
        f"- Jami daromad: {format_money(income)} ({inc_count} ta)\n"
        f"- Jami xarajat: {format_money(expenses)} ({exp_count} ta)\n"
        f"- Sof balans: {format_money(balance)}\n\n"
        f"XARAJATLAR KATEGORIYALAR BO'YICHA:\n{cat_lines}\n\n"
        f"VAZIFANG:\n"
        f"1. Xarajat tuzilmasini qisqacha tahlil qil\n"
        f"2. Haddan oshib ketgan yoki e'tibor talab qiladigan sohalarni ko'rsat\n"
        f"3. 2-3 ta konkret va amaliy tejash yoki moliyaviy maslahat ber\n"
        f"4. Ijobiy yutuqlarni ham qayd et\n"
        f"5. O'zbek tilida, 200-250 so'z, oddiy va iliq uslubda yoz"
    )

    content = await chat_completion(
        OPENAI_API_KEY, [{"role": "user", "content": prompt}],
        temperature=0.7, max_tokens=550, purpose="advice",
    )
    return content.strip() if content else None


# ===================== PDF =====================

def generate_stats_pdf(user_name, stats, cat_stats, budget, month_str, transactions=None):
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=A4,
                           rightMargin=2*cm, leftMargin=2*cm,
                           topMargin=2*cm, bottomMargin=2*cm)

    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        'Title', parent=styles['Title'],
        fontSize=16, spaceAfter=20
    )
    normal_style = ParagraphStyle(
        'Normal', parent=styles['Normal'],
        fontSize=11, spaceAfter=6
    )
    cat_heading_style = ParagraphStyle(
        'CatHeading', parent=styles['Heading3'],
        fontSize=12, spaceAfter=8, spaceBefore=10,
        textColor=colors.HexColor('#2255A8')
    )

    elements = []
    elements.append(Paragraph(f"Oson Byudjet — Hisobot", title_style))
    elements.append(Paragraph(f"Foydalanuvchi: {user_name}", normal_style))
    elements.append(Paragraph(f"Davr: {month_str}", normal_style))
    elements.append(Spacer(1, 0.5*cm))

    main_data = [
        ["Ko'rsatkich", "Miqdor"],
        ["Jami daromad", f"{stats['income']:,.0f} so'm"],
        ["Jami xarajat", f"{stats['expenses']:,.0f} so'm"],
        ["Sof balans", f"{stats['balance']:,.0f} so'm"],
    ]

    if budget > 0:
        used_pct = int(stats['expenses'] / budget * 100) if budget else 0
        remaining = max(budget - stats['expenses'], 0)
        main_data.append(["Belgilangan budget", f"{budget:,.0f} so'm"])
        main_data.append(["Sarflangan", f"{stats['expenses']:,.0f} so'm ({used_pct}%)"])
        main_data.append(["Qolgan budget", f"{remaining:,.0f} so'm"])

    main_table = Table(main_data, colWidths=[9*cm, 8*cm])
    main_table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#2255A8')),
        ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
        ('FONTSIZE', (0, 0), (-1, 0), 12),
        ('FONTSIZE', (0, 1), (-1, -1), 11),
        ('ALIGN', (0, 0), (-1, -1), 'LEFT'),
        ('ALIGN', (1, 0), (1, -1), 'RIGHT'),
        ('GRID', (0, 0), (-1, -1), 0.5, colors.grey),
        ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#F0F4FF')]),
        ('TOPPADDING', (0, 0), (-1, -1), 8),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 8),
        ('LEFTPADDING', (0, 0), (-1, -1), 10),
    ]))
    elements.append(main_table)
    elements.append(Spacer(1, 0.5*cm))

    if cat_stats:
        elements.append(Paragraph("Xarajatlar kategoriyalar bo'yicha:", normal_style))
        elements.append(Spacer(1, 0.3*cm))

        cat_data = [["Kategoriya", "Miqdor", "Foiz"]]
        total_exp = stats['expenses'] if stats['expenses'] > 0 else 1

        for cat, amt in sorted(cat_stats.items(), key=lambda x: -x[1]):
            pct = int(amt / total_exp * 100)
            cat_data.append([cat, f"{amt:,.0f} so'm", f"{pct}%"])

        cat_table = Table(cat_data, colWidths=[9*cm, 6*cm, 2*cm])
        cat_table.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#2255A8')),
            ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
            ('FONTSIZE', (0, 0), (-1, 0), 11),
            ('FONTSIZE', (0, 1), (-1, -1), 10),
            ('ALIGN', (1, 0), (2, -1), 'RIGHT'),
            ('GRID', (0, 0), (-1, -1), 0.5, colors.grey),
            ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#F0F4FF')]),
            ('TOPPADDING', (0, 0), (-1, -1), 6),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 6),
            ('LEFTPADDING', (0, 0), (-1, -1), 8),
        ]))
        elements.append(cat_table)
        elements.append(Spacer(1, 0.7*cm))

    if transactions:
        cat_txns = {}
        for t in transactions:
            cat = t.get("category", "Boshqa")
            if cat not in cat_txns:
                cat_txns[cat] = []
            cat_txns[cat].append(t)

        expense_cats = sorted(
            [(c, ts) for c, ts in cat_txns.items() if any(t["type"] == "expense" for t in ts)],
            key=lambda x: -sum(float(t["amount"]) for t in x[1] if t["type"] == "expense")
        )

        if expense_cats:
            elements.append(Paragraph("Batafsil xarajatlar (izohlar bilan):", normal_style))
            elements.append(Spacer(1, 0.3*cm))

            for cat, txns in expense_cats:
                cat_total = sum(float(t["amount"]) for t in txns if t["type"] == "expense")
                elements.append(Paragraph(
                    f"{cat} — {cat_total:,.0f} so'm",
                    cat_heading_style
                ))

                detail_data = [["Sana", "Miqdor", "Izoh"]]
                for t in txns:
                    if t["type"] != "expense":
                        continue
                    date_str = t["date"].strftime("%d.%m") if hasattr(t["date"], "strftime") else str(t["date"])[:10]
                    note = t.get("note", "") or "—"
                    if len(note) > 50:
                        note = note[:47] + "..."
                    detail_data.append([
                        date_str,
                        f"{float(t['amount']):,.0f} so'm",
                        note
                    ])

                detail_table = Table(detail_data, colWidths=[2.5*cm, 4*cm, 10.5*cm])
                detail_table.setStyle(TableStyle([
                    ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#E8EDF5')),
                    ('TEXTCOLOR', (0, 0), (-1, 0), colors.HexColor('#2255A8')),
                    ('FONTSIZE', (0, 0), (-1, 0), 10),
                    ('FONTSIZE', (0, 1), (-1, -1), 9),
                    ('ALIGN', (1, 0), (1, -1), 'RIGHT'),
                    ('GRID', (0, 0), (-1, -1), 0.3, colors.lightgrey),
                    ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#FAFBFD')]),
                    ('TOPPADDING', (0, 0), (-1, -1), 4),
                    ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
                    ('LEFTPADDING', (0, 0), (-1, -1), 6),
                ]))
                elements.append(detail_table)
                elements.append(Spacer(1, 0.3*cm))

        income_cats = sorted(
            [(c, ts) for c, ts in cat_txns.items() if any(t["type"] == "income" for t in ts)],
            key=lambda x: -sum(float(t["amount"]) for t in x[1] if t["type"] == "income")
        )

        if income_cats:
            elements.append(Spacer(1, 0.3*cm))
            elements.append(Paragraph("Batafsil daromadlar (izohlar bilan):", normal_style))
            elements.append(Spacer(1, 0.3*cm))

            for cat, txns in income_cats:
                cat_total = sum(float(t["amount"]) for t in txns if t["type"] == "income")
                elements.append(Paragraph(
                    f"{cat} — {cat_total:,.0f} so'm",
                    cat_heading_style
                ))

                detail_data = [["Sana", "Miqdor", "Izoh"]]
                for t in txns:
                    if t["type"] != "income":
                        continue
                    date_str = t["date"].strftime("%d.%m") if hasattr(t["date"], "strftime") else str(t["date"])[:10]
                    note = t.get("note", "") or "—"
                    if len(note) > 50:
                        note = note[:47] + "..."
                    detail_data.append([
                        date_str,
                        f"{float(t['amount']):,.0f} so'm",
                        note
                    ])

                detail_table = Table(detail_data, colWidths=[2.5*cm, 4*cm, 10.5*cm])
                detail_table.setStyle(TableStyle([
                    ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#E8F5E9')),
                    ('TEXTCOLOR', (0, 0), (-1, 0), colors.HexColor('#2E7D32')),
                    ('FONTSIZE', (0, 0), (-1, 0), 10),
                    ('FONTSIZE', (0, 1), (-1, -1), 9),
                    ('ALIGN', (1, 0), (1, -1), 'RIGHT'),
                    ('GRID', (0, 0), (-1, -1), 0.3, colors.lightgrey),
                    ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#F5FAF5')]),
                    ('TOPPADDING', (0, 0), (-1, -1), 4),
                    ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
                    ('LEFTPADDING', (0, 0), (-1, -1), 6),
                ]))
                elements.append(detail_table)
                elements.append(Spacer(1, 0.3*cm))

    doc.build(elements)
    buffer.seek(0)
    return buffer.getvalue()

# ===================== YORDAMCHI =====================

def calc_stats(transactions: list) -> dict:
    income = expenses = 0
    for t in transactions:
        if t["type"] == "income":
            income += float(t["amount"])
        else:
            expenses += float(t["amount"])
    return {"income": income, "expenses": expenses,
            "balance": income - expenses, "transactions": transactions}

def format_money(amount: float) -> str:
    return f"{amount:,.0f} so'm"

_TELEGRAM_TEXT_LIMIT = 4096

def _chunk_telegram_text(text: str, limit: int = _TELEGRAM_TEXT_LIMIT) -> list:
    """Telegram xabar matni limitidan (4096 belgi) oshib ketmasligi uchun
    qator chegaralarida bo'lib beradi (bitta qator o'zi limitdan uzun
    bo'lmasa hech qachon o'rtasidan kesmaydi). Har doim kamida bitta element
    qaytaradi, hatto text bo'sh bo'lsa ham."""
    if len(text) <= limit:
        return [text]
    chunks, current = [], ""
    for line in text.splitlines(keepends=True):
        if len(current) + len(line) > limit:
            if current:
                chunks.append(current)
                current = ""
            while len(line) > limit:
                chunks.append(line[:limit])
                line = line[limit:]
        current += line
    if current:
        chunks.append(current)
    return chunks or [text]

# ===================== TRANZAKSIYA KARTASI (VAZIFA 2) =====================

def _card_money(amount: float, force_minus: bool = False) -> str:
    """Karta uchun probel bilan ajratilgan pul formati (masalan '127 000
    so'm'). force_minus=True yoki summa manfiy bo'lsa oldida '−' turadi."""
    sign = "−" if (force_minus or amount < 0) else ""
    s = f"{abs(amount):,.0f}".replace(",", " ")
    return f"{sign}{s} so'm"

def _tashkent_datetime_for_date(target_date: date) -> datetime:
    """Berilgan taqvim kuni (Toshkent) uchun DB yozuvi bilan mos naive
    datetime hisoblaydi. Hozirgi soat:daqiqa saqlanadi, faqat kalendar kuni
    almashtiriladi, so'ng mavjud DB konvensiyasiga mos ravishda UTC-naive'ga
    o'giriladi (ustunlar TIMESTAMP, saqlangan qiymat UTC devor vaqti sifatida
    o'qiladi — mavjud kod bazasida hamma joyda shunday)."""
    tz = pytz.timezone("Asia/Tashkent")
    now_local = datetime.now(tz)
    target_local = tz.localize(datetime.combine(target_date, now_local.time()))
    return target_local.astimezone(pytz.utc).replace(tzinfo=None)

def _tz_col(col: str) -> str:
    """SQL ifoda: berilgan UTC-naive timestamp ustunini ("t.date" kabi)
    Toshkent devor vaqtiga TO'G'RI o'giradi.

    ⚠️ Faqat "col AT TIME ZONE 'Asia/Tashkent'" ishlatish XATO — bu col
    qiymatini (aslida UTC) ALLAQACHON Toshkent mahalliy vaqti deb
    hisoblab, yana -5 soat suradi (natijada soat Toshkentda ~19:00-05:00
    oralig'ida bo'lganda taqvim kuni bir kun OLDINGA noto'g'ri hisoblanadi
    — pytest orqali aniqlangan, real xato edi). To'g'ri yo'l: avval
    qiymatni UTC deb "belgilash" (AT TIME ZONE 'UTC' — naive'dan
    timestamptz'ga o'tadi, +0 soat), SO'NG Toshkentga o'girish (yana AT
    TIME ZONE 'Asia/Tashkent' — timestamptz'dan naive'ga, +5 soat).

    NOW() bilan solishtirilganda BU FUNKSIYA KERAK EMAS — NOW() allaqachon
    timestamptz, "NOW() AT TIME ZONE 'Asia/Tashkent'" o'zi to'g'ri."""
    return f"({col} AT TIME ZONE 'UTC') AT TIME ZONE 'Asia/Tashkent'"

async def build_saved_card(telegram_id: int, txn_type: str, amount: float,
                            category: str, note: str, tx_date: date,
                            balance_id: int = None) -> str:
    """VAZIFA 2: boyitilgan tranzaksiya kartasi matni — sana, oylik
    kategoriya jami va oylik balans bilan. tx_date TRANZAKSIYA sodir bo'lgan
    oyning statistikasini ko'rsatadi (joriy oy emas) — shunda orqaga
    sanalgan ('kecha' va h.k.) yozuvlar ham to'g'ri oyda hisoblanadi.
    "Balans" — barcha hisoblarning JORIY qoldig'i (balances jadvali
    yig'indisi), oylik kirim−chiqim farqi EMAS (ular alohida "Bu oygi
    chiqimlar/daromad" qatorida ko'rsatiladi)."""
    direction_label = "Kirim" if txn_type == "income" else "Chiqim"
    date_str = tx_date.strftime("%d.%m.%Y")
    note_line = f"\n📝 {note}" if note else ""

    month_txns = await get_transactions_by_month(telegram_id, tx_date.year, tx_date.month)
    stats = calc_stats(month_txns)
    cat_total = sum(
        float(t["amount"]) for t in month_txns
        if t["category"] == category and t["type"] == txn_type
    )

    balances = await get_balances(telegram_id)
    total_balance = sum(float(b["amount"]) for b in balances)
    used_balance = next((b for b in balances if b["id"] == balance_id), None)

    amount_line = _card_money(amount, force_minus=(txn_type == "expense"))
    # "💡" qatorida kategoriya nomi o'z emojisiz ko'rsatiladi (sarlavhada
    # allaqachon "🍔 Oziq-ovqat · Chiqim" ko'rinishida bitta marta bor —
    # ikkinchi marta takrorlanmasin)
    category_name = category.split(" ", 1)[1] if " " in category else category

    text = (
        f"✅ <b>Yozib qo'ydim</b>\n\n"
        f"{category} · {direction_label}\n"
        f"<b>{amount_line}</b>\n"
        f"📅 {date_str}{note_line}\n\n"
        f"💡 {category_name}: bu oy {_card_money(cat_total)}\n"
    )
    if txn_type == "expense":
        text += f"Bu oygi chiqimlar: {_card_money(stats['expenses'])}\n"
    else:
        text += f"Bu oygi daromad: {_card_money(stats['income'])}\n"
    text += f"Balans: {_card_money(total_balance)}"
    if used_balance:
        text += f"\n💳 {used_balance['name']}: {_card_money(float(used_balance['amount']))}"
    return text

# ===================== /START KESHI =====================
# In-memory TTL kesh — Render'da bitta worker (WEB_CONCURRENCY=1) ishlagani
# uchun jarayonlar orasida kesh nomuvofiqligi bo'lmaydi, Redis shart emas.

_start_cache = {}
_START_CACHE_TTL = 60  # soniya

def invalidate_start_cache(telegram_id: int):
    _start_cache.pop(telegram_id, None)

async def get_start_screen_data(telegram_id: int) -> dict:
    """/start ekrani uchun oylik+bugungi statistika va balanslarni
    60 soniyalik keshdan qaytaradi (yoki bazadan hisoblab keshlaydi)."""
    now = time.monotonic()
    cached = _start_cache.get(telegram_id)
    if cached and (now - cached[1]) < _START_CACHE_TTL:
        return cached[0]

    txns = await get_month_transactions(telegram_id)
    stats = calc_stats(txns)
    today_txns = await get_today_transactions(telegram_id)
    today_stats = calc_stats(today_txns)
    bals = await get_balances(telegram_id)
    total_balance = sum(float(b["amount"]) for b in bals)

    data = {
        "stats": stats,
        "today_stats": today_stats,
        "balances": bals,
        "total_balance": total_balance,
    }
    _start_cache[telegram_id] = (data, now)
    return data

# ===================== ONBOARDING =====================

ONBOARDING_TIP = (
    "🎉 Zo'r! Endi sirni aytamiz:\n\n"
    "Menyu bosishingiz shart emas. Shunchaki yozing:\n"
    "   \"20 ming taksi\"\n"
    "   \"150000 oziq-ovqat\"\n\n"
    "Yoki ovozli xabar yuboring — men o'zim tushunib olaman 🎙\n\n"
    "Sinab ko'ring 👇"
)

TOUR_SLIDES = [
    {
        "emoji": "🎤",
        "title": "Ovozli yoki matnli tezkor kiritish",
        "body": (
            "Menyuni bosishingiz shart emas — shunchaki yozing yoki ovozli "
            "xabar yuboring:\n\n"
            "   \"20 ming taksi\"\n"
            "   \"150000 oziq-ovqat\"\n\n"
            "Men o'zim tushunib, yozib qo'yaman ✨"
        ),
    },
    {
        "emoji": "💳",
        "title": "Bir nechta balans",
        "body": (
            "Naqd pul, Karta — bir nechta balansingizni alohida kuzatib "
            "boring. Har bir amaliyotda qaysi balansdan ekanini tanlaysiz, "
            "bot avtomatik hisoblab boradi."
        ),
    },
    {
        "emoji": "💸",
        "title": "Qarzlar",
        "body": (
            "Kimdir sizdan qarz oldimi yoki siz berdingizmi — botga "
            "shunchaki ayting: \"Alisherga 100 ming qarz berdim\".\n\n"
            "Muddatini belgilang — bot o'z vaqtida eslatadi."
        ),
    },
    {
        "emoji": "📊",
        "title": "Statistika va byudjet",
        "body": (
            "Har oy qayerga qancha sarflaganingizni ko'ring, kategoriyalar "
            "bo'yicha byudjet belgilang, PDF hisobot oling — barchasi bosh "
            "menyuda."
        ),
    },
]


def _tour_text(idx: int) -> str:
    slide = TOUR_SLIDES[idx]
    return (
        f"{slide['emoji']} <b>{slide['title']}</b>  ({idx + 1}/{len(TOUR_SLIDES)})\n\n"
        f"{slide['body']}"
    )


def _tour_keyboard(idx: int) -> InlineKeyboardMarkup:
    last = len(TOUR_SLIDES) - 1
    nav_row = []
    if idx > 0:
        nav_row.append(InlineKeyboardButton("⬅️ Orqaga", callback_data=f"tour_{idx - 1}"))
    if idx < last:
        nav_row.append(InlineKeyboardButton("Keyingi ➡️", callback_data=f"tour_{idx + 1}"))
    else:
        nav_row.append(InlineKeyboardButton("🚀 Boshlash", callback_data="add_expense"))
    rows = [nav_row]
    if idx < last:
        rows.append([InlineKeyboardButton("⏭ O'tkazib yuborish", callback_data="back_main")])
    return InlineKeyboardMarkup(rows)


async def maybe_send_onboarding_tip(bot, telegram_id: int, batch_count: int = 1, context=None):
    """Foydalanuvchining ENG BIRINCHI tranzaksiyasidan keyin bir martalik
    maslahat xabarini yuboradi (matnli/ovozli tez kiritish haqida) va
    to'liq (ReplyKeyboard) menyuni ochadi.
    `context` argumenti endi ishlatilmaydi (VAZIFA 6: doimiy menyu
    ko'rsatilgani DB'da saqlanadi, context.user_data'da emas) — chaqiruv
    joylarini o'zgartirmaslik uchun parametr saqlab qolindi."""
    total = await count_transactions(telegram_id)
    if total <= batch_count:
        try:
            await bot.send_message(
                chat_id=telegram_id, text=ONBOARDING_TIP,
                reply_markup=main_reply_keyboard())
            await mark_reply_kb_shown(telegram_id)
        except Exception as e:
            logger.warning(f"Onboarding maslahati yuborilmadi ({telegram_id}): {e}")

# ===================== TRANZAKSIYANI O'CHIRISH + QAYTARISH =====================
# 15 soniyalik "Qaytarish" oynasi — alohida DB ustuni talab qilmaydi,
# o'chirilgan tranzaksiya ma'lumotlari xotirada vaqtinchalik saqlanadi.

_undo_cache = {}  # tx_id -> {"telegram_id", "type", "amount", "category", "note", "balance_id", "deleted_at"}
UNDO_WINDOW_SECONDS = 15

async def delete_transaction_with_undo(telegram_id: int, tx_id: int) -> bool:
    """Tranzaksiyani o'chiradi va 15 soniya ichida tiklash uchun keshda saqlaydi."""
    tx = await get_transaction(telegram_id, tx_id)
    if not tx:
        return False
    ok = await delete_transaction(telegram_id, tx_id)
    if ok:
        _undo_cache[tx_id] = {
            "telegram_id": telegram_id,
            "type": tx["type"],
            "amount": float(tx["amount"]),
            "category": tx["category"],
            "note": tx["note"] or "",
            "balance_id": tx["balance_id"],
            "date": tx["date"],
            "deleted_at": time.monotonic(),
        }
    return ok

async def restore_transaction(telegram_id: int, tx_id: int):
    """Kesh ichidagi o'chirilgan tranzaksiyani tiklaydi. (yangi_id, xato_matni) qaytaradi."""
    entry = _undo_cache.get(tx_id)
    if not entry or entry["telegram_id"] != telegram_id:
        return None, "❌ Qaytarish muddati tugagan yoki topilmadi."
    if time.monotonic() - entry["deleted_at"] > UNDO_WINDOW_SECONDS:
        _undo_cache.pop(tx_id, None)
        return None, "⏱ Qaytarish muddati (15 soniya) tugadi."
    new_id = await add_transaction(
        telegram_id, entry["type"], entry["amount"],
        entry["category"], entry["note"], entry["balance_id"],
        date=entry.get("date"),
    )
    _undo_cache.pop(tx_id, None)
    return new_id, None

async def expire_undo_button(bot, chat_id, message_id, tx_id, fallback_markup):
    """15 soniyadan keyin 'Qaytarish' tugmasini xabardan olib tashlaydi (agar ishlatilmagan bo'lsa)."""
    await asyncio.sleep(UNDO_WINDOW_SECONDS)
    if tx_id in _undo_cache:
        _undo_cache.pop(tx_id, None)
        try:
            await bot.edit_message_reply_markup(
                chat_id=chat_id, message_id=message_id, reply_markup=fallback_markup)
        except Exception:
            pass

_background_tasks = set()

def fire_and_forget(coro):
    """asyncio.create_task natijasini kuchli havola bilan saqlaydi — aks holda
    Python vazifani muddatidan oldin GC qilib yuborishi mumkin (fon vazifalar
    uchun rasmiy asyncio tavsiyasi)."""
    task = asyncio.create_task(coro)
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)
    return task

# ===================== KLAVIATURALAR =====================

def main_keyboard(user_id=None):
    buttons = [
        [InlineKeyboardButton("➕ Daromad", callback_data="add_income"),
         InlineKeyboardButton("➖ Xarajat", callback_data="add_expense")],
        [InlineKeyboardButton("📊 Statistika", callback_data="stats"),
         InlineKeyboardButton("💰 Budget belgilash", callback_data="set_budget")],
        [InlineKeyboardButton("📋 Tarix", callback_data="history"),
         InlineKeyboardButton("📝 Oxirgi amaliyotlar", callback_data="recent")],
        [InlineKeyboardButton("📅 Sana oralig'i hisoboti", callback_data="date_range_report")],
        [InlineKeyboardButton("🤖 AI Maslahat", callback_data="ai_advice"),
         InlineKeyboardButton("📈 Oylik AI Xulosa", callback_data="ai_monthly")],
        [InlineKeyboardButton("💸 Qarzlar", callback_data="debts"),
         InlineKeyboardButton("💳 Balanslar", callback_data="balances")],
        [InlineKeyboardButton("🗑️ Tozalash", callback_data="clear_month"),
         InlineKeyboardButton("📖 Qo'llanma", callback_data="guide")],
        [miniapp_button()],
    ]
    if user_id == ADMIN_ID:
        buttons.append([InlineKeyboardButton("👑 Admin Panel", callback_data="admin_panel")])
    return InlineKeyboardMarkup(buttons)

# ----- BOSQICH 2: 2 qavatli menyu (YANGI) -----
# Asosiy navigatsiya endi doimiy pastki ReplyKeyboard orqali, ichki
# bo'limlar (Hisobot/AI/Sozlamalar) esa inline klaviatura sifatida ochiladi.

def main_reply_keyboard():
    """Doimiy pastki menyu — 3 qator x 2 ustun."""
    return ReplyKeyboardMarkup(
        [
            [KeyboardButton("💰 Daromad"), KeyboardButton("💸 Xarajat")],
            [KeyboardButton("📊 Hisobot"), KeyboardButton("💳 Qarzlar")],
            [KeyboardButton("🤖 AI"), KeyboardButton("⚙️ Sozlamalar")],
        ],
        resize_keyboard=True,
    )

def hisobot_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("📊 Statistika", callback_data="stats")],
        [InlineKeyboardButton("💰 Budjet belgilash", callback_data="set_budget")],
        [InlineKeyboardButton("📋 Tarix", callback_data="history")],
        [InlineKeyboardButton("📅 Sana oralig'i hisoboti", callback_data="date_range_report")],
        [InlineKeyboardButton("📝 Oxirgi amaliyotlar", callback_data="recent")],
        [miniapp_button()],
        [InlineKeyboardButton("◀️ Orqaga", callback_data="back_main")],
    ])

def ai_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🤖 AI Maslahat", callback_data="ai_advice")],
        [InlineKeyboardButton("📅 Haftalik AI hisobot", callback_data="ai_weekly")],
        [InlineKeyboardButton("📈 Oylik AI xulosa", callback_data="ai_monthly")],
        [InlineKeyboardButton("📊 Oy oxiri prognozi", callback_data="monthly_forecast")],
        [InlineKeyboardButton("🏆 Moliyaviy Salomatlik", callback_data="health_score")],
        [InlineKeyboardButton("◀️ Orqaga", callback_data="back_main")],
    ])

def sozlamalar_keyboard(user_id=None):
    buttons = [
        [InlineKeyboardButton("💳 Balanslar", callback_data="balances")],
        [InlineKeyboardButton("⏰ Eslatma vaqti", callback_data="reminder_settings")],
        [InlineKeyboardButton("🔗 AI'ga ulash", callback_data="mcp_connect_link")],
        [InlineKeyboardButton("📖 Qo'llanma", callback_data="guide")],
        [InlineKeyboardButton("🗑️ Ma'lumotlarni tozalash", callback_data="clear_month")],
    ]
    if user_id == ADMIN_ID:
        buttons.append([InlineKeyboardButton("👑 Admin Panel", callback_data="admin_panel")])
    buttons.append([InlineKeyboardButton("◀️ Orqaga", callback_data="back_main")])
    return InlineKeyboardMarkup(buttons)

def reminder_settings_keyboard(current_hour=None):
    def _label(hour, text):
        return f"✅ {text}" if current_hour == hour else text

    buttons = [
        [InlineKeyboardButton(_label(18, "18:00"), callback_data="set_reminder_18")],
        [InlineKeyboardButton(_label(20, "20:00"), callback_data="set_reminder_20")],
        [InlineKeyboardButton(_label(22, "22:00"), callback_data="set_reminder_22")],
        [InlineKeyboardButton(
            "✅ O'chirilgan" if current_hour is None else "🔕 O'chirish",
            callback_data="set_reminder_off")],
        [InlineKeyboardButton("◀️ Orqaga", callback_data="back_main")],
    ]
    return InlineKeyboardMarkup(buttons)

def category_keyboard(categories, txn_type):
    buttons, row = [], []
    for i, cat in enumerate(categories):
        row.append(InlineKeyboardButton(cat, callback_data=f"cat_{txn_type}_{i}"))
        if len(row) == 2:
            buttons.append(row); row = []
    if row:
        buttons.append(row)
    buttons.append([InlineKeyboardButton("🔙 Orqaga", callback_data="back_main")])
    return InlineKeyboardMarkup(buttons)

def balance_select_keyboard(balances: list):
    """Tranzaksiya uchun balans tanlash klaviaturasi."""
    buttons = []
    for b in balances:
        type_emoji = BALANCE_TYPES.get(b["type"], "📦").split()[0]
        label = f"{type_emoji} {b['name']} — {format_money(float(b['amount']))}"
        buttons.append([InlineKeyboardButton(label, callback_data=f"selbal_{b['id']}")])
    buttons.append([InlineKeyboardButton("🔙 Orqaga", callback_data="back_main")])
    return InlineKeyboardMarkup(buttons)

def payment_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("📅 Oylik — 25,000 so'm", callback_data="pay_monthly")],
        [InlineKeyboardButton("📆 3 oylik — 60,000 so'm", callback_data="pay_quarterly")],
        [InlineKeyboardButton("🗓 Yillik — 199,000 so'm", callback_data="pay_yearly")],
    ])

def history_months_keyboard(months: list):
    buttons, row = [], []
    for m in months:
        label = f"{MONTH_NAMES[m['month']]} {m['year']}"
        cb    = f"history_{m['year']}_{m['month']}"
        row.append(InlineKeyboardButton(label, callback_data=cb))
        if len(row) == 2:
            buttons.append(row); row = []
    if row:
        buttons.append(row)
    buttons.append([InlineKeyboardButton("🔙 Bosh menyu", callback_data="back_main")])
    return InlineKeyboardMarkup(buttons)

def _build_calendar_grid(year: int, month: int, pfx: str, mark_date=None,
                          start_date=None, end_date=None) -> list:
    """Kalendar tugmalar qatorlarini yaratadi (umumiy yordamchi)."""
    weeks = cal_module.monthcalendar(year, month)
    month_name = MONTH_NAMES[month]

    prev_year  = year if month > 1 else year - 1
    prev_month = month - 1 if month > 1 else 12
    next_year  = year if month < 12 else year + 1
    next_month = month + 1 if month < 12 else 1

    buttons = []
    buttons.append([
        InlineKeyboardButton("◀️", callback_data=f"{pfx}p_{prev_year}_{prev_month}"),
        InlineKeyboardButton(f"{month_name} {year}", callback_data=f"{pfx}x"),
        InlineKeyboardButton("▶️", callback_data=f"{pfx}n_{next_year}_{next_month}"),
    ])
    buttons.append([
        InlineKeyboardButton(d, callback_data=f"{pfx}x")
        for d in ["Du", "Se", "Ch", "Pa", "Ju", "Sh", "Ya"]
    ])
    for week in weeks:
        row = []
        for day in week:
            if day == 0:
                row.append(InlineKeyboardButton(" ", callback_data=f"{pfx}x"))
            else:
                cur = date(year, month, day)
                label = str(day)
                if mark_date and cur == mark_date:
                    label = f"✔{day}"
                elif start_date and cur == start_date:
                    label = f"[{day}"
                elif end_date and cur == end_date:
                    label = f"{day}]"
                elif start_date and end_date and start_date < cur < end_date:
                    label = f"·{day}·"
                row.append(InlineKeyboardButton(label, callback_data=f"{pfx}d_{year}_{month}_{day}"))
        buttons.append(row)
    return buttons


def generate_calendar_keyboard(year: int, month: int, start_date=None, end_date=None):
    buttons = _build_calendar_grid(year, month, "cal_", start_date=start_date, end_date=end_date)
    if start_date and end_date:
        buttons.append([
            InlineKeyboardButton("✅ Tasdiqlash", callback_data="cal_confirm"),
            InlineKeyboardButton("🔄 Qayta tanlash", callback_data="date_range_report"),
        ])
    else:
        buttons.append([InlineKeyboardButton("❌ Bekor", callback_data="back_main")])
    return InlineKeyboardMarkup(buttons)


def generate_debt_date_keyboard(year: int, month: int, selected: date = None):
    quick = [InlineKeyboardButton("1 hafta", callback_data="dbt_q_7"),
             InlineKeyboardButton("2 hafta", callback_data="dbt_q_14"),
             InlineKeyboardButton("1 oy", callback_data="dbt_q_30")]
    buttons = [quick] + _build_calendar_grid(year, month, "dbt_", mark_date=selected)
    if selected:
        buttons.append([
            InlineKeyboardButton(
                f"✅ {selected.strftime('%d.%m.%Y')} — Tasdiqlash",
                callback_data=f"dbt_confirm_{year}_{month}"
            ),
        ])
    buttons.append([
        InlineKeyboardButton("⏭️ Muddatsiz", callback_data="debt_skip_date"),
        InlineKeyboardButton("❌ Bekor", callback_data="dbt_cancel"),
    ])
    return InlineKeyboardMarkup(buttons)

def debt_direction_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🔴 Men berdim (menga qaytarishi kerak)", callback_data="debt_dir_gave")],
        [InlineKeyboardButton("🟢 Men oldim (men qaytarishi kerak)", callback_data="debt_dir_took")],
        [InlineKeyboardButton("🔙 Orqaga", callback_data="debts")],
    ])

def balance_type_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("💵 Naqd pul", callback_data="bal_type_cash")],
        [InlineKeyboardButton("💳 Karta", callback_data="bal_type_card")],
        [InlineKeyboardButton("🏦 Bank hisobi", callback_data="bal_type_bank")],
        [InlineKeyboardButton("🎯 Jamg'arma", callback_data="bal_type_savings")],
        [InlineKeyboardButton("📦 Boshqa", callback_data="bal_type_other")],
        [InlineKeyboardButton("🔙 Orqaga", callback_data="balances")],
    ])

# ----- Tranzaksiya tahrirlash klaviaturalari (YANGI) -----

def tx_confirm_keyboard(tx_id, fresh=False):
    """Tranzaksiya saqlangach chiqadigan tugmalar — FAQAT tahrir/o'chir
    (VAZIFA 2: navigatsiya tugmalari olib tashlandi, ular doimiy pastki
    ReplyKeyboard'da allaqachon bor — Daromad/Xarajat/Statistika/Bosh menyu).
    fresh=True — bu yangi saqlangan tranzaksiyaning tasdiq xabari, shuning
    uchun tahrir/o'chirish tugmalari faqat 15 daqiqa ichida ishlaydi.
    fresh=False (standart) — navigatsiya orqali ochilgan karta (masalan
    "Oxirgi amaliyotlar" ro'yxatidan), cheklovsiz ishlaydi."""
    suffix = ":fresh" if fresh else ""
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("✏️ Tahrirlash", callback_data=f"txedit:{tx_id}{suffix}"),
         InlineKeyboardButton("🗑 O'chirish", callback_data=f"txdel:{tx_id}{suffix}")],
    ])

def tx_edit_keyboard(tx_id):
    """Nimani tahrirlash menyusi."""
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("💰 Summa", callback_data=f"txamt:{tx_id}")],
        [InlineKeyboardButton("🏷 Kategoriya", callback_data=f"txcat:{tx_id}")],
        [InlineKeyboardButton("🔄 Tur (daromad/xarajat)", callback_data=f"txtype:{tx_id}")],
        [InlineKeyboardButton("⬅️ Orqaga", callback_data=f"txback:{tx_id}")],
    ])

async def render_tx_card(telegram_id, tx_id):
    """Tranzaksiya kartasini (matn + tugmalar) tayyorlaydi — VAZIFA 2
    boyitilgan formatida (sana, oylik kategoriya jami, oylik balans)."""
    tx = await get_transaction(telegram_id, tx_id)
    if not tx:
        return None, None
    tz = pytz.timezone("Asia/Tashkent")
    tx_date = tx["date"].astimezone(tz).date()
    text = await build_saved_card(
        telegram_id, tx["type"], float(tx["amount"]),
        tx["category"], tx.get("note") or "", tx_date,
        balance_id=tx.get("balance_id"))
    return text, tx_confirm_keyboard(tx_id)

# ===================== TO'LOV =====================

async def show_payment_screen(update: Update, context: ContextTypes.DEFAULT_TYPE,
                              expired: bool = True):
    header = (
        "⏰ <b>Sinov muddati tugadi!</b>\n\n"
        "Budget botdan foydalanishni davom ettirish uchun\n"
        "quyidagi tariflardan birini tanlang:\n\n"
        if expired else
        "💎 <b>Premium tariflar</b>\n\n"
    )
    text = (
        header +
        f"📅 Oylik    — <b>{PRICE_MONTHLY:,} so'm</b> yoki {STARS_MONTHLY} ⭐\n"
        f"📆 3 oylik  — <b>{PRICE_QUARTERLY:,} so'm</b> yoki {STARS_QUARTERLY} ⭐\n"
        f"🗓 Yillik   — <b>{PRICE_YEARLY:,} so'm</b> yoki {STARS_YEARLY} ⭐\n"
    )
    if update.message:
        await update.message.reply_text(
            text, parse_mode="HTML", reply_markup=payment_keyboard())
    else:
        await update.callback_query.edit_message_text(
            text, parse_mode="HTML", reply_markup=payment_keyboard())

async def notify_admin_payment(context, user_id, user_name, plan_key,
                               photo_file_id=None, is_document=False):
    """Karta to'lovi so'rovini adminga yuboradi. photo_file_id berilsa —
    chek skrinshoti bilan (rasm/fayl + izoh + tugmalar)."""
    plan = PLANS[plan_key]
    text = (
        f"💳 <b>Yangi to'lov so'rovi!</b>\n\n"
        f"👤 Foydalanuvchi: <b>{html.escape(user_name or '')}</b>\n"
        f"🆔 ID: <code>{user_id}</code>\n"
        f"📅 Tarif: <b>{plan['name']}</b>\n"
        f"💰 Summa: <b>{plan['price']:,} so'm</b>\n"
        f"🧾 Chek: <b>{'ilova qilingan 👆' if photo_file_id else 'YUBORILMAGAN ⚠️'}</b>\n\n"
        f"Bank ilovasida tushumni tekshirib, tasdiqlang:"
    )
    markup = InlineKeyboardMarkup([
        [InlineKeyboardButton("✅ Tasdiqlash", callback_data=f"adm_confirm_{user_id}_{plan['days']}")],
        [InlineKeyboardButton("❌ Bekor qilish", callback_data=f"adm_reject_{user_id}")],
    ])
    if photo_file_id and is_document:
        await context.bot.send_document(
            chat_id=ADMIN_ID, document=photo_file_id, caption=text,
            parse_mode="HTML", reply_markup=markup,
        )
    elif photo_file_id:
        await context.bot.send_photo(
            chat_id=ADMIN_ID, photo=photo_file_id, caption=text,
            parse_mode="HTML", reply_markup=markup,
        )
    else:
        await context.bot.send_message(
            chat_id=ADMIN_ID, text=text, parse_mode="HTML", reply_markup=markup
        )

def plan_methods_keyboard(plan_key: str):
    """Tarif tanlangach: karta (bo'lsa) va Stars tugmalari."""
    plan = PLANS[plan_key]
    rows = []
    if CARD_NUMBER:
        rows.append([InlineKeyboardButton("✅ Kartaga to'lov qildim",
                                          callback_data=f"paid_pay_{plan_key}")])
    rows.append([InlineKeyboardButton(f"⭐ Stars bilan to'lash — {plan['stars']} ⭐",
                                      callback_data=f"paystars_{plan_key}")])
    rows.append([InlineKeyboardButton("🔙 Tariflar", callback_data="pay_plans")])
    return InlineKeyboardMarkup(rows)

async def submit_payment_receipt(update: Update, context: ContextTypes.DEFAULT_TYPE,
                                 photo_file_id: str, is_document: bool = False) -> bool:
    """Foydalanuvchi karta to'lovi chekini yuborishini kutayotgan bo'lsak —
    chekni adminga jo'natadi va True qaytaradi. Aks holda False (rasm
    odatdagidek xarajat cheki sifatida tahlil qilinadi)."""
    plan_key = context.user_data.pop("awaiting_payment_receipt", None)
    if not plan_key or plan_key not in PLANS:
        return False
    user = update.effective_user
    await notify_admin_payment(context, user.id, user.full_name, plan_key,
                               photo_file_id=photo_file_id, is_document=is_document)
    await update.message.reply_text(
        "⏳ <b>Chek qabul qilindi!</b>\n\n"
        "Admin to'lovni tekshirib, tez orada premiumni faollashtiradi.\n"
        "Odatda <b>5-15 daqiqa</b> ichida.",
        parse_mode="HTML",
    )
    return True

async def precheckout_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Stars to'lovi oldidan Telegram so'raydi: buyurtma hali amalda'mi?
    10 soniya ichida javob berish shart."""
    q = update.pre_checkout_query
    parsed = parse_stars_payload(q.invoice_payload)
    ok = (
        parsed is not None
        and parsed[1] == q.from_user.id
        and q.currency == "XTR"
        and q.total_amount == PLANS[parsed[0]]["stars"]
    )
    if ok:
        await q.answer(ok=True)
    else:
        logger.warning(f"Stars pre-checkout rad etildi: user={q.from_user.id} "
                       f"payload={q.invoice_payload!r} amount={q.total_amount}")
        await q.answer(ok=False, error_message=(
            "Bu hisob-faktura eskirgan. Botda tarifni qaytadan tanlang."))

async def successful_payment_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Stars to'lovi muvaffaqiyatli — premium avtomatik yoqiladi."""
    sp      = update.message.successful_payment
    user    = update.effective_user
    parsed  = parse_stars_payload(sp.invoice_payload)
    if parsed is None:
        logger.error(f"Stars: noma'lum payload {sp.invoice_payload!r} "
                     f"charge={sp.telegram_payment_charge_id}")
        await context.bot.send_message(
            chat_id=ADMIN_ID,
            text=(f"⚠️ <b>Stars to'lovi — payload tanilmadi!</b>\n"
                  f"🆔 <code>{user.id}</code> | {sp.total_amount} ⭐\n"
                  f"charge: <code>{sp.telegram_payment_charge_id}</code>\n"
                  f"Premiumni qo'lda yoqing."),
            parse_mode="HTML",
        )
        return
    plan_key, _ = parsed
    plan = PLANS[plan_key]
    async with db_pool.acquire() as conn:
        inserted = await conn.fetchval("""
            INSERT INTO star_payments (telegram_id, plan, days, stars, charge_id)
            VALUES ($1, $2, $3, $4, $5)
            ON CONFLICT (charge_id) DO NOTHING
            RETURNING id
        """, user.id, plan_key, plan["days"], sp.total_amount,
            sp.telegram_payment_charge_id)
    if inserted is None:
        logger.info(f"Stars: takroriy successful_payment e'tiborsiz "
                    f"({sp.telegram_payment_charge_id})")
        return
    until = await activate_premium(user.id, plan["days"])
    until_txt = until.strftime("%d.%m.%Y") if until else ""
    await update.message.reply_text(
        f"🎉 <b>Premium faollashtirildi!</b>\n\n"
        f"📅 Tarif: <b>{plan['name']}</b>\n"
        f"⏳ Amal qiladi: <b>{until_txt}</b> gacha\n\n"
        f"Rahmat! /start",
        parse_mode="HTML",
    )
    try:
        await context.bot.send_message(
            chat_id=ADMIN_ID,
            text=(f"⭐ <b>Stars to'lovi!</b>\n\n"
                  f"👤 {html.escape(user.full_name or '')}\n"
                  f"🆔 <code>{user.id}</code>\n"
                  f"📅 {plan['name']} — {sp.total_amount} ⭐\n"
                  f"✅ Premium avtomatik yoqildi ({until_txt} gacha)"),
            parse_mode="HTML",
        )
    except Exception as e:
        logger.warning(f"Stars admin xabari yuborilmadi: {e}")

async def paysupport_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/paysupport — Telegram Stars qoidalari bo'yicha majburiy buyruq."""
    user = update.effective_user
    await update.message.reply_text(
        "🛟 <b>To'lov bo'yicha yordam</b>\n\n"
        "So'rovingiz adminga yuborildi — tez orada shu chatda bog'lanamiz.\n"
        "Muammoni batafsil yozib qoldirishingiz mumkin.",
        parse_mode="HTML",
    )
    try:
        await context.bot.send_message(
            chat_id=ADMIN_ID,
            text=(f"🛟 <b>/paysupport</b>\n"
                  f"👤 {html.escape(user.full_name or '')}\n"
                  f"🆔 <code>{user.id}</code>"),
            parse_mode="HTML",
        )
    except Exception as e:
        logger.warning(f"paysupport admin xabari yuborilmadi: {e}")

# ===================== HANDLERLAR =====================

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    is_new = await is_new_user(user.id)
    await ensure_user(user.id, user.first_name)

    due_debts = await check_due_debts(user.id)
    if due_debts:
        msg = "🔔 <b>Qarz eslatmasi!</b>\n\n"
        overdue = [d for d in due_debts if d["days_left"] < 0]
        today_debts = [d for d in due_debts if d["days_left"] == 0]
        urgent = [d for d in due_debts if 0 < d["days_left"] <= 3]
        soon = [d for d in due_debts if 3 < d["days_left"] <= 14]
        future = [d for d in due_debts if d["days_left"] > 14]

        if overdue:
            msg += "⚠️ <b>KECHIKKAN:</b>\n"
            for d in overdue:
                msg += f"⛔️ {d['person_name']} — {format_money(float(d['amount']))} ({abs(d['days_left'])} kun kechikdi)\n"
            msg += "\n"

        if today_debts:
            msg += "🚨 <b>BUGUN:</b>\n"
            for d in today_debts:
                emoji = "🟢" if d["direction"] == "took" else "🔴"
                action = "qaytarishingiz" if d["direction"] == "took" else "olishingiz"
                msg += f"{emoji} {d['person_name']} — {format_money(float(d['amount']))} ({action})\n"
            msg += "\n"

        if urgent:
            msg += "🟠 <b>1-3 kun ichida:</b>\n"
            for d in urgent:
                msg += f"📅 {d['days_left']} kun ({d['due_date'].strftime('%d.%m')}) — {d['person_name']}: {format_money(float(d['amount']))}\n"
            msg += "\n"

        if soon:
            msg += "🟡 <b>1-2 hafta ichida:</b>\n"
            for d in soon:
                msg += f"📅 {d['days_left']} kun ({d['due_date'].strftime('%d.%m')}) — {d['person_name']}: {format_money(float(d['amount']))}\n"
            msg += "\n"

        if future:
            msg += "🔵 <b>Kelajakda (1 oy ichida):</b>\n"
            for d in future:
                msg += f"📅 {d['days_left']} kun ({d['due_date'].strftime('%d.%m')}) — {d['person_name']}: {format_money(float(d['amount']))}\n"

        await update.message.reply_text(
            msg, parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("💸 Qarzlar", callback_data="debts")
            ]])
        )

    if is_new:
        onboarding_text = (
            f"👋 Salom, <b>{user.first_name}</b>!\n\n"
            f"Men <b>Oson</b> — sizning shaxsiy moliya yordamchingizman. "
            f"Pulingiz qayerga ketayotganini birga kuzatib boramiz.\n\n"
            f"🎁 Sizga <b>7 kunlik bepul sinov</b> ochdim va <b>Naqd</b> hamda "
            f"<b>Karta</b> hisoblarini tayyorlab qo'ydim.\n\n"
            f"Boshlaymizmi? Birinchi xarajatingizni yozing yoki ovoz yuboring, "
            f"men yozib boraman 👇"
        )
        await update.message.reply_text(
            onboarding_text, parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("📖 Qanday ishlaydi?", callback_data="tour_0")],
                [InlineKeyboardButton("💸 Xarajat qo'shish", callback_data="add_expense")],
                [InlineKeyboardButton("⏭ Keyinroq", callback_data="back_main")]
            ])
        )
        return

    premium = await is_user_premium(user.id)
    if not premium:
        await show_payment_screen(update, context)
        return

    days_left = await get_trial_days_left(user.id)
    data   = await get_start_screen_data(user.id)
    stats  = data["stats"]
    today_stats = data["today_stats"]
    budget = await get_budget(user.id)
    bals   = data["balances"]

    trial_msg = ""
    if days_left > 0:
        trial_msg = f"🎁 Bepul sinov: <b>{days_left} kun qoldi</b>\n"

    if today_stats["expenses"] > 0 or today_stats["income"] > 0:
        today_line = (
            f"📅 Bugun: {format_money(today_stats['expenses'])} xarajat, "
            f"{format_money(today_stats['income'])} daromad\n"
        )
    else:
        today_line = "📅 Bugun hali yozuv kiritilmadi.\n"

    streak = await get_current_streak(user.id)
    streak_line = f"🔥 {streak} kun ketma-ket\n" if streak > 0 else ""

    text = (
        f"👋 Assalomu alaykum, <b>{user.first_name}</b>!\n\n"
        f"💰 Joriy balans: <b>{format_money(data['total_balance'])}</b>\n"
        f"{today_line}"
        f"{streak_line}"
        f"{trial_msg}"
        f"\n━━━━━━━━━━━━━━━━━━━━\n"
        f"📅 <b>{datetime.now().strftime('%B %Y')}</b>\n"
        f"📥 Daromad : <b>{format_money(stats['income'])}</b>\n"
        f"📤 Xarajat : <b>{format_money(stats['expenses'])}</b>\n"
        f"💵 Sof natija: <b>{format_money(stats['balance'])}</b>\n"
    )
    if budget > 0:
        pct = min(int(stats["expenses"] / budget * 10), 10)
        bar = "🟥" * pct + "⬜" * (10 - pct)
        remaining = budget - stats["expenses"]
        text += (
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"🎯 Budget : <b>{format_money(budget)}</b>\n"
            f"📊 {bar} {int(stats['expenses']/budget*100)}%\n"
            f"✅ Qolgan : <b>{format_money(max(remaining, 0))}</b>\n"
        )
    text += "\nKerakli amalni tanlang 👇"
    # VAZIFA 6: /start — menyu ko'rsatilishi RUXSAT ETILGAN joylardan biri,
    # shuning uchun shart-sharoitsiz yuboriladi; bayroq DB'ga yoziladi
    # (keyingi "🏠 Bosh menyu" bosilganda qayta yuborilmasligi uchun).
    await mark_reply_kb_shown(user.id)
    await update.message.reply_text(
        text, parse_mode="HTML", reply_markup=main_reply_keyboard())

async def menu_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """VAZIFA 6: /menu — Bosh menyuni ko'rsatadigan RUXSAT ETILGAN joylardan
    biri (/start va "🏠 Bosh menyu" tugmasi bilan bir qatorda). Avval bu
    buyruq umuman mavjud emas edi."""
    user_id = update.effective_user.id
    txns  = await get_month_transactions(user_id)
    stats = calc_stats(txns)
    kb_already_shown = await is_reply_kb_shown(user_id)
    await update.message.reply_text(
        f"🏠 <b>Bosh menyu</b>\n\n"
        f"📅 {datetime.now().strftime('%B %Y')}\n"
        f"📥 {format_money(stats['income'])}\n"
        f"📤 {format_money(stats['expenses'])}\n"
        f"💵 {format_money(stats['balance'])}\n\n"
        f"Kerakli amalni tanlang 👇",
        parse_mode="HTML",
        reply_markup=None if kb_already_shown else main_reply_keyboard(),
    )
    if not kb_already_shown:
        await mark_reply_kb_shown(user_id)

async def _handle_debt_repay(user_id, item, context, bot, chat_id):
    """VAZIFA 4: 'eski qarz to'lovi' / 'qarzimni qaytardim' kabi — bu YANGI
    qarz EMAS, MAVJUD ochiq qarzni yopish so'rovi. Yangi debts yozuvi
    yaratmaydi, aksincha:
      - ism bo'yicha ANIQ bitta ochiq qarz topilsa -> darhol balans so'raydi
        (mark_paid_ bilan bir xil oqim)
      - bir nechta mos qarz topilsa -> tanlash tugmalari beradi
      - hech qanday mos ochiq qarz topilmasa -> buni yangi qarz sifatida
        qo'shishni taklif qiladi (agar summa aytilgan bo'lsa)."""
    person = item.get("person")
    open_debts = await get_debts(user_id)
    matches = _match_debts_by_person(open_debts, person)

    if len(matches) == 1:
        debt = matches[0]
        balances = await get_balances(user_id)
        msg, markup = debt_balance_prompt(debt, balances)
        header = f"🤝 <b>{person or debt['person_name']}</b> bilan hisob-kitob topildi:\n\n"
        await bot.send_message(chat_id=chat_id, text=header + msg,
                                parse_mode="HTML", reply_markup=markup)
        return

    if len(matches) > 1:
        await bot.send_message(
            chat_id=chat_id,
            text=f"🤝 <b>{person}</b> nomida bir nechta ochiq qarz topildi. "
                 f"Qaysi biri yopilsin?",
            parse_mode="HTML",
            reply_markup=debt_pick_keyboard(matches),
        )
        return

    # Hech qanday mos ochiq qarz topilmadi
    display_person = person or "Noma'lum"
    amount = item.get("amount") or 0
    text_msg = f"🤝 <b>{display_person}</b> uchun ochiq qarz topilmadi.\n"
    buttons = []
    if amount and amount > 0:
        context.user_data["debt_person"] = display_person
        context.user_data["debt_amount"] = amount
        context.user_data["debt_direction"] = "gave"
        text_msg += (
            f"\n💰 Aytilgan summa: <b>{format_money(amount)}</b>\n\n"
            f"Buni yangi qarz sifatida (men bergan) qo'shaymi?"
        )
        buttons.append([InlineKeyboardButton(
            "➕ Ha, yangi qarz sifatida qo'sh", callback_data="debt_skip_date")])
        buttons.append([InlineKeyboardButton(
            "❌ Bekor qilish", callback_data="debtrepay_cancel")])
    else:
        text_msg += "\n<i>Agar bu yangi qarz bo'lsa, 💸 Qarzlar bo'limidan qo'lda qo'shing.</i>"
        buttons.append([InlineKeyboardButton("💸 Qarzlar bo'limi", callback_data="debts")])

    await bot.send_message(chat_id=chat_id, text=text_msg, parse_mode="HTML",
                            reply_markup=InlineKeyboardMarkup(buttons))


async def _process_parsed_text(user_id, context, text, status_msg, label="Tanildi", emoji_prefix="🎤"):
    """Ovozdan yoki erkin matndan (masalan '20 ming taksi') ajratilgan
    amaliyotlarni qayta ishlaydi: pul amaliyotlari VA yangi qarzlar bir xil
    balans tanlash bosqichidan o'tadi (shuning uchun 'qarz berdim' balansdan
    to'g'ri ayriladi) — voice_handler va matnli tez-kiritish (message_handler)
    uchun umumiy."""
    transactions = await parse_voice_transactions(text)

    if not transactions:
        await status_msg.edit_text(
            f"{emoji_prefix} <b>{label}:</b> {text}\n\n"
            f"🤔 Bu yerdan summa topa olmadim.\n"
            f"<i>Masalan: «Non uchun 5000 so'm» deb yozing yoki ayting.</i>",
            parse_mode="HTML"
        )
        return

    # YANGI qarzlar — balans tanlangandan keyin saqlanadi (pastda, selbal_
    # handlerida), aks holda asosiy balansdan summa ayrilmay qoladi.
    debts_new   = [t for t in transactions if t["type"] in ("debt_gave", "debt_took")]
    # MAVJUD qarzni yopish so'rovlari — alohida xabar(lar)da, chunki foydalanuvchi
    # tasdiqi/tanlovi kerak bo'lishi mumkin (VAZIFA 4)
    debt_repays = [t for t in transactions if t["type"] == "debt_repay"]
    money_txns  = [t for t in transactions if t["type"] in ("income", "expense")]

    debt_summary = ""
    for d in debts_new:
        direction = "gave" if d["type"] == "debt_gave" else "took"
        emoji = "🔴" if direction == "gave" else "🟢"
        action = "beriladi" if direction == "gave" else "olinadi"
        debt_summary += f"{emoji} Qarz {action}: {d.get('person') or '—'} — {format_money(d['amount'])}\n"

    for r in debt_repays:
        await _handle_debt_repay(user_id, r, context, context.bot, status_msg.chat_id)
    if debt_repays:
        debt_summary += f"🤝 {len(debt_repays)} ta qarz-hisob so'rovi yuqoridagi xabar(lar)da — tasdiqlang\n"

    # Agar na yangi qarz, na pul amaliyoti bo'lmasa (faqat repay so'rovi bo'lgan holat)
    if not money_txns and not debts_new:
        await status_msg.edit_text(
            f"{emoji_prefix} <b>{label}:</b> {text}\n\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"{debt_summary}",
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("💸 Qarzlar", callback_data="debts"),
                InlineKeyboardButton("🏠 Menyu", callback_data="back_main")
            ]])
        )
        return

    # Qarz(lar) — qo'lda kiritishdagi kabi to'liq so'rov bilan: avval
    # qaytarish muddati, keyin pul qaysi hisobdan chiqdi/tushdi. Bir nechta
    # qarz bo'lsa — navbat bilan; pul amaliyotlari (bo'lsa) qarzlardan keyin.
    if debts_new:
        context.user_data.pop("pending_debts", None)
        if money_txns:
            context.user_data["pending_txns"] = money_txns
            context.user_data["pending_text"] = text
        else:
            context.user_data.pop("pending_txns", None)
        context.user_data["debt_queue"] = debts_new[1:]
        summary = f"{emoji_prefix} <b>{label}:</b> {html.escape(text)}\n\n━━━━━━━━━━━━━━━━━━━━\n{debt_summary}"
        if money_txns:
            summary += f"📋 Yana {len(money_txns)} ta amaliyot — qarzdan keyin so'rayman.\n"
        summary += "\nAvval qarzni aniqlab olaylik 👇"
        await status_msg.edit_text(summary, parse_mode="HTML")
        await _start_voice_debt(user_id, context, debts_new[0])
        return

    if money_txns:
        context.user_data["pending_txns"] = money_txns
    context.user_data["pending_text"] = text

    # Xulosa ko'rsatish
    summary = f"{emoji_prefix} <b>{label}:</b> {text}\n\n━━━━━━━━━━━━━━━━━━━━\n"
    if debt_summary:
        summary += debt_summary + "\n"
    if money_txns:
        summary += f"📋 <b>{len(money_txns)} ta amaliyotni ajratdim:</b>\n\n"
        for i, t in enumerate(money_txns, 1):
            emoji = "📥" if t["type"] == "income" else "📤"
            summary += f"{i}. {emoji} {format_money(t['amount'])} — {t['category']}\n   <i>{t['note']}</i>\n"
    summary += "\nQaysi hisobga yozib qo'yay?"

    bals = await get_balances(user_id)
    await status_msg.edit_text(
        summary,
        parse_mode="HTML",
        reply_markup=balance_select_keyboard(bals)
    )

async def voice_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id

    premium = await is_user_premium(user_id)
    if not premium:
        await show_payment_screen(update, context)
        return

    if not ai_quota_take(user_id, "voice"):
        await update.message.reply_text(ai_limit_text("voice"), parse_mode="HTML")
        return

    msg = await update.message.reply_text("🎧 Eshityapman...")

    voice = update.message.voice
    file  = await context.bot.get_file(voice.file_id)

    with tempfile.NamedTemporaryFile(suffix=".ogg", delete=False) as tmp:
        tmp_path = tmp.name
    try:
        await file.download_to_drive(tmp_path)
        text = await transcribe_voice(tmp_path)
    finally:
        # delete=False edi va fayl hech qachon o'chirilmasdi — diskda yig'ilib qolardi
        try:
            os.unlink(tmp_path)
        except OSError:
            pass

    if not text:
        await msg.edit_text("😕 Ovozingizni yaxshi eshita olmadim. Yana bir bor, sekinroq aytib ko'ring.")
        return

    # 2-bosqich: eshitganini ko'rsatib, yozib olayotganini bildiradi —
    # foydalanuvchi yordamchi ishlayotganini ko'rib turadi
    try:
        await msg.edit_text(
            f"🎧 <b>Eshitdim:</b> {html.escape(text)}\n\n✍️ Yozib olyapman...",
            parse_mode="HTML")
    except Exception:
        pass

    await _process_parsed_text(user_id, context, text, msg, label="Eshitdim", emoji_prefix="🎧")


async def receipt_document_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Chek skrinshoti "fayl" sifatida yuborilsa (siqilmagan rasm)."""
    # Chek kutilmayotgan bo'lsa — hech narsa qilmaymiz (avvalgi xatti-harakat).
    await submit_payment_receipt(update, context, update.message.document.file_id,
                                 is_document=True)

async def photo_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Chek rasmi qabul qilib, GPT Vision orqali tahlil qiladi."""
    user_id = update.effective_user.id

    # Karta to'lovi cheki kutilayotgan bo'lsa — premium tekshiruvidan OLDIN
    # (muddati tugagan foydalanuvchi ham to'lov chekini yubora olishi kerak).
    if await submit_payment_receipt(update, context, update.message.photo[-1].file_id):
        return

    premium = await is_user_premium(user_id)
    if not premium:
        await show_payment_screen(update, context)
        return

    if not ai_quota_take(user_id, "receipt"):
        await update.message.reply_text(ai_limit_text("receipt"), parse_mode="HTML")
        return

    msg = await update.message.reply_text(
        "📸 Chekni oldim, o'qiyapman... (5-10 soniya)"
    )

    photo = update.message.photo[-1]
    file = await context.bot.get_file(photo.file_id)

    image_bytes_io = await file.download_as_bytearray()
    image_bytes = bytes(image_bytes_io)

    if len(image_bytes) > 10 * 1024 * 1024:
        await msg.edit_text(
            "😕 Rasm juda katta ekan (10 MB dan ortiq).\n"
            "Kichikroq rasm yuboring, men o'qib beraman."
        )
        return

    result = await analyze_receipt_image(image_bytes)

    if not result["success"]:
        error_messages = {
            "not_a_receipt": (
                "🤔 Bu chekka o'xshamayapti.\n\n"
                "Do'kon yoki to'lov chekining aniq rasmini yuboring."
            ),
            "amount_not_detected": (
                "😕 Chekdagi summani o'qiy olmadim.\n\n"
                "Yorug' joyda, to'g'ri burchakdan qaytadan suratga olib "
                "yuboring."
            ),
            "api_error": "😕 Hozir chekni o'qiy olmayapman. Birozdan keyin qayta yuboring.",
        }
        error_text = error_messages.get(
            result["error"],
            f"❌ Xatolik yuz berdi. Qaytadan urinib ko'ring."
        )
        await msg.edit_text(error_text)
        return

    context.user_data["receipt_parsed"] = result

    confidence_emoji = {"high": "🟢", "medium": "🟡", "low": "🔴"}
    conf_emoji = confidence_emoji.get(result["confidence"], "⚪")

    merchant_text = f"\n🏪 Savdo: <b>{result['merchant']}</b>" if result.get("merchant") else ""

    confirmation_text = (
        f"🧾 <b>Chek tahlili tayyor</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"📤 Tur: <b>Xarajat</b>{merchant_text}\n"
        f"💰 Summa: <b>{format_money(result['amount'])}</b>\n"
        f"🏷 Kategoriya: <b>{result['category']}</b>\n"
        f"📝 Izoh: <i>{result['note']}</i>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"{conf_emoji} Ishonch: {result['confidence']}\n\n"
        f"Tasdiqlaysizmi?"
    )

    keyboard = InlineKeyboardMarkup([
        [
            InlineKeyboardButton("✅ Tasdiqlash", callback_data="receipt_confirm"),
            InlineKeyboardButton("✏️ Tahrirlash", callback_data="receipt_edit"),
        ],
        [InlineKeyboardButton("❌ Bekor qilish", callback_data="receipt_cancel")],
    ])

    await msg.edit_text(
        confirmation_text,
        parse_mode="HTML",
        reply_markup=keyboard
    )


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "📖 <b>Yordam — Oson Byudjet</b>\n\n"
        "/start — Bosh menyu\n/menu — Bosh menyu\n/help — Yordam\n/tour — Botni tanishtirish turi\n/oxirgi — Oxirgi amaliyotlar (tahrirlash)\n"
        "/sverka — Hisoblarni cho'ntakdagi haqiqiy pul bilan tenglashtirish\n\n"
        "➕ Daromad/Xarajat kiritish\n"
        "🎤 Ovoz orqali kiritish (bir nechta amaliyot ham)\n"
        "📸 Chek rasm orqali kiritish\n"
        "✏️ Har bir amaliyotni tahrirlash/o'chirish\n"
        "💳 Balanslar bilan bog'langan\n"
        "📊 Statistika va PDF hisobot\n"
        "💸 Qarzlar ro'yxati\n"
        "🎯 Byudjet belgilash\n\n"
        "📖 Qo'llanma videosi — menyudan",
        parse_mode="HTML"
    )

async def tour_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Botni tanishtirish turini istalgan vaqt qayta ko'rsatadi (test uchun
    ham qulay — yangi foydalanuvchi bo'lish shart emas)."""
    await update.message.reply_text(
        _tour_text(0), parse_mode="HTML", reply_markup=_tour_keyboard(0)
    )

async def video_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Admin video yuborsa, file_id ni qaytaradi (qo'llanma videosini sozlash uchun)."""
    user_id = update.effective_user.id
    if user_id != ADMIN_ID:
        return

    video = update.message.video or update.message.document
    if not video:
        return

    file_id = video.file_id
    file_size = getattr(video, "file_size", 0) or 0
    duration = getattr(video, "duration", 0) or 0

    await update.message.reply_text(
        f"✅ <b>Video qabul qilindi!</b>\n\n"
        f"📹 Davomiyligi: <b>{duration} sek</b>\n"
        f"💾 Hajmi: <b>{file_size / 1024 / 1024:.1f} MB</b>\n\n"
        f"🔑 <b>file_id:</b>\n"
        f"<code>{file_id}</code>\n\n"
        f"📋 <i>Yuqoridagi file_id ni nusxalab, Railway'da\n"
        f"(Variables bo'limi) GUIDE_VIDEO_FILE_ID environment variable'ga qo'ying.</i>",
        parse_mode="HTML"
    )

async def admin_test_reminder(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Admin uchun: kunlik eslatmani zudlik bilan test qilish."""
    user_id = update.effective_user.id
    if user_id != ADMIN_ID:
        await update.message.reply_text("❌ Bu komanda faqat admin uchun.")
        return

    await update.message.reply_text(
        "🔔 <b>Kunlik eslatma test qilinmoqda...</b>\n\n"
        "Barcha foydalanuvchilarga (bugun kiritmaganlariga) eslatma yuboriladi.",
        parse_mode="HTML"
    )

    await send_daily_reminders(context.bot, force=True)

    await update.message.reply_text(
        "✅ <b>Test tugadi!</b>\n\n"
        "Natijalarni Railway logs'dan ko'ring:\n"
        "<code>✅ Eslatmalar yuborildi: X ta</code>",
        parse_mode="HTML"
    )

async def admin_stats(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Admin uchun: umumiy statistika."""
    user_id = update.effective_user.id
    if user_id != ADMIN_ID:
        await update.message.reply_text("❌ Bu komanda faqat admin uchun.")
        return

    async with db_pool.acquire() as conn:
        total_users = await conn.fetchval("SELECT COUNT(*) FROM users")
        premium_users = await conn.fetchval(
            "SELECT COUNT(*) FROM users WHERE is_premium = TRUE AND premium_until > NOW()"
        )
        today_active = await conn.fetchval(f"""
            SELECT COUNT(DISTINCT telegram_id) FROM transactions
            WHERE DATE({_tz_col('date')}) = (NOW() AT TIME ZONE 'Asia/Tashkent')::date
        """)
        week_active = await conn.fetchval("""
            SELECT COUNT(DISTINCT telegram_id) FROM transactions
            WHERE date >= NOW() - INTERVAL '7 days'
        """)
        total_txns = await conn.fetchval("SELECT COUNT(*) FROM transactions")

    msg = (
        f"👑 <b>Admin Statistika</b>\n\n"
        f"👥 Jami foydalanuvchilar: <b>{total_users}</b>\n"
        f"⭐ Premium: <b>{premium_users}</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"📅 Bugun faol: <b>{today_active}</b>\n"
        f"📊 Haftalik faol: <b>{week_active}</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"💳 Jami tranzaksiyalar: <b>{total_txns}</b>\n"
    )
    await update.message.reply_text(msg, parse_mode="HTML")

async def recent_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/oxirgi — oxirgi amaliyotlar ro'yxati (tahrirlash uchun)."""
    user_id = update.effective_user.id
    if not await is_user_premium(user_id):
        await show_payment_screen(update, context)
        return
    await _show_recent(user_id, reply_fn=update.message.reply_text)

async def mcp_token_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/mcp_token — 24 soatlik MCP Bearer token generatsiya qiladi."""
    user_id = update.effective_user.id
    if not await is_user_premium(user_id):
        await update.message.reply_text(
            "❌ Bu funksiya faqat premium foydalanuvchilar uchun.",
            parse_mode="HTML",
        )
        return
    token = await create_mcp_token(user_id)
    await update.message.reply_text(
        "🔑 <b>MCP API Token</b>\n\n"
        f"<code>{token}</code>\n\n"
        "⏰ <b>24 soat</b> davomida amal qiladi.\n"
        "🔒 Bu tokenni hech kim bilan ulashmang!\n\n"
        "<b>Ishlatish:</b>\n"
        "<code>Authorization: Bearer &lt;token&gt;</code>\n\n"
        f"📋 Manifest: <code>{WEBHOOK_URL}/.well-known/mcp.json</code>",
        parse_mode="HTML",
    )

async def mcp_login_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/mcp_login — Claude (yoki boshqa MCP mijoz)ni "bitta manzil
    joylashtirib ulash" (OAuth) oqimida ulash uchun bir martalik kod."""
    user_id = update.effective_user.id
    if not await is_user_premium(user_id):
        await update.message.reply_text(
            "❌ Bu funksiya faqat premium foydalanuvchilar uchun.",
            parse_mode="HTML",
        )
        return
    code = await create_oauth_link_code(user_id)
    await update.message.reply_text(
        "🤖 <b>AI ulash kodi</b>\n\n"
        f"<code>{code}</code>\n\n"
        "⏰ <b>10 daqiqa</b> davomida amal qiladi.\n"
        "Claude'da ulanish sahifasiga shu kodni kiriting.",
        parse_mode="HTML",
    )

def _mcp_config_slug(label: str) -> str:
    slug = "".join(c if c.isalnum() else "-" for c in label.lower()).strip("-")
    while "--" in slug:
        slug = slug.replace("--", "-")
    return slug or "oson-byudjet"

def _mcp_token_message(label: str, token: str) -> str:
    """/mcp_ulash buyrug'i va "🔗 AI'ga ulash" tugmasi UMUMIY foydalanadigan
    xabar matni. Ikki usul ko'rsatiladi:
    1) Bitta URL (token manzil ichida) — Authorization header'ni qo'llab-
       quvvatlamaydigan har qanday MCP mijoziga (Hisobchi AI'dagi kabi)
       shunchaki shu URL'ni joylashtirish kifoya.
    2) Claude Desktop config bloki — header-based auth qo'llab-quvvatlagan
       mijozlar uchun.
    Ikkalasi ham BIR XIL tokendan foydalanadi (mcp_jsonrpc_handler ikkala
    yo'ldan ham xuddi shu resolve_mcp_auth orqali tekshiradi)."""
    slug = _mcp_config_slug(label)
    one_click_url = f"{WEBHOOK_URL}/mcp/{token}"
    config_snippet = (
        "{\n"
        '  "mcpServers": {\n'
        f'    "{slug}": {{\n'
        f'      "url": "{WEBHOOK_URL}/mcp",\n'
        '      "headers": { "Authorization": "Bearer ' + token + '" }\n'
        "    }\n"
        "  }\n"
        "}"
    )
    return (
        "🔑 <b>Yangi MCP ulanish yaratildi</b>\n\n"
        f"Nom: <b>{html.escape(label)}</b>\n\n"
        "⚠️ Quyidagi manzil/token <b>faqat shu yerda, bir marta</b> ko'rsatiladi — "
        "saqlab qo'ying, boshqa hech kimga yubormang.\n"
        "⏰ Muddatsiz amal qiladi, faqat <code>/mcp_ochirish</code> orqali bekor qilinadi.\n\n"
        "<b>1) Bitta manzil bilan ulash (istalgan AI'ga — Claude, ChatGPT va h.k.):</b>\n"
        "Shu manzilni connector/MCP manzili sifatida joylashtiring, boshqa hech narsa "
        "sozlash shart emas:\n"
        f"<code>{html.escape(one_click_url)}</code>\n\n"
        "<b>2) Claude Desktop config (claude_desktop_config.json):</b>\n"
        f"<pre>{html.escape(config_snippet)}</pre>"
    )

async def mcp_ulash_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/mcp_ulash [nom] — P0: bitta /mcp manzili uchun doimiy (muddatsiz,
    faqat qo'lda /mcp_ochirish bilan bekor qilinadigan) token yaratadi.
    Ochiq qiymat FAQAT shu xabarda ko'rsatiladi, bazada faqat hash saqlanadi
    — qayta ko'rish imkoni yo'q, yo'qotilsa yangisini oling."""
    user_id = update.effective_user.id
    if not await is_user_premium(user_id):
        await update.message.reply_text(
            "❌ Bu funksiya faqat premium foydalanuvchilar uchun.",
            parse_mode="HTML",
        )
        return

    label = " ".join(context.args).strip() if context.args else ""
    if not label:
        existing = await list_mcp_api_tokens(user_id)
        label = f"Hisob {len(existing) + 1}"

    token = await create_mcp_api_token(user_id, label)
    await update.message.reply_text(_mcp_token_message(label, token), parse_mode="HTML")

async def mcp_royxat_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/mcp_royxat — faol (bekor qilinmagan) MCP tokenlar ro'yxati."""
    user_id = update.effective_user.id
    tokens = await list_mcp_api_tokens(user_id)
    if not tokens:
        await update.message.reply_text(
            "📋 Faol MCP tokeningiz yo'q. <code>/mcp_ulash</code> orqali yangi token oling.",
            parse_mode="HTML",
        )
        return
    lines = ["📋 <b>Faol MCP tokenlar:</b>\n"]
    for t in tokens:
        last_used = (t["last_used_at"].strftime("%d.%m.%Y %H:%M")
                     if t["last_used_at"] else "hali ishlatilmagan")
        lines.append(f"• <b>{html.escape(t['label'])}</b> — oxirgi ishlatilgan: {last_used}")
    await update.message.reply_text("\n".join(lines), parse_mode="HTML")

async def mcp_ochirish_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/mcp_ochirish <nom> — berilgan nomdagi faol tokenni bekor qiladi."""
    user_id = update.effective_user.id
    label = " ".join(context.args).strip() if context.args else ""
    if not label:
        await update.message.reply_text(
            "❗️ Nomini ko'rsating: <code>/mcp_ochirish Asosiy akkaunt</code>\n"
            "Nomlarni <code>/mcp_royxat</code> orqali ko'rishingiz mumkin.",
            parse_mode="HTML",
        )
        return
    ok = await revoke_mcp_api_token(user_id, label)
    if ok:
        await update.message.reply_text(
            f"🗑 <b>{html.escape(label)}</b> tokeni bekor qilindi.",
            parse_mode="HTML",
        )
    else:
        await update.message.reply_text(
            f"❌ <b>{html.escape(label)}</b> nomli faol token topilmadi.\n"
            "Nomlarni <code>/mcp_royxat</code> orqali tekshiring.",
            parse_mode="HTML",
        )

async def button_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query   = update.callback_query
    await query.answer()
    data    = query.data
    user_id = query.from_user.id

    async def safe_edit(text, **kwargs):
        try:
            await query.edit_message_text(text, **kwargs)
        except Exception:
            await context.bot.send_message(
                chat_id=user_id, text=text, **kwargs
            )

    # ---------- TO'LOV BLOKLARI (premiumdan oldin) ----------
    if data in ("pay_plans", "premium"):
        await show_payment_screen(update, context, expired=False)
        return

    elif data in ("pay_monthly", "pay_quarterly", "pay_yearly"):
        plan_key = data[len("pay_"):]
        plan = PLANS[plan_key]
        context.user_data.pop("awaiting_payment_receipt", None)
        if CARD_NUMBER:
            owner_line = f"👤 <b>Egasi:</b> {html.escape(CARD_OWNER)}\n" if CARD_OWNER else ""
            text = (
                f"💳 <b>{plan['name']} — {plan['price']:,} so'm</b>\n\n"
                f"<b>1-usul: Karta (Click / Payme / bank ilovasi)</b>\n"
                f"🏦 <b>Karta:</b> <code>{html.escape(CARD_NUMBER)}</code>\n"
                f"{owner_line}"
                f"To'lov qilgach «✅ Kartaga to'lov qildim» ni bosing va chek "
                f"skrinshotini yuboring.\n\n"
                f"<b>2-usul: Telegram Stars</b> — {plan['stars']} ⭐, "
                f"premium darhol avtomatik yoqiladi."
            )
        else:
            text = (
                f"💎 <b>{plan['name']} — {plan['stars']} ⭐</b>\n\n"
                f"Telegram Stars orqali to'lang — premium darhol avtomatik yoqiladi."
            )
        await query.edit_message_text(
            text, parse_mode="HTML", reply_markup=plan_methods_keyboard(plan_key))
        return

    elif data.startswith("paystars_"):
        plan_key = data[len("paystars_"):]
        if plan_key not in PLANS:
            return
        plan = PLANS[plan_key]
        try:
            await context.bot.send_invoice(
                chat_id=user_id,
                title=f"Oson Budget Premium — {plan['name']}",
                description=(f"{plan['days']} kunlik premium: ovozli kiritish, chek "
                             f"skaneri, PDF hisobotlar, web-kabinet va boshqalar."),
                payload=build_stars_payload(plan_key, user_id),
                provider_token="",
                currency="XTR",
                prices=[LabeledPrice(f"Premium {plan['name']}", plan["stars"])],
            )
        except Exception as e:
            logger.error(f"Stars invoice yuborilmadi ({user_id}): {e}")
            await safe_edit("❌ Hisob-faktura yaratilmadi. Birozdan keyin qayta urinib ko'ring.")
        return

    elif data.startswith("paid_pay_"):
        plan_key = data[len("paid_pay_"):]
        if plan_key not in PLANS:
            return
        context.user_data["awaiting_payment_receipt"] = plan_key
        await query.edit_message_text(
            "📸 <b>Chek skrinshotini yuboring</b>\n\n"
            "Click / Payme / bank ilovasidagi to'lov chekining rasmini shu "
            "chatga yuboring — admin tekshirib, premiumni yoqadi.",
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("📨 Cheksiz yuborish", callback_data=f"paidnorcpt_{plan_key}")],
                [InlineKeyboardButton("🔙 Orqaga", callback_data=f"pay_{plan_key}")],
            ])
        )
        return

    elif data.startswith("paidnorcpt_"):
        plan_key = data[len("paidnorcpt_"):]
        if plan_key not in PLANS:
            return
        context.user_data.pop("awaiting_payment_receipt", None)
        await notify_admin_payment(context, user_id, query.from_user.full_name, plan_key)
        await query.edit_message_text(
            "⏳ <b>So'rovingiz yuborildi!</b>\n\n"
            "Admin to'lovni tekshirib, tez orada faollashtiradi.\n"
            "Odatda <b>5-15 daqiqa</b> ichida.",
            parse_mode="HTML"
        )
        return

    elif data.startswith("adm_confirm_") or data.startswith("adm_reject_"):
        # Faqat admin. callback_data'ni maxsus klient orqali soxtalashtirish
        # mumkin — tekshiruvsiz har kim o'ziga premium yoqib olishi mumkin edi.
        if user_id != ADMIN_ID:
            logger.warning(f"Admin bo'lmagan foydalanuvchi {user_id} "
                           f"'{data}' callback'ini yubordi — rad etildi")
            return

        async def admin_edit(text):
            # Chekli so'rov rasm bo'lib keladi — uning matni "caption".
            if query.message and (query.message.photo or query.message.document):
                await query.edit_message_caption(caption=text, parse_mode="HTML")
            else:
                await query.edit_message_text(text, parse_mode="HTML")

        parts = data.split("_")
        try:
            target_id = int(parts[2])
            days      = int(parts[3]) if data.startswith("adm_confirm_") else 0
        except (IndexError, ValueError):
            return

        if data.startswith("adm_confirm_"):
            until = await activate_premium(target_id, days)
            until_txt = until.strftime("%d.%m.%Y") if until else ""
            await admin_edit(
                f"✅ Premium faollashtirildi!\n🆔 {target_id} | 📅 {days} kun"
                f" | ⏳ {until_txt} gacha")
            await context.bot.send_message(
                chat_id=target_id,
                text="🎉 <b>Premium faollashtirildi!</b>\n\n"
                     f"⏳ Amal qiladi: <b>{until_txt}</b> gacha\n\n"
                     "Endi botdan to'liq foydalanishingiz mumkin.\n/start",
                parse_mode="HTML"
            )
        else:
            await admin_edit(f"❌ Bekor qilindi. 🆔 {target_id}")
            await context.bot.send_message(
                chat_id=target_id,
                text="❌ <b>To'lov tasdiqlanmadi.</b>\n\n"
                     "Muammo bo'lsa /paysupport orqali murojaat qiling.",
                parse_mode="HTML"
            )
        return

    # ---------- PREMIUM TEKSHIRUVI ----------
    premium = await is_user_premium(user_id)
    if not premium:
        await show_payment_screen(update, context)
        return

    # ---------- TRANZAKSIYANI TAHRIRLASH ----------
    if data.startswith("txedit:"):
        parts   = data.split(":")
        tx_id   = int(parts[1])
        is_fresh = len(parts) > 2 and parts[2] == "fresh"
        tx = await get_transaction(user_id, tx_id)
        if not tx:
            await query.edit_message_text("❌ Amaliyot topilmadi (o'chirilgan).")
            return
        if is_fresh:
            age = datetime.now(pytz.timezone("Asia/Tashkent")) - tx["created_at"].astimezone(pytz.timezone("Asia/Tashkent"))
            if age > timedelta(minutes=15):
                await safe_edit(
                    "⏱ <b>Bu yozuv eskirdi.</b>\n\n"
                    "15 daqiqadan keyin tezkor tugmalar ishlamaydi — "
                    "\"📝 Oxirgi amaliyotlar\" bo'limidan tahrirlang.",
                    parse_mode="HTML",
                    reply_markup=InlineKeyboardMarkup([[
                        InlineKeyboardButton("📝 Oxirgi amaliyotlar", callback_data="recent")],
                        [InlineKeyboardButton("🏠 Bosh menyu", callback_data="back_main")]])
                )
                return
        emoji  = "📥" if tx["type"] == "income" else "📤"
        type_t = "Daromad" if tx["type"] == "income" else "Xarajat"
        await query.edit_message_text(
            f"✏️ <b>Tahrirlash</b>\n\n"
            f"{emoji} {type_t}: <b>{format_money(float(tx['amount']))}</b>\n"
            f"🏷 {tx['category']}\n\nNimani o'zgartiramiz?",
            parse_mode="HTML", reply_markup=tx_edit_keyboard(tx_id))

    elif data.startswith("txback:"):
        tx_id = int(data.split(":")[1])
        text, kb = await render_tx_card(user_id, tx_id)
        if text:
            await query.edit_message_text(text, parse_mode="HTML", reply_markup=kb)
        else:
            await query.edit_message_text("❌ Amaliyot topilmadi.")

    elif data.startswith("txundo:"):
        tx_id = int(data.split(":")[1])
        new_id, err = await restore_transaction(user_id, tx_id)
        if err:
            await query.answer(err, show_alert=True)
            return
        await query.edit_message_text(
            "↩️ <b>Amaliyot tiklandi!</b>",
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("📝 Oxirgi amaliyotlar", callback_data="recent")],
                [InlineKeyboardButton("🏠 Bosh menyu", callback_data="back_main")]]))

    elif data.startswith("txdel:"):
        parts    = data.split(":")
        tx_id    = int(parts[1])
        is_fresh = len(parts) > 2 and parts[2] == "fresh"
        if is_fresh:
            tx = await get_transaction(user_id, tx_id)
            if not tx:
                await query.edit_message_text("❌ Amaliyot topilmadi.")
                return
            age = datetime.now(pytz.timezone("Asia/Tashkent")) - tx["created_at"].astimezone(pytz.timezone("Asia/Tashkent"))
            if age > timedelta(minutes=15):
                await safe_edit(
                    "⏱ <b>Bu yozuv eskirdi.</b>\n\n"
                    "15 daqiqadan keyin tezkor tugmalar ishlamaydi — "
                    "\"📝 Oxirgi amaliyotlar\" bo'limidan tahrirlang.",
                    parse_mode="HTML",
                    reply_markup=InlineKeyboardMarkup([[
                        InlineKeyboardButton("📝 Oxirgi amaliyotlar", callback_data="recent")],
                        [InlineKeyboardButton("🏠 Bosh menyu", callback_data="back_main")]])
                )
                return

        fallback_markup = InlineKeyboardMarkup([[
            InlineKeyboardButton("📝 Oxirgi amaliyotlar", callback_data="recent")],
            [InlineKeyboardButton("🏠 Bosh menyu", callback_data="back_main")]])

        ok = await delete_transaction_with_undo(user_id, tx_id)
        if ok:
            undo_markup = InlineKeyboardMarkup([
                [InlineKeyboardButton("↩️ Qaytarish", callback_data=f"txundo:{tx_id}")],
                [InlineKeyboardButton("📝 Oxirgi amaliyotlar", callback_data="recent")],
                [InlineKeyboardButton("🏠 Bosh menyu", callback_data="back_main")],
            ])
            await query.edit_message_text(
                "🗑 <b>Amaliyot o'chirildi, balans tiklandi.</b>\n\n"
                "<i>15 soniya ichida qaytarishingiz mumkin.</i>",
                parse_mode="HTML", reply_markup=undo_markup)
            fire_and_forget(expire_undo_button(
                context.bot, query.message.chat_id, query.message.message_id,
                tx_id, fallback_markup))
        else:
            await query.edit_message_text(
                "❌ Amaliyot topilmadi.", parse_mode="HTML", reply_markup=fallback_markup)

    elif data.startswith("txamt:"):
        tx_id = int(data.split(":")[1])
        context.user_data["awaiting_edit_amount"] = True
        context.user_data["edit_tx_id"] = tx_id
        await query.edit_message_text(
            "💰 Yangi summani kiriting (faqat raqam):\n<i>Masalan: 50000</i>",
            parse_mode="HTML")

    elif data.startswith("txtype:"):
        tx_id = int(data.split(":")[1])
        tx = await get_transaction(user_id, tx_id)
        if not tx:
            await query.edit_message_text("❌ Amaliyot topilmadi.")
            return
        if tx["type"] == "expense":
            new_type, new_cat = "income", "📦 Boshqa daromad"
        else:
            new_type, new_cat = "expense", "📦 Boshqa"
        await update_transaction(user_id, tx_id, new_type=new_type, new_category=new_cat)
        text, kb = await render_tx_card(user_id, tx_id)
        await query.edit_message_text(text, parse_mode="HTML", reply_markup=kb)

    elif data.startswith("txcat:"):
        tx_id = int(data.split(":")[1])
        tx = await get_transaction(user_id, tx_id)
        if not tx:
            await query.edit_message_text("❌ Amaliyot topilmadi.")
            return
        cats = INCOME_CATEGORIES if tx["type"] == "income" else EXPENSE_CATEGORIES
        buttons, row = [], []
        for i, c in enumerate(cats):
            row.append(InlineKeyboardButton(c, callback_data=f"txsetcat:{tx_id}:{i}"))
            if len(row) == 2:
                buttons.append(row); row = []
        if row:
            buttons.append(row)
        buttons.append([InlineKeyboardButton("⬅️ Orqaga", callback_data=f"txedit:{tx_id}")])
        await query.edit_message_text(
            "🏷 <b>Yangi kategoriyani tanlang:</b>",
            parse_mode="HTML", reply_markup=InlineKeyboardMarkup(buttons))

    elif data.startswith("txsetcat:"):
        _, tx_id_s, idx_s = data.split(":")
        tx_id = int(tx_id_s)
        tx = await get_transaction(user_id, tx_id)
        if not tx:
            await query.edit_message_text("❌ Amaliyot topilmadi.")
            return
        cats = INCOME_CATEGORIES if tx["type"] == "income" else EXPENSE_CATEGORIES
        new_cat = cats[int(idx_s)]
        old_cat = tx["category"]
        await update_transaction(user_id, tx_id, new_category=new_cat)
        # VAZIFA 3: qo'lda tuzatilgan kategoriyani keyingi lug'at/prompt
        # takomillashtirish uchun qayd qilib boramiz
        if new_cat != old_cat:
            await log_category_correction(
                user_id, tx.get("note") or "", old_cat, new_cat
            )
        text, kb = await render_tx_card(user_id, tx_id)
        await query.edit_message_text(text, parse_mode="HTML", reply_markup=kb)

    elif data == "recent":
        await _show_recent(user_id, query=query)

    # ---------- TANISHTIRUV TURI (yangi foydalanuvchi, "Qanday ishlaydi?") ----------
    elif data.startswith("tour_"):
        idx = int(data.split("_", 1)[1])
        await safe_edit(_tour_text(idx), parse_mode="HTML", reply_markup=_tour_keyboard(idx))

    # ---------- ASOSIY HANDLERLAR ----------
    elif data == "add_income":
        context.user_data["txn_type"] = "income"
        await safe_edit(
            "📥 <b>Daromad kategoriyasini tanlang:</b>",
            parse_mode="HTML",
            reply_markup=category_keyboard(INCOME_CATEGORIES, "income"))

    elif data == "add_expense":
        context.user_data["txn_type"] = "expense"
        await safe_edit(
            "📤 <b>Xarajat kategoriyasini tanlang:</b>",
            parse_mode="HTML",
            reply_markup=category_keyboard(EXPENSE_CATEGORIES, "expense"))

    elif data.startswith("cat_"):
        _, txn_type, idx = data.split("_", 2)
        cats     = INCOME_CATEGORIES if txn_type == "income" else EXPENSE_CATEGORIES
        category = cats[int(idx)]
        context.user_data.update({
            "category": category,
            "txn_type": txn_type,
        })
        bals = await get_balances(user_id)
        emoji = "📥" if txn_type == "income" else "📤"
        action = "qaysi balansga tushadi" if txn_type == "income" else "qaysi balansdan chiqadi"
        await query.edit_message_text(
            f"{emoji} <b>Kategoriya:</b> {category}\n\n"
            f"💳 Pul {action}?",
            parse_mode="HTML",
            reply_markup=balance_select_keyboard(bals))

    # ---------- BALANS TANLASH (yagona, birlashtirilgan) ----------
    elif data.startswith("selbal_"):
        balance_id = int(data.split("_")[1])

        # 1) Multi-transaction (ovozdan/matndan kelgan bir yoki bir nechta
        # amaliyot/qarz). VAZIFA 2: birlashtirilgan "N ta amaliyot saqlandi"
        # xabari olib tashlandi — har biri o'z boyitilgan kartasini oladi
        # (sana, oylik kategoriya jami, oylik balans bilan). Qarzlar ham
        # shu yerda — tanlangan balansga ta'sir qilishi uchun (bal.summasi
        # "berdim"da kamayadi, "oldim"da ortadi) add_debt balance_id bilan
        # chaqiriladi.
        pending_debts = context.user_data.pop("pending_debts", None)
        pending_txns = context.user_data.pop("pending_txns", None)
        if pending_debts or pending_txns:
            context.user_data.pop("pending_text", None)
            tz = pytz.timezone("Asia/Tashkent")
            first_card_sent = False

            for d in (pending_debts or []):
                direction = "gave" if d["type"] == "debt_gave" else "took"
                await add_debt(
                    user_id,
                    person_name=d.get("person") or "Noma'lum",
                    amount=d["amount"],
                    direction=direction,
                    due_date=None,
                    note=d.get("note", ""),
                    balance_id=balance_id,
                )
                emoji = "🔴" if direction == "gave" else "🟢"
                action = "berdim" if direction == "gave" else "oldim"
                card_text = (
                    f"✅ <b>Qarz {action}!</b>\n\n"
                    f"{emoji} 👤 {d.get('person') or '—'}\n"
                    f"💰 {format_money(d['amount'])}"
                )
                markup = InlineKeyboardMarkup([[
                    InlineKeyboardButton("💸 Qarzlar", callback_data="debts"),
                    InlineKeyboardButton("🏠 Menyu", callback_data="back_main")
                ]])
                if not first_card_sent:
                    await query.edit_message_text(card_text, parse_mode="HTML", reply_markup=markup)
                    first_card_sent = True
                else:
                    await context.bot.send_message(
                        chat_id=user_id, text=card_text,
                        parse_mode="HTML", reply_markup=markup)

            for t in (pending_txns or []):
                tx_date = t.get("date") or datetime.now(tz).date()
                tx_id = await add_transaction(
                    user_id, t["type"], t["amount"], t["category"],
                    t.get("note", ""), balance_id,
                    date=_tashkent_datetime_for_date(tx_date),
                )
                card_text = await build_saved_card(
                    user_id, t["type"], float(t["amount"]),
                    t["category"], t.get("note", ""), tx_date,
                    balance_id=balance_id)
                markup = tx_confirm_keyboard(tx_id, fresh=True)
                if not first_card_sent:
                    await query.edit_message_text(card_text, parse_mode="HTML", reply_markup=markup)
                    first_card_sent = True
                else:
                    await context.bot.send_message(
                        chat_id=user_id, text=card_text,
                        parse_mode="HTML", reply_markup=markup)

            if pending_txns:
                await maybe_send_onboarding_tip(context.bot, user_id, batch_count=len(pending_txns), context=context)
                streak_result = await close_streak_day(user_id)
                await notify_streak_result(context.bot, user_id, streak_result)
            return

        # 2) Bitta amaliyot (voice_parsed — chek tasdiqi ham shu yerga
        # keladi; chek tahlilida sana signali yo'q, shuning uchun bugungi
        # sana ishlatiladi).
        if context.user_data.get("voice_parsed"):
            parsed = context.user_data["voice_parsed"]
            tz = pytz.timezone("Asia/Tashkent")
            tx_date = parsed.get("date") or datetime.now(tz).date()
            tx_id = await add_transaction(
                user_id, parsed["type"], parsed["amount"],
                parsed["category"], parsed.get("note", parsed.get("text", "")), balance_id,
                date=_tashkent_datetime_for_date(tx_date),
            )
            context.user_data.pop("voice_parsed", None)

            card_text = await build_saved_card(
                user_id, parsed["type"], float(parsed["amount"]),
                parsed["category"], parsed.get("note", parsed.get("text", "")), tx_date,
                balance_id=balance_id)

            await query.edit_message_text(
                card_text, parse_mode="HTML",
                reply_markup=tx_confirm_keyboard(tx_id, fresh=True)
            )
            await maybe_send_onboarding_tip(context.bot, user_id, context=context)
            streak_result = await close_streak_day(user_id)
            await notify_streak_result(context.bot, user_id, streak_result)
            return

        # 3) Qo'lda kiritish (cat_ tugmasidan keyin — miqdor so'raladi)
        context.user_data["balance_id"] = balance_id
        context.user_data["awaiting_amount"] = True
        emoji = "📥" if context.user_data.get("txn_type") == "income" else "📤"
        await query.edit_message_text(
            f"{emoji} <b>Kategoriya:</b> {context.user_data.get('category')}\n\n"
            f"💬 Miqdorni kiriting (faqat raqam):\n<i>Masalan: 50000</i>",
            parse_mode="HTML")
        return

    # ---------- CHEK TAHLILI ----------
    elif data == "receipt_confirm":
        parsed = context.user_data.get("receipt_parsed")
        if not parsed:
            await query.edit_message_text("❌ Ma'lumot topilmadi. /start bosing.")
            return

        context.user_data["voice_parsed"] = {
            "type": parsed["type"],
            "amount": parsed["amount"],
            "category": parsed["category"],
            "note": parsed["note"],
            "text": parsed.get("merchant", "Chek tahlili"),
        }
        context.user_data.pop("receipt_parsed", None)

        bals = await get_balances(user_id)
        await query.edit_message_text(
            f"✅ Tasdiqlandi\n\n"
            f"📤 {format_money(parsed['amount'])}\n"
            f"🏷 {parsed['category']}\n\n"
            f"💳 Qaysi balansdan chiqdi?",
            parse_mode="HTML",
            reply_markup=balance_select_keyboard(bals)
        )

    elif data == "receipt_cancel":
        context.user_data.pop("receipt_parsed", None)
        await query.edit_message_text(
            "❌ Chek tahlili bekor qilindi.",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("🏠 Bosh menyu", callback_data="back_main")
            ]])
        )

    elif data == "receipt_edit":
        parsed = context.user_data.get("receipt_parsed")
        if not parsed:
            await query.edit_message_text("❌ Ma'lumot topilmadi. /start bosing.")
            return

        await query.edit_message_text(
            f"✏️ <b>Nimani tahrirlamoqchisiz?</b>\n\n"
            f"💰 Summa: {format_money(parsed['amount'])}\n"
            f"🏷 Kategoriya: {parsed['category']}\n"
            f"📝 Izoh: {parsed['note']}",
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("💰 Summa", callback_data="receipt_edit_amount")],
                [InlineKeyboardButton("🏷 Kategoriya", callback_data="receipt_edit_category")],
                [InlineKeyboardButton("📝 Izoh", callback_data="receipt_edit_note")],
                [
                    InlineKeyboardButton("✅ Saqlash", callback_data="receipt_confirm"),
                    InlineKeyboardButton("❌ Bekor", callback_data="receipt_cancel"),
                ],
            ])
        )

    elif data == "receipt_edit_amount":
        context.user_data["awaiting_receipt_amount"] = True
        await query.edit_message_text(
            "💰 Yangi summani kiriting:\n<i>Masalan: 247500</i>",
            parse_mode="HTML"
        )

    elif data == "receipt_edit_category":
        buttons, row = [], []
        for i, cat in enumerate(EXPENSE_CATEGORIES):
            row.append(InlineKeyboardButton(cat, callback_data=f"rcat_{i}"))
            if len(row) == 2:
                buttons.append(row); row = []
        if row:
            buttons.append(row)
        buttons.append([InlineKeyboardButton("🔙 Orqaga", callback_data="receipt_edit")])

        await query.edit_message_text(
            "🏷 <b>Yangi kategoriyani tanlang:</b>",
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup(buttons)
        )

    elif data.startswith("rcat_"):
        idx = int(data.split("_")[1])
        new_category = EXPENSE_CATEGORIES[idx]
        parsed = context.user_data.get("receipt_parsed", {})
        parsed["category"] = new_category
        context.user_data["receipt_parsed"] = parsed

        confidence_emoji = {"high": "🟢", "medium": "🟡", "low": "🔴"}
        conf_emoji = confidence_emoji.get(parsed.get("confidence", "medium"), "⚪")
        merchant_text = f"\n🏪 Savdo: <b>{parsed.get('merchant', '')}</b>" if parsed.get("merchant") else ""

        await query.edit_message_text(
            f"🧾 <b>Chek tahlili (tahrirlangan)</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"📤 Tur: <b>Xarajat</b>{merchant_text}\n"
            f"💰 Summa: <b>{format_money(parsed['amount'])}</b>\n"
            f"🏷 Kategoriya: <b>{parsed['category']}</b> ✏️\n"
            f"📝 Izoh: <i>{parsed['note']}</i>\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"{conf_emoji} Ishonch: {parsed.get('confidence', 'medium')}\n\n"
            f"Tasdiqlaysizmi?",
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup([
                [
                    InlineKeyboardButton("✅ Tasdiqlash", callback_data="receipt_confirm"),
                    InlineKeyboardButton("✏️ Yana tahrir", callback_data="receipt_edit"),
                ],
                [InlineKeyboardButton("❌ Bekor", callback_data="receipt_cancel")],
            ])
        )

    elif data == "receipt_edit_note":
        context.user_data["awaiting_receipt_note"] = True
        await query.edit_message_text(
            "📝 Yangi izohni kiriting:",
            parse_mode="HTML"
        )

    # ---------- STATISTIKA ----------
    elif data == "stats":
        txns   = await get_month_transactions(user_id)
        stats  = calc_stats(txns)
        budget = await get_budget(user_id)
        cat_stats = {}
        for t in txns:
            if t["type"] == "expense":
                cat = t.get("category", "Boshqa")
                cat_stats[cat] = cat_stats.get(cat, 0) + float(t["amount"])

        month_str = datetime.now().strftime("%B %Y")
        stats_kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("📄 PDF yuklab olish", callback_data="stats_pdf")],
            [InlineKeyboardButton("🔙 Bosh menyu", callback_data="back_main")]
        ])
        # VAZIFA 4: qarz — chiqim emas, statistikaga aralashtirilmaydi,
        # lekin alohida bo'lim sifatida ko'rsatiladi
        debts_section = await build_debts_report_section(user_id)

        chart_buf = generate_donut_chart(
            cat_stats, stats['expenses'], stats['income'], month_str
        )
        if chart_buf:
            caption = (
                f"📊 <b>Statistika — {month_str}</b>\n\n"
                f"📥 Daromad: <b>{format_money(stats['income'])}</b>\n"
                f"📤 Xarajat: <b>{format_money(stats['expenses'])}</b>\n"
                f"💵 Balans:  <b>{format_money(stats['balance'])}</b>"
            )
            if budget > 0:
                used = int(stats['expenses'] / budget * 100) if budget else 0
                rem  = budget - stats['expenses']
                caption += (
                    f"\n\n🎯 Budget: {format_money(budget)} ({used}% sarflandi)"
                )
                if rem < 0:
                    caption += f"\n⚠️ {format_money(abs(rem))} oshib ketdi!"
            if debts_section:
                caption += f"\n{debts_section}"
            try:
                await query.message.delete()
            except Exception:
                pass
            await context.bot.send_photo(
                chat_id=user_id,
                photo=chart_buf,
                caption=caption,
                parse_mode="HTML",
                reply_markup=stats_kb,
            )
        else:
            msg = f"📊 <b>Statistika — {month_str}</b>\n\n"
            msg += "┌─────────────────────────┐\n"
            msg += f"│ 📥 Daromad : {format_money(stats['income']):>12} │\n"
            msg += f"│ 📤 Xarajat : {format_money(stats['expenses']):>12} │\n"
            msg += f"│ 💵 Balans  : {format_money(stats['balance']):>12} │\n"
            msg += "└─────────────────────────┘\n"
            if budget > 0:
                used = int(stats['expenses'] / budget * 100) if budget else 0
                rem  = budget - stats['expenses']
                pct  = min(int(stats["expenses"] / budget * 10), 10)
                bar  = "🟥" * pct + "⬜" * (10 - pct)
                msg += f"\n🎯 <b>Budget:</b>\n"
                msg += f"  {bar} {used}%\n"
                msg += f"  Belgilangan : {format_money(budget)}\n"
                msg += f"  Sarflangan  : {format_money(stats['expenses'])}\n"
                msg += f"  Qolgan      : {format_money(max(rem, 0))}\n"
                if rem < 0:
                    msg += f"  ⚠️ {format_money(abs(rem))} oshib ketdi!\n"
            if cat_stats:
                msg += f"\n🏆 <b>Top xarajatlar:</b>\n"
                msg += "─" * 30 + "\n"
                for cat, amt in sorted(cat_stats.items(), key=lambda x: -x[1])[:5]:
                    pct = int(amt / stats['expenses'] * 100) if stats['expenses'] else 0
                    bar = "█" * (pct // 10) + "░" * (10 - pct // 10)
                    msg += f"{cat}\n  {bar} {pct}%  {format_money(amt)}\n"
            if debts_section:
                msg += f"\n{debts_section}"
            await safe_edit(msg, parse_mode="HTML", reply_markup=stats_kb)

    elif data == "stats_pdf":
        txns   = await get_month_transactions(user_id)
        stats  = calc_stats(txns)
        budget = await get_budget(user_id)
        cat_stats = {}
        for t in txns:
            if t["type"] == "expense":
                cat = t.get("category", "Boshqa")
                cat_stats[cat] = cat_stats.get(cat, 0) + float(t["amount"])

        user_name = query.from_user.full_name
        month_str = datetime.now().strftime("%B %Y")

        await query.answer("PDF tayyorlayapman...")

        pdf_bytes = generate_stats_pdf(user_name, stats, cat_stats, budget, month_str, transactions=txns)

        await context.bot.send_document(
            chat_id=user_id,
            document=io.BytesIO(pdf_bytes),
            filename=f"hisobot_{datetime.now().strftime('%Y_%m')}.pdf",
            caption=f"📄 <b>{month_str} hisoboti</b>\n\nDavom etish uchun tugma bosing 👇",
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("➕ Daromad", callback_data="add_income"),
                 InlineKeyboardButton("➖ Xarajat", callback_data="add_expense")],
                [InlineKeyboardButton("📊 Statistika", callback_data="stats")],
                [InlineKeyboardButton("🏠 Bosh menyu", callback_data="back_main")],
            ])
        )

    # ---------- AI MASLAHAT ----------
    elif data == "ai_advice":
        await query.edit_message_text(
            "🤖 <b>Xarajatlaringizni tahlil qilyapman...</b>\n\n<i>Bir daqiqa sabr qiling</i>",
            parse_mode="HTML"
        )
        txns      = await get_month_transactions(user_id)
        period    = datetime.now().strftime("%B %Y")
        user_name = query.from_user.full_name

        if not txns:
            await query.edit_message_text(
                f"📊 <b>{period}</b>\n\nBu oy hali tranzaksiyalar yo'q.\n"
                f"Daromad va xarajatlaringizni kiritiing, keyin AI tahlil qila oladi.",
                parse_mode="HTML",
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton("🏠 Bosh menyu", callback_data="back_main")]])
            )
            return

        advice = await get_ai_financial_advice(txns, period, user_name)
        income   = sum(float(t["amount"]) for t in txns if t["type"] == "income")
        expenses = sum(float(t["amount"]) for t in txns if t["type"] == "expense")

        msg = (
            f"🤖 <b>AI Moliyaviy Maslahat — {period}</b>\n\n"
            f"📥 Daromad: <b>{format_money(income)}</b>  |  "
            f"📤 Xarajat: <b>{format_money(expenses)}</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━\n\n"
            f"{advice or 'AI vaqtincha javob bermadi. Keyinroq urinib ko`ring.'}"
        )
        await query.edit_message_text(
            msg, parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("🔄 Yangilash", callback_data="ai_advice")],
                [InlineKeyboardButton("📈 Oylik AI Xulosa", callback_data="ai_monthly"),
                 InlineKeyboardButton("🏠 Menyu", callback_data="back_main")],
            ])
        )

    elif data == "ai_monthly":
        await query.edit_message_text(
            "📈 <b>Oylik xulosangizni tayyorlayapman...</b>\n\n<i>Bir daqiqa sabr qiling</i>",
            parse_mode="HTML"
        )
        now = datetime.now()
        prev_month = now.month - 1 if now.month > 1 else 12
        prev_year  = now.year if now.month > 1 else now.year - 1
        txns_cur   = await get_month_transactions(user_id)
        txns_prev  = await get_transactions_by_month(user_id, prev_year, prev_month)
        user_name  = query.from_user.full_name
        cur_period  = now.strftime("%B %Y")
        prev_period = f"{MONTH_NAMES[prev_month]} {prev_year}"

        if not txns_cur and not txns_prev:
            await query.edit_message_text(
                "📊 Tahlil uchun yetarli ma'lumot yo'q.\nAvval daromad va xarajatlaringizni kiriting.",
                parse_mode="HTML",
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton("🏠 Bosh menyu", callback_data="back_main")]])
            )
            return

        target_txns   = txns_cur if txns_cur else txns_prev
        target_period = cur_period if txns_cur else prev_period

        advice = await get_ai_financial_advice(target_txns, target_period, user_name)

        income   = sum(float(t["amount"]) for t in target_txns if t["type"] == "income")
        expenses = sum(float(t["amount"]) for t in target_txns if t["type"] == "expense")

        # Oldingi oy bilan taqqoslash
        compare_text = ""
        if txns_cur and txns_prev:
            prev_exp = sum(float(t["amount"]) for t in txns_prev if t["type"] == "expense")
            diff     = expenses - prev_exp
            arrow    = "📈" if diff > 0 else "📉"
            compare_text = (
                f"\n{arrow} O'tgan oy ({prev_period}) xarajat: <b>{format_money(prev_exp)}</b>\n"
                f"Farq: <b>{'+'if diff>0 else ''}{format_money(diff)}</b>\n"
            )

        msg = (
            f"📈 <b>Oylik AI Xulosa — {target_period}</b>\n\n"
            f"📥 Daromad: <b>{format_money(income)}</b>\n"
            f"📤 Xarajat: <b>{format_money(expenses)}</b>"
            f"{compare_text}\n"
            f"━━━━━━━━━━━━━━━━━━━━\n\n"
            f"{advice or 'AI vaqtincha javob bermadi. Keyinroq urinib ko`ring.'}"
        )
        await query.edit_message_text(
            msg, parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("🤖 Joriy oy maslahat", callback_data="ai_advice")],
                [InlineKeyboardButton("🏠 Bosh menyu", callback_data="back_main")],
            ])
        )

    elif data == "ai_weekly":
        await query.edit_message_text(
            "📅 <b>Haftalik hisobotingizni tayyorlayapman...</b>\n\n<i>Bir daqiqa sabr qiling</i>",
            parse_mode="HTML"
        )
        today      = datetime.now(pytz.timezone("Asia/Tashkent")).date()
        week_start = today - timedelta(days=6)
        txns       = await get_transactions_by_date_range(user_id, week_start, today)
        user_name  = query.from_user.full_name
        period_str = f"{week_start.strftime('%d.%m')} - {today.strftime('%d.%m.%Y')}"

        if not txns:
            await query.edit_message_text(
                f"📅 <b>{period_str}</b>\n\nBu hafta hali tranzaksiyalar yo'q.\n"
                f"Daromad va xarajatlaringizni kiriting, keyin AI tahlil qila oladi.",
                parse_mode="HTML",
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton("🏠 Bosh menyu", callback_data="back_main")]])
            )
            return

        advice   = await get_ai_financial_advice(txns, period_str, user_name)
        income   = sum(float(t["amount"]) for t in txns if t["type"] == "income")
        expenses = sum(float(t["amount"]) for t in txns if t["type"] == "expense")

        msg = (
            f"📅 <b>Haftalik AI Hisobot — {period_str}</b>\n\n"
            f"📥 Daromad: <b>{format_money(income)}</b>  |  "
            f"📤 Xarajat: <b>{format_money(expenses)}</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━\n\n"
            f"{advice or 'AI vaqtincha javob bermadi. Keyinroq urinib ko`ring.'}"
        )
        await query.edit_message_text(
            msg, parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("🔄 Yangilash", callback_data="ai_weekly")],
                [InlineKeyboardButton("🏠 Bosh menyu", callback_data="back_main")],
            ])
        )

    elif data == "monthly_forecast":
        forecast = await calculate_monthly_forecast(user_id)

        if not forecast["available"]:
            if forecast["reason"] == "too_early":
                text = (
                    "📊 <b>Oy oxiri prognozi</b>\n\n"
                    "Bu funksiya oyning <b>10-kunidan keyin</b> ishlay boshlaydi — "
                    "hozircha ishonchli prognoz uchun yetarli ma'lumot yo'q."
                )
            else:
                text = (
                    "📊 <b>Oy oxiri prognozi</b>\n\n"
                    "Prognoz uchun kamida <b>2 oylik</b> tarix kerak. "
                    "Xarajat/daromadlaringizni kiritishda davom eting — "
                    "yaqinda bu funksiya ochiladi!"
                )
            await query.edit_message_text(
                text, parse_mode="HTML",
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton("🏠 Bosh menyu", callback_data="back_main")]])
            )
            return

        text = (
            f"📊 <b>Oy oxiri prognozi</b>\n\n"
            f"Agar shu sur'at davom etsa:\n"
            f"<b>{format_money(forecast['low'])} – {format_money(forecast['high'])}</b>\n\n"
            f"💵 Kunlik o'rtacha xarajat: <b>{format_money(forecast['daily_median'])}</b>\n"
            f"📅 Qolgan kunlar: <b>{forecast['remaining_days']}</b>\n\n"
            f"<i>Bu taxminiy oraliq — takrorlanuvchi (maosh, ijara) va "
            f"kundalik xarajatlar tahliliga asoslangan.</i>"
        )
        await query.edit_message_text(
            text, parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("🏠 Bosh menyu", callback_data="back_main")]])
        )

    elif data == "health_score":
        await query.edit_message_text(
            "🏆 <b>Moliyaviy salomatligingizni hisoblayapman...</b>\n\n<i>Bir daqiqa sabr qiling</i>",
            parse_mode="HTML"
        )
        today = datetime.now(pytz.timezone("Asia/Tashkent")).date()
        prev_month = today.month - 1 if today.month > 1 else 12
        prev_year  = today.year if today.month > 1 else today.year - 1

        scores_now  = await calculate_health_score_for_month(
            user_id, today.year, today.month, days_elapsed=today.day)
        scores_prev = await calculate_health_score_for_month(user_id, prev_year, prev_month)

        top_cat, top_pct, top_diff = _health_top_growth_category(
            scores_now["txns"], scores_prev["txns"])

        explanation = await get_health_score_explanation(scores_now, scores_prev, top_cat, top_pct)

        delta_total = scores_now["total"] - scores_prev["total"]
        delta_str = f" ({delta_total:+d})" if scores_prev["income"] or scores_prev["expense"] else ""

        text = (
            f"🏆 <b>Moliyaviy salomatlik: {scores_now['total']}/100</b>{delta_str}\n\n"
            f"{explanation or 'AI tushuntirish vaqtincha ishlamayapti. Keyinroq urinib ko`ring.'}"
        )
        await query.edit_message_text(
            text, parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("🔄 Yangilash", callback_data="health_score")],
                [InlineKeyboardButton("🏠 Bosh menyu", callback_data="back_main")],
            ])
        )

    # ---------- TARIX ----------
    elif data == "history":
        months = await get_available_months(user_id)
        if not months:
            await query.edit_message_text(
                "📋 <b>Hali tranzaksiyalar yo'q.</b>",
                parse_mode="HTML",
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton("🔙 Bosh menyu", callback_data="back_main")]]))
            return
        await query.edit_message_text(
            "📋 <b>Qaysi oyni ko'rmoqchisiz?</b>",
            parse_mode="HTML",
            reply_markup=history_months_keyboard(months))

    elif data.startswith("history_"):
        _, year, month = data.split("_")
        year, month = int(year), int(month)
        txns = await get_transactions_by_month(user_id, year, month)
        if not txns:
            msg = f"📋 <b>{MONTH_NAMES[month]} {year} — tranzaksiyalar yo'q.</b>"
        else:
            income   = sum(float(t['amount']) for t in txns if t['type'] == 'income')
            expenses = sum(float(t['amount']) for t in txns if t['type'] == 'expense')
            msg = (
                f"📋 <b>{MONTH_NAMES[month]} {year}</b>\n"
                f"📥 Daromad: <b>{format_money(income)}</b>\n"
                f"📤 Xarajat: <b>{format_money(expenses)}</b>\n"
                f"💵 Balans: <b>{format_money(income - expenses)}</b>\n\n"
            )
            for t in txns:
                emoji = "📥" if t["type"] == "income" else "📤"
                date_str = t["date"].strftime("%d.%m") if hasattr(t["date"], "strftime") else str(t["date"])[:10]
                bal   = f" | 💳 {t['balance_name']}" if t.get("balance_name") else ""
                note  = f" — {t['note']}" if t.get("note") else ""
                msg  += f"{emoji} <b>{format_money(float(t['amount']))}</b>\n   📁 {t.get('category','Boshqa')}{bal} | 📅 {date_str}{note}\n\n"

        await query.edit_message_text(
            msg, parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("🔙 Oylar", callback_data="history"),
                InlineKeyboardButton("🏠 Menyu", callback_data="back_main")]]))

    # ---------- SANA ORALIG'I HISOBOTI ----------
    elif data == "date_range_report":
        for k in ("date_range_start", "date_range_end", "cal_year", "cal_month"):
            context.user_data.pop(k, None)
        now = datetime.now()
        year, month = now.year, now.month
        context.user_data["cal_year"] = year
        context.user_data["cal_month"] = month
        await query.edit_message_text(
            "📅 <b>Sana oralig'i hisoboti</b>\n\n"
            "Boshlanish sanasini tanlang 👇",
            parse_mode="HTML",
            reply_markup=generate_calendar_keyboard(year, month)
        )

    elif data == "cal_x":
        await query.answer()

    elif data.startswith("cal_p_") or data.startswith("cal_n_"):
        parts = data.split("_")
        year, month = int(parts[2]), int(parts[3])
        context.user_data["cal_year"] = year
        context.user_data["cal_month"] = month
        start = context.user_data.get("date_range_start")
        end   = context.user_data.get("date_range_end")
        if start and end:
            header = (
                f"📅 <b>Sana oralig'i tanlandi:</b>\n"
                f"▶️ Boshlanish: <b>{start.strftime('%d.%m.%Y')}</b>\n"
                f"⏹ Tugash: <b>{end.strftime('%d.%m.%Y')}</b>\n\n"
                f"✅ Tasdiqlang yoki boshqa oraliq tanlang"
            )
        elif start:
            header = (
                f"📅 <b>Tugash sanasini tanlang:</b>\n"
                f"▶️ Boshlanish: <b>{start.strftime('%d.%m.%Y')}</b>"
            )
        else:
            header = "📅 <b>Boshlanish sanasini tanlang:</b>"
        await query.edit_message_text(
            header, parse_mode="HTML",
            reply_markup=generate_calendar_keyboard(year, month, start, end)
        )

    elif data.startswith("cal_d_"):
        parts = data.split("_")
        year, month, day = int(parts[2]), int(parts[3]), int(parts[4])
        selected = date(year, month, day)
        start = context.user_data.get("date_range_start")
        end   = context.user_data.get("date_range_end")
        cal_year  = context.user_data.get("cal_year", year)
        cal_month = context.user_data.get("cal_month", month)

        if not start:
            context.user_data["date_range_start"] = selected
            start = selected
            header = (
                f"📅 <b>Tugash sanasini tanlang:</b>\n"
                f"▶️ Boshlanish: <b>{start.strftime('%d.%m.%Y')}</b>"
            )
        elif not end:
            if selected == start:
                await query.answer("Boshqa kun tanlang")
                return
            if selected < start:
                selected, start = start, selected
                context.user_data["date_range_start"] = start
            context.user_data["date_range_end"] = selected
            end = selected
            header = (
                f"📅 <b>Sana oralig'i tanlandi:</b>\n"
                f"▶️ Boshlanish: <b>{start.strftime('%d.%m.%Y')}</b>\n"
                f"⏹ Tugash: <b>{end.strftime('%d.%m.%Y')}</b>\n\n"
                f"✅ Tasdiqlang yoki boshqa oraliq tanlang"
            )
        else:
            context.user_data["date_range_start"] = selected
            context.user_data.pop("date_range_end", None)
            start, end = selected, None
            header = (
                f"📅 <b>Tugash sanasini tanlang:</b>\n"
                f"▶️ Boshlanish: <b>{start.strftime('%d.%m.%Y')}</b>"
            )

        await query.edit_message_text(
            header, parse_mode="HTML",
            reply_markup=generate_calendar_keyboard(cal_year, cal_month, start, end)
        )

    elif data == "cal_confirm":
        start = context.user_data.pop("date_range_start", None)
        end   = context.user_data.pop("date_range_end", None)
        for k in ("cal_year", "cal_month"):
            context.user_data.pop(k, None)

        if not start or not end:
            await query.answer("❌ Ikkala sana ham tanlanmagan!")
            return

        await query.edit_message_text(
            f"⏳ <b>{start.strftime('%d.%m.%Y')} — {end.strftime('%d.%m.%Y')}</b> hisobotini tayyorlayapman...",
            parse_mode="HTML"
        )

        txns = await get_transactions_by_date_range(user_id, start, end)
        start_str = start.strftime("%d.%m.%Y")
        end_str   = end.strftime("%d.%m.%Y")

        if not txns:
            await query.edit_message_text(
                f"📋 <b>{start_str} — {end_str}</b>\n\n"
                f"Bu sana oralig'ida tranzaksiyalar topilmadi.",
                parse_mode="HTML",
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton("📅 Yangi oraliq", callback_data="date_range_report"),
                    InlineKeyboardButton("🏠 Menyu", callback_data="back_main")
                ]])
            )
            return

        income   = sum(float(t["amount"]) for t in txns if t["type"] == "income")
        expenses = sum(float(t["amount"]) for t in txns if t["type"] == "expense")
        balance  = income - expenses

        cat_stats = {}
        for t in txns:
            if t["type"] == "expense":
                cat = t.get("category") or "📦 Boshqa"
                cat_stats[cat] = cat_stats.get(cat, 0) + float(t["amount"])

        range_kb = InlineKeyboardMarkup([[
            InlineKeyboardButton("📅 Yangi oraliq", callback_data="date_range_report"),
            InlineKeyboardButton("🏠 Menyu", callback_data="back_main")
        ]])

        # ⚠️ category/note/balance_name — foydalanuvchi kiritgan ERKIN matn
        # (ovozli/matnli kiritish orqali "<", ">", "&" kabi belgilar ham
        # kelishi mumkin) — html.escape() qilinmasa, parse_mode="HTML"
        # Telegram tomonidan rad etiladi (butun hisobot "javob bermay"
        # qolib ketadi, chunki bu blokda try/except yo'q).
        txn_lines = ""
        for t in txns[:20]:
            emoji    = "📥" if t["type"] == "income" else "📤"
            date_str = t["date"].strftime("%d.%m") if hasattr(t["date"], "strftime") else str(t["date"])[:10]
            bal      = f" | 💳 {html.escape(t['balance_name'])}" if t.get("balance_name") else ""
            note     = f" — {html.escape(t['note'])}" if t.get("note") else ""
            cat_name = html.escape(t.get("category") or "📦 Boshqa")
            txn_lines += f"{emoji} <b>{format_money(float(t['amount']))}</b> · {cat_name}{bal} | {date_str}{note}\n"
        if len(txns) > 20:
            txn_lines += f"\n<i>...va yana {len(txns) - 20} ta amaliyot</i>\n"

        chart_buf = generate_donut_chart(
            cat_stats, expenses, income, f"{start_str} — {end_str}"
        )
        if chart_buf:
            # ⚠️ Telegram photo caption'i 1024 belgigacha cheklangan (oddiy
            # xabar 4096) — sana oralig'i ko'p tranzaksiyani qamrab olsa,
            # to'liq ro'yxat bilan caption oson shu chegaradan oshib ketadi
            # va send_photo BadRequest bilan yiqiladi (hisobot "javob
            # bermay" qolib ketardi). Shuning uchun caption'ga FAQAT qisqa
            # va doim xavfsiz jami kiradi, to'liq ro'yxat alohida xabar
            # sifatida (4096 limit bilan) yuboriladi.
            caption = (
                f"📅 <b>Hisobot: {start_str} — {end_str}</b>\n\n"
                f"📥 Daromad: <b>{format_money(income)}</b>\n"
                f"📤 Xarajat: <b>{format_money(expenses)}</b>\n"
                f"💵 Balans:  <b>{format_money(balance)}</b>"
            )
            try:
                await query.message.delete()
            except Exception:
                pass
            await context.bot.send_photo(
                chat_id=user_id,
                photo=chart_buf,
                caption=caption,
                parse_mode="HTML",
                reply_markup=range_kb if not txn_lines else None,
            )
            if txn_lines:
                chunks = _chunk_telegram_text(f"📋 <b>Amaliyotlar ({len(txns)} ta):</b>\n" + txn_lines)
                for chunk in chunks[:-1]:
                    await context.bot.send_message(chat_id=user_id, text=chunk, parse_mode="HTML")
                await context.bot.send_message(
                    chat_id=user_id, text=chunks[-1], parse_mode="HTML", reply_markup=range_kb
                )
        else:
            msg = (
                f"📅 <b>Hisobot: {start_str} — {end_str}</b>\n\n"
                "┌─────────────────────────┐\n"
                f"│ 📥 Daromad : {format_money(income):>12} │\n"
                f"│ 📤 Xarajat : {format_money(expenses):>12} │\n"
                f"│ 💵 Balans  : {format_money(balance):>12} │\n"
                "└─────────────────────────┘\n"
            )
            if cat_stats:
                msg += f"\n🏆 <b>Xarajatlar bo'yicha:</b>\n"
                msg += "─" * 28 + "\n"
                for cat, amt in sorted(cat_stats.items(), key=lambda x: -x[1]):
                    pct = int(amt / expenses * 100) if expenses else 0
                    msg += f"  {html.escape(cat)}: <b>{format_money(amt)}</b> ({pct}%)\n"
            msg += f"\n📋 <b>Amaliyotlar ({len(txns)} ta):</b>\n"
            msg += "─" * 28 + "\n" + txn_lines
            # ⚠️ Oddiy xabar ham 4096 belgidan oshsa Telegram rad etadi —
            # juda uzun sana oralig'ida (ko'p tranzaksiya) shu ham sodir
            # bo'lishi mumkin, shuning uchun xavfsiz chegarada bo'laklarga
            # bo'lib yuboramiz.
            chunks = _chunk_telegram_text(msg)
            await query.edit_message_text(
                chunks[0], parse_mode="HTML",
                reply_markup=range_kb if len(chunks) == 1 else None,
            )
            for chunk in chunks[1:-1]:
                await context.bot.send_message(chat_id=user_id, text=chunk, parse_mode="HTML")
            if len(chunks) > 1:
                await context.bot.send_message(
                    chat_id=user_id, text=chunks[-1], parse_mode="HTML", reply_markup=range_kb
                )

    # ---------- QARZLAR ----------
    elif data == "debts":
        msg, markup = await build_debts_screen(user_id)
        await query.edit_message_text(msg, parse_mode="HTML", reply_markup=markup)

    elif data == "add_debt":
        await query.edit_message_text(
            "💸 <b>Yangi qarz</b>\n\nQarz yo'nalishini tanlang:",
            parse_mode="HTML",
            reply_markup=debt_direction_keyboard()
        )

    elif data in ("debt_dir_gave", "debt_dir_took"):
        context.user_data["debt_direction"] = "gave" if data == "debt_dir_gave" else "took"
        context.user_data["awaiting_debt_person"] = True
        direction_text = "bergan" if data == "debt_dir_gave" else "olgan"
        await query.edit_message_text(
            f"👤 Qarz {direction_text} odamning <b>ismini</b> yozing:\n"
            f"<i>Masalan: Akbar</i>",
            parse_mode="HTML"
        )

    elif data == "debt_paid_list":
        debts = await get_debts(user_id)
        if not debts:
            await query.edit_message_text(
                "✅ <b>Hozircha to'lanmagan qarz yo'q!</b>",
                parse_mode="HTML",
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton("🔙 Orqaga", callback_data="debts")]]))
            return
        await query.edit_message_text(
            "✅ <b>Qaysi qarz to'landi?</b>",
            parse_mode="HTML",
            reply_markup=debt_pick_keyboard(debts)
        )

    elif data.startswith("mark_paid_"):
        debt_id = int(data.split("_")[2])
        debts = await get_debts(user_id)
        debt = next((d for d in debts if d["id"] == debt_id), None)
        if not debt:
            await query.answer("❌ Qarz topilmadi")
            return
        balances = await get_balances(user_id)
        msg, markup = debt_balance_prompt(debt, balances)
        await query.edit_message_text(msg, parse_mode="HTML", reply_markup=markup)

    elif data.startswith("debt_ret_bal_"):
        parts     = data.split("_")
        debt_id   = int(parts[3])
        bal_id    = int(parts[4])
        ok = await mark_debt_paid(user_id, debt_id, return_balance_id=bal_id)
        if not ok:
            await query.answer("❌ Qarz topilmadi", show_alert=True)
            return
        async with db_pool.acquire() as conn:
            bal = await conn.fetchrow(
                "SELECT name, amount FROM balances WHERE id = $1 AND telegram_id = $2",
                bal_id, user_id)
        bal_text = f"\n💳 Balans: <b>{bal['name']}</b> — {format_money(float(bal['amount']))}" if bal else ""
        await query.edit_message_text(
            f"✅ <b>Qarz to'landi!</b>{bal_text}",
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("🔙 Qarzlar", callback_data="debts")]]))

    elif data.startswith("debt_ret_no_bal_"):
        debt_id = int(data.split("_")[4])
        ok = await mark_debt_paid(user_id, debt_id)
        if not ok:
            await query.answer("❌ Qarz topilmadi", show_alert=True)
            return
        await query.edit_message_text(
            "✅ <b>Qarz to'landi deb belgilandi!</b>",
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("🔙 Qarzlar", callback_data="debts")]]))

    # ---------- BALANSLAR ----------
    elif data == "balances":
        bals = await get_balances(user_id)
        msg = "💳 <b>Balanslar</b>\n\n"
        if bals:
            total = sum(float(b["amount"]) for b in bals if b["type"] != "savings")
            for b in bals:
                type_name = BALANCE_TYPES.get(b["type"], "📦 Boshqa")
                msg += f"{type_name} — <b>{html.escape(b['name'])}</b>\n"
                target = b.get("target_amount")
                if b["type"] == "savings" and target:
                    bar = _savings_progress_bar(float(b["amount"]), float(target))
                    msg += (f"   💵 {format_money(float(b['amount']))} / "
                            f"{format_money(float(target))}\n")
                    msg += f"   {bar}\n\n"
                else:
                    msg += f"   💵 {format_money(float(b['amount']))}\n\n"
            msg += f"━━━━━━━━━━━━━━━━━━━━\n"
            msg += f"💰 Jami (jamg'armasiz): <b>{format_money(total)}</b>"
        else:
            msg += "Hali balans qo'shilmagan."

        buttons = []
        for b in bals:
            buttons.append([
                InlineKeyboardButton(f"✏️ {b['name']}", callback_data=f"bal_edit_{b['id']}"),
                InlineKeyboardButton("🗑️", callback_data=f"bal_delconfirm_{b['id']}"),
            ])

        if bals:
            buttons.append([InlineKeyboardButton("🔄 Haqiqiy pul bilan tenglashtirish", callback_data="rec_start")])
        buttons.append([InlineKeyboardButton("➕ Yangi balans", callback_data="add_balance")])
        buttons.append([InlineKeyboardButton("🔙 Bosh menyu", callback_data="back_main")])
        await query.edit_message_text(
            msg, parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup(buttons)
        )

    elif data == "add_balance":
        await query.edit_message_text(
            "💳 <b>Balans turi</b>\n\nQaysi turdagi balans qo'shmoqchisiz?",
            parse_mode="HTML",
            reply_markup=balance_type_keyboard()
        )

    elif data.startswith("bal_type_"):
        bal_type = data.replace("bal_type_", "")
        context.user_data["balance_type"] = bal_type
        context.user_data["awaiting_balance_name"] = True
        type_name = BALANCE_TYPES.get(bal_type, "Boshqa")
        await query.edit_message_text(
            f"{type_name} uchun <b>nom</b> kiriting:\n"
            f"<i>Masalan: Kapitalbank, Naqd, Hamyon</i>",
            parse_mode="HTML"
        )

    elif data == "rec_start":
        await start_reconcile(user_id, context, lambda *a, **k: context.bot.send_message(user_id, *a, **k))

    elif data in ("rec_ok", "rec_cancel", "rec_as_tx", "rec_only_bal"):
        queue = context.user_data.get("rec_queue") or []
        if not queue:
            await safe_edit("⌛ Bu so'rov eskirgan. Qaytadan boshlash uchun /sverka yozing.")
            return
        send = lambda *a, **k: context.bot.send_message(user_id, *a, **k)
        if data == "rec_cancel":
            for k in ("rec_queue", "rec_done", "awaiting_rec_amount", "rec_real"):
                context.user_data.pop(k, None)
            await safe_edit("⏹ To'xtatildi. O'zgartirilgan hisoblar saqlangan, qolganlariga tegmadim.")
            return
        bal_id = queue[0]
        bal = next((b for b in await get_balances(user_id) if b["id"] == bal_id), None)
        if data in ("rec_as_tx", "rec_only_bal") and bal is not None:
            real = context.user_data.pop("rec_real", None)
            if real is None:
                await safe_edit("⌛ Bu so'rov eskirgan. Qaytadan boshlash uchun /sverka yozing.")
                return
            old = float(bal["amount"])
            diff = real - old
            if data == "rec_as_tx" and abs(diff) > 0:
                if diff < 0:
                    txn_type, cat, cname, note = "expense", "📦 Boshqa", "Boshqa", "Sverka: yozilmay qolgan xarajat"
                else:
                    txn_type, cat, cname, note = "income", "📦 Boshqa daromad", "Boshqa daromad", "Sverka: yozilmay qolgan daromad"
                cid = await _rec_system_category_id(cname, txn_type)
                await add_transaction(user_id, txn_type, abs(diff), cat, note, bal_id, category_id=cid)
                how = "xarajat" if diff < 0 else "daromad"
                line = f"• {html.escape(bal['name'])}: {format_money(old)} → <b>{format_money(real)}</b> ({format_money(abs(diff))} {how} sifatida yozildi)"
            else:
                await update_balance(user_id, bal_id, real)
                line = f"• {html.escape(bal['name'])}: {format_money(old)} → <b>{format_money(real)}</b> (faqat balans)"
            context.user_data.setdefault("rec_done", []).append(line)
            await safe_edit(f"✅ {line[2:]}", parse_mode="HTML")
        else:
            await safe_edit(f"👌 {html.escape(bal['name']) if bal else 'Hisob'}: o'zgarishsiz qoldi.", parse_mode="HTML")
        context.user_data["rec_queue"] = queue[1:]
        await _rec_next(user_id, context, send)

    elif data.startswith("bal_edit_"):
        bal_id = int(data.split("_")[2])
        bals = await get_balances(user_id)
        if not any(b["id"] == bal_id for b in bals):
            await query.answer("❌ Balans topilmadi", show_alert=True)
            return
        context.user_data["editing_balance_id"] = bal_id
        context.user_data["awaiting_balance_update"] = True
        await query.edit_message_text(
            "💰 Yangi miqdorni kiriting:\n<i>Masalan: 500000</i>",
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("🗑️ O'chirish", callback_data=f"bal_delete_{bal_id}"),
                InlineKeyboardButton("🔙 Orqaga", callback_data="balances")
            ]])
        )

    elif data.startswith("bal_delconfirm_"):
        bal_id = int(data.split("_")[2])
        bals = await get_balances(user_id)
        bal = next((b for b in bals if b["id"] == bal_id), None)
        if not bal:
            await query.answer("❌ Balans topilmadi", show_alert=True)
            return
        type_name = BALANCE_TYPES.get(bal["type"], "📦 Boshqa")
        await query.edit_message_text(
            f"❗ <b>{type_name} — {bal['name']}</b> balansini o'chirmoqchimisiz?\n\n"
            f"💵 Undagi mablag': {format_money(float(bal['amount']))}\n\n"
            f"<i>Tranzaksiya tarixi saqlanib qoladi, faqat balans o'zi o'chadi.</i>",
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("✅ Ha, o'chirish", callback_data=f"bal_delete_{bal_id}"),
                InlineKeyboardButton("❌ Bekor qilish", callback_data="balances"),
            ]])
        )

    elif data.startswith("bal_delete_"):
        bal_id = int(data.split("_")[2])
        ok = await delete_balance(user_id, bal_id)
        if not ok:
            await query.answer("❌ Balans topilmadi", show_alert=True)
            return
        await query.edit_message_text(
            "🗑️ <b>Balans o'chirildi!</b>",
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("🔙 Balanslar", callback_data="balances")]]))

    # ---------- BUDGET / TOZALASH ----------
    elif data == "set_budget":
        context.user_data["awaiting_budget"] = True
        await query.edit_message_text(
            "🎯 <b>Oylik budget miqdorini kiriting:</b>\n\n<i>Masalan: 2000000</i>",
            parse_mode="HTML")

    elif data == "clear_month":
        await query.edit_message_text(
            "⚠️ <b>Diqqat!</b>\n\nBu oyning barcha ma'lumotlarini o'chirishni istaysizmi?",
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("✅ Ha", callback_data="confirm_clear"),
                InlineKeyboardButton("❌ Yo'q", callback_data="back_main")]]))

    elif data == "confirm_clear":
        await clear_month_transactions(user_id)
        await query.edit_message_text("🗑️ Bu oyning ma'lumotlari o'chirildi.\n\n/start")

    elif data == "skip_note":
        await _save_transaction(user_id, context, note="", via_query=query)

    elif data == "dbt_x":
        await query.answer()

    elif data.startswith("dbt_q_"):
        if "debt_amount" not in context.user_data:
            await query.edit_message_text("⌛ Bu so'rov eskirgan. Qarzni qaytadan ayting yoki yozing.")
            return
        days = int(data.split("_")[2])
        due = datetime.now(pytz.timezone("Asia/Tashkent")).date() + timedelta(days=days)
        for k in ("dbt_selected_date", "dbt_cal_year", "dbt_cal_month"):
            context.user_data.pop(k, None)
        await _ask_debt_balance(user_id, context, due_date=due, via_query=query)

    elif data == "dbt_cancel":
        _clear_debt_flow(context)
        await query.edit_message_text(
            "❌ Bekor qildim. Qarz yozilmadi.",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🏠 Menyu", callback_data="back_main")]]))

    elif data.startswith("dbt_p_") or data.startswith("dbt_n_"):
        parts = data.split("_")
        year, month = int(parts[2]), int(parts[3])
        context.user_data["dbt_cal_year"]  = year
        context.user_data["dbt_cal_month"] = month
        text_p, kb = _debt_due_prompt(context)
        await query.edit_message_text(text_p, parse_mode="HTML", reply_markup=kb)

    elif data.startswith("dbt_d_"):
        parts = data.split("_")
        year, month, day = int(parts[2]), int(parts[3]), int(parts[4])
        selected = date(year, month, day)
        context.user_data["dbt_selected_date"] = selected
        context.user_data.setdefault("dbt_cal_year", year)
        context.user_data.setdefault("dbt_cal_month", month)
        text_p, kb = _debt_due_prompt(context)
        await query.edit_message_text(
            text_p + f"\n\n✅ Tanlangan: <b>{selected.strftime('%d.%m.%Y')}</b> — tasdiqlang yoki boshqasini tanlang.",
            parse_mode="HTML", reply_markup=kb)

    elif data.startswith("dbt_confirm_"):
        selected = context.user_data.pop("dbt_selected_date", None)
        for k in ("dbt_cal_year", "dbt_cal_month"):
            context.user_data.pop(k, None)
        if not selected:
            await query.answer("❌ Sana tanlanmagan!")
            return
        await _ask_debt_balance(user_id, context, due_date=selected, via_query=query)

    elif data == "debt_skip_date":
        for k in ("dbt_selected_date", "dbt_cal_year", "dbt_cal_month"):
            context.user_data.pop(k, None)
        await _ask_debt_balance(user_id, context, due_date=None, via_query=query)

    elif data == "debt_skip_bal":
        await _save_debt(user_id, context, balance_id=None, via_query=query)

    elif data.startswith("debt_sel_bal_"):
        balance_id = int(data.split("_")[3])
        await _save_debt(user_id, context, balance_id=balance_id, via_query=query)

    elif data == "debtrepay_cancel":
        # VAZIFA 4: debt_repay ochiq qarz topolmaganda taklif qilingan
        # "yangi qarz sifatida qo'sh" so'rovini bekor qilish
        for k in ("debt_person", "debt_amount", "debt_direction"):
            context.user_data.pop(k, None)
        await query.edit_message_text("❌ Bekor qilindi.", parse_mode="HTML")

    # ---------- ADMIN PANEL ----------
    elif data == "admin_panel":
        if user_id != ADMIN_ID:
            await query.edit_message_text("❌ Ruxsat yo'q.")
            return
        async with db_pool.acquire() as conn:
            total_users = await conn.fetchval("SELECT COUNT(*) FROM users")
            premium_users = await conn.fetchval(
                "SELECT COUNT(*) FROM users WHERE is_premium = TRUE AND premium_until > NOW()"
            )
            today_active = await conn.fetchval(f"""
                SELECT COUNT(DISTINCT telegram_id) FROM transactions
                WHERE DATE({_tz_col('date')}) = (NOW() AT TIME ZONE 'Asia/Tashkent')::date
            """)
            week_active = await conn.fetchval("""
                SELECT COUNT(DISTINCT telegram_id) FROM transactions
                WHERE date >= NOW() - INTERVAL '7 days'
            """)
            total_txns = await conn.fetchval("SELECT COUNT(*) FROM transactions")

        msg = (
            f"👑 <b>Admin Panel</b>\n\n"
            f"👥 Jami foydalanuvchilar: <b>{total_users}</b>\n"
            f"⭐ Premium: <b>{premium_users}</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"📅 Bugun faol: <b>{today_active}</b>\n"
            f"📊 Haftalik faol: <b>{week_active}</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"💳 Jami tranzaksiyalar: <b>{total_txns}</b>\n"
        )
        markup = InlineKeyboardMarkup([
            [InlineKeyboardButton("🔔 Eslatma yuborish (test)", callback_data="admin_send_reminder")],
            [InlineKeyboardButton("💸 Qarz eslatmasi (test)", callback_data="admin_send_debt")],
            [InlineKeyboardButton("📊 Haftalik hisobot (test)", callback_data="admin_send_weekly")],
            [InlineKeyboardButton("💳 Barchaga balans qo'shish", callback_data="admin_fix_balances")],
            [InlineKeyboardButton("📢 Broadcast xabar", callback_data="admin_broadcast")],
            [miniapp_button("📊 Grafiklar ilovada", "adm")],
            [InlineKeyboardButton("🔙 Bosh menyu", callback_data="back_main")],
        ])
        await query.edit_message_text(msg, parse_mode="HTML", reply_markup=markup)

    elif data == "admin_send_reminder":
        if user_id != ADMIN_ID:
            return
        await query.edit_message_text(
            "🔔 <b>Eslatmalar yuborilmoqda...</b>\n\n"
            "Bugun tranzaksiya kiritmagan foydalanuvchilarga eslatma boradi.",
            parse_mode="HTML"
        )
        await send_daily_reminders(context.bot, force=True)
        await context.bot.send_message(
            chat_id=user_id,
            text="✅ <b>Eslatmalar yuborildi!</b>\n\nNatijani Railway logs'dan ko'ring.",
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("👑 Admin Panel", callback_data="admin_panel")
            ]])
        )

    elif data == "admin_send_debt":
        if user_id != ADMIN_ID:
            return
        await query.edit_message_text(
            "💸 <b>Qarz eslatmalari yuborilmoqda...</b>\n\n"
            "Bugun yoki 3 kun ichida qaytarish kerak bo'lganlarga eslatma boradi.",
            parse_mode="HTML"
        )
        await send_debt_reminders(context.bot)
        await context.bot.send_message(
            chat_id=user_id,
            text="✅ <b>Qarz eslatmalari yuborildi!</b>\n\nAgar hech kim olmagan bo'lsa — demak bugun yoki yaqin kunlarda qarz yo'q.",
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("👑 Admin Panel", callback_data="admin_panel")
            ]])
        )

    elif data == "admin_send_weekly":
        if user_id != ADMIN_ID:
            return
        await query.edit_message_text(
            "📊 <b>Haftalik hisobotlar yuborilmoqda...</b>\n\n"
            "Barcha faol foydalanuvchilarga PDF hisobot boradi.\n"
            "Biroz vaqt oladi (PDF yaratish sekin).",
            parse_mode="HTML"
        )
        await send_weekly_reports(context.bot)
        await context.bot.send_message(
            chat_id=user_id,
            text="✅ <b>Haftalik hisobotlar yuborildi!</b>\n\nNatijani Railway logs'dan ko'ring.",
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("👑 Admin Panel", callback_data="admin_panel")
            ]])
        )

    elif data == "admin_fix_balances":
        if user_id != ADMIN_ID:
            return
        await query.edit_message_text(
            "💳 <b>Tekshirilmoqda...</b>\n\n"
            "Balansi yo'q foydalanuvchilarga Naqd va Karta qo'shiladi.",
            parse_mode="HTML"
        )
        async with db_pool.acquire() as conn:
            users_without_balance = await conn.fetch("""
                SELECT u.telegram_id, u.name
                FROM users u
                WHERE NOT EXISTS (
                    SELECT 1 FROM balances b WHERE b.telegram_id = u.telegram_id
                )
            """)

            added = 0
            for u in users_without_balance:
                await conn.execute("""
                    INSERT INTO balances (telegram_id, name, type, amount)
                    VALUES ($1, 'Naqd', 'cash', 0), ($1, 'Karta', 'card', 0)
                """, u["telegram_id"])
                added += 1

        await context.bot.send_message(
            chat_id=user_id,
            text=(
                f"✅ <b>Bajarildi!</b>\n\n"
                f"💳 Balans qo'shildi: <b>{added}</b> ta foydalanuvchiga\n"
                f"(har biriga Naqd va Karta = jami {added*2} ta balans)\n\n"
                f"Endi ular bot'ni to'liq ishlata oladi!"
            ),
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("👑 Admin Panel", callback_data="admin_panel")
            ]])
        )

    elif data == "admin_broadcast":
        if user_id != ADMIN_ID:
            return
        context.user_data["awaiting_broadcast"] = True
        await query.edit_message_text(
            "📢 <b>Broadcast xabar</b>\n\n"
            "Barcha foydalanuvchilarga yubormoqchi bo'lgan xabarni yozing:\n\n"
            "<i>HTML teglar qo'llab-quvvatlanadi (&lt;b&gt;, &lt;i&gt;, &lt;code&gt;)</i>\n\n"
            "Bekor qilish uchun /start bosing.",
            parse_mode="HTML"
        )

    # ---------- AI'GA ULASH (MCP token, bitta URL) ----------
    elif data == "mcp_connect_link":
        if not await is_user_premium(user_id):
            await safe_edit(
                "❌ Bu funksiya faqat premium foydalanuvchilar uchun.",
                parse_mode="HTML",
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton("🔙 Sozlamalar", callback_data="back_main")
                ]]),
            )
            return
        existing = await list_mcp_api_tokens(user_id)
        label = f"Hisob {len(existing) + 1}"
        token = await create_mcp_api_token(user_id, label)
        await query.message.reply_text(_mcp_token_message(label, token), parse_mode="HTML")
        return

    # ---------- QO'LLANMA ----------
    elif data == "guide":
        if not GUIDE_VIDEO_FILE_ID:
            await query.edit_message_text(
                "📖 <b>Qo'llanma</b>\n\n"
                "⚠️ Video hali yuklanmagan.\n"
                "Admin bilan bog'laning.",
                parse_mode="HTML",
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton("🔙 Bosh menyu", callback_data="back_main")
                ]])
            )
            return

        caption = (
            "📖 <b>Botni ishlatish bo'yicha qo'llanma</b>\n\n"
            "Ushbu videoda ko'rsatilgan:\n"
            "✅ Xarajat va daromad qo'shish\n"
            "✅ Balansni boshqarish\n"
            "✅ Ovoz orqali kiritish 🎤\n"
            "✅ Statistika va PDF hisobot\n\n"
            "<i>Savollar bo'lsa: @elyorbek_tech</i>"
        )
        try:
            await context.bot.send_video(
                chat_id=user_id,
                video=GUIDE_VIDEO_FILE_ID,
                caption=caption,
                parse_mode="HTML",
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton("🏠 Bosh menyu", callback_data="back_main")
                ]])
            )
        except Exception as e:
            logger.error(f"❌ Qo'llanma video yuborilmadi: {e}")
            await query.message.reply_text(
                "❌ Video yuborilmadi. Qaytadan urinib ko'ring.",
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton("🔙 Bosh menyu", callback_data="back_main")
                ]])
            )
        return

    elif data == "web_cabinet":
        # Eski "🌐 Web-kabinet" tugmali xabarlar uchun: web-kabinet o'rnini
        # endi Telegram ichidagi Mini App egalladi (kirish kodi kerak emas).
        if not WEBHOOK_URL.startswith("https://"):
            await safe_edit("📊 Ilova hozircha sozlanmagan (WEBHOOK_URL https emas).")
            return
        await safe_edit(
            "📊 <b>Oson Budget ilovasi</b>\n\n"
            "Grafiklar, donut diagrammalar, hisoblar, qarzlar va oylik hisobot — "
            "hammasi Telegram ichida. Pastdagi tugmani bosing.",
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("📊 Ilovani ochish", web_app=WebAppInfo(url=miniapp_url("rep")))],
                [InlineKeyboardButton("🏠 Bosh menyu", callback_data="back_main")],
            ])
        )

    elif data == "no_expense_today":
        result = await close_streak_day(user_id)
        if not result["changed"]:
            await query.answer("Bugun allaqachon qayd etilgan ✅", show_alert=True)
            return
        text = f"✅ <b>Qabul qilindi!</b> Bugun uchun xarajat yo'q deb belgilandi.\n\n"
        if result["freeze_used"] > 0:
            text += (
                f"🧊 {result['freeze_used']} kun yozuv kiritmagansiz, "
                f"lekin muzlatish ishlatildi.\n"
                f"🔥 Seriya davom etmoqda: <b>{result['streak']} kun</b>\n"
                f"Qolgan muzlatish: {result['freezes_left']}"
            )
        else:
            text += f"🔥 Seriya: <b>{result['streak']} kun</b>"
        await query.edit_message_text(
            text, parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("🏠 Bosh menyu", callback_data="back_main")]])
        )
        if result["milestone"]:
            await notify_streak_result(context.bot, user_id, result)

    elif data == "reminder_settings":
        async with db_pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT reminder_hour FROM users WHERE telegram_id = $1", user_id)
        current_hour = row["reminder_hour"] if row else 20
        text = (
            "⏰ <b>Eslatma vaqti</b>\n\n"
            "Kunlik eslatma (agar bugun yozuv kiritmagan bo'lsangiz) "
            "qaysi vaqtda kelishini tanlang:"
        )
        await query.edit_message_text(
            text, parse_mode="HTML",
            reply_markup=reminder_settings_keyboard(current_hour))

    elif data.startswith("set_reminder_"):
        choice = data.replace("set_reminder_", "")
        new_hour = None if choice == "off" else int(choice)
        async with db_pool.acquire() as conn:
            await conn.execute(
                "UPDATE users SET reminder_hour = $1, reminder_miss_streak = 0 "
                "WHERE telegram_id = $2", new_hour, user_id)
        if new_hour is None:
            text = "🔕 <b>Eslatmalar o'chirildi.</b>"
        else:
            text = f"✅ <b>Eslatma vaqti {new_hour}:00 ga o'rnatildi!</b>"
        await query.edit_message_text(
            text, parse_mode="HTML",
            reply_markup=reminder_settings_keyboard(new_hour))

    elif data == "back_main":
        txns  = await get_month_transactions(user_id)
        stats = calc_stats(txns)
        await safe_edit(
            f"🏠 <b>Bosh menyu</b>\n\n"
            f"📅 {datetime.now().strftime('%B %Y')}\n"
            f"📥 {format_money(stats['income'])}\n"
            f"📤 {format_money(stats['expenses'])}\n"
            f"💵 {format_money(stats['balance'])}",
            parse_mode="HTML", reply_markup=None)
        # VAZIFA 6: doimiy pastki menyu (ReplyKeyboard) faqat bir marta
        # yuboriladi — Telegram uni suhbatda saqlab qoladi, qayta-qayta
        # xabar shart emas. Bayroq DB'da saqlanadi (context.user_data'da
        # EMAS) — aks holda Render qayta ishga tushganda RAM tozalanib,
        # menyu har safar "🏠 Bosh menyu" bosilganda qayta yuborilardi
        # (foydalanuvchi ko'rgan asosiy bug shu edi).
        if not await is_reply_kb_shown(user_id):
            await mark_reply_kb_shown(user_id)
            await context.bot.send_message(
                chat_id=user_id, text="Kerakli amalni tanlang 👇",
                reply_markup=main_reply_keyboard())

# ----- BOSQICH 2: ReplyKeyboard matn yo'naltirish -----

async def show_income_menu(update, context):
    context.user_data["txn_type"] = "income"
    await update.message.reply_text(
        "📥 <b>Daromad kategoriyasini tanlang:</b>",
        parse_mode="HTML",
        reply_markup=category_keyboard(INCOME_CATEGORIES, "income"))

async def show_expense_menu(update, context):
    context.user_data["txn_type"] = "expense"
    await update.message.reply_text(
        "📤 <b>Xarajat kategoriyasini tanlang:</b>",
        parse_mode="HTML",
        reply_markup=category_keyboard(EXPENSE_CATEGORIES, "expense"))

async def show_hisobot_menu(update, context):
    await update.message.reply_text(
        "📊 <b>Hisobot</b>\n\nKerakli bo'limni tanlang:",
        parse_mode="HTML", reply_markup=hisobot_keyboard())

async def show_qarzlar_menu(update, context):
    msg, markup = await build_debts_screen(update.effective_user.id)
    await update.message.reply_text(msg, parse_mode="HTML", reply_markup=markup)

async def show_ai_menu(update, context):
    await update.message.reply_text(
        "🤖 <b>AI</b>\n\nKerakli bo'limni tanlang:",
        parse_mode="HTML", reply_markup=ai_keyboard())

async def show_sozlamalar_menu(update, context):
    await update.message.reply_text(
        "⚙️ <b>Sozlamalar</b>\n\nKerakli bo'limni tanlang:",
        parse_mode="HTML", reply_markup=sozlamalar_keyboard(update.effective_user.id))

MAIN_MENU_TEXT_ROUTES = {
    "💰 Daromad": show_income_menu,
    "💸 Xarajat": show_expense_menu,
    "📊 Hisobot": show_hisobot_menu,
    "💳 Qarzlar": show_qarzlar_menu,
    "🤖 AI": show_ai_menu,
    "⚙️ Sozlamalar": show_sozlamalar_menu,
}

async def message_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    text    = update.message.text.strip()

    # ---------- BOSQICH 2: doimiy pastki menyu tugmalari ----------
    if text in MAIN_MENU_TEXT_ROUTES:
        premium = await is_user_premium(user_id)
        if not premium:
            await show_payment_screen(update, context)
            return
        await MAIN_MENU_TEXT_ROUTES[text](update, context)
        return

    if not any([
        context.user_data.get("awaiting_amount"),
        context.user_data.get("awaiting_note"),
        context.user_data.get("awaiting_budget"),
        context.user_data.get("awaiting_debt_person"),
        context.user_data.get("awaiting_debt_amount"),
        context.user_data.get("awaiting_balance_name"),
        context.user_data.get("awaiting_balance_target"),
        context.user_data.get("awaiting_balance_amount"),
        context.user_data.get("awaiting_balance_update"),
        context.user_data.get("awaiting_rec_amount"),
        context.user_data.get("awaiting_broadcast"),
        context.user_data.get("awaiting_receipt_amount"),
        context.user_data.get("awaiting_receipt_note"),
        context.user_data.get("awaiting_edit_amount"),
    ]):
        premium = await is_user_premium(user_id)
        if not premium:
            await show_payment_screen(update, context)
            return
        # Erkin matnli tez kiritish (masalan "20 ming taksi") — ovozli
        # kiritish bilan bir xil GPT tahlilchisi ishlatiladi.
        if not ai_quota_take(user_id, "text"):
            await update.message.reply_text(ai_limit_text("text"), parse_mode="HTML")
            return
        status_msg = await update.message.reply_text("✍️ Yozib olyapman...")
        await _process_parsed_text(user_id, context, text, status_msg,
                                    label="Tushundim", emoji_prefix="✍️")
        return

    if context.user_data.get("awaiting_broadcast"):
        context.user_data.pop("awaiting_broadcast", None)
        if user_id != ADMIN_ID:
            return
        await update.message.reply_text(
            f"📢 <b>Yuborilmoqda...</b>\n\nXabar matni:\n\n{text}",
            parse_mode="HTML"
        )
        async with db_pool.acquire() as conn:
            rows = await conn.fetch("SELECT telegram_id FROM users")
        sent = 0
        failed = 0
        for row in rows:
            try:
                await context.bot.send_message(
                    chat_id=row["telegram_id"],
                    text=text,
                    parse_mode="HTML"
                )
                sent += 1
            except Exception as e:
                failed += 1
                logger.warning(f"⚠️ Broadcast xato {row['telegram_id']}: {e}")
            await asyncio.sleep(0.1)
        await update.message.reply_text(
            f"✅ <b>Broadcast tugadi!</b>\n\n"
            f"📤 Yuborildi: <b>{sent}</b>\n"
            f"❌ Xato: <b>{failed}</b>",
            parse_mode="HTML"
        )
        return

    if context.user_data.get("awaiting_balance_name"):
        context.user_data["balance_name"] = text
        context.user_data.pop("awaiting_balance_name")
        if context.user_data.get("balance_type") == "savings":
            context.user_data["awaiting_balance_target"] = True
            await update.message.reply_text(
                f"🎯 Nom: <b>{html.escape(text)}</b>\n\n"
                f"💰 Necha so'm yig'moqchisiz? Maqsad summasini kiriting:\n"
                f"<i>Masalan: 20000000</i>",
                parse_mode="HTML"
            )
        else:
            context.user_data["awaiting_balance_amount"] = True
            await update.message.reply_text(
                f"💳 Nom: <b>{html.escape(text)}</b>\n\n"
                f"💰 Hozirgi miqdorini kiriting:\n<i>Masalan: 500000</i>",
                parse_mode="HTML"
            )

    elif context.user_data.get("awaiting_balance_target"):
        try:
            target = float(text.replace(" ", "").replace(",", ""))
            if target <= 0:
                raise ValueError
            context.user_data["balance_target"] = target
            context.user_data.pop("awaiting_balance_target")
            context.user_data["awaiting_balance_amount"] = True
            await update.message.reply_text(
                f"🎯 Maqsad: <b>{format_money(target)}</b>\n\n"
                f"💰 Hozirgi yig'ilgan miqdorni kiriting:\n"
                f"<i>Hali pul yig'masangiz — 0 deb yozing</i>",
                parse_mode="HTML"
            )
        except ValueError:
            await update.message.reply_text("❌ Faqat musbat raqam kiriting.")

    elif context.user_data.get("awaiting_balance_amount"):
        try:
            amount = float(text.replace(" ", "").replace(",", ""))
            if amount < 0:
                raise ValueError
            name     = context.user_data.get("balance_name", "")
            bal_type = context.user_data.get("balance_type", "other")
            target   = context.user_data.get("balance_target")
            await add_balance(user_id, name, bal_type, amount, target_amount=target)
            for k in ("balance_name", "balance_type", "balance_target", "awaiting_balance_amount"):
                context.user_data.pop(k, None)
            type_name = BALANCE_TYPES.get(bal_type, "📦 Boshqa")
            msg = (f"✅ <b>Balans qo'shildi!</b>\n\n"
                   f"{type_name} — <b>{html.escape(name)}</b>\n"
                   f"💵 {format_money(amount)}")
            if target:
                bar = _savings_progress_bar(amount, target)
                msg += f" / {format_money(target)}\n{bar}"
            await update.message.reply_text(
                msg,
                parse_mode="HTML",
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton("💳 Balanslar", callback_data="balances"),
                    InlineKeyboardButton("🏠 Menyu", callback_data="back_main")
                ]])
            )
        except ValueError:
            await update.message.reply_text("❌ Faqat musbat raqam kiriting.")

    elif context.user_data.get("awaiting_rec_amount"):
        real = parse_money_text(text)
        queue = context.user_data.get("rec_queue") or []
        if real is None or real < 0 or not queue:
            await update.message.reply_text(
                "🤔 Summani tushunmadim. Raqam bilan yozing, masalan: <b>980000</b> yoki <b>980 ming</b>.",
                parse_mode="HTML")
            return
        bal = next((b for b in await get_balances(user_id) if b["id"] == queue[0]), None)
        if bal is None:
            context.user_data["rec_queue"] = queue[1:]
            await _rec_next(user_id, context, update.message.reply_text)
            return
        old = float(bal["amount"])
        diff = real - old
        if abs(diff) < 0.5:
            context.user_data["rec_queue"] = queue[1:]
            await update.message.reply_text(f"👌 {html.escape(bal['name'])}: to'g'ri ekan, o'zgarishsiz.", parse_mode="HTML")
            await _rec_next(user_id, context, update.message.reply_text)
            return
        context.user_data["rec_real"] = real
        context.user_data["awaiting_rec_amount"] = False
        if diff < 0:
            head = f"Botda {format_money(old)}, aslida {format_money(real)} — <b>{format_money(-diff)} kam</b>."
            opt = "📤 Yozilmagan xarajat sifatida yoz"
            hint = "Xarajat sifatida yozsam, oylik statistikada ham ko'rinadi."
        else:
            head = f"Botda {format_money(old)}, aslida {format_money(real)} — <b>{format_money(diff)} ko'p</b>."
            opt = "📥 Yozilmagan daromad sifatida yoz"
            hint = "Daromad sifatida yozsam, oylik statistikada ham ko'rinadi."
        await update.message.reply_text(
            f"💳 <b>{html.escape(bal['name'])}</b>\n{head}\n\nBu farqni qanday yozay?\n<i>{hint}</i>",
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton(opt, callback_data="rec_as_tx")],
                [InlineKeyboardButton("✏️ Faqat balansni to'g'rila", callback_data="rec_only_bal")],
                [InlineKeyboardButton("❌ To'xtatish", callback_data="rec_cancel")],
            ]))

    elif context.user_data.get("awaiting_balance_update"):
        try:
            amount = float(text.replace(" ", "").replace(",", ""))
            if amount < 0:
                raise ValueError
            bal_id = context.user_data.get("editing_balance_id")
            context.user_data.pop("awaiting_balance_update", None)
            context.user_data.pop("editing_balance_id", None)
            ok = await update_balance(user_id, bal_id, amount)
            if not ok:
                await update.message.reply_text("❌ Balans topilmadi.")
                return
            await update.message.reply_text(
                f"✅ <b>Balans yangilandi!</b>\n💵 {format_money(amount)}",
                parse_mode="HTML",
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton("💳 Balanslar", callback_data="balances"),
                    InlineKeyboardButton("🏠 Menyu", callback_data="back_main")
                ]])
            )
        except ValueError:
            await update.message.reply_text("❌ Faqat musbat raqam kiriting.")

    elif context.user_data.get("awaiting_debt_person"):
        context.user_data["debt_person"] = text
        context.user_data.pop("awaiting_debt_person")
        context.user_data["awaiting_debt_amount"] = True
        await update.message.reply_text(
            f"👤 Ism: <b>{text}</b>\n\n"
            f"💰 Qarz miqdorini kiriting:\n<i>Masalan: 100000</i>",
            parse_mode="HTML"
        )

    elif context.user_data.get("awaiting_debt_amount"):
        try:
            amount = float(text.replace(" ", "").replace(",", ""))
            if amount <= 0:
                raise ValueError
            context.user_data["debt_amount"] = amount
            context.user_data.pop("awaiting_debt_amount")
            now = datetime.now()
            context.user_data["dbt_cal_year"]  = now.year
            context.user_data["dbt_cal_month"] = now.month
            text_p, kb = _debt_due_prompt(context)
            await update.message.reply_text(text_p, parse_mode="HTML", reply_markup=kb)
        except ValueError:
            await update.message.reply_text("❌ Faqat musbat raqam kiriting.")

    elif context.user_data.get("awaiting_amount"):
        try:
            amount = float(text.replace(" ", "").replace(",", ""))
            if amount <= 0:
                raise ValueError
            context.user_data.update({
                "amount": amount,
                "awaiting_amount": False,
                "awaiting_note": True
            })
            await update.message.reply_text(
                f"✅ Miqdor: <b>{format_money(amount)}</b>\n\n"
                f"📝 Izoh qo'shmoqchimisiz? (Ixtiyoriy)",
                parse_mode="HTML",
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton("⏭️ O'tkazib yuborish", callback_data="skip_note")]]))
        except ValueError:
            await update.message.reply_text(
                "❌ Faqat musbat raqam kiriting. <i>Masalan: 50000</i>",
                parse_mode="HTML")

    elif context.user_data.get("awaiting_note"):
        await _save_transaction(user_id, context, note=text,
                                reply_fn=update.message.reply_text)

    elif context.user_data.get("awaiting_budget"):
        try:
            budget = float(text.replace(" ", "").replace(",", ""))
            if budget <= 0:
                raise ValueError
            await set_budget(user_id, budget)
            context.user_data.pop("awaiting_budget")
            await update.message.reply_text(
                f"✅ <b>Oylik budget belgilandi!</b>\n\n"
                f"🎯 Budget: <b>{format_money(budget)}</b>\n\n/start",
                parse_mode="HTML")
        except ValueError:
            await update.message.reply_text("❌ Faqat musbat raqam kiriting.")

    elif context.user_data.get("awaiting_receipt_amount"):
        try:
            amount = float(text.replace(" ", "").replace(",", ""))
            if amount <= 0:
                raise ValueError
            parsed = context.user_data.get("receipt_parsed", {})
            parsed["amount"] = amount
            context.user_data["receipt_parsed"] = parsed
            context.user_data.pop("awaiting_receipt_amount")

            await update.message.reply_text(
                f"✅ Summa o'zgartirildi: <b>{format_money(amount)}</b>",
                parse_mode="HTML",
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("✅ Tasdiqlash", callback_data="receipt_confirm")],
                    [InlineKeyboardButton("✏️ Yana tahrir", callback_data="receipt_edit")],
                    [InlineKeyboardButton("❌ Bekor", callback_data="receipt_cancel")],
                ])
            )
        except ValueError:
            await update.message.reply_text("❌ Faqat musbat raqam kiriting.")

    elif context.user_data.get("awaiting_receipt_note"):
        parsed = context.user_data.get("receipt_parsed", {})
        parsed["note"] = text[:200]
        context.user_data["receipt_parsed"] = parsed
        context.user_data.pop("awaiting_receipt_note")

        await update.message.reply_text(
            f"✅ Izoh yangilandi.",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("✅ Tasdiqlash", callback_data="receipt_confirm")],
                [InlineKeyboardButton("✏️ Yana tahrir", callback_data="receipt_edit")],
                [InlineKeyboardButton("❌ Bekor", callback_data="receipt_cancel")],
            ])
        )

    # ---------- TRANZAKSIYA SUMMASINI TAHRIRLASH (YANGI) ----------
    elif context.user_data.get("awaiting_edit_amount"):
        try:
            amount = float(text.replace(" ", "").replace(",", ""))
            if amount <= 0:
                raise ValueError
            tx_id = context.user_data.pop("edit_tx_id", None)
            context.user_data.pop("awaiting_edit_amount", None)
            await update_transaction(user_id, tx_id, new_amount=amount)
            text_card, kb = await render_tx_card(user_id, tx_id)
            if text_card:
                await update.message.reply_text(text_card, parse_mode="HTML", reply_markup=kb)
            else:
                await update.message.reply_text("❌ Amaliyot topilmadi.")
        except ValueError:
            await update.message.reply_text("❌ Faqat musbat raqam kiriting.")

def _debt_due_prompt(context) -> "tuple[str, InlineKeyboardMarkup]":
    """Qarz uchun qaytarish muddati savoli (qo'lda va ovozli oqim uchun umumiy)."""
    person    = html.escape(str(context.user_data.get("debt_person", "")))
    amount    = context.user_data.get("debt_amount", 0)
    direction = context.user_data.get("debt_direction", "gave")
    year  = context.user_data.get("dbt_cal_year")  or datetime.now().year
    month = context.user_data.get("dbt_cal_month") or datetime.now().month
    question = (f"📅 <b>{person}</b> qachon qaytaradi?" if direction == "gave"
                else f"📅 <b>{person}</b>ga qachon qaytarasiz?")
    text = (f"{'🔴' if direction == 'gave' else '🟢'} <b>{person}</b> — <b>{format_money(amount)}</b>\n\n"
            f"{question}\n<i>Muddat yaqinlashganda eslatib turaman.</i>")
    return text, generate_debt_date_keyboard(year, month, context.user_data.get("dbt_selected_date"))


async def _start_voice_debt(user_id, context, d):
    """Ovoz/matndan ajratilgan bitta yangi qarz uchun so'rovni boshlaydi."""
    for k in ("dbt_selected_date",):
        context.user_data.pop(k, None)
    now = datetime.now(pytz.timezone("Asia/Tashkent"))
    context.user_data["debt_person"]    = d.get("person") or "Noma'lum"
    context.user_data["debt_amount"]    = float(d["amount"])
    context.user_data["debt_direction"] = "gave" if d["type"] == "debt_gave" else "took"
    context.user_data["debt_note"]      = d.get("note", "") or ""
    context.user_data["dbt_cal_year"]   = now.year
    context.user_data["dbt_cal_month"]  = now.month
    context.user_data["voice_debt_active"] = True
    text, kb = _debt_due_prompt(context)
    await context.bot.send_message(chat_id=user_id, text=text, parse_mode="HTML", reply_markup=kb)


async def _continue_after_debt(user_id, context):
    """Qarz saqlangach: navbatda yana qarz bo'lsa — uni so'raydi, aks holda
    shu xabardagi pul amaliyotlari uchun hisob so'raladi."""
    queue = context.user_data.get("debt_queue") or []
    if queue:
        context.user_data["debt_queue"] = queue[1:]
        await _start_voice_debt(user_id, context, queue[0])
        return
    context.user_data.pop("debt_queue", None)
    txns = context.user_data.get("pending_txns")
    if txns:
        summary = f"📋 <b>Endi {len(txns)} ta amaliyot:</b>\n\n"
        for i, t in enumerate(txns, 1):
            emoji = "📥" if t["type"] == "income" else "📤"
            summary += f"{i}. {emoji} {format_money(t['amount'])} — {t['category']}\n   <i>{html.escape(t.get('note', ''))}</i>\n"
        summary += "\nQaysi hisobga yozib qo'yay?"
        await context.bot.send_message(
            chat_id=user_id, text=summary, parse_mode="HTML",
            reply_markup=balance_select_keyboard(await get_balances(user_id)))


def _clear_debt_flow(context):
    for k in ("debt_person", "debt_amount", "debt_direction", "debt_due_date", "debt_note",
              "awaiting_debt_date", "dbt_selected_date", "dbt_cal_year", "dbt_cal_month",
              "debt_queue", "pending_txns", "pending_text", "voice_debt_active"):
        context.user_data.pop(k, None)


# ===================== SVERKA: hisoblarni haqiqiy pul bilan tenglashtirish =====================
# Foydalanuvchi 1-2 xarajatni yozishni unutsa, botdagi balans cho'ntakdagi
# puldan farq qilib qoladi. /sverka har bir hisob uchun "aslida qancha bor?"
# deb so'raydi va farqni ikki usulda tuzatadi:
#   • yozilmagan xarajat/daromad sifatida — statistikada ham ko'rinadi;
#   • faqat balansni to'g'rilash — tarixga tegmaydi.

def parse_money_text(text: str) -> "float | None":
    """'1 250 000', '980 ming', '1,5 mln', '350k' -> son. Tushunilmasa None."""
    t = (text or "").lower().replace("so'm", "").replace("сум", "").strip()
    mult = 1
    for suffix, m in (("million", 1e6), ("mln", 1e6), ("млн", 1e6), ("ming", 1e3), ("тыс", 1e3), ("k", 1e3)):
        if t.endswith(suffix):
            mult, t = m, t[: -len(suffix)].strip()
            break
    if mult != 1:
        try:
            return round(float(t.replace(" ", "").replace(",", ".")) * mult)
        except ValueError:
            return None
    digits = re.sub(r"[^0-9]", "", t)
    return float(digits) if digits else None


def _rec_prompt(bal: dict) -> "tuple[str, InlineKeyboardMarkup]":
    type_emoji = BALANCE_TYPES.get(bal["type"], "📦").split()[0]
    text = (f"{type_emoji} <b>{html.escape(bal['name'])}</b>\n"
            f"Botda: <b>{format_money(float(bal['amount']))}</b>\n\n"
            f"Hozir aslida qancha pul bor? Summani yozing.\n"
            f"<i>Masalan: 980000 yoki 980 ming</i>")
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("✅ To'g'ri, shuncha", callback_data="rec_ok")],
        [InlineKeyboardButton("⏭ O'tkazib yuborish", callback_data="rec_ok"),
         InlineKeyboardButton("❌ To'xtatish", callback_data="rec_cancel")],
    ])
    return text, kb


async def _rec_next(user_id, context, send):
    """Navbatdagi hisobni so'raydi yoki yakuniy xulosani chiqaradi."""
    queue = context.user_data.get("rec_queue") or []
    bals = {b["id"]: b for b in await get_balances(user_id)}
    while queue and queue[0] not in bals:
        queue.pop(0)
    if queue:
        context.user_data["rec_queue"] = queue
        context.user_data["awaiting_rec_amount"] = True
        text, kb = _rec_prompt(bals[queue[0]])
        await send(text, parse_mode="HTML", reply_markup=kb)
        return
    done = context.user_data.pop("rec_done", [])
    for k in ("rec_queue", "awaiting_rec_amount", "rec_real"):
        context.user_data.pop(k, None)
    total = sum(float(b["amount"]) for b in bals.values() if b["type"] != "savings")
    lines = "\n".join(done) if done else "Hamma hisob to'g'ri ekan, hech narsa o'zgarmadi 👌"
    await send(
        f"✅ <b>Hisoblaringiz haqiqiy pul bilan tenglashdi</b>\n\n{lines}\n\n"
        f"💰 Jami (jamg'armasiz): <b>{format_money(total)}</b>\n\n"
        f"Endi shu yerdan davom etamiz — yangi xarajatlarni yozib boring.",
        parse_mode="HTML",
        reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("💳 Balanslar", callback_data="balances"),
            InlineKeyboardButton("🏠 Menyu", callback_data="back_main")]]))


async def start_reconcile(user_id, context, send):
    bals = await get_balances(user_id)
    if not bals:
        await send("💳 Hali hisob yo'q. Avval <b>Sozlamalar → Balanslar</b>dan hisob qo'shing.",
                   parse_mode="HTML")
        return
    for k in ("rec_queue", "rec_done", "awaiting_rec_amount", "rec_real"):
        context.user_data.pop(k, None)
    context.user_data["rec_queue"] = [b["id"] for b in bals]
    context.user_data["rec_done"] = []
    await send(
        "🔄 <b>Hisoblarni haqiqiy pul bilan tenglashtiramiz</b>\n\n"
        "Ba'zan bir-ikki xarajat yozilmay qoladi va botdagi balans cho'ntakdagi "
        "puldan farq qiladi. Har bir hisob uchun hozir aslida qancha pul borligini "
        "so'rayman, farqini o'zim to'g'rilab qo'yaman.",
        parse_mode="HTML")
    await _rec_next(user_id, context, send)


async def _rec_system_category_id(name: str, ctype: str) -> "int | None":
    async with db_pool.acquire() as conn:
        return await conn.fetchval(
            "SELECT id FROM categories WHERE telegram_id IS NULL AND name = $1 AND type = $2 "
            "ORDER BY id LIMIT 1", name, ctype)


async def sverka_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    if not await is_user_premium(user_id):
        await show_payment_screen(update, context)
        return
    await start_reconcile(user_id, context, update.message.reply_text)


async def _ask_debt_balance(user_id, context, due_date, reply_fn=None, via_query=None):
    """Qarzni saqlashdan oldin qaysi balansdan yechishni so'raydi."""
    context.user_data["debt_due_date"] = due_date
    balances = await get_balances(user_id)
    direction = context.user_data.get("debt_direction", "gave")
    amount    = context.user_data.get("debt_amount", 0)
    person    = context.user_data.get("debt_person", "")
    emoji     = "🔴" if direction == "gave" else "🟢"
    due_line  = f"📅 Qaytarish: <b>{due_date.strftime('%d.%m.%Y')}</b>\n" if due_date else ""
    if direction == "gave":
        question = "💳 Pul <b>qaysi hisobdan chiqdi</b>?"
        later = "Qaytarganida qaysi hisobga tushishini o'sha kuni so'rayman."
    else:
        question = "💳 Pul <b>qaysi hisobga tushdi</b>?"
        later = "Qaytarganingizda qaysi hisobdan berishingizni o'sha kuni so'rayman."

    msg = (
        f"{emoji} <b>{html.escape(str(person))}</b> — <b>{format_money(amount)}</b>\n"
        f"{due_line}\n{question}\n<i>{later}</i>"
    )
    buttons = []
    for b in balances:
        type_emoji = BALANCE_TYPES.get(b["type"], "📦").split()[0]
        label = f"{type_emoji} {b['name']} — {format_money(float(b['amount']))}"
        buttons.append([InlineKeyboardButton(label, callback_data=f"debt_sel_bal_{b['id']}")])
    buttons.append([InlineKeyboardButton("⏭️ Hisobga yozilmasin", callback_data="debt_skip_bal")])
    buttons.append([InlineKeyboardButton("❌ Bekor", callback_data="dbt_cancel")])
    markup = InlineKeyboardMarkup(buttons)

    if via_query:
        await via_query.edit_message_text(msg, parse_mode="HTML", reply_markup=markup)
    elif reply_fn:
        await reply_fn(msg, parse_mode="HTML", reply_markup=markup)

async def _save_debt(user_id, context, balance_id=None, reply_fn=None, via_query=None):
    person    = context.user_data.get("debt_person", "")
    amount    = context.user_data.get("debt_amount", 0)
    direction = context.user_data.get("debt_direction", "gave")
    due_date  = context.user_data.get("debt_due_date")
    note      = context.user_data.get("debt_note", "")

    for k in ("debt_person", "debt_amount", "debt_direction", "debt_due_date",
              "awaiting_debt_date", "debt_note", "dbt_selected_date"):
        context.user_data.pop(k, None)

    await add_debt(user_id, person, amount, direction, due_date, note=note, balance_id=balance_id)

    direction_text = "bergan" if direction == "gave" else "olgan"
    due_text = (f"\n📅 Qaytarish: {due_date.strftime('%d.%m.%Y')} — o'sha kuni eslatib qo'yaman"
                if due_date else "")
    emoji = "🔴" if direction == "gave" else "🟢"

    bal_text = ""
    if balance_id:
        async with db_pool.acquire() as conn:
            bal = await conn.fetchrow(
                "SELECT name, amount FROM balances WHERE id = $1 AND telegram_id = $2",
                balance_id, user_id)
            if bal:
                action = "yechildi" if direction == "gave" else "qo'shildi"
                bal_text = f"\n💳 Balans: <b>{bal['name']}</b> — {format_money(float(bal['amount']))} ({action})"

    msg = (
        f"✅ <b>Qarzni yozib qo'ydim</b>\n\n"
        f"{emoji} Men <b>{direction_text}</b>\n"
        f"👤 Ism: <b>{person}</b>\n"
        f"💰 Miqdor: <b>{format_money(amount)}</b>{due_text}{bal_text}"
    )
    markup = InlineKeyboardMarkup([[
        InlineKeyboardButton("💸 Qarzlar", callback_data="debts"),
        InlineKeyboardButton("🏠 Menyu", callback_data="back_main")
    ]])

    if via_query:
        await via_query.edit_message_text(msg, parse_mode="HTML", reply_markup=markup)
    elif reply_fn:
        await reply_fn(msg, parse_mode="HTML", reply_markup=markup)

    if context.user_data.pop("voice_debt_active", False):
        await _continue_after_debt(user_id, context)

async def _save_transaction(user_id, context, note="",
                            reply_fn=None, via_query=None):
    amount     = context.user_data.get("amount")
    category   = context.user_data.get("category", "📦 Boshqa")
    txn_type   = context.user_data.get("txn_type", "expense")
    balance_id = context.user_data.get("balance_id")

    for k in ("amount", "category", "txn_type", "balance_id",
              "awaiting_amount", "awaiting_note"):
        context.user_data.pop(k, None)

    if not amount:
        return

    tz      = pytz.timezone("Asia/Tashkent")
    tx_date = datetime.now(tz).date()

    tx_id  = await add_transaction(user_id, txn_type, amount, category, note, balance_id)
    budget = await get_budget(user_id)

    msg = await build_saved_card(user_id, txn_type, amount, category, note, tx_date,
                                  balance_id=balance_id)

    if budget > 0 and txn_type == "expense":
        month_txns = await get_transactions_by_month(user_id, tx_date.year, tx_date.month)
        stats = calc_stats(month_txns)
        rem = budget - stats["expenses"]
        if rem < 0:
            msg += f"\n\n⚠️ <b>Budget {format_money(abs(rem))} oshib ketdi!</b>"
        elif rem < budget * 0.2:
            msg += f"\n\n⚠️ Budget tugayapti! Qolgan: {format_money(rem)}"

    # Tahrir/o'chirish tugmalari bilan
    markup = tx_confirm_keyboard(tx_id, fresh=True)

    if via_query:
        await via_query.edit_message_text(msg, parse_mode="HTML", reply_markup=markup)
    elif reply_fn:
        await reply_fn(msg, parse_mode="HTML", reply_markup=markup)

    await maybe_send_onboarding_tip(context.bot, user_id, context=context)
    streak_result = await close_streak_day(user_id)
    await notify_streak_result(context.bot, user_id, streak_result)

async def _show_recent(telegram_id, reply_fn=None, query=None):
    """Oxirgi amaliyotlar ro'yxati — har biriga tahrirlash tugmasi."""
    txns = await get_recent_transactions(telegram_id)
    if not txns:
        text = "📋 Hali amaliyot yo'q."
        kb = InlineKeyboardMarkup([[InlineKeyboardButton("🏠 Menyu", callback_data="back_main")]])
    else:
        text = "📝 <b>Oxirgi amaliyotlar</b>\nTahrirlash uchun tanlang:"
        buttons = []
        for t in txns:
            emoji = "📥" if t["type"] == "income" else "📤"
            d = t["date"].strftime("%d.%m") if hasattr(t["date"], "strftime") else ""
            label = f"{emoji} {format_money(float(t['amount']))} — {t['category']} ({d})"
            buttons.append([InlineKeyboardButton(label[:60], callback_data=f"txedit:{t['id']}")])
        buttons.append([InlineKeyboardButton("🏠 Menyu", callback_data="back_main")])
        kb = InlineKeyboardMarkup(buttons)
    if query:
        await query.edit_message_text(text, parse_mode="HTML", reply_markup=kb)
    elif reply_fn:
        await reply_fn(text, parse_mode="HTML", reply_markup=kb)

# ===================== HAFTALIK PDF =====================

def generate_weekly_pdf(user_name, week_data, week_start, week_end, transactions=None):
    """Haftalik hisobot uchun chiroyli PDF yaratadi."""
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=A4,
                           rightMargin=2*cm, leftMargin=2*cm,
                           topMargin=2*cm, bottomMargin=2*cm)

    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        'Title', parent=styles['Title'],
        fontSize=18, spaceAfter=10, textColor=colors.HexColor('#2255A8')
    )
    subtitle_style = ParagraphStyle(
        'Subtitle', parent=styles['Normal'],
        fontSize=13, spaceAfter=15, textColor=colors.HexColor('#666666')
    )
    normal_style = ParagraphStyle(
        'Normal', parent=styles['Normal'],
        fontSize=11, spaceAfter=6
    )
    heading_style = ParagraphStyle(
        'Heading', parent=styles['Heading2'],
        fontSize=13, spaceAfter=10, textColor=colors.HexColor('#2255A8')
    )
    cat_heading_style = ParagraphStyle(
        'CatHeading', parent=styles['Heading3'],
        fontSize=12, spaceAfter=8, spaceBefore=10,
        textColor=colors.HexColor('#2255A8')
    )

    elements = []

    elements.append(Paragraph("Haftalik Moliyaviy Hisobot", title_style))
    elements.append(Paragraph(
        f"Foydalanuvchi: {user_name} | "
        f"Davr: {week_start.strftime('%d.%m.%Y')} - {week_end.strftime('%d.%m.%Y')}",
        subtitle_style
    ))
    elements.append(Spacer(1, 0.3*cm))

    income = week_data['income']
    expense = week_data['expense']
    balance = income - expense
    balance_status = "+" if balance >= 0 else ""

    summary_data = [
        ["Ko'rsatkich", "Miqdor"],
        ["Jami daromad", f"{income:,.0f} so'm"],
        ["Jami xarajat", f"{expense:,.0f} so'm"],
        ["Sof natija", f"{balance_status}{balance:,.0f} so'm"],
    ]
    if week_data['tx_count'] > 0:
        avg_daily = expense / 7
        summary_data.append(["Kunlik o'rtacha xarajat", f"{avg_daily:,.0f} so'm"])
        summary_data.append(["Tranzaksiyalar soni", f"{week_data['tx_count']} ta"])

    summary_table = Table(summary_data, colWidths=[10*cm, 7*cm])
    summary_table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#2255A8')),
        ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
        ('FONTSIZE', (0, 0), (-1, 0), 12),
        ('FONTSIZE', (0, 1), (-1, -1), 11),
        ('ALIGN', (1, 0), (1, -1), 'RIGHT'),
        ('GRID', (0, 0), (-1, -1), 0.5, colors.grey),
        ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#F0F4FF')]),
        ('TOPPADDING', (0, 0), (-1, -1), 8),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 8),
        ('LEFTPADDING', (0, 0), (-1, -1), 10),
    ]))
    elements.append(summary_table)
    elements.append(Spacer(1, 0.7*cm))

    if week_data['categories']:
        elements.append(Paragraph("Kategoriyalar bo'yicha xarajatlar:", heading_style))
        cat_data = [["Kategoriya", "Miqdor", "Foiz"]]
        total_exp = expense if expense > 0 else 1
        for cat, amt in sorted(week_data['categories'].items(), key=lambda x: -x[1]):
            pct = int(amt / total_exp * 100)
            cat_data.append([cat, f"{amt:,.0f} so'm", f"{pct}%"])
        cat_table = Table(cat_data, colWidths=[9*cm, 6*cm, 2*cm])
        cat_table.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#2255A8')),
            ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
            ('FONTSIZE', (0, 0), (-1, 0), 11),
            ('FONTSIZE', (0, 1), (-1, -1), 10),
            ('ALIGN', (1, 0), (2, -1), 'RIGHT'),
            ('GRID', (0, 0), (-1, -1), 0.5, colors.grey),
            ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#F0F4FF')]),
            ('TOPPADDING', (0, 0), (-1, -1), 6),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 6),
        ]))
        elements.append(cat_table)
        elements.append(Spacer(1, 0.7*cm))

    if week_data['daily']:
        elements.append(Paragraph("Kunlik xarajatlar:", heading_style))
        daily_data = [["Kun", "Xarajat", "Tranzaksiya"]]
        day_names_uz = {
            0: "Dushanba", 1: "Seshanba", 2: "Chorshanba",
            3: "Payshanba", 4: "Juma", 5: "Shanba", 6: "Yakshanba"
        }
        for day_date, day_info in sorted(week_data['daily'].items()):
            day_name = day_names_uz.get(day_date.weekday(), "")
            date_str = f"{day_name}, {day_date.strftime('%d.%m')}"
            daily_data.append([
                date_str,
                f"{day_info['amount']:,.0f} so'm",
                f"{day_info['count']} ta"
            ])
        daily_table = Table(daily_data, colWidths=[7*cm, 6*cm, 4*cm])
        daily_table.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#2255A8')),
            ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
            ('FONTSIZE', (0, 0), (-1, 0), 11),
            ('FONTSIZE', (0, 1), (-1, -1), 10),
            ('ALIGN', (1, 0), (2, -1), 'RIGHT'),
            ('GRID', (0, 0), (-1, -1), 0.5, colors.grey),
            ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#F0F4FF')]),
            ('TOPPADDING', (0, 0), (-1, -1), 6),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 6),
        ]))
        elements.append(daily_table)

    if transactions:
        cat_txns = {}
        for t in transactions:
            cat = t.get("category") or "📦 Boshqa"
            cat_txns.setdefault(cat, []).append(t)

        def _detail_table(txns, ttype, header_bg, header_fg):
            detail_data = [["Sana", "Miqdor", "Izoh"]]
            for t in txns:
                if t["type"] != ttype:
                    continue
                date_str = t["date"].strftime("%d.%m") if hasattr(t["date"], "strftime") else str(t["date"])[:10]
                note = t.get("note", "") or "—"
                if len(note) > 50:
                    note = note[:47] + "..."
                detail_data.append([date_str, f"{float(t['amount']):,.0f} so'm", note])
            if len(detail_data) == 1:
                return None
            tbl = Table(detail_data, colWidths=[2.5*cm, 4*cm, 10.5*cm])
            tbl.setStyle(TableStyle([
                ('BACKGROUND', (0, 0), (-1, 0), header_bg),
                ('TEXTCOLOR', (0, 0), (-1, 0), header_fg),
                ('FONTSIZE', (0, 0), (-1, 0), 10),
                ('FONTSIZE', (0, 1), (-1, -1), 9),
                ('ALIGN', (1, 0), (1, -1), 'RIGHT'),
                ('GRID', (0, 0), (-1, -1), 0.3, colors.lightgrey),
                ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#FAFBFD')]),
                ('TOPPADDING', (0, 0), (-1, -1), 4),
                ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
                ('LEFTPADDING', (0, 0), (-1, -1), 6),
            ]))
            return tbl

        expense_cats = sorted(
            [(c, ts) for c, ts in cat_txns.items() if any(t["type"] == "expense" for t in ts)],
            key=lambda x: -sum(float(t["amount"]) for t in x[1] if t["type"] == "expense")
        )
        if expense_cats:
            elements.append(Spacer(1, 0.7*cm))
            elements.append(Paragraph("Batafsil xarajatlar (izohlar bilan):", heading_style))
            for cat, txns in expense_cats:
                cat_total = sum(float(t["amount"]) for t in txns if t["type"] == "expense")
                tbl = _detail_table(txns, "expense", colors.HexColor('#E8EDF5'), colors.HexColor('#2255A8'))
                if tbl is None:
                    continue
                elements.append(Paragraph(f"{cat} — {cat_total:,.0f} so'm", cat_heading_style))
                elements.append(tbl)
                elements.append(Spacer(1, 0.3*cm))

        income_cats = sorted(
            [(c, ts) for c, ts in cat_txns.items() if any(t["type"] == "income" for t in ts)],
            key=lambda x: -sum(float(t["amount"]) for t in x[1] if t["type"] == "income")
        )
        if income_cats:
            elements.append(Spacer(1, 0.3*cm))
            elements.append(Paragraph("Batafsil daromadlar (izohlar bilan):", heading_style))
            for cat, txns in income_cats:
                cat_total = sum(float(t["amount"]) for t in txns if t["type"] == "income")
                tbl = _detail_table(txns, "income", colors.HexColor('#E8F5E9'), colors.HexColor('#2E7D32'))
                if tbl is None:
                    continue
                elements.append(Paragraph(f"{cat} — {cat_total:,.0f} so'm", cat_heading_style))
                elements.append(tbl)
                elements.append(Spacer(1, 0.3*cm))

    elements.append(Spacer(1, 1*cm))
    footer_style = ParagraphStyle(
        'Footer', parent=styles['Normal'],
        fontSize=9, textColor=colors.HexColor('#888888'), alignment=1
    )
    elements.append(Paragraph(
        "Oson Byudjet — Shaxsiy moliya yordamchingiz | @monthbudget_bot",
        footer_style
    ))

    doc.build(elements)
    buffer.seek(0)
    return buffer.getvalue()


async def send_weekly_reports(bot):
    """Har Dushanba ertalab 9:00 da o'tgan haftaning hisobotini yuboradi."""
    try:
        async with db_pool.acquire() as conn:
            users = await conn.fetch("SELECT telegram_id, name FROM users")

        logger.info(f"📊 Haftalik hisobot: {len(users)} foydalanuvchiga yuboriladi")

        today = datetime.now(pytz.timezone("Asia/Tashkent")).date()
        last_monday = today - timedelta(days=7)
        last_sunday = today - timedelta(days=1)

        sent = 0
        failed = 0
        skipped = 0

        for user in users:
            user_id = user["telegram_id"]
            name = user["name"] or "Do'stim"

            premium = await is_user_premium(user_id)
            if not premium:
                skipped += 1
                continue

            async with db_pool.acquire() as conn:
                rows = await conn.fetch(f"""
                    SELECT type, amount, category, note, date
                    FROM transactions
                    WHERE telegram_id = $1
                      AND DATE({_tz_col('date')}) >= $2
                      AND DATE({_tz_col('date')}) <= $3
                """, user_id, last_monday, last_sunday)

            if not rows:
                try:
                    await bot.send_message(
                        chat_id=user_id,
                        text=(
                            f"📊 <b>Haftalik hisobot</b>\n\n"
                            f"Assalomu alaykum, {name}!\n\n"
                            f"📅 {last_monday.strftime('%d.%m')} - {last_sunday.strftime('%d.%m.%Y')}\n\n"
                            f"O'tgan haftada hech qanday xarajat kiritmadingiz 📭\n\n"
                            f"Moliyaviy nazorat — boy bo'lishning birinchi qadami!\n"
                            f"Bu haftadan boshlab xarajatlaringizni yozib boring 💪"
                        ),
                        parse_mode="HTML",
                        reply_markup=InlineKeyboardMarkup([[
                            InlineKeyboardButton("➕ Xarajat qo'shish", callback_data="add_expense")
                        ]])
                    )
                    sent += 1
                except Exception as e:
                    failed += 1
                    logger.warning(f"⚠️ Haftalik xabar yuborilmadi {user_id}: {e}")
                await asyncio.sleep(0.1)
                continue

            income = 0.0
            expense = 0.0
            categories = {}
            daily = {}

            for r in rows:
                amt = float(r["amount"])
                tx_date = r["date"].astimezone(pytz.timezone("Asia/Tashkent")).date()

                if r["type"] == "income":
                    income += amt
                else:
                    expense += amt
                    cat = r["category"] or "Boshqa"
                    categories[cat] = categories.get(cat, 0) + amt
                    if tx_date not in daily:
                        daily[tx_date] = {"amount": 0, "count": 0}
                    daily[tx_date]["amount"] += amt
                    daily[tx_date]["count"] += 1

            week_data = {
                "income": income,
                "expense": expense,
                "tx_count": len(rows),
                "categories": categories,
                "daily": daily,
            }
            week_transactions = [dict(r) for r in rows]

            try:
                pdf_bytes = generate_weekly_pdf(
                    name, week_data,
                    last_monday, last_sunday,
                    transactions=week_transactions,
                )

                balance = income - expense
                balance_emoji = "✅" if balance >= 0 else "⚠️"
                top_cat = max(categories.items(), key=lambda x: x[1])[0] if categories else "—"

                caption = (
                    f"📊 <b>Haftalik hisobot</b>\n\n"
                    f"📅 {last_monday.strftime('%d.%m')} - {last_sunday.strftime('%d.%m.%Y')}\n\n"
                    f"📥 Daromad: <b>{format_money(income)}</b>\n"
                    f"📤 Xarajat: <b>{format_money(expense)}</b>\n"
                    f"{balance_emoji} Natija: <b>{format_money(balance)}</b>\n\n"
                    f"🏆 Eng ko'p: {top_cat}\n\n"
                    f"📄 To'liq tahlil PDF faylda ⬆️"
                )

                await bot.send_document(
                    chat_id=user_id,
                    document=io.BytesIO(pdf_bytes),
                    filename=f"haftalik_hisobot_{last_monday.strftime('%Y_%m_%d')}.pdf",
                    caption=caption,
                    parse_mode="HTML",
                    reply_markup=InlineKeyboardMarkup([
                        [InlineKeyboardButton("➕ Daromad", callback_data="add_income"),
                         InlineKeyboardButton("➖ Xarajat", callback_data="add_expense")],
                        [InlineKeyboardButton("🏠 Bosh menyu", callback_data="back_main")],
                    ])
                )

                # AI haftalik xulosa
                week_txns = [
                    {"type": r["type"], "amount": r["amount"],
                     "category": r.get("category", "Boshqa")}
                    for r in rows
                ]
                period_str = (
                    f"{last_monday.strftime('%d.%m')} – {last_sunday.strftime('%d.%m.%Y')}"
                )
                advice = await get_ai_financial_advice(week_txns, period_str, name)
                if advice:
                    await bot.send_message(
                        chat_id=user_id,
                        text=(
                            f"🤖 <b>AI haftalik xulosa</b>\n\n"
                            f"📅 {period_str}\n"
                            f"━━━━━━━━━━━━━━━━━━━━\n\n"
                            f"{advice}"
                        ),
                        parse_mode="HTML",
                        reply_markup=InlineKeyboardMarkup([[
                            InlineKeyboardButton("🤖 AI Maslahat", callback_data="ai_advice"),
                            InlineKeyboardButton("🏠 Menyu", callback_data="back_main"),
                        ]])
                    )
                sent += 1
            except Exception as e:
                failed += 1
                logger.warning(f"⚠️ PDF xato {user_id}: {e}")

            await asyncio.sleep(0.15)

        logger.info(
            f"✅ Haftalik hisobot: {sent} yuborildi | "
            f"❌ {failed} xato | ⏭️ {skipped} o'tkazildi"
        )

    except Exception as e:
        logger.error(f"❌ Haftalik hisobot xato: {e}")


# ===================== OYLIK AI XULOSA =====================

async def send_monthly_ai_summaries(bot):
    """Har oyning 1-sanasida o'tgan oyning AI xulosasini yuboradi."""
    try:
        now         = datetime.now(pytz.timezone("Asia/Tashkent"))
        prev_month  = now.month - 1 if now.month > 1 else 12
        prev_year   = now.year if now.month > 1 else now.year - 1
        period_str  = f"{MONTH_NAMES[prev_month]} {prev_year}"

        async with db_pool.acquire() as conn:
            users = await conn.fetch("SELECT telegram_id, name FROM users")

        sent = 0; failed = 0; skipped = 0

        for user in users:
            user_id   = user["telegram_id"]
            user_name = user["name"] or "Foydalanuvchi"

            try:
                premium = await is_user_premium(user_id)
                if not premium:
                    skipped += 1
                    continue

                txns = await get_transactions_by_month(user_id, prev_year, prev_month)
                if not txns:
                    skipped += 1
                    continue

                advice = await get_ai_financial_advice(txns, period_str, user_name)
                if not advice:
                    skipped += 1
                    continue

                income   = sum(float(t["amount"]) for t in txns if t["type"] == "income")
                expenses = sum(float(t["amount"]) for t in txns if t["type"] == "expense")

                await bot.send_message(
                    chat_id=user_id,
                    text=(
                        f"📈 <b>Oylik AI Xulosa — {period_str}</b>\n\n"
                        f"📥 Daromad: <b>{format_money(income)}</b>\n"
                        f"📤 Xarajat: <b>{format_money(expenses)}</b>\n"
                        f"💵 Balans: <b>{format_money(income - expenses)}</b>\n"
                        f"━━━━━━━━━━━━━━━━━━━━\n\n"
                        f"{advice}"
                    ),
                    parse_mode="HTML",
                    reply_markup=InlineKeyboardMarkup([[
                        InlineKeyboardButton("🤖 AI Maslahat", callback_data="ai_advice"),
                        InlineKeyboardButton("🏠 Menyu", callback_data="back_main"),
                    ]])
                )
                sent += 1
            except Exception as e:
                failed += 1
                logger.warning(f"⚠️ Oylik AI xulosa xato {user_id}: {e}")

            await asyncio.sleep(0.3)

        logger.info(
            f"✅ Oylik AI xulosa: {sent} yuborildi | "
            f"❌ {failed} xato | ⏭️ {skipped} o'tkazildi"
        )

    except Exception as e:
        logger.error(f"❌ Oylik AI xulosa xato: {e}")


# ===================== KUNLIK ESLATMA =====================

async def send_debt_reminders(bot):
    """Har kuni 9:00 (Toshkent) da qarz eslatmalarini yuboradi."""
    try:
        async with db_pool.acquire() as conn:
            rows = await conn.fetch("""
                SELECT
                    d.id,
                    d.telegram_id,
                    d.person_name,
                    d.amount,
                    d.direction,
                    d.due_date,
                    (d.due_date - CURRENT_DATE) AS days_left
                FROM debts d
                WHERE d.is_paid = FALSE
                  AND d.due_date IS NOT NULL
                  AND (
                      (d.due_date - CURRENT_DATE) IN (30, 14, 7, 3, 2, 1, 0)
                      OR d.due_date < CURRENT_DATE
                  )
                ORDER BY d.telegram_id, d.due_date ASC
            """)

        if not rows:
            logger.info("📭 Qarz eslatmasi: bugun eslatma yuborish kerak bo'lgan qarz yo'q")
            return

        user_debts = {}
        for r in rows:
            uid = r["telegram_id"]
            days = r["days_left"]
            if uid not in user_debts:
                user_debts[uid] = {
                    "overdue": [],
                    "today": [],
                    "urgent": [],
                    "soon": [],
                    "future": [],
                }
            if days < 0:
                user_debts[uid]["overdue"].append(r)
            elif days == 0:
                user_debts[uid]["today"].append(r)
            elif days <= 3:
                user_debts[uid]["urgent"].append(r)
            elif days <= 14:
                user_debts[uid]["soon"].append(r)
            else:
                user_debts[uid]["future"].append(r)

        logger.info(f"💸 Qarz eslatmasi: {len(user_debts)} foydalanuvchiga yuboriladi")

        sent = 0
        failed = 0
        for uid, debts in user_debts.items():
            premium = await is_user_premium(uid)
            if not premium:
                continue

            msg = "💸 <b>Qarz eslatmasi!</b>\n\n"

            if debts["overdue"]:
                msg += "⚠️ <b>KECHIKKAN!</b>\n"
                msg += "━━━━━━━━━━━━━━━━━━━━\n"
                for d in debts["overdue"]:
                    days_late = abs(d["days_left"])
                    action = "qaytarishingiz" if d["direction"] == "took" else "olishingiz"
                    msg += (
                        f"⛔️ <b>{days_late} kun kechikdi!</b>\n"
                        f"👤 {d['person_name']} — {format_money(float(d['amount']))}\n"
                        f"   <i>{action} kerak edi: {d['due_date'].strftime('%d.%m.%Y')}</i>\n\n"
                    )

            if debts["today"]:
                msg += "🚨 <b>BUGUN qaytarish kerak!</b>\n"
                msg += "━━━━━━━━━━━━━━━━━━━━\n"
                for d in debts["today"]:
                    emoji = "🟢" if d["direction"] == "took" else "🔴"
                    direction = "Men olganman (qaytarishim kerak)" if d["direction"] == "took" else "Men berganman (olishim kerak)"
                    msg += (
                        f"{emoji} <b>{d['person_name']}</b> — {format_money(float(d['amount']))}\n"
                        f"   <i>{direction}</i>\n\n"
                    )

            if debts["urgent"]:
                msg += "🟠 <b>Tayyorlaning:</b>\n"
                msg += "━━━━━━━━━━━━━━━━━━━━\n"
                for d in debts["urgent"]:
                    action = "qaytarishingiz" if d["direction"] == "took" else "olishingiz"
                    msg += (
                        f"📅 <b>{d['days_left']} kun</b> qoldi — {d['due_date'].strftime('%d.%m.%Y')}\n"
                        f"👤 {d['person_name']} — {format_money(float(d['amount']))}\n"
                        f"   <i>{action}</i>\n\n"
                    )

            if debts["soon"]:
                msg += "🟡 <b>Yaqin kunlarda:</b>\n"
                msg += "━━━━━━━━━━━━━━━━━━━━\n"
                for d in debts["soon"]:
                    action = "qaytarishingiz" if d["direction"] == "took" else "olishingiz"
                    msg += (
                        f"📅 <b>{d['days_left']} kun</b> qoldi — {d['due_date'].strftime('%d.%m.%Y')}\n"
                        f"👤 {d['person_name']} — {format_money(float(d['amount']))}\n"
                        f"   <i>{action}</i>\n\n"
                    )

            if debts["future"]:
                msg += "🔵 <b>1 oydan keyin:</b>\n"
                msg += "━━━━━━━━━━━━━━━━━━━━\n"
                for d in debts["future"]:
                    action = "qaytarishingiz" if d["direction"] == "took" else "olishingiz"
                    msg += (
                        f"📅 30 kun qoldi — {d['due_date'].strftime('%d.%m.%Y')}\n"
                        f"👤 {d['person_name']} — {format_money(float(d['amount']))}\n"
                        f"   <i>{action} kerak</i>\n\n"
                    )

            msg += "Qaytarilgan bo'lsa, pastdan belgilang — qaysi hisobga yozishni so'rayman 👇"

            # Muddati o'tgan / bugungi / yaqin qarzlar uchun to'g'ridan-to'g'ri
            # "qaytarildi" tugmasi -> mark_paid_ -> qaysi hisobga tushdi so'rovi
            pay_buttons = []
            for d in (debts["overdue"] + debts["today"] + debts["urgent"])[:6]:
                label = (f"✅ {d['person_name']} qaytardi" if d["direction"] == "gave"
                         else f"✅ {d['person_name']}ga qaytardim")
                pay_buttons.append([InlineKeyboardButton(label[:60], callback_data=f"mark_paid_{d['id']}")])
            markup = InlineKeyboardMarkup(pay_buttons + [
                [InlineKeyboardButton("💸 Qarzlar", callback_data="debts")],
                [InlineKeyboardButton("🏠 Bosh menyu", callback_data="back_main")],
            ])

            try:
                await bot.send_message(
                    chat_id=uid, text=msg,
                    parse_mode="HTML", reply_markup=markup
                )
                sent += 1
            except Exception as e:
                failed += 1
                logger.warning(f"⚠️ Qarz eslatmasi yuborilmadi {uid}: {e}")

            await asyncio.sleep(0.1)

        logger.info(f"✅ Qarz eslatmalari: {sent} yuborildi | ❌ {failed} xato")

    except Exception as e:
        logger.error(f"❌ Qarz eslatmasi funksiyasida xato: {e}")


REMINDER_MISS_LIMIT = 5

NOTIF_TYPE_REMINDER = "no_transaction_reminder"
NOTIF_TYPE_DIGEST   = "daily_digest"
NOTIF_TYPE_PAUSED   = "reminders_paused"

# ~20 xabar/soniyadan oshmaslik uchun ommaviy yuborishda urinishlar orasidagi
# minimal interval (0.05s = 20/s).
_BROADCAST_MIN_INTERVAL = 0.05

async def _log_notification(user_id: int, notif_type: str, blocked: bool):
    """notification_log — 2 haftadan keyin bloklanish darajasini
    (blocked=TRUE ulushi) o'lchash uchun. Har bir yuborish URINISHI
    (muvaffaqiyatli yoki yo'q) bitta qator — 429 qayta urinishlar
    bundan mustasno (ular muvaffaqiyatli urinishga birlashtiriladi)."""
    async with db_pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO notification_log (user_id, type, blocked) VALUES ($1, $2, $3)",
            user_id, notif_type, blocked,
        )

async def _send_logged_message(bot, user_id: int, notif_type: str, **send_kwargs) -> bool:
    """bot.send_message'ni xatolarni to'g'ri tasniflab yuboradi va
    notification_log'ga yozadi:
      - RetryAfter (429) — retry_after soniya kutib QAYTA yuboriladi;
        bu urinish muvaffaqiyatsiz deb HISOBLANMAYDI (statistika
        buzilmasligi uchun) — faqat yakuniy natija yoziladi.
      - Forbidden (403) yoki "chat not found" (BadRequest) — blocked=TRUE.
      - Boshqa har qanday xato — blocked=FALSE, lekin baribir urinish
        sifatida qayd etiladi.
    Qaytaradi: True — muvaffaqiyatli yuborildi, False — yuborilmadi."""
    while True:
        try:
            await bot.send_message(chat_id=user_id, **send_kwargs)
            await _log_notification(user_id, notif_type, blocked=False)
            return True
        except RetryAfter as e:
            await asyncio.sleep(e.retry_after)
            continue
        except Forbidden:
            await _log_notification(user_id, notif_type, blocked=True)
            return False
        except BadRequest as e:
            blocked = "chat not found" in str(e).lower()
            await _log_notification(user_id, notif_type, blocked=blocked)
            return False
        except Exception as e:
            logger.warning(f"⚠️ Xabar yuborilmadi {user_id} ({notif_type}): {e}")
            await _log_notification(user_id, notif_type, blocked=False)
            return False

async def _build_daily_digest_message(user_id: int, name: str, registered_at) -> str:
    """"Kunlik yakun" xabari — faqat MAVJUD MCP tool funksiyalaridan
    (get_spending_overview, list_balances) yig'iladi, alohida SQL
    yozilmaydi — aks holda bot va MCP turli raqam aytishi mumkin edi
    (get_summary/get_spending_overview mos kelmasligi bilan bir xil
    sinf xato). Kunlik jamlar (_mcp_expense_daily_sums) esa
    _mcp_stats_where orqali — statistikaning qolgan qismi bilan bir xil
    filtr."""
    tz = pytz.timezone("Asia/Tashkent")
    today = datetime.now(tz).date()
    window_start = today - timedelta(days=7)
    window_end   = today - timedelta(days=1)

    today_overview = await _mcp_get_spending_overview(user_id, {
        "from_date": today.isoformat(), "to_date": today.isoformat(), "side": "expense",
    })
    today_total = today_overview.get("total", 0.0)
    categories  = today_overview.get("categories", [])

    lines = [
        f"🌙 <b>Assalomu alaykum, {html.escape(name)}!</b>",
        "",
        f"📊 <b>Kunlik yakun — {today.strftime('%d.%m.%Y')}</b>",
        "━━━━━━━━━━━━━━━━━━━━",
        f"📤 Bugun xarajat: <b>{_card_money(today_total)}</b>",
    ]

    if categories:
        top, rest = categories[:3], categories[3:]
        for c in top:
            lines.append(f"   {html.escape(c['category'])} — {_card_money(c['amount'])} ({round(c['pct'])}%)")
        if rest:
            rest_amount = sum(c["amount"] for c in rest)
            rest_pct = round(rest_amount / today_total * 100) if today_total else 0
            lines.append(f"   📦 Boshqalar — {_card_money(rest_amount)} ({rest_pct}%)")

    # Taqqoslash qatori — FAQAT uchala shart bajarilsa:
    # (1) ro'yxatdan o'tganiga >=7 kun, (2) bazaviy davr jami xarajati >0,
    # (3) bazaviy 7 kunning kamida 4 tasida xarajat yozuvi bor. Aks holda
    # qator butunlay tushib qoladi (noto'g'ri foizdan ko'ra yo'qligi yaxshi).
    history_ok = registered_at is not None and (today - registered_at.date()) >= timedelta(days=7)
    if history_ok:
        daily_sums = await _mcp_expense_daily_sums(user_id, window_start, window_end)
        if len(daily_sums) >= 4 and sum(daily_sums.values()) > 0:
            typical = statistics.median(daily_sums.values())
            if typical > 0:
                diff_pct = (today_total - typical) / typical * 100
                lines.append("")
                lines.append(f"📈 Odatiy kunlik sarf: <b>{_card_money(typical)}</b>")
                if abs(diff_pct) <= 15:
                    lines.append("   (odatdagidek sarfladingiz)")
                elif diff_pct > 0:
                    lines.append(f"   (bugun odatdagidan {round(diff_pct)}% ko'p)")
                else:
                    lines.append(f"   (bugun odatdagidan {round(abs(diff_pct))}% kam)")

    balances = await _mcp_list_balances(user_id, {})
    items = balances.get("items", [])
    lines.append("━━━━━━━━━━━━━━━━━━━━")
    lines.append("💳 <b>Balanslaringiz:</b>")
    shown = items[:3]
    for b in shown:
        lines.append(f"   {html.escape(b['name'])} — {_card_money(b['amount'])}")
    if len(items) > 3:
        lines.append(f"   va yana {len(items) - 3} ta hisob")
        lines.append(f"   Jami (barcha hisoblar): <b>{_card_money(balances['summaries']['total_amount'])}</b>")
    else:
        lines.append(f"   Jami: <b>{_card_money(sum(b['amount'] for b in shown))}</b>")
    lines.append("━━━━━━━━━━━━━━━━━━━━")

    return "\n".join(lines)

async def send_daily_reminders(bot, force=False):
    """Har soat boshida ishga tushadi (scheduler), lekin har bir foydalanuvchiga
    faqat O'ZI TANLAGAN soatda (users.reminder_hour) yuboradi. Ikki tarmoq:
      - Bugun tranzaksiya YO'Q — "hozirgi" eslatma matni (o'zgarishsiz).
      - Bugun tranzaksiya BOR — "kunlik yakun" (daily digest).
    "✅ Bugun xarajat bo'lmadi" tugmasi bilan (tranzaksiyasiz) yopilgan kun —
    ikkalasi ham yuborilmaydi (avvalgidek). Ketma-ket 5 marta javobsiz
    qolsa — avtomatik o'chiriladi.

    force=True — admin test uchun (/testreminder, admin_send_reminder):
    soat mosligini tekshirmasdan, bugun (tranzaksiyasiz) yopilmagan barcha
    foydalanuvchilarga darhol yuboradi (o'chirilgan reminder_hour'ga
    qaramasdan)."""
    try:
        tz = pytz.timezone("Asia/Tashkent")
        current_hour = datetime.now(tz).hour

        hour_filter = "" if force else "AND u.reminder_hour = $1"
        query_sql = f"""
            SELECT u.telegram_id, u.name, u.reminder_miss_streak, u.registered_at
            FROM users u
            LEFT JOIN user_streaks s ON s.telegram_id = u.telegram_id
            WHERE (
                s.last_closed_date IS NULL
                OR s.last_closed_date != (NOW() AT TIME ZONE 'Asia/Tashkent')::date
                OR EXISTS (
                    SELECT 1 FROM transactions t
                    WHERE t.telegram_id = u.telegram_id
                      AND t.is_deleted = FALSE
                      AND DATE({_tz_col('t.date')}) = (NOW() AT TIME ZONE 'Asia/Tashkent')::date
                )
            )
              {hour_filter}
        """
        async with db_pool.acquire() as conn:
            rows = await conn.fetch(query_sql) if force else await conn.fetch(query_sql, current_hour)

        if not rows:
            return
        logger.info(f"📬 Eslatma soati {current_hour}:00 (force={force}) — {len(rows)} foydalanuvchi")

        sent = 0
        digests = 0
        paused = 0
        failed = 0
        for row in rows:
            user_id = row["telegram_id"]
            name = row["name"] or "Do'stim"

            premium = await is_user_premium(user_id)
            if not premium:
                continue

            # Ketma-ket 5 marta javobsiz qolgan bo'lsa — eslatmani o'chirib,
            # bitta xabar yuboramiz (spam qilib, keyin ham yubormaymiz)
            if row["reminder_miss_streak"] >= REMINDER_MISS_LIMIT:
                async with db_pool.acquire() as conn:
                    await conn.execute(
                        "UPDATE users SET reminder_hour = NULL, reminder_miss_streak = 0 "
                        "WHERE telegram_id = $1", user_id)
                ok = await _send_logged_message(
                    bot, user_id, NOTIF_TYPE_PAUSED,
                    text=(
                        "🔕 <b>Eslatmalar to'xtatildi.</b>\n\n"
                        f"{REMINDER_MISS_LIMIT} kun ketma-ket javobsiz qoldi. "
                        "Qayta yoqish: ⚙️ Sozlamalar → ⏰ Eslatma vaqti"
                    ),
                    parse_mode="HTML",
                )
                if ok:
                    paused += 1
                else:
                    failed += 1
                await asyncio.sleep(_BROADCAST_MIN_INTERVAL)
                continue

            today_txns = await get_today_transactions(user_id)

            if today_txns:
                # ---------- KUNLIK YAKUN (bugun tranzaksiya BOR) ----------
                text = await _build_daily_digest_message(user_id, name, row["registered_at"])
                markup = InlineKeyboardMarkup([
                    [InlineKeyboardButton("📊 Statistika", callback_data="stats")],
                ])
                ok = await _send_logged_message(
                    bot, user_id, NOTIF_TYPE_DIGEST,
                    text=text, parse_mode="HTML", reply_markup=markup,
                )
                if ok:
                    digests += 1
                else:
                    failed += 1
                await asyncio.sleep(_BROADCAST_MIN_INTERVAL)
                continue

            # ---------- ESLATMA (bugun tranzaksiya YO'Q) — o'zgarishsiz ----------
            async with db_pool.acquire() as conn:
                week_row = await conn.fetchrow(f"""
                    SELECT
                        COALESCE(SUM(CASE WHEN type='income' THEN amount END), 0) AS income,
                        COALESCE(SUM(CASE WHEN type='expense' THEN amount END), 0) AS expense
                    FROM transactions
                    WHERE telegram_id = $1
                      AND {_tz_col('date')} >= DATE_TRUNC('week', NOW() AT TIME ZONE 'Asia/Tashkent')
                """, user_id)

            income = float(week_row["income"])
            expense = float(week_row["expense"])
            balance = income - expense

            msg = (
                f"🌙 <b>Assalomu alaykum, {name}!</b>\n\n"
                f"Bugun hali xarajat yoki daromad kiritmadingiz 📝\n\n"
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"📊 <b>Bu hafta:</b>\n"
                f"📥 Daromad: <b>{format_money(income)}</b>\n"
                f"📤 Xarajat: <b>{format_money(expense)}</b>\n"
                f"💵 Balans: <b>{format_money(balance)}</b>\n"
                f"━━━━━━━━━━━━━━━━━━━━\n\n"
                f"Hoziroq qo'shishni unutmang! 👇"
            )

            markup = InlineKeyboardMarkup([
                [InlineKeyboardButton("➕ Daromad", callback_data="add_income"),
                 InlineKeyboardButton("➖ Xarajat", callback_data="add_expense")],
                [InlineKeyboardButton("✅ Bugun xarajat bo'lmadi", callback_data="no_expense_today")],
                [InlineKeyboardButton("📊 Statistika", callback_data="stats")],
            ])

            ok = await _send_logged_message(
                bot, user_id, NOTIF_TYPE_REMINDER,
                text=msg, parse_mode="HTML", reply_markup=markup,
            )
            if ok:
                async with db_pool.acquire() as conn:
                    await conn.execute(
                        "UPDATE users SET reminder_miss_streak = reminder_miss_streak + 1 "
                        "WHERE telegram_id = $1", user_id)
                sent += 1
            else:
                failed += 1

            await asyncio.sleep(_BROADCAST_MIN_INTERVAL)

        logger.info(
            f"✅ Eslatmalar: {sent} ta | 📊 Kunlik yakun: {digests} ta | "
            f"🔕 Pauza: {paused} ta | ❌ Xato: {failed} ta"
        )

    except Exception as e:
        logger.error(f"❌ Eslatma funksiyasida xato: {e}")

# ===================== SMART OGOHLANTIRISHLAR (BOSQICH 6) =====================

SMART_ALERT_PCT_THRESHOLD = 40.0
SMART_ALERT_ABS_THRESHOLD = 50000.0
SMART_ALERT_MAX_PER_WEEK = 2
SMART_ALERT_MAX_PER_CATEGORY_PER_MONTH = 1

async def send_smart_alerts(bot):
    """Kuniga bir marta (12:00-20:00 oralig'idagi belgilangan soatda) ishga
    tushadi — kategoriya xarajati keskin oshgan premium foydalanuvchilarga
    ogohlantirish yuboradi. Faqat >=3 oylik tarixi bo'lganlar uchun,
    chastota chegaralari bilan (haftasiga <=2, kategoriya boyicha oyiga <=1)."""
    try:
        async with db_pool.acquire() as conn:
            users = await conn.fetch("SELECT telegram_id FROM users")

        tz = pytz.timezone("Asia/Tashkent")
        today = datetime.now(tz).date()
        days_in_month = cal_module.monthrange(today.year, today.month)[1]
        days_left_in_month = days_in_month - today.day

        sent_total = 0
        for u in users:
            user_id = u["telegram_id"]

            premium = await is_user_premium(user_id)
            if not premium:
                continue

            available_months = await get_available_months(user_id)
            if len(available_months) < 3:
                continue

            async with db_pool.acquire() as conn:
                week_count = await conn.fetchval("""
                    SELECT COUNT(*) FROM smart_alerts_log
                    WHERE telegram_id = $1 AND sent_at >= NOW() - INTERVAL '7 days'
                """, user_id)
            remaining_this_week = SMART_ALERT_MAX_PER_WEEK - week_count
            if remaining_this_week <= 0:
                continue

            cur_txns = await get_month_transactions(user_id)
            cur_totals = _health_category_totals(cur_txns)
            if not cur_totals:
                continue

            prev_expenses_by_cat = {}
            y, m = today.year, today.month
            for _ in range(3):
                m -= 1
                if m == 0:
                    m = 12
                    y -= 1
                ptxns = await get_transactions_by_month(user_id, y, m)
                for cat, amt in _health_category_totals(ptxns).items():
                    prev_expenses_by_cat.setdefault(cat, []).append(amt)

            candidates = []
            for cat, cur_amt in cur_totals.items():
                valid_hist = [h for h in prev_expenses_by_cat.get(cat, []) if h > 0]
                if not valid_hist:
                    continue
                median_hist = statistics.median(valid_hist)
                if median_hist <= 0:
                    continue
                pct_change = (cur_amt - median_hist) / median_hist * 100
                abs_diff = cur_amt - median_hist
                if pct_change >= SMART_ALERT_PCT_THRESHOLD and abs_diff >= SMART_ALERT_ABS_THRESHOLD:
                    candidates.append((cat, cur_amt, median_hist, pct_change))

            if not candidates:
                continue
            candidates.sort(key=lambda c: -c[3])

            for cat, cur_amt, median_hist, pct_change in candidates:
                if remaining_this_week <= 0:
                    break
                async with db_pool.acquire() as conn:
                    month_count = await conn.fetchval(f"""
                        SELECT COUNT(*) FROM smart_alerts_log
                        WHERE telegram_id = $1 AND category = $2
                          AND {_tz_col('sent_at')} >= DATE_TRUNC('month', NOW() AT TIME ZONE 'Asia/Tashkent')
                    """, user_id, cat)
                if month_count >= SMART_ALERT_MAX_PER_CATEGORY_PER_MONTH:
                    continue

                msg = (
                    f"⚠️ <b>Diqqat</b>\n\n"
                    f"{cat} xarajatlari bu oyda {format_money(cur_amt)}.\n"
                    f"Odatdagi darajangiz: ~{format_money(median_hist)} ({pct_change:+.0f}%)\n\n"
                    f"Oy tugashiga {days_left_in_month} kun qoldi."
                )
                try:
                    await bot.send_message(chat_id=user_id, text=msg, parse_mode="HTML")
                    async with db_pool.acquire() as conn:
                        await conn.execute(
                            "INSERT INTO smart_alerts_log (telegram_id, category) VALUES ($1, $2)",
                            user_id, cat)
                    remaining_this_week -= 1
                    sent_total += 1
                except Exception as e:
                    logger.warning(f"⚠️ Smart alert yuborilmadi {user_id}: {e}")
                await asyncio.sleep(0.1)

        logger.info(f"⚠️ Smart ogohlantirishlar yuborildi: {sent_total} ta")

    except Exception as e:
        logger.error(f"❌ Smart alerts funksiyasida xato: {e}")

# ===================== MCP SERVER =====================

MCP_MANIFEST = {
    "schema_version": "v1",
    "name": "Oson Byudjet",
    "description": "Personal budget management — transactions, summary, debts",
    "tools": [
        {
            "name": "get_transactions",
            "description": "Get transactions for the current month or a custom date range",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "start_date": {"type": "string", "format": "date", "description": "YYYY-MM-DD"},
                    "end_date":   {"type": "string", "format": "date", "description": "YYYY-MM-DD"},
                },
            },
        },
        {
            "name": "add_transaction",
            "description": "Add a new income or expense transaction",
            "inputSchema": {
                "type": "object",
                "required": ["type", "amount", "category"],
                "properties": {
                    "type":     {"type": "string", "enum": ["income", "expense"]},
                    "amount":   {"type": "number", "description": "Positive amount in UZS"},
                    "category": {"type": "string", "description": "Category name"},
                    "note":     {"type": "string", "description": "Optional note"},
                },
            },
        },
        {
            "name": "get_summary",
            "description": "Get financial summary for the current month (income, expenses, balance, categories)",
            "inputSchema": {"type": "object", "properties": {}},
        },
        {
            "name": "get_debts",
            "description": "Get list of active (unpaid) debts",
            "inputSchema": {"type": "object", "properties": {}},
        },
    ],
}


async def _mcp_get_transactions(user_id: int, params: dict) -> dict:
    start_raw = params.get("start_date")
    end_raw   = params.get("end_date")
    if start_raw and end_raw:
        try:
            txns = await get_transactions_by_date_range(
                user_id,
                date.fromisoformat(start_raw),
                date.fromisoformat(end_raw),
            )
        except ValueError:
            return {"error": "Invalid date format. Use YYYY-MM-DD"}
    else:
        txns = await get_month_transactions(user_id)

    return {
        "transactions": [
            {
                "id":       t["id"],
                "type":     t["type"],
                "amount":   float(t["amount"]),
                "category": t.get("category", ""),
                "note":     t.get("note", ""),
                "date":     t["date"].isoformat() if hasattr(t["date"], "isoformat") else str(t["date"]),
            }
            for t in txns
        ],
        "count": len(txns),
    }


async def _mcp_resolve_category(user_id: int, category_id, category_text: "str | None"):
    """add_transaction/update_transaction/replace_transaction uchun umumiy:
    category_id (tercih qilinadi) yoki eski category matn parametrini hal
    qiladi. Qaytaradi: (category_id, category_text_db_uchun, xato_dict|None)."""
    if category_id is not None:
        try:
            category_id = int(category_id)
        except (TypeError, ValueError):
            return None, "", {"error": "validation_error",
                              "message": "category_id butun son bo'lishi kerak.", "hint": ""}
        async with db_pool.acquire() as conn:
            cat = await conn.fetchrow("""
                SELECT name, emoji FROM categories
                WHERE id = $1 AND (telegram_id IS NULL OR telegram_id = $2) AND is_hidden = FALSE
                  AND NOT EXISTS (SELECT 1 FROM hidden_categories h
                                  WHERE h.telegram_id = $2 AND h.category_id = categories.id)
            """, category_id, user_id)
        if not cat:
            return None, "", {
                "error": "not_found", "message": "category_id topilmadi.",
                "hint": "list_categories yoki get_used_categories orqali to'g'ri ID oling.",
            }
        text = f"{cat['emoji']} {cat['name']}".strip()
        return category_id, text, None
    # DEPRECATED: eski matn-based category — 1 oy backward-compat.
    return None, (category_text or "📦 Boshqa").strip(), None

async def _mcp_add_transaction(user_id: int, params: dict) -> dict:
    """add_transaction v2: category_id (tercih qilinadi) yoki eski
    deprecated category matn parametri, ixtiyoriy date/balance_id/qarz
    integratsiyasi bilan."""
    txn_type = params.get("type")
    if txn_type not in ("income", "expense"):
        return {"error": "validation_error",
                "message": "type 'income' yoki 'expense' bo'lishi kerak.", "hint": ""}
    try:
        amount = float(params.get("amount"))
    except (TypeError, ValueError):
        return {"error": "validation_error", "message": "amount son bo'lishi kerak.", "hint": ""}
    if amount <= 0:
        return {"error": "validation_error", "message": "amount musbat bo'lishi kerak.", "hint": ""}

    category_id, category_text, err = await _mcp_resolve_category(
        user_id, params.get("category_id"), params.get("category"))
    if err:
        return err

    note = params.get("comment") or params.get("note", "")

    tx_date = None
    date_raw = params.get("date")
    if date_raw:
        try:
            tx_date = _tashkent_datetime_for_date(date.fromisoformat(date_raw))
        except ValueError:
            return {"error": "validation_error",
                    "message": "date YYYY-MM-DD formatida bo'lishi kerak.", "hint": ""}

    bals = await get_balances(user_id)
    balance_id = params.get("balance_id")
    if balance_id is not None:
        try:
            balance_id = int(balance_id)
        except (TypeError, ValueError):
            return {"error": "validation_error", "message": "balance_id butun son bo'lishi kerak.", "hint": ""}
        if not any(b["id"] == balance_id for b in bals):
            return {"error": "not_found", "message": "balance_id topilmadi.",
                    "hint": "Bot /balanslar menyusidan to'g'ri ID oling."}
    else:
        balance_id = bals[0]["id"] if bals else None

    tx_id = await add_transaction(user_id, txn_type, amount, category_text, note,
                                   balance_id, date=tx_date, category_id=category_id)
    # Bot native yo'llari (masalan _save_transaction, ovoz/matn orqali ko'p
    # tranzaksiya) tranzaksiya qo'shilgach doim close_streak_day()ni
    # chaqiradi — bu MCP orqali yozilganda ham bir xil bo'lishi kerak,
    # aks holda reminder_miss_streak MCP-only foydalanuvchilar uchun hech
    # qachon nolga tushmaydi va ular bekorga "yozuv kiritmadingiz" degan
    # kunlik eslatma oladi.
    await close_streak_day(user_id)

    debt_created = False
    if params.get("is_debt") and params.get("debt_name"):
        deadline = None
        if params.get("deadline"):
            try:
                deadline = date.fromisoformat(params["deadline"])
            except ValueError:
                deadline = None
        direction = "gave" if txn_type == "expense" else "took"
        await add_debt(user_id, params["debt_name"], amount, direction, deadline)
        debt_created = True

    return {
        "success": True, "transaction_id": tx_id,
        "category_id": category_id, "debt_created": debt_created,
    }

def _mcp_tx_out(tx) -> dict:
    return {
        "id":          tx["id"],
        "type":        tx["type"],
        "amount":      float(tx["amount"]),
        "category":    tx.get("category", ""),
        "category_id": tx.get("category_id"),
        "note":        tx.get("note", ""),
        "balance_id":  tx.get("balance_id"),
        "date":        tx["date"].isoformat() if hasattr(tx["date"], "isoformat") else str(tx["date"]),
    }

async def _mcp_get_transaction(user_id: int, params: dict) -> dict:
    tx_id = params.get("id")
    if tx_id is None:
        return {"error": "validation_error", "message": "id majburiy.", "hint": ""}
    try:
        tx_id = int(tx_id)
    except (TypeError, ValueError):
        return {"error": "validation_error", "message": "id butun son bo'lishi kerak.", "hint": ""}

    tx = await get_transaction(user_id, tx_id)
    if not tx:
        return {"error": "not_found", "message": "Tranzaksiya topilmadi.",
                "hint": "list_transactions yoki get_reports orqali to'g'ri id oling."}
    return _mcp_tx_out(tx)

async def _mcp_update_transaction(user_id: int, params: dict) -> dict:
    tx_id = params.get("id")
    if tx_id is None:
        return {"error": "validation_error", "message": "id majburiy.", "hint": ""}
    try:
        tx_id = int(tx_id)
    except (TypeError, ValueError):
        return {"error": "validation_error", "message": "id butun son bo'lishi kerak.", "hint": ""}

    new_amount = params.get("amount")
    if new_amount is not None:
        try:
            new_amount = float(new_amount)
        except (TypeError, ValueError):
            return {"error": "validation_error", "message": "amount son bo'lishi kerak.", "hint": ""}
        if new_amount <= 0:
            return {"error": "validation_error", "message": "amount musbat bo'lishi kerak.", "hint": ""}

    new_type = params.get("type")
    if new_type is not None and new_type not in ("income", "expense"):
        return {"error": "validation_error", "message": "type 'income' yoki 'expense' bo'lishi kerak.", "hint": ""}

    new_category_id = None
    if params.get("category_id") is not None:
        new_category_id, _, err = await _mcp_resolve_category(user_id, params.get("category_id"), None)
        if err:
            return err

    new_date = None
    if params.get("date"):
        try:
            new_date = _tashkent_datetime_for_date(date.fromisoformat(params["date"]))
        except ValueError:
            return {"error": "validation_error",
                    "message": "date YYYY-MM-DD formatida bo'lishi kerak.", "hint": ""}

    ok = await update_transaction(
        user_id, tx_id,
        new_amount=new_amount, new_type=new_type,
        new_category_id=new_category_id,
        new_note=params.get("comment") if params.get("comment") is not None else params.get("note"),
        new_date=new_date,
    )
    if not ok:
        return {"error": "not_found", "message": "Tranzaksiya topilmadi.", "hint": ""}

    tx = await get_transaction(user_id, tx_id)
    return _mcp_tx_out(tx)

async def _mcp_delete_transaction(user_id: int, params: dict) -> dict:
    """⚠️ Foydalanuvchidan tasdiq so'ramasdan chaqirmang (tool description'ga
    qarang). Soft-delete — yozuv fizik o'chirilmaydi (is_deleted=TRUE),
    balans effekti qaytariladi."""
    tx_id = params.get("id")
    if tx_id is None:
        return {"error": "validation_error", "message": "id majburiy.", "hint": ""}
    try:
        tx_id = int(tx_id)
    except (TypeError, ValueError):
        return {"error": "validation_error", "message": "id butun son bo'lishi kerak.", "hint": ""}

    ok = await soft_delete_transaction(user_id, tx_id)
    if not ok:
        return {"error": "not_found", "message": "Tranzaksiya topilmadi.", "hint": ""}
    return {"success": True, "deleted_id": tx_id}

async def _mcp_replace_transaction(user_id: int, params: dict) -> dict:
    tx_id = params.get("id")
    if tx_id is None:
        return {"error": "validation_error", "message": "id majburiy.", "hint": ""}
    try:
        tx_id = int(tx_id)
    except (TypeError, ValueError):
        return {"error": "validation_error", "message": "id butun son bo'lishi kerak.", "hint": ""}

    txn_type = params.get("type")
    if txn_type not in ("income", "expense"):
        return {"error": "validation_error",
                "message": "type 'income' yoki 'expense' bo'lishi kerak.", "hint": ""}
    try:
        amount = float(params.get("amount"))
    except (TypeError, ValueError):
        return {"error": "validation_error", "message": "amount son bo'lishi kerak.", "hint": ""}
    if amount <= 0:
        return {"error": "validation_error", "message": "amount musbat bo'lishi kerak.", "hint": ""}

    category_id, category_text, err = await _mcp_resolve_category(
        user_id, params.get("category_id"), params.get("category"))
    if err:
        return err

    note = params.get("comment") or params.get("note", "")

    tx_date = None
    if params.get("date"):
        try:
            tx_date = _tashkent_datetime_for_date(date.fromisoformat(params["date"]))
        except ValueError:
            return {"error": "validation_error",
                    "message": "date YYYY-MM-DD formatida bo'lishi kerak.", "hint": ""}

    bals = await get_balances(user_id)
    balance_id = params.get("balance_id")
    if balance_id is not None:
        try:
            balance_id = int(balance_id)
        except (TypeError, ValueError):
            return {"error": "validation_error", "message": "balance_id butun son bo'lishi kerak.", "hint": ""}
        if not any(b["id"] == balance_id for b in bals):
            return {"error": "not_found", "message": "balance_id topilmadi.", "hint": ""}
    else:
        balance_id = bals[0]["id"] if bals else None

    new_id = await replace_transaction(
        user_id, tx_id, txn_type, amount, category_text, category_id, note, balance_id, tx_date)
    if new_id is None:
        return {"error": "not_found", "message": "Almashtiriladigan tranzaksiya topilmadi.", "hint": ""}

    tx = await get_transaction(user_id, new_id)
    return _mcp_tx_out(tx)

async def _mcp_list_transactions(user_id: int, params: dict) -> dict:
    limit = min(200, max(1, int(params.get("limit") or 20)))
    async with db_pool.acquire() as conn:
        rows = await conn.fetch("""
            SELECT id, type, amount, category, category_id, note, balance_id, date
            FROM transactions
            WHERE telegram_id = $1 AND is_deleted = FALSE
            ORDER BY date DESC
            LIMIT $2
        """, user_id, limit)

    grouped: dict = {}
    order: list = []
    total_income = total_expense = 0.0
    for r in rows:
        tz_date = r["date"].astimezone(pytz.timezone("Asia/Tashkent")).date().isoformat()
        if tz_date not in grouped:
            grouped[tz_date] = []
            order.append(tz_date)
        grouped[tz_date].append(_mcp_tx_out(r))
        if r["type"] == "income":
            total_income += float(r["amount"])
        else:
            total_expense += float(r["amount"])

    return {
        "items": [{"date": d, "transactions": grouped[d]} for d in order],
        "summaries": {"income": total_income, "expense": total_expense, "count": len(rows)},
        "meta": {"page": 1, "limit": limit, "hasMore": len(rows) >= limit},
    }

async def _mcp_get_reports(user_id: int, params: dict) -> dict:
    where = "WHERE telegram_id = $1 AND is_deleted = FALSE"
    args: list = [user_id]

    if params.get("from_date"):
        try:
            where += f" AND DATE({_tz_col('date')}) >= ${len(args) + 1}"
            args.append(date.fromisoformat(params["from_date"]))
        except ValueError:
            return {"error": "validation_error", "message": "from_date YYYY-MM-DD formatida bo'lishi kerak.", "hint": ""}
    if params.get("to_date"):
        try:
            where += f" AND DATE({_tz_col('date')}) <= ${len(args) + 1}"
            args.append(date.fromisoformat(params["to_date"]))
        except ValueError:
            return {"error": "validation_error", "message": "to_date YYYY-MM-DD formatida bo'lishi kerak.", "hint": ""}

    tx_type = params.get("type")
    if tx_type in ("income", "expense"):
        where += f" AND type = ${len(args) + 1}"
        args.append(tx_type)
    elif tx_type == "debt":
        # Qarzlar transactions jadvalida emas, alohida debts jadvalida
        # saqlanadi — bu yerda filtrlash mumkin emas, chalkash noto'g'ri
        # natija (masalan bo'sh ro'yxat) qaytarish o'rniga aniq xato beramiz.
        return {"error": "validation_error",
                "message": "type='debt' bu tool'da qo'llab-quvvatlanmaydi.",
                "hint": "Qarzlar uchun get_debts (yoki Bosqich 4'dagi get_debts_detail) chaqiring."}
    elif tx_type not in (None, "all"):
        return {"error": "validation_error",
                "message": "type 'income', 'expense' yoki 'all' bo'lishi kerak.", "hint": ""}

    category_ids = params.get("category_ids")
    if category_ids:
        try:
            category_ids = [int(c) for c in category_ids]
        except (TypeError, ValueError):
            return {"error": "validation_error", "message": "category_ids butun sonlar ro'yxati bo'lishi kerak.", "hint": ""}
        where += f" AND category_id = ANY(${len(args) + 1}::int[])"
        args.append(category_ids)

    search = (params.get("search") or "").strip()
    if search:
        where += f" AND LOWER(note) LIKE ${len(args) + 1}"
        args.append(f"%{search.lower()}%")

    page, limit, offset = _mcp_pagination(params)

    async with db_pool.acquire() as conn:
        total_row = await conn.fetchrow(f"""
            SELECT COUNT(*) AS cnt,
                   COALESCE(SUM(amount) FILTER (WHERE type = 'income'), 0) AS income,
                   COALESCE(SUM(amount) FILTER (WHERE type = 'expense'), 0) AS expense
            FROM transactions {where}
        """, *args)
        rows = await conn.fetch(f"""
            SELECT id, type, amount, category, category_id, note, balance_id, date
            FROM transactions {where}
            ORDER BY date DESC
            LIMIT ${len(args) + 1} OFFSET ${len(args) + 2}
        """, *args, limit, offset)

    items = [_mcp_tx_out(r) for r in rows]
    return {
        "items": items,
        "summaries": {
            "count": total_row["cnt"],
            "income": float(total_row["income"]),
            "expense": float(total_row["expense"]),
        },
        "meta": {"page": page, "limit": limit, "hasMore": offset + len(items) < total_row["cnt"]},
    }


# ===================== BOSQICH 3: STATISTIKA (SQL agregatsiya) =====================
# Barcha statistika tool'lari SQL GROUP BY bilan ishlaydi, Python'da xom
# tranzaksiya ro'yxatini tortib loop bilan emas (section 7 talabi).

# transactions.category_id bo'lsa categories jadvalidan nom/emoji olinadi,
# bo'lmasa (eski, hali migratsiya qilinmagan yozuvlar) transactions.category
# matn ustuni ishlatiladi — uchala statistika tool'ida bir xil SQL bo'lagi.
_MCP_CATEGORY_JOIN    = "LEFT JOIN categories c ON c.id = t.category_id"
_MCP_CATEGORY_SELECT  = "t.category_id, c.name AS cat_name, c.emoji AS cat_emoji, t.category AS legacy_category"
_MCP_CATEGORY_GROUPBY = "t.category_id, c.name, c.emoji, t.category"

def _mcp_category_display(row) -> str:
    if row["cat_name"]:
        return f"{row['cat_emoji']} {row['cat_name']}".strip()
    if row["legacy_category"]:
        return row["legacy_category"]
    # category_id ham, eski matn ustuni ham bo'sh — bu haqiqatan
    # kategoriyasiz yozuv, "📦 Boshqa" (haqiqiy kategoriya nomi) bilan
    # aralashtirmaslik uchun alohida ko'rsatiladi.
    return "❓ Aniqlanmagan"

def _mcp_pct_change(cur: float, prev: float) -> "float | None":
    if prev == 0:
        return None if cur == 0 else 100.0
    return round((cur - prev) / prev * 100, 1)

def _mcp_stats_where(user_id: int, from_d: date, to_d: date,
                      side: "str | None" = None,
                      category_ids: "list[int] | None" = None):
    """get_summary/get_spending_overview/get_category_stats/compare_periods/
    generate_pdf_report — BARCHASI shu bir xil filtrni ishlatadi. Totals va
    category breakdown har doim AYNAN shu WHERE'dan hisoblanadi, shuning
    uchun ular orasida jami hech qachon mos kelmay qolishi mumkin emas
    (category_id IS NULL yozuvlar ham "❓ Aniqlanmagan" sifatida hisobga
    kiradi — jamidan tushib qolmaydi)."""
    where = (f"WHERE t.telegram_id = $1 AND t.is_deleted = FALSE "
             f"AND DATE({_tz_col('t.date')}) >= $2 "
             f"AND DATE({_tz_col('t.date')}) <= $3")
    args: list = [user_id, from_d, to_d]
    if side is not None:
        where += f" AND t.type = ${len(args) + 1}"
        args.append(side)
    if category_ids:
        where += f" AND t.category_id = ANY(${len(args) + 1}::int[])"
        args.append(category_ids)
    return where, args

async def _mcp_totals(conn, where: str, args: list) -> dict:
    row = await conn.fetchrow(f"""
        SELECT COALESCE(SUM(t.amount) FILTER (WHERE t.type = 'income'), 0)  AS income,
               COALESCE(SUM(t.amount) FILTER (WHERE t.type = 'expense'), 0) AS expense
        FROM transactions t
        {where}
    """, *args)
    return {"income": float(row["income"]), "expense": float(row["expense"])}

async def _mcp_category_breakdown(conn, where: str, args: list):
    return await conn.fetch(f"""
        SELECT {_MCP_CATEGORY_SELECT}, SUM(t.amount) AS amt, COUNT(*) AS cnt
        FROM transactions t {_MCP_CATEGORY_JOIN}
        {where}
        GROUP BY {_MCP_CATEGORY_GROUPBY}
        ORDER BY amt DESC
    """, *args)

async def _mcp_expense_daily_sums(user_id: int, from_d: date, to_d: date) -> dict:
    """Berilgan davrdagi HAR BIR kun uchun xarajat jamini qaytaradi
    ({kun: jami}) — faqat yozuv BOR kunlar kiradi (yozuv yo'q kun
    natijada umuman ko'rinmaydi, 0 bilan to'ldirilmaydi). "Kunlik yakun"
    xabaridagi mediana va "tarix yetarlimi" (kamida 4/7 kun) tekshiruvi
    uchun. _mcp_stats_where — get_summary/get_spending_overview bilan
    BIR XIL where-builder — shuning uchun bu yerdagi kunlik jamlar ham
    boshqa statistika tool'lari bilan hech qachon mos kelmay qolmaydi."""
    where, args = _mcp_stats_where(user_id, from_d, to_d, side="expense")
    async with db_pool.acquire() as conn:
        rows = await conn.fetch(f"""
            SELECT DATE({_tz_col('t.date')}) AS day, SUM(t.amount) AS daily_total
            FROM transactions t
            {where}
            GROUP BY day
            ORDER BY day
        """, *args)
    return {r["day"]: float(r["daily_total"]) for r in rows}

async def _mcp_get_summary(user_id: int, params: dict) -> dict:
    """get_summary v2: from_date/to_date berilmasa joriy oy, + o'tgan
    (bir xil uzunlikdagi) davr bilan taqqoslash (%)."""
    tz = pytz.timezone("Asia/Tashkent")
    today = datetime.now(tz).date()

    from_raw, to_raw = params.get("from_date"), params.get("to_date")
    try:
        from_d = date.fromisoformat(from_raw) if from_raw else today.replace(day=1)
        to_d   = date.fromisoformat(to_raw) if to_raw else today
    except ValueError:
        return {"error": "validation_error",
                "message": "from_date/to_date YYYY-MM-DD formatida bo'lishi kerak.", "hint": ""}
    if from_d > to_d:
        return {"error": "validation_error", "message": "from_date to_date'dan katta bo'lishi mumkin emas.", "hint": ""}

    period_days = (to_d - from_d).days + 1
    prev_to   = from_d - timedelta(days=1)
    prev_from = prev_to - timedelta(days=period_days - 1)

    where_cur,  args_cur  = _mcp_stats_where(user_id, from_d, to_d)
    where_prev, args_prev = _mcp_stats_where(user_id, prev_from, prev_to)
    where_exp,  args_exp  = _mcp_stats_where(user_id, from_d, to_d, side="expense")

    async with db_pool.acquire() as conn:
        totals_cur  = await _mcp_totals(conn, where_cur, args_cur)
        totals_prev = await _mcp_totals(conn, where_prev, args_prev)
        # top_categories shu YAGONA SQL agregatsiyadan keladi (get_spending_overview
        # bilan bir xil helper) — expense jami va kategoriya yig'indisi hech qachon
        # mos kelmay qolmaydi (category_id IS NULL yozuvlar ham "❓ Aniqlanmagan"
        # sifatida shu yerda hisoblanadi, tushib qolmaydi).
        top_rows = (await _mcp_category_breakdown(conn, where_exp, args_exp))[:5]
        budget = await get_budget(user_id)

    income, expense = totals_cur["income"], totals_cur["expense"]
    prev_income, prev_expense = totals_prev["income"], totals_prev["expense"]

    return {
        "from_date": from_d.isoformat(), "to_date": to_d.isoformat(),
        "income": income, "expenses": expense, "balance": income - expense,
        "budget": budget,
        "vs_previous_period": {
            "from_date": prev_from.isoformat(), "to_date": prev_to.isoformat(),
            "income_change_pct":  _mcp_pct_change(income, prev_income),
            "expense_change_pct": _mcp_pct_change(expense, prev_expense),
        },
        "top_categories": [
            {
                "category_id": r["category_id"],
                "category":    _mcp_category_display(r),
                "amount":      float(r["amt"]),
                "pct":         round(float(r["amt"]) / expense * 100, 1) if expense else 0,
            }
            for r in top_rows
        ],
    }

async def _mcp_get_spending_overview(user_id: int, params: dict) -> dict:
    try:
        from_d = date.fromisoformat(params["from_date"])
        to_d   = date.fromisoformat(params["to_date"])
    except (KeyError, TypeError, ValueError):
        return {"error": "validation_error",
                "message": "from_date va to_date (YYYY-MM-DD) majburiy.", "hint": ""}
    side = params.get("side")
    if side not in ("income", "expense"):
        return {"error": "validation_error", "message": "side 'income' yoki 'expense' bo'lishi kerak.", "hint": ""}

    category_ids = params.get("category_ids")
    if category_ids:
        try:
            category_ids = [int(c) for c in category_ids]
        except (TypeError, ValueError):
            return {"error": "validation_error",
                    "message": "category_ids butun sonlar ro'yxati bo'lishi kerak.", "hint": ""}

    # get_summary bilan BIR XIL where-builder — total (totals query) va
    # categories (breakdown query) aynan shu bir predikatdan hisoblanadi,
    # shuning uchun ular orasida jami mos kelmay qolishi mumkin emas.
    where, args = _mcp_stats_where(user_id, from_d, to_d, side=side, category_ids=category_ids)

    async with db_pool.acquire() as conn:
        totals = await _mcp_totals(conn, where, args)
        rows = await _mcp_category_breakdown(conn, where, args)

    total = totals[side]
    return {
        "from_date": from_d.isoformat(), "to_date": to_d.isoformat(), "side": side,
        "total": total,
        "categories": [
            {
                "category_id": r["category_id"],
                "category":    _mcp_category_display(r),
                "amount":      float(r["amt"]),
                "count":       r["cnt"],
                "pct":         round(float(r["amt"]) / total * 100, 1) if total else 0,
            }
            for r in rows
        ],
    }

async def _mcp_get_category_stats(user_id: int, params: dict) -> dict:
    """Ona kategoriya → subkategoriya daraxti. Hozircha hech kim
    subkategoriya yaratmagan, shuning uchun 'children' odatda bo'sh —
    bu xato emas, faqat hali kimdir subkategoriya yaratmagan degani."""
    try:
        from_d = date.fromisoformat(params["from_date"])
        to_d   = date.fromisoformat(params["to_date"])
    except (KeyError, TypeError, ValueError):
        return {"error": "validation_error",
                "message": "from_date va to_date (YYYY-MM-DD) majburiy.", "hint": ""}
    side = params.get("side")
    if side not in ("income", "expense"):
        return {"error": "validation_error", "message": "side 'income' yoki 'expense' bo'lishi kerak.", "hint": ""}

    category_ids = params.get("category_ids")
    if category_ids:
        try:
            category_ids = [int(c) for c in category_ids]
        except (TypeError, ValueError):
            return {"error": "validation_error",
                    "message": "category_ids butun sonlar ro'yxati bo'lishi kerak.", "hint": ""}

    where, args = _mcp_stats_where(user_id, from_d, to_d, side=side, category_ids=category_ids)

    async with db_pool.acquire() as conn:
        rows = await _mcp_category_breakdown(conn, where, args)
        cat_rows = await conn.fetch(
            "SELECT id, name, emoji, parent_id FROM categories WHERE telegram_id IS NULL OR telegram_id = $1",
            user_id)

    cat_lookup = {r["id"]: r for r in cat_rows}
    total = sum(float(r["amt"]) for r in rows)

    roots: dict = {}
    for r in rows:
        amt = float(r["amt"])
        cid = r["category_id"]
        if cid is None or cid not in cat_lookup:
            key = ("legacy", _mcp_category_display(r))
            node = roots.setdefault(key, {"category_id": None, "category": key[1],
                                           "amount": 0.0, "children": []})
            node["amount"] += amt
            continue
        cat = cat_lookup[cid]
        chain = [cat]
        while chain[-1]["parent_id"] is not None and chain[-1]["parent_id"] in cat_lookup:
            chain.append(cat_lookup[chain[-1]["parent_id"]])
        root_cat = chain[-1]
        key = ("cat", root_cat["id"])
        display = f"{root_cat['emoji']} {root_cat['name']}".strip()
        node = roots.setdefault(key, {"category_id": root_cat["id"], "category": display,
                                       "amount": 0.0, "children": []})
        node["amount"] += amt
        if root_cat["id"] != cid:
            child_display = f"{cat['emoji']} {cat['name']}".strip()
            node["children"].append({
                "category_id": cid, "category": child_display, "amount": amt,
                "pct": round(amt / total * 100, 1) if total else 0,
            })

    items = [
        {
            "category_id": node["category_id"],
            "category":    node["category"],
            "amount":      node["amount"],
            "pct":         round(node["amount"] / total * 100, 1) if total else 0,
            "children":    sorted(node["children"], key=lambda c: -c["amount"]),
        }
        for node in roots.values()
    ]
    items.sort(key=lambda x: -x["amount"])

    return {
        "from_date": from_d.isoformat(), "to_date": to_d.isoformat(), "side": side,
        "total": total,
        "categories": items,
    }

async def _mcp_get_balance_timeseries(user_id: int, params: dict) -> dict:
    """Balans hech qachon davriy 'snapshot' sifatida saqlanmaydi — faqat
    joriy qoldiq bor. Shuning uchun tarixiy nuqtalar HOZIRGI balansdan
    ORQAGA hisoblanadi: balans(bucket) = hozirgi_balans - net(bucket dan
    hozirgacha bo'lgan barcha tranzaksiyalar)."""
    try:
        from_d = date.fromisoformat(params["from_date"])
        to_d   = date.fromisoformat(params["to_date"])
    except (KeyError, TypeError, ValueError):
        return {"error": "validation_error",
                "message": "from_date va to_date (YYYY-MM-DD) majburiy.", "hint": ""}
    granularity = params.get("granularity") or "day"
    if granularity not in ("day", "week", "month"):
        return {"error": "validation_error",
                "message": "granularity 'day', 'week' yoki 'month' bo'lishi kerak.", "hint": ""}
    trunc_unit = {"day": "day", "week": "week", "month": "month"}[granularity]  # whitelist — SQL injection yo'q

    bals = await get_balances(user_id)
    current_balance = sum(float(b["amount"]) for b in bals)

    async with db_pool.acquire() as conn:
        rows = await conn.fetch(f"""
            SELECT DATE_TRUNC('{trunc_unit}', {_tz_col('date')})::date AS bucket,
                   COALESCE(SUM(amount) FILTER (WHERE type = 'income'), 0)
                     - COALESCE(SUM(amount) FILTER (WHERE type = 'expense'), 0) AS net
            FROM transactions
            WHERE telegram_id = $1 AND is_deleted = FALSE
              AND DATE({_tz_col('date')}) >= $2
              AND DATE({_tz_col('date')}) <= $3
            GROUP BY bucket
            ORDER BY bucket ASC
        """, user_id, from_d, to_d)
        after_row = await conn.fetchrow(f"""
            SELECT COALESCE(SUM(amount) FILTER (WHERE type = 'income'), 0)
                     - COALESCE(SUM(amount) FILTER (WHERE type = 'expense'), 0) AS net
            FROM transactions
            WHERE telegram_id = $1 AND is_deleted = FALSE
              AND DATE({_tz_col('date')}) > $2
        """, user_id, to_d)

    net_by_bucket = {r["bucket"]: float(r["net"]) for r in rows}
    ordered_buckets = sorted(net_by_bucket.keys())

    running = current_balance - float(after_row["net"])
    balance_by_bucket = {}
    for b in reversed(ordered_buckets):
        balance_by_bucket[b] = running
        running -= net_by_bucket[b]

    return {
        "from_date": from_d.isoformat(), "to_date": to_d.isoformat(),
        "granularity": granularity,
        "current_total_balance": current_balance,
        "points": [
            {"date": b.isoformat(), "balance": balance_by_bucket[b], "net_change": net_by_bucket[b]}
            for b in ordered_buckets
        ],
    }

async def _mcp_compare_periods(user_id: int, params: dict) -> dict:
    try:
        a_from = date.fromisoformat(params["period_a_from"])
        a_to   = date.fromisoformat(params["period_a_to"])
        b_from = date.fromisoformat(params["period_b_from"])
        b_to   = date.fromisoformat(params["period_b_to"])
    except (KeyError, TypeError, ValueError):
        return {"error": "validation_error",
                "message": "period_a_from/period_a_to/period_b_from/period_b_to (YYYY-MM-DD) majburiy.",
                "hint": ""}
    side = params.get("side")
    if side not in ("income", "expense"):
        return {"error": "validation_error", "message": "side 'income' yoki 'expense' bo'lishi kerak.", "hint": ""}

    async def _by_category(conn, f, t):
        where, args = _mcp_stats_where(user_id, f, t, side=side)
        rows = await _mcp_category_breakdown(conn, where, args)
        out = {}
        for r in rows:
            key = r["category_id"] if r["category_id"] is not None else f"text:{r['legacy_category']}"
            out[key] = {"category": _mcp_category_display(r), "amount": float(r["amt"])}
        return out

    async with db_pool.acquire() as conn:
        a_data = await _by_category(conn, a_from, a_to)
        b_data = await _by_category(conn, b_from, b_to)

    comparisons = []
    for key in set(a_data) | set(b_data):
        a_amt = a_data.get(key, {}).get("amount", 0.0)
        b_amt = b_data.get(key, {}).get("amount", 0.0)
        name = (a_data.get(key) or b_data.get(key))["category"]
        comparisons.append({
            "category": name,
            "period_a_amount": a_amt,
            "period_b_amount": b_amt,
            "change_pct": _mcp_pct_change(b_amt, a_amt),
        })
    comparisons.sort(key=lambda c: -abs(c["period_b_amount"] - c["period_a_amount"]))

    total_a = sum(c["period_a_amount"] for c in comparisons)
    total_b = sum(c["period_b_amount"] for c in comparisons)

    return {
        "period_a": {"from_date": a_from.isoformat(), "to_date": a_to.isoformat(), "total": total_a},
        "period_b": {"from_date": b_from.isoformat(), "to_date": b_to.isoformat(), "total": total_b},
        "side": side,
        "total_change_pct": _mcp_pct_change(total_b, total_a),
        "categories": comparisons,
    }


async def _mcp_get_debts(user_id: int, params: dict) -> dict:
    debts = await get_debts(user_id)
    return {
        "debts": [
            {
                "id":          d["id"],
                "person_name": d["person_name"],
                "amount":      float(d["amount"]),
                "direction":   d["direction"],
                "due_date":    d["due_date"].isoformat() if d.get("due_date") else None,
                "note":        d.get("note", ""),
            }
            for d in debts
        ],
        "count": len(debts),
    }


# ===================== BOSQICH 4: QARZLAR =====================
# ⚠️ get_debts_summary va get_debts_detail QASDDAN ajratilgan (spec talabi):
# summary'da HECH QACHON odam ismi bo'yicha summa ko'rsatilmaydi — faqat
# umumiy jami. Aks holda AI umumiy summani bitta odamga bog'lab noto'g'ri
# javob berib qo'yishi mumkin (Hisobchi AI'dagi tanilgan xato).

_MCP_DEBT_DIRECTIONS = {"gave", "took"}

async def _mcp_get_debts_summary(user_id: int, params: dict) -> dict:
    async with db_pool.acquire() as conn:
        row = await conn.fetchrow("""
            SELECT
                COALESCE(SUM(amount) FILTER (WHERE direction = 'gave'), 0) AS gave_total,
                COUNT(DISTINCT person_name) FILTER (WHERE direction = 'gave') AS gave_people,
                COALESCE(SUM(amount) FILTER (WHERE direction = 'took'), 0) AS took_total,
                COUNT(DISTINCT person_name) FILTER (WHERE direction = 'took') AS took_people
            FROM debts
            WHERE telegram_id = $1 AND is_paid = FALSE
        """, user_id)
    return {
        # "gave" — men bergan, ular menga qaytarishi kerak (menga qarzdor)
        "gave": {"currency": "UZS", "total": float(row["gave_total"]), "people_count": row["gave_people"]},
        # "took" — men olgan, men qaytarishim kerak (men qarzdorman)
        "took": {"currency": "UZS", "total": float(row["took_total"]), "people_count": row["took_people"]},
    }

async def _mcp_get_debts_detail(user_id: int, params: dict) -> dict:
    page, limit, offset = _mcp_pagination(params)
    async with db_pool.acquire() as conn:
        people_rows = await conn.fetch("""
            SELECT person_name FROM debts
            WHERE telegram_id = $1 AND is_paid = FALSE
            GROUP BY person_name
            ORDER BY MIN(due_date) ASC NULLS LAST, person_name ASC
        """, user_id)
        total_people = len(people_rows)
        page_names = [r["person_name"] for r in people_rows[offset: offset + limit]]

        items = []
        if page_names:
            rows = await conn.fetch("""
                SELECT id, person_name, amount, direction, due_date, note, created_at
                FROM debts
                WHERE telegram_id = $1 AND is_paid = FALSE AND person_name = ANY($2::text[])
                ORDER BY person_name, created_at DESC
            """, user_id, page_names)
            grouped: dict = {}
            for r in rows:
                grouped.setdefault(r["person_name"], []).append({
                    "id": r["id"],
                    "amount": float(r["amount"]),
                    "direction": r["direction"],
                    "due_date": r["due_date"].isoformat() if r["due_date"] else None,
                    "note": r.get("note", ""),
                    "created_at": r["created_at"].isoformat() if r["created_at"] else None,
                })
            for name in page_names:
                debts = grouped.get(name, [])
                items.append({
                    "person_name": name,
                    "gave_total": sum(d["amount"] for d in debts if d["direction"] == "gave"),
                    "took_total": sum(d["amount"] for d in debts if d["direction"] == "took"),
                    "debts": debts,
                })

    return {
        "items": items,
        "summaries": {"count": total_people},
        "meta": {"page": page, "limit": limit, "hasMore": offset + len(items) < total_people},
    }

async def _mcp_add_debt(user_id: int, params: dict) -> dict:
    person_name = (params.get("person_name") or "").strip()
    if not person_name:
        return {"error": "validation_error", "message": "person_name majburiy.", "hint": ""}

    direction = params.get("direction")
    if direction not in _MCP_DEBT_DIRECTIONS:
        return {"error": "validation_error",
                "message": "direction 'gave' (men berdim) yoki 'took' (men oldim) bo'lishi kerak.", "hint": ""}
    try:
        amount = float(params.get("amount"))
    except (TypeError, ValueError):
        return {"error": "validation_error", "message": "amount son bo'lishi kerak.", "hint": ""}
    if amount <= 0:
        return {"error": "validation_error", "message": "amount musbat bo'lishi kerak.", "hint": ""}

    deadline = None
    if params.get("deadline"):
        try:
            deadline = date.fromisoformat(params["deadline"])
        except ValueError:
            return {"error": "validation_error", "message": "deadline YYYY-MM-DD formatida bo'lishi kerak.", "hint": ""}

    note = params.get("comment", "") or ""

    balance_id = None
    if params.get("sync_to_balance"):
        balance_id = params.get("balance_id")
        bals = await get_balances(user_id)
        if balance_id is not None:
            try:
                balance_id = int(balance_id)
            except (TypeError, ValueError):
                return {"error": "validation_error", "message": "balance_id butun son bo'lishi kerak.", "hint": ""}
            if not any(b["id"] == balance_id for b in bals):
                return {"error": "not_found", "message": "balance_id topilmadi.", "hint": ""}
        else:
            balance_id = bals[0]["id"] if bals else None

    await add_debt(user_id, person_name, amount, direction, deadline, note, balance_id)
    return {"success": True, "person_name": person_name, "amount": amount,
            "direction": direction, "synced_to_balance": balance_id is not None}

async def _mcp_return_debt(user_id: int, params: dict) -> dict:
    debt_id = params.get("id")
    if debt_id is None:
        return {"error": "validation_error", "message": "id majburiy.", "hint": ""}
    try:
        debt_id = int(debt_id)
    except (TypeError, ValueError):
        return {"error": "validation_error", "message": "id butun son bo'lishi kerak.", "hint": ""}

    return_balance_id = None
    if params.get("sync_to_balance"):
        async with db_pool.acquire() as conn:
            debt_row = await conn.fetchrow(
                "SELECT balance_id FROM debts WHERE id = $1 AND telegram_id = $2 AND is_paid = FALSE",
                debt_id, user_id)
        if debt_row and debt_row["balance_id"]:
            return_balance_id = debt_row["balance_id"]
        else:
            bals = await get_balances(user_id)
            return_balance_id = bals[0]["id"] if bals else None

    ok = await mark_debt_paid(user_id, debt_id, return_balance_id=return_balance_id)
    if not ok:
        return {"error": "not_found", "message": "Ochiq qarz topilmadi.", "hint": ""}

    if params.get("comment"):
        async with db_pool.acquire() as conn:
            await conn.execute(
                "UPDATE debts SET note = note || $1 WHERE id = $2 AND telegram_id = $3",
                f" | {params['comment']}", debt_id, user_id)

    return {"success": True, "debt_id": debt_id, "synced_to_balance": return_balance_id is not None}

async def _mcp_partial_return_debt(user_id: int, params: dict) -> dict:
    debt_id = params.get("id")
    if debt_id is None:
        return {"error": "validation_error", "message": "id majburiy.", "hint": ""}
    try:
        debt_id = int(debt_id)
    except (TypeError, ValueError):
        return {"error": "validation_error", "message": "id butun son bo'lishi kerak.", "hint": ""}
    try:
        amount = float(params.get("amount"))
    except (TypeError, ValueError):
        return {"error": "validation_error", "message": "amount son bo'lishi kerak.", "hint": ""}
    if amount <= 0:
        return {"error": "validation_error", "message": "amount musbat bo'lishi kerak.", "hint": ""}

    return_balance_id = None
    if params.get("sync_to_balance"):
        async with db_pool.acquire() as conn:
            debt_row = await conn.fetchrow(
                "SELECT balance_id FROM debts WHERE id = $1 AND telegram_id = $2 AND is_paid = FALSE",
                debt_id, user_id)
        if debt_row and debt_row["balance_id"]:
            return_balance_id = debt_row["balance_id"]
        else:
            bals = await get_balances(user_id)
            return_balance_id = bals[0]["id"] if bals else None

    result = await partial_return_debt(user_id, debt_id, amount, return_balance_id=return_balance_id)
    if result is None:
        return {"error": "not_found", "message": "Ochiq qarz topilmadi.", "hint": ""}

    if params.get("comment"):
        async with db_pool.acquire() as conn:
            await conn.execute(
                "UPDATE debts SET note = note || $1 WHERE id = $2 AND telegram_id = $3",
                f" | {params['comment']}", debt_id, user_id)

    return {
        "success": True, "debt_id": debt_id,
        "applied": result["applied"], "remaining": result["remaining"],
        "fully_paid": result["fully_paid"], "synced_to_balance": return_balance_id is not None,
    }

async def _mcp_list_closed_debts(user_id: int, params: dict) -> dict:
    search = (params.get("search") or "").strip()
    page, limit, offset = _mcp_pagination(params)

    where = "WHERE telegram_id = $1 AND is_paid = TRUE"
    args: list = [user_id]
    if search:
        where += f" AND LOWER(person_name) LIKE ${len(args) + 1}"
        args.append(f"%{search.lower()}%")

    async with db_pool.acquire() as conn:
        total = await conn.fetchval(f"SELECT COUNT(*) FROM debts {where}", *args)
        rows = await conn.fetch(
            f"SELECT id, person_name, amount, direction, due_date, note, created_at FROM debts {where} "
            f"ORDER BY created_at DESC LIMIT ${len(args) + 1} OFFSET ${len(args) + 2}",
            *args, limit, offset,
        )
    items = [
        {
            "id": r["id"], "person_name": r["person_name"], "amount": float(r["amount"]),
            "direction": r["direction"],
            "due_date": r["due_date"].isoformat() if r["due_date"] else None,
            "note": r.get("note", ""),
            # DB'da qarz qachon YOPILGANI alohida saqlanmaydi (paid_at ustuni
            # yo'q) — faqat yaratilgan sana bor, shuni beramiz.
            "created_at": r["created_at"].isoformat() if r["created_at"] else None,
        }
        for r in rows
    ]
    return {
        "items": items,
        "summaries": {"count": total},
        "meta": {"page": page, "limit": limit, "hasMore": offset + len(items) < total},
    }


# ===================== BOSQICH 1: FUNDAMENT (whoami, profil, kategoriyalar) =====

async def _mcp_whoami(user_id: int, params: dict) -> dict:
    premium = await is_user_premium(user_id)
    return {
        "user_id": user_id,
        "is_premium": premium,
        "trial_days_left": await get_trial_days_left(user_id),
        "scopes": [
            "tx:read", "tx:write", "category:read", "category:write",
            "balance:read", "balance:write", "debt:read", "debt:write",
            "profile:read", "profile:write", "stats:read",
        ],
    }

async def _mcp_get_profile(user_id: int, params: dict) -> dict:
    async with db_pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT name, budget, registered_at FROM users WHERE telegram_id = $1",
            user_id)
    if not row:
        return {"error": "not_found", "message": "Foydalanuvchi topilmadi.", "hint": "/start bosing."}
    return {
        "name": row["name"] or "",
        # Hozircha bot bitta tilda (o'zbek), bitta valyutada (UZS) va bitta
        # vaqt zonasida (Asia/Tashkent) ishlaydi — bu qiymatlar o'zgartirib
        # bo'lmaydigan konstantalar, DB ustuni emas (Bosqich 6'da
        # set_language/set_timezone qo'shilganda haqiqiy sozlamaga aylanadi).
        "language": "uz",
        "currency": "UZS",
        "timezone": "Asia/Tashkent",
        "monthly_budget": float(row["budget"]) if row["budget"] else 0.0,
        "registered_at": row["registered_at"].isoformat() if row["registered_at"] else None,
    }

async def _mcp_list_balances(user_id: int, params: dict) -> dict:
    bals = await get_balances(user_id)
    items = [
        {
            "id": b["id"], "name": b["name"], "type": b["type"],
            "amount": float(b["amount"]),
            "target_amount": float(b["target_amount"]) if b.get("target_amount") else None,
        }
        for b in bals
    ]
    return {
        "items": items,
        "summaries": {"count": len(items), "total_amount": sum(i["amount"] for i in items)},
        "meta": {"page": 1, "limit": len(items) or 1, "hasMore": False},
    }

def _mcp_pagination(params: dict) -> "tuple[int, int, int]":
    page  = max(1, int(params.get("page") or 1))
    limit = min(200, max(1, int(params.get("limit") or 20)))
    return page, limit, (page - 1) * limit

async def _mcp_list_categories(user_id: int, params: dict) -> dict:
    search = (params.get("search") or "").strip().lower()
    page, limit, offset = _mcp_pagination(params)

    where = ("WHERE (telegram_id IS NULL OR telegram_id = $1) AND is_hidden = FALSE "
              "AND NOT EXISTS (SELECT 1 FROM hidden_categories h "
              "WHERE h.telegram_id = $1 AND h.category_id = categories.id)")
    args: list = [user_id]
    if search:
        where += f" AND LOWER(name) LIKE ${len(args) + 1}"
        args.append(f"%{search}%")

    async with db_pool.acquire() as conn:
        total = await conn.fetchval(f"SELECT COUNT(*) FROM categories {where}", *args)
        rows = await conn.fetch(
            f"SELECT id, name, emoji, type, parent_id FROM categories {where} "
            f"ORDER BY type, name LIMIT ${len(args) + 1} OFFSET ${len(args) + 2}",
            *args, limit, offset,
        )
    items = [
        {"id": r["id"], "name": r["name"], "emoji": r["emoji"],
         "type": r["type"], "parent_id": r["parent_id"]}
        for r in rows
    ]
    return {
        "items": items,
        "summaries": {"count": total},
        "meta": {"page": page, "limit": limit, "hasMore": offset + len(items) < total},
    }

async def _mcp_get_used_categories(user_id: int, params: dict) -> dict:
    limit = min(50, max(1, int(params.get("limit") or 20)))
    async with db_pool.acquire() as conn:
        rows = await conn.fetch("""
            SELECT c.id, c.name, c.emoji, c.type, COUNT(*) AS usage_count
            FROM transactions t
            JOIN categories c ON c.id = t.category_id
            WHERE t.telegram_id = $1 AND t.is_deleted = FALSE
              AND NOT EXISTS (SELECT 1 FROM hidden_categories h
                              WHERE h.telegram_id = $1 AND h.category_id = c.id)
            GROUP BY c.id, c.name, c.emoji, c.type
            ORDER BY usage_count DESC
            LIMIT $2
        """, user_id, limit)
    items = [
        {"id": r["id"], "name": r["name"], "emoji": r["emoji"],
         "type": r["type"], "usage_count": r["usage_count"]}
        for r in rows
    ]
    return {
        "items": items,
        "summaries": {"count": len(items)},
        "meta": {"page": 1, "limit": limit, "hasMore": False},
    }

async def _mcp_list_subcategories(user_id: int, params: dict) -> dict:
    category_id = params.get("category_id")
    if category_id is None:
        return {"error": "validation_error",
                "message": "category_id majburiy.",
                "hint": "Avval list_categories yoki get_used_categories orqali category_id oling."}
    try:
        category_id = int(category_id)
    except (TypeError, ValueError):
        return {"error": "validation_error", "message": "category_id butun son bo'lishi kerak.", "hint": ""}

    async with db_pool.acquire() as conn:
        rows = await conn.fetch("""
            SELECT id, name, emoji, type FROM categories
            WHERE parent_id = $1 AND (telegram_id IS NULL OR telegram_id = $2) AND is_hidden = FALSE
              AND NOT EXISTS (SELECT 1 FROM hidden_categories h
                              WHERE h.telegram_id = $2 AND h.category_id = categories.id)
            ORDER BY name
        """, category_id, user_id)
    items = [{"id": r["id"], "name": r["name"], "emoji": r["emoji"], "type": r["type"]} for r in rows]
    return {
        "items": items,
        "summaries": {"count": len(items)},
        "meta": {"page": 1, "limit": len(items) or 1, "hasMore": False},
    }


# ===================== BOSQICH 5: KATEGORIYA BOSHQARUVI =====================

async def _mcp_create_category(user_id: int, params: dict) -> dict:
    name = (params.get("name") or "").strip()
    if not name:
        return {"error": "validation_error", "message": "name majburiy.", "hint": ""}

    parent_id = params.get("parent_id")
    cat_type = params.get("type")
    async with db_pool.acquire() as conn:
        if parent_id is not None:
            try:
                parent_id = int(parent_id)
            except (TypeError, ValueError):
                return {"error": "validation_error", "message": "parent_id butun son bo'lishi kerak.", "hint": ""}
            parent = await conn.fetchrow(
                "SELECT type FROM categories WHERE id = $1 AND (telegram_id IS NULL OR telegram_id = $2)",
                parent_id, user_id)
            if not parent:
                return {"error": "not_found", "message": "parent_id topilmadi.", "hint": ""}
            cat_type = cat_type or parent["type"]

        if cat_type not in ("income", "expense"):
            return {"error": "validation_error",
                    "message": "type 'income' yoki 'expense' bo'lishi kerak (parent_id berilmasa majburiy).",
                    "hint": "parent_id bersangiz, type ota-kategoriyadan avtomatik olinadi."}

        emoji = (params.get("emoji") or "").strip()
        color = (params.get("color") or "").strip() or None

        row = await conn.fetchrow("""
            INSERT INTO categories (telegram_id, name, emoji, type, parent_id, color)
            VALUES ($1, $2, $3, $4, $5, $6)
            RETURNING id
        """, user_id, name, emoji, cat_type, parent_id, color)

    return {
        "success": True, "category_id": row["id"], "name": name,
        "emoji": emoji, "type": cat_type, "parent_id": parent_id, "color": color,
    }

async def _mcp_update_category(user_id: int, params: dict) -> dict:
    cat_id = params.get("id")
    if cat_id is None:
        return {"error": "validation_error", "message": "id majburiy.", "hint": ""}
    try:
        cat_id = int(cat_id)
    except (TypeError, ValueError):
        return {"error": "validation_error", "message": "id butun son bo'lishi kerak.", "hint": ""}

    async with db_pool.acquire() as conn:
        cat = await conn.fetchrow("SELECT telegram_id FROM categories WHERE id = $1", cat_id)
        if not cat:
            return {"error": "not_found", "message": "Kategoriya topilmadi.", "hint": ""}
        if cat["telegram_id"] is None:
            return {"error": "validation_error",
                    "message": "Tizim kategoriyalarini tahrirlab bo'lmaydi (hamma foydalanuvchiga ta'sir qilardi).",
                    "hint": "O'zingizga mos nom/emoji kerak bo'lsa, create_category orqali yangi shaxsiy kategoriya yarating."}
        if cat["telegram_id"] != user_id:
            return {"error": "not_found", "message": "Kategoriya topilmadi.", "hint": ""}

        fields, args = [], []
        for col in ("name", "emoji", "color"):
            if params.get(col) is not None:
                args.append(params[col])
                fields.append(f"{col} = ${len(args)}")
        if not fields:
            return {"error": "validation_error",
                    "message": "Kamida bitta maydon (name/emoji/color) berilishi kerak.", "hint": ""}
        args.append(cat_id)
        args.append(user_id)
        # AND telegram_id — yuqorida egalik allaqachon tekshirilgan, lekin
        # DB darajasida ham himoya bo'lsin (P0'dagi IDOR tuzatishlari bilan
        # bir xil qoida: hech qanday yozuvni o'zgartiruvchi so'rov
        # telegram_id filtrisiz qolmasin).
        await conn.execute(
            f"UPDATE categories SET {', '.join(fields)} WHERE id = ${len(args) - 1} AND telegram_id = ${len(args)}",
            *args)
        row = await conn.fetchrow(
            "SELECT id, name, emoji, type, parent_id, color FROM categories WHERE id = $1", cat_id)

    return {
        "success": True, "category_id": row["id"], "name": row["name"], "emoji": row["emoji"],
        "type": row["type"], "parent_id": row["parent_id"], "color": row["color"],
    }

async def _mcp_delete_category(user_id: int, params: dict) -> dict:
    cat_id = params.get("id")
    if cat_id is None:
        return {"error": "validation_error", "message": "id majburiy.", "hint": ""}
    try:
        cat_id = int(cat_id)
    except (TypeError, ValueError):
        return {"error": "validation_error", "message": "id butun son bo'lishi kerak.", "hint": ""}

    async with db_pool.acquire() as conn:
        cat = await conn.fetchrow("SELECT telegram_id FROM categories WHERE id = $1", cat_id)
        if not cat:
            return {"error": "not_found", "message": "Kategoriya topilmadi.", "hint": ""}

        if cat["telegram_id"] is None:
            # Tizim kategoriyasi haqiqatda o'chirilmaydi (hammaga umumiy) —
            # faqat SHU foydalanuvchi uchun berkitiladi.
            await conn.execute("""
                INSERT INTO hidden_categories (telegram_id, category_id)
                VALUES ($1, $2)
                ON CONFLICT (telegram_id, category_id) DO NOTHING
            """, user_id, cat_id)
            return {
                "success": True, "action": "hidden",
                "message": "Bu tizim kategoriyasi — o'chirilmadi, faqat siz uchun berkitildi "
                           "(boshqa foydalanuvchilarga ta'sir qilmaydi).",
            }

        if cat["telegram_id"] != user_id:
            return {"error": "not_found", "message": "Kategoriya topilmadi.", "hint": ""}

        move_to = params.get("move_to_category_id")
        if move_to is not None:
            try:
                move_to = int(move_to)
            except (TypeError, ValueError):
                return {"error": "validation_error",
                        "message": "move_to_category_id butun son bo'lishi kerak.", "hint": ""}
            target = await conn.fetchrow(
                "SELECT id FROM categories WHERE id = $1 AND (telegram_id IS NULL OR telegram_id = $2)",
                move_to, user_id)
            if not target:
                return {"error": "not_found", "message": "move_to_category_id topilmadi.", "hint": ""}
            await conn.execute(
                "UPDATE transactions SET category_id = $1 WHERE category_id = $2 AND telegram_id = $3",
                move_to, cat_id, user_id)

        # move_to berilmagan bo'lsa — category_id FK (ON DELETE SET NULL)
        # o'zi bog'liq tranzaksiyalarni "Aniqlanmagan"ga (category_id=NULL)
        # o'tkazadi; bola kategoriyalar (parent_id) ham ON DELETE SET NULL
        # bo'lgani uchun ildizga ko'tariladi.
        await conn.execute("DELETE FROM categories WHERE id = $1 AND telegram_id = $2", cat_id, user_id)

    return {"success": True, "action": "deleted", "moved_to_category_id": move_to}


# ===================== BOSQICH 6: SOZLAMALAR VA PDF HISOBOT =====================
# get_budget alohida tool sifatida QO'SHILMADI — get_profile (Bosqich 1)
# allaqachon monthly_budget qaytaradi, ikkinchi marta ayni narsani
# qaytaradigan tool ortiqcha bo'lardi.
#
# set_language / set_timezone ATAYLAB QO'SHILMADI: bot butunlay bitta tilda
# (o'zbek, barcha matnlar hardcoded) va bitta vaqt zonasida (Asia/Tashkent,
# kod bo'ylab pytz.timezone("Asia/Tashkent") to'g'ridan-to'g'ri yozilgan)
# ishlaydi — buni "o'zgartiradigan" tool qo'shish, aslida hech narsani
# o'zgartirmaydigan soxta imkoniyat bo'lar edi (foydalanuvchi "ruscha
# qildim" deb o'ylaydi, lekin bot baribir o'zbekcha javob beraveradi).
# Haqiqiy i18n/tz infratuzilmasi yo'q holda bunday tool qo'shish
# aldamchi bo'lgani uchun qoldirilmadi.

REMINDER_ALLOWED_HOURS = (18, 20, 22)  # reminder_settings_keyboard bilan bir xil

async def _mcp_get_notification_settings(user_id: int, params: dict) -> dict:
    async with db_pool.acquire() as conn:
        row = await conn.fetchrow("SELECT reminder_hour FROM users WHERE telegram_id = $1", user_id)
    hour = row["reminder_hour"] if row else None
    return {"enabled": hour is not None, "hour": hour}

async def _mcp_update_notification_settings(user_id: int, params: dict) -> dict:
    enabled = params.get("enabled")
    hour = params.get("hour")

    if hour is not None:
        try:
            hour = int(hour)
        except (TypeError, ValueError):
            return {"error": "validation_error", "message": "hour butun son bo'lishi kerak.", "hint": ""}
        if hour not in REMINDER_ALLOWED_HOURS:
            return {"error": "validation_error",
                    "message": f"hour faqat {', '.join(map(str, REMINDER_ALLOWED_HOURS))} bo'lishi mumkin.",
                    "hint": "Bot bu uchtasidan boshqa vaqtni qo'llab-quvvatlamaydi."}
        new_hour = hour
    elif enabled is False:
        new_hour = None
    elif enabled is True:
        new_hour = REMINDER_ALLOWED_HOURS[1]  # 20:00 — standart
    else:
        return {"error": "validation_error",
                "message": "enabled yoki hour dan kamida bittasi berilishi kerak.", "hint": ""}

    async with db_pool.acquire() as conn:
        await conn.execute(
            "UPDATE users SET reminder_hour = $1, reminder_miss_streak = 0 WHERE telegram_id = $2",
            new_hour, user_id)
    return {"success": True, "enabled": new_hour is not None, "hour": new_hour}

async def _mcp_set_budget(user_id: int, params: dict) -> dict:
    try:
        amount = float(params.get("amount"))
    except (TypeError, ValueError):
        return {"error": "validation_error", "message": "amount son bo'lishi kerak.", "hint": ""}
    if amount < 0:
        return {"error": "validation_error", "message": "amount manfiy bo'lishi mumkin emas.", "hint": ""}
    if params.get("category_id") is not None:
        # Hozirgi schema faqat YAGONA (umumiy) oylik budjetni qo'llab-quvvatlaydi
        # (users.budget) — kategoriya bo'yicha alohida budjet jadvali yo'q.
        return {"error": "validation_error",
                "message": "Kategoriya bo'yicha alohida budjet hozircha qo'llab-quvvatlanmaydi — "
                           "faqat umumiy oylik budjet bor.",
                "hint": "category_id'siz chaqiring."}
    await set_budget(user_id, amount)
    return {"success": True, "monthly_budget": amount}

# PDF hisobotlar xotirada saqlanadi (token -> (bytes, muddati)) — Render'da
# WEB_CONCURRENCY=1 bo'lgani uchun xavfsiz (xuddi _mcp_rate_limit_state
# uslubida). Fayl DB'ga yoki diskka yozilmaydi, jarayon qayta ishga
# tushsa (deploy) yo'qoladi — bu 24 soatlik vaqtinchalik havola uchun
# yetarli.
_mcp_pdf_reports: dict = {}
_MCP_PDF_TTL = timedelta(hours=24)

async def _mcp_generate_pdf_report(user_id: int, params: dict) -> dict:
    try:
        from_d = date.fromisoformat(params["from_date"])
        to_d   = date.fromisoformat(params["to_date"])
    except (KeyError, TypeError, ValueError):
        return {"error": "validation_error",
                "message": "from_date va to_date (YYYY-MM-DD) majburiy.", "hint": ""}
    if from_d > to_d:
        return {"error": "validation_error", "message": "from_date to_date'dan katta bo'lishi mumkin emas.", "hint": ""}

    where_all, args_all = _mcp_stats_where(user_id, from_d, to_d)
    where_exp, args_exp = _mcp_stats_where(user_id, from_d, to_d, side="expense")

    async with db_pool.acquire() as conn:
        user_row = await conn.fetchrow("SELECT name, budget FROM users WHERE telegram_id = $1", user_id)
        totals = await _mcp_totals(conn, where_all, args_all)
        cat_rows = await _mcp_category_breakdown(conn, where_exp, args_exp)

    stats = {
        "income": totals["income"],
        "expenses": totals["expense"],
        "balance": totals["income"] - totals["expense"],
    }
    cat_stats = {_mcp_category_display(r): float(r["amt"]) for r in cat_rows}
    user_name = (user_row["name"] if user_row else "") or "Foydalanuvchi"
    budget = float(user_row["budget"]) if user_row and user_row["budget"] else 0.0
    period_str = f"{from_d.strftime('%d.%m.%Y')} — {to_d.strftime('%d.%m.%Y')}"

    pdf_bytes = generate_stats_pdf(user_name, stats, cat_stats, budget, period_str)

    token = secrets.token_urlsafe(24)
    expires_at = datetime.now() + _MCP_PDF_TTL
    _mcp_pdf_reports[token] = (pdf_bytes, expires_at)
    # Har yangi hisobotda eskirganlarni tozalaymiz — xotira cheksiz o'smasin
    # (hech kim havolani qayta ochmasa ham, muddati o'tgan yozuv qolib
    # ketmaydi).
    now = datetime.now()
    for old_token, (_, old_expires) in list(_mcp_pdf_reports.items()):
        if old_expires < now:
            _mcp_pdf_reports.pop(old_token, None)

    return {
        "success": True,
        "download_url": f"{WEBHOOK_URL}/reports/{token}.pdf",
        "expires_at": expires_at.isoformat(),
        "from_date": from_d.isoformat(), "to_date": to_d.isoformat(),
    }

async def mcp_pdf_report_handler(request: web.Request) -> web.Response:
    token = request.match_info["token"]
    entry = _mcp_pdf_reports.get(token)
    if not entry:
        return web.Response(status=404, text="Hisobot topilmadi yoki muddati tugagan.")
    pdf_bytes, expires_at = entry
    if datetime.now() > expires_at:
        _mcp_pdf_reports.pop(token, None)
        return web.Response(status=404, text="Hisobot muddati tugagan.")
    return web.Response(
        body=pdf_bytes, content_type="application/pdf",
        headers={"Content-Disposition": "inline; filename=hisobot.pdf"},
    )


# ===================== P0: RATE LIMIT, AUDIT LOG, PREMIUM GATE =====================

_MCP_RATE_LIMIT_WINDOW = 60.0   # soniya
_MCP_RATE_LIMIT_MAX    = 60     # bitta token uchun oynada ruxsat etilgan so'rov soni
# Xotiradagi holat — Render'da WEB_CONCURRENCY=1 (bitta worker) bo'lgani
# uchun jarayonlar orasida nomuvofiqlik yo'q, Redis shart emas (xuddi
# _start_cache uslubida). Foydalanuvchilar soni kam bo'lgani uchun bu
# dict cheksiz o'smaydi (amalda bir necha o'nlab token).
_mcp_rate_limit_state: dict = {}

def _mcp_rate_limited(token: str) -> bool:
    now = time.monotonic()
    hits = _mcp_rate_limit_state.setdefault(token, [])
    cutoff = now - _MCP_RATE_LIMIT_WINDOW
    while hits and hits[0] < cutoff:
        hits.pop(0)
    if len(hits) >= _MCP_RATE_LIMIT_MAX:
        return True
    hits.append(now)
    return False

async def _mcp_write_audit_log(user_id, token_ref, auth_method, tool_name, params, status, duration_ms):
    """Audit yozuvi hech qachon asosiy javobni buzmasligi kerak — xato
    bo'lsa faqat logga yoziladi, foydalanuvchiga xato qaytarilmaydi."""
    params_hash = None
    if params:
        try:
            params_hash = _sha256_hex(json.dumps(params, sort_keys=True, default=str))
        except Exception:
            params_hash = None
    try:
        async with db_pool.acquire() as conn:
            await conn.execute("""
                INSERT INTO mcp_audit_log
                    (user_id, token_ref, auth_method, tool_name, params_hash, status, duration_ms)
                VALUES ($1, $2, $3, $4, $5, $6, $7)
            """, user_id, token_ref, auth_method, tool_name, params_hash, status, duration_ms)
    except Exception:
        logger.exception("mcp_audit_log yozib bo'lmadi")

_MCP_PREMIUM_EXEMPT_TOOLS = {"whoami", "get_profile"}

async def _mcp_premium_gate(user_id: int, tool_name: "str | None" = None) -> "dict | None":
    """Section 5: MCP orqali haqiqiy tool chaqirish (whoami/get_profile
    bundan mustasno) premium obuna talab qiladi. Ruxsat bo'lsa None, aks
    holda foydalanuvchiga ko'rsatiladigan (sotuv matni vazifasini ham
    bajaradigan) xato qaytaradi."""
    if tool_name in _MCP_PREMIUM_EXEMPT_TOOLS:
        return None
    if await is_user_premium(user_id):
        return None
    return {
        "error": "premium_required",
        "message": "MCP orqali kirish premium obuna talab qiladi. Botda /premium buyrug'i orqali faollashtiring.",
        "upgrade_url": "https://t.me/monthbudget_bot?start=premium",
    }


_MCP_TOOLS = {
    "get_transactions":    _mcp_get_transactions,
    "add_transaction":     _mcp_add_transaction,
    "get_summary":         _mcp_get_summary,
    "get_debts":           _mcp_get_debts,
    "whoami":              _mcp_whoami,
    "get_profile":         _mcp_get_profile,
    "list_balances":       _mcp_list_balances,
    "list_categories":     _mcp_list_categories,
    "get_used_categories": _mcp_get_used_categories,
    "list_subcategories":  _mcp_list_subcategories,
    "get_transaction":     _mcp_get_transaction,
    "update_transaction":  _mcp_update_transaction,
    "delete_transaction":  _mcp_delete_transaction,
    "replace_transaction": _mcp_replace_transaction,
    "list_transactions":   _mcp_list_transactions,
    "get_reports":         _mcp_get_reports,
    "get_spending_overview":  _mcp_get_spending_overview,
    "get_category_stats":     _mcp_get_category_stats,
    "get_balance_timeseries": _mcp_get_balance_timeseries,
    "compare_periods":        _mcp_compare_periods,
    "get_debts_summary":      _mcp_get_debts_summary,
    "get_debts_detail":       _mcp_get_debts_detail,
    "add_debt":               _mcp_add_debt,
    "return_debt":            _mcp_return_debt,
    "partial_return_debt":    _mcp_partial_return_debt,
    "list_closed_debts":      _mcp_list_closed_debts,
    "create_category":        _mcp_create_category,
    "update_category":        _mcp_update_category,
    "delete_category":        _mcp_delete_category,
    "set_budget":                       _mcp_set_budget,
    "get_notification_settings":        _mcp_get_notification_settings,
    "update_notification_settings":     _mcp_update_notification_settings,
    "generate_pdf_report":              _mcp_generate_pdf_report,
}


async def mcp_manifest_handler(request: web.Request) -> web.Response:
    return web.json_response(MCP_MANIFEST)


async def mcp_tool_handler(request: web.Request) -> web.Response:
    t0 = time.monotonic()
    tool_name = request.match_info.get("tool_name")

    auth = request.headers.get("Authorization", "")
    if not auth.startswith("Bearer "):
        await _mcp_write_audit_log(None, None, None, tool_name, None,
                                    "unauthorized", int((time.monotonic() - t0) * 1000))
        return web.json_response(
            {"error": "Unauthorized"}, status=401,
            headers={"WWW-Authenticate": _mcp_www_authenticate(request)},
        )

    token = auth[7:]
    auth_info = await resolve_mcp_auth(token)
    if not auth_info:
        await _mcp_write_audit_log(None, None, None, tool_name, None,
                                    "unauthorized", int((time.monotonic() - t0) * 1000))
        return web.json_response({"error": "Invalid or expired token"}, status=401)
    user_id, auth_method, token_ref = auth_info["user_id"], auth_info["auth_method"], auth_info["token_ref"]

    if _mcp_rate_limited(token):
        await _mcp_write_audit_log(user_id, token_ref, auth_method, tool_name, None,
                                    "rate_limited", int((time.monotonic() - t0) * 1000))
        return web.json_response({
            "error": "rate_limited",
            "message": "Juda ko'p so'rov yuborildi. Bir daqiqadan keyin qayta urinib ko'ring.",
            "hint": "Bitta token uchun daqiqasiga 60 tadan ko'p chaqiruvga ruxsat yo'q.",
        }, status=429)

    gate_error = await _mcp_premium_gate(user_id, tool_name)
    if gate_error:
        await _mcp_write_audit_log(user_id, token_ref, auth_method, tool_name, None,
                                    "premium_required", int((time.monotonic() - t0) * 1000))
        return web.json_response(gate_error, status=402)

    handler = _MCP_TOOLS.get(tool_name)
    if handler is None:
        await _mcp_write_audit_log(user_id, token_ref, auth_method, tool_name, None,
                                    "not_found", int((time.monotonic() - t0) * 1000))
        return web.json_response(
            {"error": f"Unknown tool: {tool_name}",
             "available": list(_MCP_TOOLS.keys())},
            status=404,
        )

    try:
        params = await request.json()
    except Exception:
        params = {}

    try:
        result = await handler(user_id, params)
    except Exception as e:
        logger.exception("MCP tool error: %s", tool_name)
        await _mcp_write_audit_log(user_id, token_ref, auth_method, tool_name, params,
                                    "internal_error", int((time.monotonic() - t0) * 1000))
        return web.json_response({"error": str(e)}, status=500)

    await _mcp_write_audit_log(user_id, token_ref, auth_method, tool_name, params,
                                "ok", int((time.monotonic() - t0) * 1000))
    return web.json_response(result)


# ── Proper MCP Streamable HTTP endpoint (JSON-RPC 2.0) ──────────────────────
# Compatible with Claude Desktop 0.7+, Claude Code, and any MCP client.
# Config: { "url": "https://your-app.render.com/mcp",
#           "headers": { "Authorization": "Bearer <token>" } }

_MCP_TOOLS_SCHEMA = [
    {
        "name": "get_transactions",
        "description": "Get transactions for the current month or a custom date range",
        "inputSchema": {
            "type": "object",
            "properties": {
                "start_date": {"type": "string", "format": "date", "description": "Start date YYYY-MM-DD (optional)"},
                "end_date":   {"type": "string", "format": "date", "description": "End date YYYY-MM-DD (optional)"},
            },
        },
    },
    {
        "name": "add_transaction",
        "description": (
            "Yangi kirim/chiqim tranzaksiyasi qo'shadi (v2 — category_id "
            "tercih qilinadi), ixtiyoriy ravishda qarz sifatida ham "
            "belgilash mumkin.\n\n"
            "✅ SHU TOOL'NI ishlating: foydalanuvchi xarajat/daromad "
            "haqida gapirganda (\"45 ming taksiga ketdi\", \"oylik "
            "oldim\").\n\n"
            "⚠️ MAJBURIY TARTIB: avval get_used_categories (yoki topilmasa "
            "list_categories) chaqirib category_id oling — category_id "
            "berilmasa yozuv \"Aniqlanmagan\"ga tushib statistikada "
            "ko'rinmay qoladi. Eski category (matn) parametri DEPRECATED "
            "— faqat 1 oy backward-compat uchun saqlangan, yangi "
            "yozuvlarda ishlatmang.\n\n"
            "is_debt=true bo'lsa (va debt_name berilsa), tranzaksiya bilan "
            "BIRGA qarz yozuvi ham yaratiladi (add_debt chaqirishga hojat "
            "yo'q)."
        ),
        "inputSchema": {
            "type": "object",
            "required": ["type", "amount"],
            "properties": {
                "type":        {"type": "string", "enum": ["income", "expense"]},
                "amount":      {"type": "number", "description": "Musbat summa (UZS)"},
                "category_id": {"type": "integer", "description": "Tercih qilinadi — get_used_categories/list_categories'dan"},
                "category":    {"type": "string", "description": "DEPRECATED — faqat category_id berilmasa, 1 oy backward-compat"},
                "comment":     {"type": "string", "description": "Izoh (eski 'note' bilan bir xil)"},
                "date":        {"type": "string", "format": "date", "description": "YYYY-MM-DD, berilmasa hozirgi vaqt"},
                "balance_id":  {"type": "integer", "description": "Qaysi hisob/balans, berilmasa birinchisi ishlatiladi"},
                "is_debt":     {"type": "boolean", "description": "true bo'lsa, debt_name bilan birga qarz yozuvi ham yaratiladi"},
                "debt_name":   {"type": "string", "description": "is_debt=true bo'lsa majburiy — qarzdor/qarz beruvchi ismi"},
                "deadline":    {"type": "string", "format": "date", "description": "Qarz qaytarish muddati (ixtiyoriy, faqat is_debt=true)"},
            },
        },
    },
    {
        "name": "get_summary",
        "description": (
            "Berilgan davr (default: joriy oy) uchun kirim/chiqim/balans + "
            "TENG uzunlikdagi o'tgan davr bilan taqqoslash (%) va top-5 "
            "chiqim kategoriyasi.\n\n"
            "✅ \"shu oy qancha sarfladim\", \"o'tgan oyga nisbatan qanday\" "
            "kabi umumiy savollarga ishlating — hech qanday parametrsiz "
            "chaqirilsa joriy oyni beradi.\n\n"
            "❌ Kategoriya bo'yicha TO'LIQ taqsimot (faqat top-5 emas) kerak "
            "bo'lsa get_spending_overview chaqiring."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "from_date": {"type": "string", "format": "date", "description": "default: joriy oyning 1-kuni"},
                "to_date":   {"type": "string", "format": "date", "description": "default: bugun"},
            },
        },
    },
    {
        "name": "get_debts",
        "description": (
            "Barcha ochiq (to'lanmagan) qarzlarning XOM (guruhlanmagan, "
            "sahifalanmagan) ro'yxati.\n\n"
            "✅ Kichik ro'yxat (bir necha o'nlab qarz) uchun tezkor umumiy "
            "ko'rinish kerak bo'lganda ishlating.\n\n"
            "❌ \"kimga qancha qarzim bor\" turidagi savolga "
            "get_debts_detail (odam kesimida guruhlangan) yaxshiroq. Faqat "
            "umumiy son/summa kerak bo'lsa get_debts_summary chaqiring."
        ),
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "whoami",
        "description": (
            "Joriy MCP token qaysi foydalanuvchiga tegishli ekanini, premium "
            "holatini va ruxsatlarini qaytaradi.\n\n"
            "✅ SHU TOOL'NI ishlating: suhbat boshida bir marta, yoki foydalanuvchi "
            "\"men premiummi\", \"necha kunlik sinov qoldi\" deb so'raganda.\n\n"
            "❌ Boshqa hech qanday moliyaviy ma'lumot bermaydi — tranzaksiya/balans "
            "uchun mos tool'ni chaqiring.\n\n"
            "Premium talab qilmaydi — har doim ishlaydi."
        ),
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "get_profile",
        "description": (
            "Foydalanuvchi profili: ism, valyuta (hozircha faqat UZS), vaqt zonasi "
            "(Asia/Tashkent, hozircha o'zgartirib bo'lmaydi), oylik budget, "
            "ro'yxatdan o'tgan sana.\n\n"
            "✅ SHU TOOL'NI ishlating: \"mening profilim\", \"oylik budjetim qancha\" "
            "kabi savollarga.\n\n"
            "❌ Statistika uchun EMAS — get_summary chaqiring.\n\n"
            "Premium talab qilmaydi — har doim ishlaydi."
        ),
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "list_balances",
        "description": (
            "Foydalanuvchining barcha hisoblari/balanslari (naqd, karta, "
            "hamyon, jamg'arma va h.k.) — ID, nom, tur, joriy summa. "
            "type=\"savings\" bo'lgan yozuvlarda target_amount (maqsad summasi, "
            "bo'lmasa null) ham keladi — jamg'arma maqsadiga qanchalik yaqinlashgani "
            "shundan hisoblanadi (amount/target_amount).\n\n"
            "✅ SHU TOOL'NI ishlating: add_transaction/add_debt/return_debt/"
            "partial_return_debt'da balance_id (sync_to_balance=true bo'lganda) "
            "kerak bo'lganda — balance_id olishning BOSHQA yo'li yo'q. Shuningdek "
            "\"qaysi hisoblarim bor\", \"kartamda qancha pul bor\", \"jamg'armam "
            "qanday ketyapti\" kabi savollarga.\n\n"
            "❌ Umumiy jami balans uchun EMAS (garchi summaries.total_amount buni "
            "ham beradi) — davr bo'yicha tahlil kerak bo'lsa get_balance_timeseries "
            "chaqiring."
        ),
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "list_categories",
        "description": (
            "Barcha mavjud kategoriyalar (tizim + foydalanuvchi o'zi qo'shgan), "
            "ID bilan.\n\n"
            "✅ SHU TOOL'NI ishlating: add_transaction uchun category_id kerak "
            "bo'lganda, lekin get_used_categories'da mos kelmagan yoki foydalanuvchi "
            "noodatiy/kamdan-kam ishlatiladigan kategoriyani aytganda. Ko'p sonli "
            "kategoriyalar orasidan qidirish uchun search parametridan foydalaning.\n\n"
            "❌ Oddiy holatda BUNI CHAQIRMANG — avval get_used_categories'ni sinab "
            "ko'ring, u tezroq va odam odatda ishlatadigan kategoriyalarni beradi.\n\n"
            "⚠️ Natija sahifalangan (page/limit) — summaries.count BUTUN natija "
            "bo'yicha jami, faqat shu sahifa emas."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "search": {"type": "string", "description": "Kategoriya nomi bo'yicha qidiruv (ixtiyoriy)"},
                "page":   {"type": "integer", "description": "Sahifa raqami, default 1"},
                "limit":  {"type": "integer", "description": "Sahifadagi son, default 20, maks 200"},
            },
        },
    },
    {
        "name": "get_used_categories",
        "description": (
            "Foydalanuvchi ENG KO'P ishlatgan kategoriyalar, ishlatilish soni "
            "bo'yicha kamayish tartibida (default 20 ta).\n\n"
            "✅ SHU TOOL'NI ishlating: add_transaction'dan OLDIN, deyarli har doim "
            "— to'liq ro'yxatni tortmasdan, odam odatda tanlaydigan kategoriyalardan "
            "category_id oling.\n\n"
            "❌ list_categories'ni faqat shu yerda kerakli kategoriya topilmasa "
            "chaqiring.\n\n"
            "⚠️ MAJBURIY TARTIB: yangi sessiyada birinchi add_transaction'dan oldin "
            "shuni bir marta chaqiring va category_id'larni eslab qoling — har "
            "yozuv uchun qayta chaqirish shart emas."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "limit": {"type": "integer", "description": "Nechta kategoriya, default 20, maks 50"},
            },
        },
    },
    {
        "name": "list_subcategories",
        "description": (
            "Berilgan category_id'ning bolalari (subkategoriyalari).\n\n"
            "✅ Foydalanuvchi kategoriya ichida aniqroq bo'linish so'raganda "
            "ishlating.\n\n"
            "❌ Hozircha aksariyat kategoriyalarda subkategoriya yo'q — bo'sh "
            "ro'yxat qaytsa, bu XATO EMAS, shunchaki subkategoriya hali "
            "yaratilmagan."
        ),
        "inputSchema": {
            "type": "object",
            "required": ["category_id"],
            "properties": {
                "category_id": {"type": "integer", "description": "list_categories/get_used_categories'dan olingan ID"},
            },
        },
    },
    {
        "name": "get_transaction",
        "description": (
            "Bitta tranzaksiyaning to'liq maydonlari (tahrirlash/ko'rish uchun).\n\n"
            "✅ update_transaction yoki replace_transaction'dan OLDIN, mavjud "
            "qiymatlarni bilish uchun ishlating.\n\n"
            "❌ Ro'yxat kerak bo'lsa list_transactions yoki get_reports chaqiring."
        ),
        "inputSchema": {
            "type": "object", "required": ["id"],
            "properties": {"id": {"type": "integer", "description": "Tranzaksiya ID"}},
        },
    },
    {
        "name": "update_transaction",
        "description": (
            "Tranzaksiyaning FAQAT berilgan maydonlarini yangilaydi (berilmagan "
            "maydonlar o'zgarmay qoladi).\n\n"
            "✅ Miqdor/tur/kategoriya/izoh/sanada xato bo'lsa — foydalanuvchi "
            "\"summani tuzat\", \"kategoriyasini almashtir\" desa ishlating.\n\n"
            "❌ balance_id (hisob/balans) BU YERDA o'zgartirilmaydi — agar "
            "foydalanuvchi \"bu boshqa hisobdan edi\" desa, o'rniga "
            "replace_transaction chaqiring.\n\n"
            "⚠️ id majburiy, qolgan hammasi ixtiyoriy."
        ),
        "inputSchema": {
            "type": "object",
            "required": ["id"],
            "properties": {
                "id":          {"type": "integer"},
                "amount":      {"type": "number", "description": "Yangi musbat summa (ixtiyoriy)"},
                "type":        {"type": "string", "enum": ["income", "expense"], "description": "Yangi tur (ixtiyoriy)"},
                "category_id": {"type": "integer", "description": "Yangi kategoriya ID (ixtiyoriy)"},
                "comment":     {"type": "string", "description": "Yangi izoh (ixtiyoriy)"},
                "date":        {"type": "string", "format": "date", "description": "Yangi sana YYYY-MM-DD (ixtiyoriy)"},
            },
        },
    },
    {
        "name": "delete_transaction",
        "description": (
            "Tranzaksiyani o'chiradi (soft-delete — ma'lumot fizik yo'qolmaydi, "
            "balans effekti qaytariladi).\n\n"
            "✅ Foydalanuvchi aniq \"o'chir\" desa ishlating.\n\n"
            "⚠️ FOYDALANUVCHIDAN TASDIQ SO'RAMASDAN CHAQIRMANG — bu qaytarib "
            "bo'lmaydigan (foydalanuvchi nuqtai nazaridan) amal. Avval qaysi "
            "tranzaksiya ekanini (summa, kategoriya, sana) aytib tasdiqlang."
        ),
        "inputSchema": {
            "type": "object", "required": ["id"],
            "properties": {"id": {"type": "integer", "description": "O'chiriladigan tranzaksiya ID"}},
        },
    },
    {
        "name": "replace_transaction",
        "description": (
            "Tranzaksiyani BUTUNLAY yangisiga almashtiradi (atomik: eskisi "
            "o'chadi, yangisi yaratiladi) — barcha maydonlar (jumladan "
            "balance_id/hisob) qayta beriladi.\n\n"
            "✅ Hisob/balans yoki valyuta o'zgarganda, yoki foydalanuvchi "
            "yozuvni butunlay boshqacha qilib qayta yozmoqchi bo'lganda "
            "ishlating.\n\n"
            "❌ Faqat summa/tur/kategoriya/izoh/sana o'zgarsa — bu tool ORTIQCHA, "
            "o'rniga update_transaction chaqiring (u tezroq va balansni ikki "
            "marta emas, bir marta yangilaydi).\n\n"
            "⚠️ amount/type/category_id (yoki category) majburiy — bular "
            "yangi tranzaksiyaning to'liq holati, faqat o'zgargan maydon emas."
        ),
        "inputSchema": {
            "type": "object",
            "required": ["id", "amount", "type"],
            "properties": {
                "id":          {"type": "integer"},
                "amount":      {"type": "number"},
                "type":        {"type": "string", "enum": ["income", "expense"]},
                "category_id": {"type": "integer", "description": "Tercih qilinadi"},
                "category":    {"type": "string", "description": "DEPRECATED — category_id o'rniga faqat 1 oy backward-compat uchun"},
                "comment":     {"type": "string"},
                "date":        {"type": "string", "format": "date"},
                "balance_id":  {"type": "integer", "description": "Yangi hisob/balans (ixtiyoriy, berilmasa birinchi balans ishlatiladi)"},
            },
        },
    },
    {
        "name": "list_transactions",
        "description": (
            "Oxirgi tranzaksiyalar, KUNLAR bo'yicha guruhlangan (eng yangi kun "
            "birinchi).\n\n"
            "✅ \"oxirgi tranzaksiyalarim\", \"so'nggi 20 ta yozuvim\" kabi "
            "so'rovlarga ishlating.\n\n"
            "❌ Sana oralig'i, kategoriya yoki matn bo'yicha filtr kerak bo'lsa "
            "get_reports chaqiring — bu tool filtrlarsiz, faqat oxirgilarni "
            "beradi.\n\n"
            "⚠️ summaries — FAQAT shu chaqiruvda qaytgan yozuvlar bo'yicha jami, "
            "butun oy/davr jami EMAS (buni get_summary/get_spending_overview beradi)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "limit": {"type": "integer", "description": "Nechta yozuv, default 20, maks 200"},
            },
        },
    },
    {
        "name": "get_reports",
        "description": (
            "Filtrlangan (sana oralig'i, tur, kategoriyalar, izoh matni bo'yicha "
            "qidiruv) XOM tranzaksiya ro'yxati, sahifalangan.\n\n"
            "✅ Bir nechta filtrni birga qo'llash kerak bo'lganda (\"fevral "
            "oyida Transport va Oziq-ovqatga nechta xarajat bo'lgan\") yoki "
            "matn bo'yicha qidirishda ishlating.\n\n"
            "❌ Oddiy \"shu oy qancha sarfladim\"/\"eng ko'p qaysi kategoriyaga "
            "ketyapti\" turidagi savolga BUNI ISHLATMANG — bu XOM RO'YXAT "
            "qaytaradi, siz uni sahifalab o'zingiz qo'shishingiz kerak bo'ladi "
            "(token isrof va hisob xatosi xavfi). Bunday savollarga "
            "get_spending_overview yoki get_category_stats mo'ljallangan "
            "(Bosqich 3).\n\n"
            "⚠️ summaries — FAQAT filtrlarga mos BUTUN natija bo'yicha jami "
            "(income/expense/count), faqat qaytgan sahifa emas."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "from_date":    {"type": "string", "format": "date"},
                "to_date":      {"type": "string", "format": "date"},
                "type":         {"type": "string", "enum": ["income", "expense", "all"]},
                "category_ids": {"type": "array", "items": {"type": "integer"}},
                "search":       {"type": "string", "description": "Izoh (note) matnida qidirish"},
                "page":         {"type": "integer"},
                "limit":        {"type": "integer", "description": "default 20, maks 200"},
            },
        },
    },
    {
        "name": "get_spending_overview",
        "description": (
            "Berilgan davrdagi kirim YOKI chiqim — TO'LIQ kategoriya "
            "taqsimoti (har biriga summa, soni va foiz), server tomonda "
            "SQL bilan hisoblangan.\n\n"
            "✅ SHU TOOL'NI ishlating: \"bugun/shu hafta/shu oy qancha "
            "sarfladim\", \"eng ko'p qaysi kategoriyaga ketyapti\", "
            "\"daromadlarim qanday taqsimlangan\".\n\n"
            "❌ get_reports NI ISHLATMANG bunday savollarga — u xom ro'yxat "
            "qaytaradi, siz uni sahifalab o'zingiz qo'shishingiz kerak "
            "bo'ladi: token isrof va hisob xatosi. Bu tool tayyor jamini "
            "beradi.\n\n"
            "⚠️ from_date, to_date va side MAJBURIY. side: \"income\" yoki "
            "\"expense\" — ikkalasini birga bermaydi, kerak bo'lsa ikki "
            "marta chaqiring."
        ),
        "inputSchema": {
            "type": "object",
            "required": ["from_date", "to_date", "side"],
            "properties": {
                "from_date":    {"type": "string", "format": "date"},
                "to_date":      {"type": "string", "format": "date"},
                "side":         {"type": "string", "enum": ["income", "expense"]},
                "category_ids": {"type": "array", "items": {"type": "integer"}, "description": "Faqat shu kategoriyalar bilan cheklash (ixtiyoriy)"},
            },
        },
    },
    {
        "name": "get_category_stats",
        "description": (
            "get_spending_overview bilan bir xil, lekin ONA KATEGORIYA → "
            "SUBKATEGORIYA daraxti ko'rinishida (har biriga summa/foiz, "
            "\"children\" ro'yxati bilan).\n\n"
            "✅ Foydalanuvchi aniq subkategoriya darajasidagi bo'linishni "
            "so'raganda ishlating (\"Transport ichida taksi va benzin "
            "qancha-qancha\").\n\n"
            "❌ Oddiy \"kategoriyalar bo'yicha taqsimot\" savoliga "
            "get_spending_overview yetarli va soddaroq — buni faqat "
            "daraxt kerak bo'lganda ishlating.\n\n"
            "⚠️ Hozircha aksariyat kategoriyalarda subkategoriya yo'q — "
            "\"children\" bo'sh qaytsa, bu XATO EMAS."
        ),
        "inputSchema": {
            "type": "object",
            "required": ["from_date", "to_date", "side"],
            "properties": {
                "from_date":    {"type": "string", "format": "date"},
                "to_date":      {"type": "string", "format": "date"},
                "side":         {"type": "string", "enum": ["income", "expense"]},
                "category_ids": {"type": "array", "items": {"type": "integer"}},
            },
        },
    },
    {
        "name": "get_balance_timeseries",
        "description": (
            "Kunlik/haftalik/oylik balans qatori — \"oxirgi 3 oyda pulim "
            "qanday o'zgardi\" turidagi savollar uchun.\n\n"
            "✅ Balansning VAQT ICHIDA o'zgarishi so'ralganda ishlating "
            "(grafik/trend).\n\n"
            "❌ Faqat HOZIRGI umumiy balans kerak bo'lsa (\"hozir qancha "
            "pulim bor\") get_summary yetarli — bu tool ORTIQCHA.\n\n"
            "⚠️ Tarixiy balans alohida saqlanmaydi — hozirgi umumiy "
            "balansdan orqaga hisoblab chiqariladi, shuning uchun har doim "
            "aniq (barcha tranzaksiyalar hisobga olingan)."
        ),
        "inputSchema": {
            "type": "object",
            "required": ["from_date", "to_date"],
            "properties": {
                "from_date":   {"type": "string", "format": "date"},
                "to_date":     {"type": "string", "format": "date"},
                "granularity": {"type": "string", "enum": ["day", "week", "month"], "description": "default: day"},
            },
        },
    },
    {
        "name": "compare_periods",
        "description": (
            "Ikki davrni kategoriya kesimida solishtiradi, har biriga "
            "o'sish/pasayish foizi bilan (masalan \"shu oy o'tgan oyga "
            "nisbatan\" yoki \"bu yil shu oy o'tgan yil shu oyga nisbatan\").\n\n"
            "✅ Foydalanuvchi ikki aniq davrni taqqoslashni so'raganda "
            "ishlating — bu boshqa hech bir tool'da yo'q, faqat shu yerda.\n\n"
            "❌ Faqat BITTA davr uchun ma'lumot kerak bo'lsa "
            "get_spending_overview yoki get_summary chaqiring.\n\n"
            "⚠️ Ikkala davr ham BIR XIL side (income YOKI expense) bo'yicha "
            "solishtiriladi."
        ),
        "inputSchema": {
            "type": "object",
            "required": ["period_a_from", "period_a_to", "period_b_from", "period_b_to", "side"],
            "properties": {
                "period_a_from": {"type": "string", "format": "date"},
                "period_a_to":   {"type": "string", "format": "date"},
                "period_b_from": {"type": "string", "format": "date"},
                "period_b_to":   {"type": "string", "format": "date"},
                "side":          {"type": "string", "enum": ["income", "expense"]},
            },
        },
    },
    {
        "name": "get_debts_summary",
        "description": (
            "Qarzlarning FAQAT umumiy jami — har yo'nalish (gave/took) "
            "uchun jami summa va nechta odam bilan bog'liqligi.\n\n"
            "✅ \"jami qancha qarzim bor\", \"nechta odamga qarzdorman\" "
            "kabi UMUMIY savollarga ishlating.\n\n"
            "⚠️⚠️⚠️ BU YERDA HECH QANDAY SHAXSIY (odam bo'yicha) SUMMA "
            "YO'Q — faqat umumiy jami. \"Kim qancha qarzdor\", \"Aliga "
            "qancha qarzim bor\" savoliga get_debts_detail chaqiring. "
            "Umumiy summani BITTA ODAMGA BOG'LAB javob berish — NOTO'G'RI "
            "va XATO javob (bu ustida ayniqsa ehtiyot bo'ling — bu eng "
            "keng tarqalgan xato)."
        ),
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "get_debts_detail",
        "description": (
            "Ochiq qarzlar — ODAM KESIMIDA GURUHLANGAN (har odam uchun "
            "o'z gave_total/took_total va shu odamning barcha alohida "
            "qarz yozuvlari — id/summa/muddat/izoh bilan), sahifalangan.\n\n"
            "✅ SHU TOOL'NI ishlating: \"kimlarga qarzim bor\", \"Aliga "
            "qancha qarzim bor\", \"kim menga qarzdor\" — har qanday "
            "SHAXSGA BOG'LIQ savolga.\n\n"
            "❌ Faqat umumiy jami kerak bo'lsa get_debts_summary yetarli "
            "va soddaroq.\n\n"
            "⚠️ Sahifalash ODAM darajasida (bir sahifada N ta odam, har "
            "birining barcha qarzlari to'liq ko'rsatiladi)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "page":  {"type": "integer", "description": "default 1"},
                "limit": {"type": "integer", "description": "Sahifadagi ODAMLAR soni, default 20"},
            },
        },
    },
    {
        "name": "add_debt",
        "description": (
            "Yangi qarz yozuvi qo'shadi.\n\n"
            "✅ \"Aliga 500 ming berdim\", \"Vali 200 ming qarz berdi\" "
            "kabi xabarlarga ishlating.\n\n"
            "⚠️ direction: \"gave\" = MEN berdim (ular menga qaytarishi "
            "kerak, menga qarzdor), \"took\" = MEN oldim (men qaytarishim "
            "kerak, men qarzdorman). Bu get_debts/get_debts_detail "
            "natijasidagi direction bilan bir xil qiymatlar.\n\n"
            "sync_to_balance=true bo'lsa, summa darhol tanlangan (yoki "
            "birinchi) balansdan yechiladi/qo'shiladi — xuddi add_transaction "
            "kabi, naqd pul qo'lma-qo'l berilgan/olingan bo'lsa ishlating."
        ),
        "inputSchema": {
            "type": "object",
            "required": ["amount", "person_name", "direction"],
            "properties": {
                "amount":          {"type": "number"},
                "person_name":     {"type": "string"},
                "direction":       {"type": "string", "enum": ["gave", "took"]},
                "deadline":        {"type": "string", "format": "date", "description": "Qaytarish muddati (ixtiyoriy)"},
                "comment":         {"type": "string"},
                "sync_to_balance": {"type": "boolean", "description": "true bo'lsa balansga darhol ta'sir qiladi"},
                "balance_id":      {"type": "integer", "description": "sync_to_balance=true bo'lganda qaysi balans (ixtiyoriy, berilmasa birinchisi)"},
            },
        },
    },
    {
        "name": "return_debt",
        "description": (
            "Qarzni TO'LIQ yopadi (is_paid=TRUE).\n\n"
            "✅ \"Alining qarzini to'liq qaytardi/qaytardim\" kabi aniq "
            "to'liq yopish holatlarida ishlating.\n\n"
            "❌ Faqat bir qismi qaytarilgan bo'lsa partial_return_debt "
            "chaqiring — buni ishlatsangiz qolgan qism ham noto'g'ri "
            "yopilib qoladi.\n\n"
            "sync_to_balance=true bo'lsa, qarz o'zi bog'langan balansga "
            "(yoki bog'lanmagan bo'lsa birinchi balansga) summa qo'shiladi/"
            "yechiladi."
        ),
        "inputSchema": {
            "type": "object",
            "required": ["id"],
            "properties": {
                "id":              {"type": "integer"},
                "sync_to_balance": {"type": "boolean"},
                "comment":         {"type": "string"},
            },
        },
    },
    {
        "name": "partial_return_debt",
        "description": (
            "Qarzning FAQAT bir qismini yopadi — qolgan summa debts "
            "yozuvida ochiq qoladi.\n\n"
            "✅ \"Alining qarzidan 200 ming qaytardi\" kabi — TO'LIQ EMAS, "
            "qisman qaytarish holatlarida ishlating.\n\n"
            "⚠️ Agar amount qarzning to'liq (yoki undan ko'p) summasiga "
            "teng bo'lsa, tool o'zi avtomatik to'liq yopadi (fully_paid=true "
            "qaytaradi) — bu xato emas, xuddi shunday ishlashi kerak."
        ),
        "inputSchema": {
            "type": "object",
            "required": ["id", "amount"],
            "properties": {
                "id":              {"type": "integer"},
                "amount":          {"type": "number", "description": "Qaytarilgan qism"},
                "sync_to_balance": {"type": "boolean"},
                "comment":         {"type": "string"},
            },
        },
    },
    {
        "name": "list_closed_debts",
        "description": (
            "Allaqachon TO'LIQ yopilgan (is_paid=TRUE) qarzlar tarixi, "
            "sahifalangan.\n\n"
            "✅ \"avval Aliga qarzim bo'lganmi\", \"yopilgan qarzlarim\" "
            "kabi tarixiy savollarga ishlating.\n\n"
            "❌ Ochiq (hali to'lanmagan) qarzlar uchun get_debts_detail "
            "chaqiring — bu tool faqat yopilganlarni beradi."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "search": {"type": "string", "description": "Ism bo'yicha qidirish (ixtiyoriy)"},
                "page":   {"type": "integer"},
                "limit":  {"type": "integer", "description": "default 20"},
            },
        },
    },
    {
        "name": "create_category",
        "description": (
            "Yangi SHAXSIY (faqat shu foydalanuvchiga tegishli) kategoriya "
            "yaratadi.\n\n"
            "✅ Foydalanuvchi mavjud kategoriyalarga sig'maydigan narsa "
            "aytsa (list_categories'da yo'q) va buni doimiy kategoriya "
            "sifatida saqlashni xohlasa ishlating.\n\n"
            "⚠️ type majburiy, LEKIN parent_id berilsa ixtiyoriy — bunda "
            "ota-kategoriyaning type'i avtomatik meros olinadi (subkategoriya "
            "har doim ota bilan bir xil turda: ikkalasi ham income yoki "
            "ikkalasi ham expense)."
        ),
        "inputSchema": {
            "type": "object",
            "required": ["name"],
            "properties": {
                "name":      {"type": "string"},
                "type":      {"type": "string", "enum": ["income", "expense"], "description": "parent_id berilmasa majburiy"},
                "emoji":     {"type": "string"},
                "color":     {"type": "string", "description": "masalan #FF5733 (ixtiyoriy)"},
                "parent_id": {"type": "integer", "description": "Subkategoriya bo'lsa ota kategoriya ID (ixtiyoriy)"},
            },
        },
    },
    {
        "name": "update_category",
        "description": (
            "FAQAT o'zingiz yaratgan (create_category orqali) shaxsiy "
            "kategoriyaning nomi/emoji/rangini yangilaydi.\n\n"
            "❌ TIZIM kategoriyalarini (list_categories'dagi ko'pchilik) "
            "tahrirlab bo'lmaydi — chaqirilsa aniq xato qaytaradi. "
            "Foydalanuvchi tizim kategoriyasini \"o'zgartirmoqchi\" bo'lsa, "
            "buning o'rniga create_category bilan yangi shaxsiy kategoriya "
            "yarating."
        ),
        "inputSchema": {
            "type": "object",
            "required": ["id"],
            "properties": {
                "id":    {"type": "integer"},
                "name":  {"type": "string"},
                "emoji": {"type": "string"},
                "color": {"type": "string"},
            },
        },
    },
    {
        "name": "delete_category",
        "description": (
            "Shaxsiy kategoriyani o'chiradi (yozuvlarni move_to_category_id "
            "bo'lsa boshqa kategoriyaga ko'chirib, bo'lmasa \"Aniqlanmagan\" "
            "holatiga qoldirib).\n\n"
            "⚠️ TIZIM kategoriyasi uchun chaqirilsa — HAQIQATDA O'CHMAYDI "
            "(boshqa foydalanuvchilarga tegishli bo'lgani uchun), balki "
            "FAQAT shu foydalanuvchi uchun ro'yxatdan berkitiladi "
            "(natijada action=\"hidden\" qaytadi, action=\"deleted\" emas — "
            "javobni shunga qarab foydalanuvchiga tushuntiring, masalan "
            "\"kategoriya sizning ro'yxatingizdan olib tashlandi\")."
        ),
        "inputSchema": {
            "type": "object",
            "required": ["id"],
            "properties": {
                "id":                  {"type": "integer"},
                "move_to_category_id": {"type": "integer", "description": "Shu kategoriyadagi yozuvlarni ko'chirish (ixtiyoriy)"},
            },
        },
    },
    {
        "name": "set_budget",
        "description": (
            "Oylik umumiy budjet limitini o'rnatadi.\n\n"
            "✅ \"oyiga 2 million so'mdan ko'p sarflamayman\" kabi "
            "xabarlarga ishlating.\n\n"
            "❌ Joriy budjet qiymatini BILISH uchun BUNI chaqirmang — "
            "get_profile allaqachon monthly_budget maydonini qaytaradi.\n\n"
            "⚠️ Hozircha faqat YAGONA umumiy budjet bor — category_id "
            "bilan chaqirilsa xato qaytaradi (kategoriya bo'yicha alohida "
            "budjet hali qo'llab-quvvatlanmaydi)."
        ),
        "inputSchema": {
            "type": "object",
            "required": ["amount"],
            "properties": {
                "amount":      {"type": "number", "description": "Yangi oylik budjet (0 = budjetni o'chirish)"},
                "category_id": {"type": "integer", "description": "QO'LLAB-QUVVATLANMAYDI — hozircha bermang"},
            },
        },
    },
    {
        "name": "get_notification_settings",
        "description": (
            "Kunlik eslatma sozlamasi — yoqilganmi va qaysi soatda.\n\n"
            "✅ \"eslatmam qachon keladi\" kabi savolga ishlating."
        ),
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "update_notification_settings",
        "description": (
            "Kunlik eslatmani yoqadi/o'chiradi yoki vaqtini o'zgartiradi "
            "(bugun yozuv kiritilmagan bo'lsa yuboriladigan eslatma).\n\n"
            "✅ \"eslatmani o'chir\", \"eslatmani 22:00 ga o'tkaz\" kabi "
            "so'rovlarga ishlating.\n\n"
            "⚠️ hour FAQAT 18, 20 yoki 22 bo'lishi mumkin — bot boshqa "
            "vaqtni qo'llab-quvvatlamaydi. enabled=false — eslatmani "
            "o'chiradi. hour berilsa, u avtomatik yoqadi ham (enabled "
            "alohida berish shart emas)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "enabled": {"type": "boolean", "description": "false = o'chirish, true = 20:00 (standart) bilan yoqish"},
                "hour":    {"type": "integer", "enum": [18, 20, 22], "description": "Aniq vaqt bersangiz, alohida enabled shart emas"},
            },
        },
    },
    {
        "name": "generate_pdf_report",
        "description": (
            "Berilgan davr uchun PDF hisobot yaratadi va 24 soat amal "
            "qiladigan yuklab olish havolasini qaytaradi.\n\n"
            "✅ \"shu oy uchun PDF hisobot tayyorla\", \"hisobotni faylga "
            "chiqarib ber\" kabi so'rovlarga ishlating.\n\n"
            "⚠️ Bevosita fayl QAYTARMAYDI — faqat download_url (havola). "
            "Foydalanuvchiga shu havolani yuboring, u brauzerda ochib "
            "yoki yuklab olishi mumkin. 24 soatdan keyin havola ishlamay "
            "qoladi."
        ),
        "inputSchema": {
            "type": "object",
            "required": ["from_date", "to_date"],
            "properties": {
                "from_date": {"type": "string", "format": "date"},
                "to_date":   {"type": "string", "format": "date"},
            },
        },
    },
]


def _jsonrpc_ok(req_id, result):
    return web.json_response({"jsonrpc": "2.0", "id": req_id, "result": result})


def _jsonrpc_err(req_id, code, message):
    return web.json_response(
        {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}
    )


def _mcp_www_authenticate(request: "web.Request | None" = None) -> str:
    """Claude (va boshqa MCP mijozlar) shu header orqali OAuth serverini
    avtomatik topadi — foydalanuvchi manzilni joylashtirganda qo'lda
    hech narsa sozlashi shart bo'lmaydi (RFC 9728).
    /mcp/{account} kabi qo'shimcha hisoblar uchun manzillarda (bitta
    Claude tashkiloti ichida bir xil URL'ni ikkinchi marta connector
    sifatida qo'shib bo'lmasligi sababli — har bir Telegram hisobi uchun
    alohida yo'l kerak) resource_metadata ham o'sha yo'lga mos keladi."""
    path = request.path if request is not None else "/mcp"
    if path.startswith("/mcp/") and not path.startswith("/mcp/tools/"):
        return f'Bearer resource_metadata="{WEBHOOK_URL}/.well-known/oauth-protected-resource{path}"'
    return f'Bearer resource_metadata="{WEBHOOK_URL}/.well-known/oauth-protected-resource"'

async def mcp_jsonrpc_handler(request: web.Request) -> web.Response:
    t0 = time.monotonic()
    auth = request.headers.get("Authorization", "")
    if auth.startswith("Bearer "):
        token = auth[7:]
    else:
        # Header yo'q — "/mcp/{account}" manzilidagi segment token bo'lishi
        # mumkin ("🔗 AI'ga ulash" — bitta URL, header sozlash shart emas,
        # Hisobchi AI'dagi kabi). Haqiqiy /mcp/2 kabi kosmetik qiymatlar
        # resolve_mcp_auth'da shunchaki mos kelmay 401 qaytaradi.
        token = request.match_info.get("account")

    if not token:
        await _mcp_write_audit_log(None, None, None, None, None,
                                    "unauthorized", int((time.monotonic() - t0) * 1000))
        return web.Response(
            text='{"error":"Unauthorized"}',
            content_type="application/json",
            status=401,
            headers={"WWW-Authenticate": _mcp_www_authenticate(request)},
        )

    auth_info = await resolve_mcp_auth(token)
    if not auth_info:
        await _mcp_write_audit_log(None, None, None, None, None,
                                    "unauthorized", int((time.monotonic() - t0) * 1000))
        return _jsonrpc_err(None, -32000, "Invalid or expired token")
    user_id, auth_method, token_ref = auth_info["user_id"], auth_info["auth_method"], auth_info["token_ref"]

    try:
        body = await request.json()
    except Exception:
        return _jsonrpc_err(None, -32700, "Parse error")

    method  = body.get("method", "")
    req_id  = body.get("id")
    params  = body.get("params") or {}

    # ── initialize ─────────────────────────────────────────────────────────
    if method == "initialize":
        return _jsonrpc_ok(req_id, {
            "protocolVersion": "2024-11-05",
            "capabilities":    {"tools": {}},
            "serverInfo":      {"name": "Oson Byudjet", "version": "1.0.0"},
        })

    # ── notifications (fire-and-forget, no response body needed) ───────────
    if method.startswith("notifications/"):
        return web.Response(status=204)

    # ── tools/list ─────────────────────────────────────────────────────────
    if method == "tools/list":
        return _jsonrpc_ok(req_id, {"tools": _MCP_TOOLS_SCHEMA})

    # ── tools/call ─────────────────────────────────────────────────────────
    if method == "tools/call":
        tool_name = params.get("name")
        arguments = params.get("arguments") or {}

        if _mcp_rate_limited(token):
            await _mcp_write_audit_log(user_id, token_ref, auth_method, tool_name, None,
                                        "rate_limited", int((time.monotonic() - t0) * 1000))
            return _jsonrpc_err(req_id, -32029, "rate_limited: 1 daqiqada 60 tadan ko'p chaqiruvga ruxsat yo'q")

        gate_error = await _mcp_premium_gate(user_id, tool_name)
        if gate_error:
            await _mcp_write_audit_log(user_id, token_ref, auth_method, tool_name, None,
                                        "premium_required", int((time.monotonic() - t0) * 1000))
            return _jsonrpc_ok(req_id, {
                "content": [{"type": "text", "text": json.dumps(gate_error, ensure_ascii=False, indent=2)}],
                "isError": True,
            })

        handler = _MCP_TOOLS.get(tool_name)
        if handler is None:
            await _mcp_write_audit_log(user_id, token_ref, auth_method, tool_name, None,
                                        "not_found", int((time.monotonic() - t0) * 1000))
            return _jsonrpc_err(req_id, -32601, f"Unknown tool: {tool_name}")
        try:
            tool_result = await handler(user_id, arguments)
            await _mcp_write_audit_log(user_id, token_ref, auth_method, tool_name, arguments,
                                        "ok", int((time.monotonic() - t0) * 1000))
            return _jsonrpc_ok(req_id, {
                "content": [{"type": "text", "text": json.dumps(tool_result, ensure_ascii=False, indent=2)}]
            })
        except Exception as e:
            logger.exception("MCP tools/call error: %s", tool_name)
            await _mcp_write_audit_log(user_id, token_ref, auth_method, tool_name, arguments,
                                        "internal_error", int((time.monotonic() - t0) * 1000))
            return _jsonrpc_err(req_id, -32000, str(e))

    return _jsonrpc_err(req_id, -32601, f"Method not found: {method}")


# ===================== OAuth 2.1 HTTP ENDPOINTLARI =====================
# Claude Desktop/Claude Code/claude.ai connector sozlamalarida faqat
# WEBHOOK_URL + "/mcp" manzilini joylashtirish kifoya — qolganini Claude
# shu metadata orqali o'zi topadi (RFC 8414 / RFC 9728 / RFC 7591).

def _oauth_escape(s: str) -> str:
    return (s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")

async def oauth_metadata_handler(request: web.Request) -> web.Response:
    base = WEBHOOK_URL
    return web.json_response({
        "issuer": base,
        "authorization_endpoint": f"{base}/authorize",
        "token_endpoint": f"{base}/token",
        "registration_endpoint": f"{base}/register",
        "response_types_supported": ["code"],
        "grant_types_supported": ["authorization_code", "refresh_token"],
        "code_challenge_methods_supported": ["S256"],
        "token_endpoint_auth_methods_supported": ["none"],
    })

async def oauth_protected_resource_handler(request: web.Request) -> web.Response:
    base = WEBHOOK_URL
    return web.json_response({
        "resource": f"{base}/mcp",
        "authorization_servers": [base],
    })

async def oauth_protected_resource_account_handler(request: web.Request) -> web.Response:
    """Bitta Claude tashkiloti bir xil connector URL'ini ikki marta qo'shishga
    yo'l qo'ymaydi, shuning uchun ikkinchi (uchinchi, ...) Telegram hisobi
    /mcp/{account} kabi alohida yo'ldan ulanadi — bu yerda faqat 'resource'
    o'sha yo'lga mos qilib qaytariladi, avtorizatsiya serveri bitta va umumiy."""
    base = WEBHOOK_URL
    account = request.match_info["account"]
    return web.json_response({
        "resource": f"{base}/mcp/{account}",
        "authorization_servers": [base],
    })

async def oauth_register_handler(request: web.Request) -> web.Response:
    try:
        body = await request.json()
    except Exception:
        body = {}
    redirect_uris = body.get("redirect_uris") or []
    if not redirect_uris:
        return web.json_response(
            {"error": "invalid_client_metadata", "error_description": "redirect_uris required"},
            status=400)
    client = await oauth_register_client(body.get("client_name", "MCP Client"), redirect_uris)
    return web.json_response({
        "client_id": client["client_id"],
        "client_name": client["client_name"],
        "redirect_uris": client["redirect_uris"],
        "token_endpoint_auth_method": "none",
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
    })

def _oauth_authorize_page(client_name: str, client_id: str, redirect_uri: str,
                           state: str, code_challenge: str, error: str = "") -> str:
    error_html = f'<p class="err">❌ {_oauth_escape(error)}</p>' if error else ""
    return f"""<!doctype html>
<html lang="uz"><head><meta charset="utf-8">
<title>Oson Byudjet — AI ulash</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
  body{{font-family:system-ui,sans-serif;background:#0f172a;color:#e2e8f0;display:flex;
       align-items:center;justify-content:center;min-height:100vh;margin:0}}
  .card{{background:#1e293b;padding:32px;border-radius:16px;max-width:380px;width:90%;
        box-shadow:0 10px 30px rgba(0,0,0,.3)}}
  h1{{font-size:20px;margin:0 0 8px}}
  p{{color:#94a3b8;font-size:14px;line-height:1.6}}
  input{{width:100%;box-sizing:border-box;padding:12px;margin-top:16px;border-radius:8px;
        border:1px solid #334155;background:#0f172a;color:#e2e8f0;font-size:16px}}
  button{{width:100%;padding:12px;margin-top:16px;border-radius:8px;border:none;
         background:#6366f1;color:#fff;font-size:16px;font-weight:600;cursor:pointer}}
  .err{{color:#f87171;font-size:14px;margin-top:8px}}
</style></head>
<body>
  <div class="card">
    <h1>🤖 {_oauth_escape(client_name)} ni ulash</h1>
    <p>1️⃣ Telegram botga <b>/mcp_login</b> buyrug'ini yuboring<br>
       2️⃣ Bot bergan kodni pastga kiriting</p>
    {error_html}
    <form method="post">
      <input type="hidden" name="client_id" value="{_oauth_escape(client_id)}">
      <input type="hidden" name="redirect_uri" value="{_oauth_escape(redirect_uri)}">
      <input type="hidden" name="state" value="{_oauth_escape(state)}">
      <input type="hidden" name="code_challenge" value="{_oauth_escape(code_challenge)}">
      <input type="text" name="link_code" placeholder="Bot bergan kod" required autofocus autocomplete="off">
      <button type="submit">Ulash</button>
    </form>
  </div>
</body></html>"""

async def oauth_authorize_get_handler(request: web.Request) -> web.Response:
    q = request.query
    client_id             = q.get("client_id", "")
    redirect_uri          = q.get("redirect_uri", "")
    state                 = q.get("state", "")
    code_challenge        = q.get("code_challenge", "")
    code_challenge_method = q.get("code_challenge_method", "")
    response_type         = q.get("response_type", "")

    client = await oauth_get_client(client_id)
    if not client or redirect_uri not in client["redirect_uris"]:
        return web.Response(text="❌ Noto'g'ri client_id yoki redirect_uri", status=400)
    if response_type != "code" or code_challenge_method != "S256" or not code_challenge:
        return web.Response(text="❌ PKCE (S256) talab qilinadi", status=400)

    html = _oauth_authorize_page(client["client_name"], client_id, redirect_uri, state, code_challenge)
    return web.Response(text=html, content_type="text/html")

async def oauth_authorize_post_handler(request: web.Request) -> web.Response:
    data           = await request.post()
    client_id      = data.get("client_id", "")
    redirect_uri   = data.get("redirect_uri", "")
    state          = data.get("state", "")
    code_challenge = data.get("code_challenge", "")
    link_code      = (data.get("link_code") or "").strip()

    client = await oauth_get_client(client_id)
    if not client or redirect_uri not in client["redirect_uris"]:
        return web.Response(text="❌ Noto'g'ri client_id yoki redirect_uri", status=400)

    user_id = await consume_oauth_link_code(link_code)
    if not user_id:
        html = _oauth_authorize_page(
            client["client_name"], client_id, redirect_uri, state, code_challenge,
            error="Kod noto'g'ri yoki muddati tugagan. Botga qayta /mcp_login yuboring.")
        return web.Response(text=html, content_type="text/html", status=400)

    auth_code = await oauth_create_auth_code(client_id, user_id, redirect_uri, code_challenge, "S256")
    sep = "&" if "?" in redirect_uri else "?"
    raise web.HTTPFound(f"{redirect_uri}{sep}code={auth_code}&state={quote(state)}")

async def oauth_token_handler(request: web.Request) -> web.Response:
    if request.content_type == "application/json":
        try:
            data = await request.json()
        except Exception:
            data = {}
    else:
        data = await request.post()

    grant_type = data.get("grant_type", "")

    if grant_type == "authorization_code":
        user_id = await oauth_consume_auth_code(
            data.get("code", ""), data.get("client_id", ""),
            data.get("redirect_uri", ""), data.get("code_verifier", ""))
        if not user_id:
            return web.json_response({"error": "invalid_grant"}, status=400)
        access_token, refresh_token, expires_in = await oauth_issue_tokens(data.get("client_id", ""), user_id)
        return web.json_response({
            "access_token": access_token, "token_type": "Bearer",
            "expires_in": expires_in, "refresh_token": refresh_token,
        })

    if grant_type == "refresh_token":
        result = await oauth_refresh_access_token(data.get("refresh_token", ""), data.get("client_id", ""))
        if not result:
            return web.json_response({"error": "invalid_grant"}, status=400)
        access_token, refresh_token, expires_in = result
        return web.json_response({
            "access_token": access_token, "token_type": "Bearer",
            "expires_in": expires_in, "refresh_token": refresh_token,
        })

    return web.json_response({"error": "unsupported_grant_type"}, status=400)


# ===================== MINI APP (Telegram WebApp) =====================
# Telegram ichida ochiladigan ilova: webapp/ papkasidagi statik fayllar +
# /api/app/* JSON API. Eski Streamlit web-kabinet o'rnini bosadi.
# Kirish: Telegram initData imzosi (services/tg_webapp_auth.py) — ID/kod yo'q.
# Ma'lumot o'zgartiruvchi amallar MCP qatlamidagi tayyor funksiyalardan
# foydalanadi (_mcp_add_transaction, _mcp_replace_transaction, ...) — balans
# va kategoriya qoidalari bot/MCP bilan bir xil bo'lishi uchun.

WEBAPP_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "webapp")
_tg_bot = None  # main() da Telegram bot tayyor bo'lgach o'rnatiladi


# Chatga fayl/adminga chek yuboradigan amallar uchun oddiy cheklov:
# (user_id, amal) -> oxirgi vaqt. Bitta worker, xotirada — yetarli.
_app_last_action: dict = {}
_APP_COOLDOWN = {"export": 10, "card": 60}


def _app_throttled(uid: int, action: str) -> bool:
    now = time.monotonic()
    last = _app_last_action.get((uid, action), 0)
    if now - last < _APP_COOLDOWN[action]:
        return True
    _app_last_action[(uid, action)] = now
    return False


def _app_json(data, status: int = 200) -> web.Response:
    return web.json_response(
        data, status=status,
        dumps=lambda o: json.dumps(o, default=str, ensure_ascii=False))


def _app_error(code: str, message: str, status: int) -> web.Response:
    return _app_json({"error": code, "message": message}, status)


def _app_user(request: web.Request) -> dict:
    """Authorization: tma <initData> -> Telegram user dict. Xato bo'lsa
    HTTPUnauthorized ko'taradi."""
    auth = request.headers.get("Authorization", "")
    if not auth.startswith("tma "):
        raise web.HTTPUnauthorized(text=json.dumps({"error": "unauthorized"}),
                                   content_type="application/json")
    try:
        return validate_init_data(auth[4:], BOT_TOKEN)
    except InitDataError as e:
        logger.info(f"Mini App: initData rad etildi ({e})")
        raise web.HTTPUnauthorized(text=json.dumps({"error": "unauthorized"}),
                                   content_type="application/json")


def _app_tx_out(r) -> dict:
    return {
        "id": r["id"], "t": "i" if r["type"] == "income" else "e",
        "a": float(r["amount"]), "c": r["category"] or "📦 Boshqa",
        "cid": r["category_id"], "n": r["note"] or "",
        "d": r["d"].isoformat(), "b": r["balance_id"],
    }


async def _app_tx_between(uid: int, d_from: date, d_to: date, limit: int = 3000) -> list:
    async with db_pool.acquire() as conn:
        rows = await conn.fetch(f"""
            SELECT id, type, amount, category, category_id, note, balance_id,
                   DATE({_tz_col('date')}) AS d
            FROM transactions
            WHERE telegram_id = $1 AND is_deleted = FALSE
              AND DATE({_tz_col('date')}) BETWEEN $2 AND $3
            ORDER BY date DESC, id DESC
            LIMIT $4
        """, uid, d_from, d_to, limit)
    return [_app_tx_out(r) for r in rows]


def _app_premium_from_row(uid: int, row) -> dict:
    """is_user_premium() va get_trial_days_left() bilan bir xil qoida, lekin
    bazaga qo'shimcha so'rovsiz — users qatoridan hisoblanadi."""
    now = datetime.now()
    paid = bool(row and row["is_premium"] and row["premium_until"]
                and row["premium_until"] > now)
    reg = row["registered_at"] if row else None
    trial_end = reg + timedelta(days=7) if reg else None
    trial_active = bool(trial_end and now < trial_end)
    return {
        "active": uid == ADMIN_ID or paid or trial_active,
        "paid": paid,
        "paid_until": row["premium_until"].date().isoformat() if paid else None,
        "trial_days_left": 0 if paid or not trial_end else max(0, (trial_end - now).days),
    }


async def _app_premium_info(uid: int) -> dict:
    async with db_pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT is_premium, premium_until, registered_at FROM users WHERE telegram_id = $1", uid)
    return _app_premium_from_row(uid, row)


def _app_plans() -> list:
    return [{"k": k, "name": p["name"], "price": p["price"], "days": p["days"],
             "stars": p["stars"]} for k, p in PLANS.items()]


def _app_month_bounds(month: str, today: date) -> "tuple[date, date]":
    try:
        y, m = (int(x) for x in month.split("-"))
        first = date(y, m, 1)
    except (ValueError, AttributeError):
        first = today.replace(day=1)
    last = date(first.year, first.month, cal_module.monthrange(first.year, first.month)[1])
    return first, last


# Ilova ochilganda kerak bo'ladigan hamma narsa BITTA so'rovda (JSON
# ko'rinishida). Avval ~19 ta ketma-ket so'rov edi — Railway va Supabase
# alohida joyda bo'lgani uchun har biri tarmoq kechikishini qo'shardi.
_APP_BOOT_SQL = f"""
SELECT
  u.budget, u.is_premium, u.premium_until, u.registered_at,
  (SELECT current_streak FROM user_streaks s WHERE s.telegram_id = $1) AS streak,
  (SELECT COALESCE(json_agg(t.o ORDER BY t.ts DESC, t.id DESC), '[]'::json) FROM (
      SELECT id, date AS ts, json_build_object(
               'id', id, 't', CASE WHEN type = 'income' THEN 'i' ELSE 'e' END,
               'a', amount, 'c', COALESCE(NULLIF(category, ''), '📦 Boshqa'),
               'cid', category_id, 'n', COALESCE(note, ''),
               'd', DATE({_tz_col('date')}), 'b', balance_id) AS o
      FROM transactions
      WHERE telegram_id = $1 AND is_deleted = FALSE
        AND DATE({_tz_col('date')}) BETWEEN $2 AND $3
      ORDER BY date DESC, id DESC LIMIT 3000) t) AS tx,
  (SELECT COALESCE(json_agg(json_build_object(
             'id', id, 'name', name, 'type', type, 'amount', amount,
             'goal', NULLIF(target_amount, 0)) ORDER BY created_at, id), '[]'::json)
     FROM balances WHERE telegram_id = $1) AS balances,
  (SELECT COALESCE(json_agg(json_build_object(
             'id', id, 'p', person_name, 'a', amount, 'dir', direction, 'due', due_date,
             'paid', is_paid, 'n', COALESCE(note, ''), 'b', balance_id)), '[]'::json)
     FROM ((SELECT * FROM debts WHERE telegram_id = $1 AND is_paid = FALSE)
           UNION ALL
           (SELECT * FROM debts WHERE telegram_id = $1 AND is_paid = TRUE
            ORDER BY created_at DESC LIMIT 30)) d) AS debts,
  (SELECT COALESCE(json_object_agg(x.balance_id, x.s), '{{}}'::json) FROM (
      SELECT balance_id, SUM(amount) AS s FROM transactions
      WHERE telegram_id = $1 AND is_deleted = FALSE AND type = 'expense'
        AND balance_id IS NOT NULL AND date >= NOW() - INTERVAL '30 days'
      GROUP BY balance_id) x) AS spend30,
  (SELECT COALESCE(json_agg(json_build_object(
             'id', c.id, 'name', c.name, 'emoji', c.emoji, 'type', c.type,
             'parent_id', c.parent_id) ORDER BY c.type, c.name), '[]'::json)
     FROM categories c
     WHERE (c.telegram_id IS NULL OR c.telegram_id = $1) AND c.is_hidden = FALSE
       AND c.parent_id IS NULL
       AND NOT EXISTS (SELECT 1 FROM hidden_categories h
                       WHERE h.telegram_id = $1 AND h.category_id = c.id)) AS categories
FROM users u
WHERE u.telegram_id = $1
"""


def _app_json_col(v, default):
    if v is None:
        return default
    return json.loads(v) if isinstance(v, str) else v


async def app_bootstrap(request: web.Request) -> web.Response:
    """Ilova ochilganda bitta so'rovda kerakli hamma narsa (tanlangan oy uchun)."""
    t0 = time.monotonic()
    tg = _app_user(request)
    uid = tg["id"]
    today = datetime.now(pytz.timezone("Asia/Tashkent")).date()
    first, last = _app_month_bounds(request.query.get("month", ""), today)
    async with db_pool.acquire() as conn:
        row = await conn.fetchrow(_APP_BOOT_SQL, uid, first, last)
    if row is None:
        # Botga hali /start bosmagan foydalanuvchi — yaratib, qayta o'qiymiz
        await ensure_user(uid, tg.get("first_name", ""))
        async with db_pool.acquire() as conn:
            row = await conn.fetchrow(_APP_BOOT_SQL, uid, first, last)

    premium = _app_premium_from_row(uid, row)
    out = {
        "user": {"id": uid, "name": tg.get("first_name", ""), "is_admin": uid == ADMIN_ID},
        "premium": premium, "today": today.isoformat(), "plans": _app_plans(),
        "card": {"number": CARD_NUMBER, "owner": CARD_OWNER} if CARD_NUMBER else None,
    }
    if premium["active"]:
        out.update({
            "month": first.strftime("%Y-%m"),
            "days_in_month": last.day,
            "budget": float(row["budget"] or 0),
            "streak": row["streak"] or 0,
            "tx": _app_json_col(row["tx"], []),
            "balances": _app_json_col(row["balances"], []),
            "debts": _app_json_col(row["debts"], []),
            "spend30": _app_json_col(row["spend30"], {}),
            "categories": _app_json_col(row["categories"], []),
        })
    ms = (time.monotonic() - t0) * 1000
    if ms > 700:
        logger.info(f"⏱ Mini App bootstrap sekin: {ms:.0f} ms (user {uid})")
    resp = _app_json(out)
    resp.headers["Server-Timing"] = f"app;dur={ms:.0f}"
    return resp


async def _app_premium_or_error(uid: int):
    info = await _app_premium_info(uid)
    if not info["active"]:
        return _app_error("premium_required", "Premium kerak", 402)
    return None


def _app_parse_date(s: str, default: date) -> date:
    try:
        return date.fromisoformat(s)
    except (TypeError, ValueError):
        return default


async def app_transactions(request: web.Request) -> web.Response:
    uid = _app_user(request)["id"]
    if (err := await _app_premium_or_error(uid)):
        return err
    today = datetime.now(pytz.timezone("Asia/Tashkent")).date()
    d_from = _app_parse_date(request.query.get("from"), today.replace(day=1))
    d_to = _app_parse_date(request.query.get("to"), today)
    if d_from > d_to:
        d_from, d_to = d_to, d_from
    return _app_json({"tx": await _app_tx_between(uid, d_from, d_to)})


async def _app_body(request: web.Request) -> dict:
    try:
        body = await request.json()
        return body if isinstance(body, dict) else {}
    except Exception:
        return {}


def _app_tx_params(body: dict) -> dict:
    return {
        "type": "income" if body.get("t") == "i" else "expense",
        "amount": body.get("a"), "category_id": body.get("cid"),
        "balance_id": body.get("b"), "note": (body.get("n") or "")[:200],
        "date": body.get("d"),
    }


async def _app_mcp_result(res: dict) -> web.Response:
    if res.get("error"):
        status = 404 if res["error"] == "not_found" else 400
        return _app_error(res["error"], res.get("message", ""), status)
    return _app_json(res)


async def app_tx_create(request: web.Request) -> web.Response:
    uid = _app_user(request)["id"]
    if (err := await _app_premium_or_error(uid)):
        return err
    return await _app_mcp_result(await _mcp_add_transaction(uid, _app_tx_params(await _app_body(request))))


async def app_tx_update(request: web.Request) -> web.Response:
    uid = _app_user(request)["id"]
    if (err := await _app_premium_or_error(uid)):
        return err
    params = _app_tx_params(await _app_body(request))
    params["id"] = request.match_info["tx_id"]
    return await _app_mcp_result(await _mcp_replace_transaction(uid, params))


async def app_tx_delete(request: web.Request) -> web.Response:
    uid = _app_user(request)["id"]
    if (err := await _app_premium_or_error(uid)):
        return err
    return await _app_mcp_result(await _mcp_delete_transaction(uid, {"id": request.match_info["tx_id"]}))


async def app_debt_paid(request: web.Request) -> web.Response:
    """Qarz qaytarildi. balance_id berilsa — summa shu hisobga qo'shiladi
    (gave) yoki undan yechiladi (took), botdagi kabi."""
    uid = _app_user(request)["id"]
    if (err := await _app_premium_or_error(uid)):
        return err
    try:
        debt_id = int(request.match_info["debt_id"])
    except ValueError:
        return _app_error("validation_error", "id noto'g'ri", 400)
    bal_id = (await _app_body(request)).get("b")
    if bal_id is not None:
        try:
            bal_id = int(bal_id)
        except (TypeError, ValueError):
            return _app_error("validation_error", "balance_id noto'g'ri", 400)
        if not any(b["id"] == bal_id for b in await get_balances(uid)):
            return _app_error("not_found", "Hisob topilmadi", 404)
    async with db_pool.acquire() as conn:
        open_debt = await conn.fetchval(
            "SELECT 1 FROM debts WHERE id = $1 AND telegram_id = $2 AND is_paid = FALSE", debt_id, uid)
    if not open_debt:
        return _app_error("not_found", "Ochiq qarz topilmadi", 404)
    await mark_debt_paid(uid, debt_id, return_balance_id=bal_id)
    return _app_json({"success": True})


async def app_admin(request: web.Request) -> web.Response:
    uid = _app_user(request)["id"]
    if uid != ADMIN_ID:
        return _app_error("forbidden", "Faqat admin uchun", 403)
    async with db_pool.acquire() as conn:
        s = await conn.fetchrow("""
            SELECT COUNT(*) AS total,
                   COUNT(*) FILTER (WHERE is_premium AND premium_until > NOW()) AS paid,
                   COUNT(*) FILTER (WHERE NOT (is_premium AND premium_until > NOW())
                                    AND registered_at + INTERVAL '7 days' > NOW()) AS trial
            FROM users""")
        today_act = await conn.fetchval(f"""
            SELECT COUNT(DISTINCT telegram_id) FROM transactions
            WHERE DATE({_tz_col('date')}) = (NOW() AT TIME ZONE 'Asia/Tashkent')::date""")
        week_act = await conn.fetchval(
            "SELECT COUNT(DISTINCT telegram_id) FROM transactions WHERE date >= NOW() - INTERVAL '7 days'")
        total_tx = await conn.fetchval("SELECT COUNT(*) FROM transactions WHERE is_deleted = FALSE")
        open_debts = await conn.fetchval("SELECT COUNT(*) FROM debts WHERE is_paid = FALSE")
        users30 = await conn.fetch(f"""
            SELECT DATE({_tz_col('registered_at')}) AS d, COUNT(*) AS n FROM users
            WHERE registered_at >= NOW() - INTERVAL '30 days' GROUP BY d""")
        tx30 = await conn.fetch(f"""
            SELECT DATE({_tz_col('date')}) AS d, COUNT(*) AS n FROM transactions
            WHERE date >= NOW() - INTERVAL '30 days' AND is_deleted = FALSE GROUP BY d""")
        top = await conn.fetch("""
            SELECT category, COUNT(*) AS n FROM transactions
            WHERE type = 'expense' AND is_deleted = FALSE
            GROUP BY category ORDER BY n DESC LIMIT 6""")
        today_agg = await conn.fetch(f"""
            SELECT type, COUNT(*) AS n, COALESCE(SUM(amount), 0) AS s FROM transactions
            WHERE is_deleted = FALSE
              AND DATE({_tz_col('date')}) = (NOW() AT TIME ZONE 'Asia/Tashkent')::date
            GROUP BY type""")
        stars = await conn.fetchrow(
            "SELECT COUNT(*) AS n, COALESCE(SUM(stars), 0) AS s FROM star_payments")
    today = datetime.now(pytz.timezone("Asia/Tashkent")).date()
    days = [today - timedelta(days=29 - i) for i in range(30)]
    u_map = {r["d"]: r["n"] for r in users30}
    t_map = {r["d"]: r["n"] for r in tx30}
    agg = {r["type"]: [r["n"], float(r["s"])] for r in today_agg}
    total, paid, trial = s["total"], s["paid"], s["trial"]
    return _app_json({
        "total": total, "paid": paid, "trial": trial, "today": today_act, "week": week_act,
        "tx": total_tx, "debts": open_debts,
        "newUsers": [u_map.get(d, 0) for d in days],
        "txDaily": [t_map.get(d, 0) for d in days],
        "plans": [["Premium", paid], ["Sinov davri", trial], ["Muddati tugagan", max(0, total - paid - trial)]],
        "topCats": [[r["category"], r["n"]] for r in top],
        "todayAgg": {"e": agg.get("expense", [0, 0]), "i": agg.get("income", [0, 0])},
        "stars": {"count": stars["n"], "sum": stars["s"]},
    })


async def app_export_csv(request: web.Request) -> web.Response:
    """Tanlangan oraliqdagi amaliyotlarni CSV qilib foydalanuvchining
    chatiga yuboradi (Mini App ichidan fayl yuklash hamma klientda ishlamaydi)."""
    uid = _app_user(request)["id"]
    if (err := await _app_premium_or_error(uid)):
        return err
    if _tg_bot is None:
        return _app_error("not_ready", "Bot hali tayyor emas", 503)
    if _app_throttled(uid, "export"):
        return _app_error("too_many", "Biroz kuting va qayta urinib ko'ring", 429)
    body = await _app_body(request)
    today = datetime.now(pytz.timezone("Asia/Tashkent")).date()
    d_from = _app_parse_date(body.get("from"), today.replace(day=1))
    d_to = _app_parse_date(body.get("to"), today)
    rows = await _app_tx_between(uid, min(d_from, d_to), max(d_from, d_to), limit=20000)
    if body.get("type") in ("e", "i"):
        rows = [r for r in rows if r["t"] == body["type"]]
    bal_names = {b["id"]: b["name"] for b in await get_balances(uid)}
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["Sana", "Tur", "Summa", "Kategoriya", "Hisob", "Izoh"])
    for r in rows:
        w.writerow([r["d"], "Daromad" if r["t"] == "i" else "Xarajat", int(r["a"]),
                    r["c"], bal_names.get(r["b"], ""), r["n"]])
    name = f"amaliyotlar_{min(d_from, d_to)}_{max(d_from, d_to)}.csv"
    await _tg_bot.send_document(
        chat_id=uid, document=buf.getvalue().encode("utf-8-sig"), filename=name,
        caption=f"📄 {len(rows)} ta amaliyot ({min(d_from, d_to):%d.%m.%Y} – {max(d_from, d_to):%d.%m.%Y})")
    return _app_json({"success": True, "count": len(rows)})


async def app_pay_stars(request: web.Request) -> web.Response:
    """Stars to'lovi uchun invoice havolasi — Mini App uni
    Telegram.WebApp.openInvoice() bilan ochadi. To'lov o'tgach odatdagi
    successful_payment_handler premiumni yoqadi (payload bir xil)."""
    uid = _app_user(request)["id"]
    if _tg_bot is None:
        return _app_error("not_ready", "Bot hali tayyor emas", 503)
    plan_key = (await _app_body(request)).get("plan")
    if plan_key not in PLANS:
        return _app_error("validation_error", "Tarif noto'g'ri", 400)
    plan = PLANS[plan_key]
    link = await _tg_bot.create_invoice_link(
        title=f"Oson Budget Premium — {plan['name']}",
        description=(f"{plan['days']} kunlik premium: ovozli kiritish, chek "
                     f"skaneri, AI xulosalar, hisobotlar va boshqalar."),
        payload=build_stars_payload(plan_key, uid),
        provider_token="", currency="XTR",
        prices=[LabeledPrice(f"Premium {plan['name']}", plan["stars"])],
    )
    return _app_json({"link": link})


async def app_pay_card(request: web.Request) -> web.Response:
    """Karta to'lovi cheki (multipart: plan + file) — adminga tasdiqlash
    tugmalari bilan yuboriladi, xuddi chatdagi oqim kabi."""
    tg = _app_user(request)
    uid = tg["id"]
    if _tg_bot is None:
        return _app_error("not_ready", "Bot hali tayyor emas", 503)
    if not CARD_NUMBER:
        return _app_error("not_available", "Karta orqali to'lov yoqilmagan", 400)
    if _app_throttled(uid, "card"):
        return _app_error("too_many", "Chek allaqachon yuborildi. Bir daqiqadan keyin qayta urinib ko'ring", 429)
    form = await request.post()
    plan_key = form.get("plan")
    upload = form.get("file")
    if plan_key not in PLANS or not hasattr(upload, "file"):
        return _app_error("validation_error", "Tarif yoki chek yo'q", 400)
    data = upload.file.read(10 * 1024 * 1024 + 1)
    if not data or len(data) > 10 * 1024 * 1024:
        return _app_error("validation_error", "Chek 10 MB dan oshmasin", 400)
    ctx = SimpleNamespace(bot=_tg_bot)
    full_name = " ".join(x for x in (tg.get("first_name"), tg.get("last_name")) if x)
    try:
        await notify_admin_payment(ctx, uid, full_name, plan_key, photo_file_id=data)
    except Exception as e:
        logger.warning(f"Mini App chek rasm sifatida ketmadi ({e}) — fayl sifatida yuboraman")
        await notify_admin_payment(ctx, uid, full_name, plan_key, photo_file_id=data, is_document=True)
    try:
        await _tg_bot.send_message(
            chat_id=uid, parse_mode="HTML",
            text="⏳ <b>Chek qabul qilindi!</b>\n\nAdmin to'lovni tekshirib, premiumni "
                 "faollashtiradi. Odatda <b>5-15 daqiqa</b> ichida.")
    except Exception:
        pass
    return _app_json({"success": True})


# Statik fayllar xotirada keshlanadi va siqilgan holda (gzip) beriladi.
# index.html'dagi havolalarga fayl mazmunining hash'i (?v=...) qo'shiladi —
# shuning uchun assetlar telefonda bir yil keshlanadi, yangi deploy'dan
# keyin esa hash o'zgarib, yangisi avtomatik yuklanadi.
_APP_ASSET_TYPES = {"app.js": "application/javascript", "app.css": "text/css"}
_app_static_cache: dict = {}


def _app_static(name: str) -> "tuple[bytes, str]":
    """(fayl baytlari, qisqa hash) — jarayon davomida bir marta o'qiladi."""
    if name not in _app_static_cache:
        path = os.path.join(WEBAPP_DIR, name if name == "index.html" else os.path.join("assets", name))
        with open(path, "rb") as f:
            data = f.read()
        _app_static_cache[name] = (data, hashlib.sha1(data).hexdigest()[:10])
    return _app_static_cache[name]


async def app_index(request: web.Request) -> web.Response:
    html_bytes, _ = _app_static("index.html")
    page = html_bytes.decode("utf-8")
    for name in _APP_ASSET_TYPES:
        page = page.replace(f"/app/assets/{name}\"", f"/app/assets/{name}?v={_app_static(name)[1]}\"")
    resp = web.Response(text=page, content_type="text/html",
                        headers={"Cache-Control": "no-cache"})
    resp.enable_compression()
    return resp


async def app_asset(request: web.Request) -> web.Response:
    name = request.match_info["name"]
    if name not in _APP_ASSET_TYPES:
        raise web.HTTPNotFound()
    data, _ = _app_static(name)
    resp = web.Response(body=data, content_type=_APP_ASSET_TYPES[name], charset="utf-8",
                        headers={"Cache-Control": "public, max-age=31536000, immutable"})
    resp.enable_compression()
    return resp


async def db_keepalive():
    try:
        async with db_pool.acquire() as conn:
            await conn.fetchval("SELECT 1")
    except Exception as e:
        logger.warning(f"DB keepalive xatosi: {e}")


def setup_miniapp_routes(web_app: web.Application) -> None:
    web_app.router.add_get("/app", app_index)
    web_app.router.add_get("/app/", app_index)
    web_app.router.add_get("/app/assets/{name}", app_asset)
    web_app.router.add_get("/api/app/bootstrap", app_bootstrap)
    web_app.router.add_get("/api/app/transactions", app_transactions)
    web_app.router.add_post("/api/app/transactions", app_tx_create)
    web_app.router.add_put("/api/app/transactions/{tx_id}", app_tx_update)
    web_app.router.add_delete("/api/app/transactions/{tx_id}", app_tx_delete)
    web_app.router.add_post("/api/app/debts/{debt_id}/paid", app_debt_paid)
    web_app.router.add_get("/api/app/admin", app_admin)
    web_app.router.add_post("/api/app/export", app_export_csv)
    web_app.router.add_post("/api/app/pay/stars", app_pay_stars)
    web_app.router.add_post("/api/app/pay/card", app_pay_card)


# ===================== WEBHOOK =====================

async def health(request):
    return web.Response(text="✅ Oson Byudjet Bot is alive!", status=200)

async def webhook_handler(request, application):
    data   = await request.json()
    update = Update.de_json(data, application.bot)
    await application.process_update(update)
    return web.Response(status=200)

async def main():
    webhook_path = f"/webhook/{BOT_TOKEN}"
    bot_ref = {"app": None}

    async def dynamic_webhook(request):
        if bot_ref["app"] is None:
            return web.Response(status=503, text="Bot initializing, retry shortly")
        return await webhook_handler(request, bot_ref["app"])

    # 1. Portni BIRINCHI ochamiz — hosting (Railway) healthcheck shu portni tekshiradi
    # client_max_size: Mini App'dan karta to'lovi cheki (rasm) yuklanadi
    web_app = web.Application(client_max_size=12 * 1024 * 1024)
    web_app.router.add_get("/", health)
    web_app.router.add_post(webhook_path, dynamic_webhook)
    web_app.router.add_get("/.well-known/mcp.json", mcp_manifest_handler)
    web_app.router.add_post("/mcp/tools/{tool_name}", mcp_tool_handler)
    web_app.router.add_post("/mcp", mcp_jsonrpc_handler)
    web_app.router.add_post("/mcp/{account}", mcp_jsonrpc_handler)
    web_app.router.add_get("/.well-known/oauth-authorization-server", oauth_metadata_handler)
    web_app.router.add_get("/.well-known/oauth-protected-resource", oauth_protected_resource_handler)
    web_app.router.add_get("/.well-known/oauth-protected-resource/mcp/{account}",
                            oauth_protected_resource_account_handler)
    web_app.router.add_post("/register", oauth_register_handler)
    web_app.router.add_get("/authorize", oauth_authorize_get_handler)
    web_app.router.add_post("/authorize", oauth_authorize_post_handler)
    web_app.router.add_get("/reports/{token}.pdf", mcp_pdf_report_handler)
    web_app.router.add_post("/token", oauth_token_handler)
    setup_miniapp_routes(web_app)

    # access_log=None: MCP token endi URL segmenti sifatida ham keladi
    # ("/mcp/<token>" — "🔗 AI'ga ulash", header shart emas) va
    # "/reports/{token}.pdf" PDF havolasi ham shunday — standart aiohttp
    # access log HAR SO'ROVNI to'liq manzili bilan log'ga yozadi, bu
    # tokenlarni Render log'larida ochiq qoldiradi. Xato/audit log
    # (logger.exception, mcp_audit_log jadvali) bundan mustasno — ular hash
    # yoki xato matnigina yozadi, token emas.
    runner = web.AppRunner(web_app, access_log=None)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", PORT)
    await site.start()
    print(f"🚀 Port {PORT} ochildi — bot ishga tushmoqda...", flush=True)

    # 2. DB — avtomatik qayta urinish bilan (45s timeout, ortib boruvchi kutish).
    # Supabase ba'zan sovuq holatdan sekin "uyg'onadi" — health-check "Healthy"
    # ko'rsatsa ham birinchi ulanish 45s dan oshishi mumkin. Bitta muvaffaqiyatsiz
    # urinishda butunlay to'xtab qolish o'rniga (avval shunday edi — faqat qo'lda
    # qayta deploy qilish orqali tuzalardi), endi cheksiz qayta urinadi.
    # Port allaqachon ochiq bo'lgani uchun Railway health-check bunga xalaqit bermaydi.
    attempt = 0
    while True:
        attempt += 1
        try:
            print(f"🔄 [1/5] DB ulanmoqda... (urinish {attempt})", flush=True)
            await asyncio.wait_for(init_db(), timeout=45)
            print("✅ [2/5] DB tayyor!", flush=True)
            break
        except asyncio.TimeoutError:
            wait_s = min(10 * attempt, 60)
            print(f"❌ [1/5] DB ulanishi 45 soniyada timeout! {wait_s}s dan keyin qayta urinaman...", flush=True)
            await asyncio.sleep(wait_s)
        except Exception as e:
            wait_s = min(10 * attempt, 60)
            print(f"❌ [1/5] DB xatolik: {e}. {wait_s}s dan keyin qayta urinaman...", flush=True)
            await asyncio.sleep(wait_s)

    # 3. Bot handlers
    print("🔄 [3/5] Telegram bot qurilmoqda...", flush=True)
    app = Application.builder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("menu", menu_command))
    app.add_handler(CommandHandler("help", help_command))
    app.add_handler(CommandHandler("tour", tour_command))
    app.add_handler(CommandHandler("sverka", sverka_command))
    app.add_handler(CommandHandler("oxirgi", recent_command))
    app.add_handler(CommandHandler("mcp_token", mcp_token_command))
    app.add_handler(CommandHandler("mcp_login", mcp_login_command))
    app.add_handler(CommandHandler("mcp_ulash", mcp_ulash_command))
    app.add_handler(CommandHandler("mcp_royxat", mcp_royxat_command))
    app.add_handler(CommandHandler("mcp_ochirish", mcp_ochirish_command))
    app.add_handler(CommandHandler("testreminder", admin_test_reminder))
    app.add_handler(CommandHandler("adminstats", admin_stats))
    app.add_handler(CommandHandler("paysupport", paysupport_command))
    app.add_handler(PreCheckoutQueryHandler(precheckout_handler))
    app.add_handler(MessageHandler(filters.SUCCESSFUL_PAYMENT, successful_payment_handler))
    app.add_handler(CallbackQueryHandler(button_handler))
    app.add_handler(MessageHandler(filters.VOICE, voice_handler))
    app.add_handler(MessageHandler(filters.PHOTO, photo_handler))
    app.add_handler(MessageHandler(filters.Document.IMAGE, receipt_document_handler))
    app.add_handler(MessageHandler(filters.VIDEO | filters.Document.VIDEO, video_handler))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, message_handler))

    # 4. Telegram ulanishi — 30 soniya timeout
    try:
        print("🔄 [4/5] Telegram ulanmoqda...", flush=True)
        await asyncio.wait_for(app.initialize(), timeout=30)
        await asyncio.wait_for(app.start(), timeout=30)
        print("✅ [4/5] Telegram tayyor!", flush=True)
    except asyncio.TimeoutError:
        print("❌ [4/5] Telegram ulanishi 30 soniyada timeout!", flush=True)
        await asyncio.Event().wait()
        return
    except Exception as e:
        print(f"❌ [4/5] Telegram xatolik: {e}", flush=True)
        await asyncio.Event().wait()
        return

    bot_ref["app"] = app  # endi 200 qaytariladi
    global _tg_bot
    _tg_bot = app.bot

    # 5. Webhook va scheduler
    if not WEBHOOK_URL:
        print("⚠️ WEBHOOK_URL aniqlanmadi (WEBHOOK_URL yoki RAILWAY_PUBLIC_DOMAIN yo'q) — "
              "Railway'da Settings → Networking → Generate Domain qiling.", flush=True)
    try:
        # allowed_updates aniq beriladi — aks holda Telegram oldingi sozlamani
        # saqlaydi va pre_checkout_query (Stars to'lovi) kelmay qolishi mumkin.
        await app.bot.set_webhook(url=f"{WEBHOOK_URL}{webhook_path}",
                                  allowed_updates=Update.ALL_TYPES)
        if WEBHOOK_URL.startswith("https://"):
            # Chat pastidagi Mini App tugmasi — hamma foydalanuvchilar uchun
            try:
                await app.bot.set_chat_menu_button(menu_button=MenuButtonWebApp(
                    text=MINIAPP_MENU_TEXT, web_app=WebAppInfo(url=miniapp_url())))
                print(f"✅ Mini App menyu tugmasi «{MINIAPP_MENU_TEXT}»: {miniapp_url()}", flush=True)
            except Exception as e:
                print(f"⚠️ Menyu tugmasi o'rnatilmadi: {e}", flush=True)
        # Yo'lda BOT_TOKEN bor — log'ga ochiq yozilmasin
        print(f"✅ [5/5] Webhook set: {WEBHOOK_URL}/webhook/<token>", flush=True)
    except Exception as e:
        print(f"⚠️ Webhook xatolik (bot ishlaydi): {e}", flush=True)

    scheduler = AsyncIOScheduler(timezone=pytz.timezone("Asia/Tashkent"))
    # Har soat boshida ishga tushadi — ichida har bir foydalanuvchining
    # o'zi tanlagan reminder_hour'i bilan solishtiriladi (18:00/20:00/22:00)
    scheduler.add_job(send_daily_reminders, trigger="cron", minute=0,
                      args=[app.bot], id="daily_reminder", replace_existing=True)
    scheduler.add_job(send_debt_reminders, trigger="cron", hour=9, minute=0,
                      args=[app.bot], id="debt_reminder", replace_existing=True)
    scheduler.add_job(send_weekly_reports, trigger="cron", day_of_week="mon",
                      hour=9, minute=1, args=[app.bot], id="weekly_report",
                      replace_existing=True)
    scheduler.add_job(send_monthly_ai_summaries, trigger="cron", day=1, hour=9,
                      minute=2, args=[app.bot], id="monthly_ai_summary",
                      replace_existing=True)
    scheduler.add_job(send_smart_alerts, trigger="cron", hour=13, minute=0,
                      args=[app.bot], id="smart_alerts", replace_existing=True)
    # asyncpg 5 daqiqa ishlatilmagan ulanishni yopadi — keyingi so'rov
    # Supabase'ga qaytadan ulanishga (TLS + autentifikatsiya) vaqt sarflaydi
    # va Mini App/bot birinchi bosishda sekin javob beradi. Har 4 daqiqada
    # bitta yengil so'rov ulanishni iliq saqlaydi.
    scheduler.add_job(db_keepalive, trigger="interval", minutes=4,
                      id="db_keepalive", replace_existing=True)
    scheduler.start()
    print("🎉 Bot to'liq ishga tushdi!", flush=True)

    await asyncio.Event().wait()

if __name__ == "__main__":
    asyncio.run(main())
