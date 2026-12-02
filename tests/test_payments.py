"""
tests/test_payments.py — to'lov oqimi testlari (DB SHART EMAS).

Telegram va bazani soxta (fake) obyektlar bilan almashtiradi:
  1. Admin bo'lmagan foydalanuvchi adm_confirm_ yuborsa — premium YOQILMAYDI.
  2. Admin chekli (rasm) so'rovni tasdiqlasa — caption tahrirlanadi, premium yoqiladi.
  3. Tarif tanlash: CARD_NUMBER bor/yo'q holatlari.
  4. "Kartaga to'lov qildim" -> chek rasmi -> adminga rasm bilan yetadi.
  5. Chek fayl (document) bo'lib kelsa — send_document ishlatiladi.
  6. Stars invoice parametrlari (XTR, bo'sh provider_token, narx).
  7. pre_checkout: to'g'ri/noto'g'ri summa, boshqa foydalanuvchi payload'i.
  8. successful_payment: premium yoqiladi; takroriy charge_id e'tiborsiz.

Ishga tushirish: python -m pytest tests/test_payments.py -v
"""

from datetime import datetime
from types import SimpleNamespace

import pytest

import budget_bot_webhook as bot

ADMIN = bot.ADMIN_ID
USER = 555000111


class Recorder:
    """Har qanday chaqiruvni (nom, kwargs) ko'rinishida yozib boradi."""

    def __init__(self):
        self.calls = []

    def __getattr__(self, name):
        async def _call(*args, **kwargs):
            self.calls.append((name, args, kwargs))
        return _call

    def names(self):
        return [c[0] for c in self.calls]

    def last(self, name):
        return [c for c in self.calls if c[0] == name][-1]


class FakeConn:
    def __init__(self, fetchval_results):
        self.fetchval_results = list(fetchval_results)
        self.queries = []

    async def fetchval(self, sql, *args):
        self.queries.append((sql, args))
        return self.fetchval_results.pop(0)


class FakePool:
    def __init__(self, conn):
        self.conn = conn

    def acquire(self):
        pool = self

        class _Ctx:
            async def __aenter__(self_inner):
                return pool.conn

            async def __aexit__(self_inner, *a):
                return False
        return _Ctx()


@pytest.fixture
def activated(monkeypatch):
    calls = []

    async def fake_activate(tid, days):
        calls.append((tid, days))
        return datetime(2027, 1, 1)
    monkeypatch.setattr(bot, "activate_premium", fake_activate)
    return calls


def make_callback(data, user_id, photo=False):
    query = Recorder()
    query.data = data
    query.from_user = SimpleNamespace(id=user_id, full_name="Test User")
    query.message = SimpleNamespace(photo=[object()] if photo else [], document=None)
    update = SimpleNamespace(callback_query=query, message=None,
                             effective_user=query.from_user)
    context = SimpleNamespace(bot=Recorder(), user_data={})
    return update, context, query


# ---------- payload ----------

def test_payload_roundtrip():
    p = bot.build_stars_payload("yearly", USER)
    assert bot.parse_stars_payload(p) == ("yearly", USER)


@pytest.mark.parametrize("bad", ["", "premium", "premium:weekly:1", "x:monthly:1",
                                 "premium:monthly:abc", "premium:monthly:1:2"])
def test_payload_rejects_garbage(bad):
    assert bot.parse_stars_payload(bad) is None


# ---------- 1-2: admin tasdiqlash ----------

async def test_non_admin_cannot_confirm(activated):
    update, context, query = make_callback(f"adm_confirm_{USER}_365", USER)
    await bot.button_handler(update, context)
    assert activated == []
    assert context.bot.calls == []


async def test_non_admin_cannot_reject(activated):
    update, context, query = make_callback(f"adm_reject_{USER}", USER)
    await bot.button_handler(update, context)
    assert context.bot.calls == []


async def test_admin_confirms_photo_request(activated):
    update, context, query = make_callback(f"adm_confirm_{USER}_30", ADMIN, photo=True)
    await bot.button_handler(update, context)
    assert activated == [(USER, 30)]
    assert "edit_message_caption" in query.names()
    assert "edit_message_text" not in query.names()
    assert context.bot.last("send_message")[2]["chat_id"] == USER


# ---------- 3: tarif tanlash ----------

async def test_plan_with_card(monkeypatch):
    monkeypatch.setattr(bot, "CARD_NUMBER", "8600 0000 0000 0000")
    monkeypatch.setattr(bot, "CARD_OWNER", "Test Owner")
    update, context, query = make_callback("pay_monthly", USER)
    await bot.button_handler(update, context)
    _, args, kwargs = query.last("edit_message_text")
    assert "8600 0000 0000 0000" in args[0]
    cbs = [b.callback_data for row in kwargs["reply_markup"].inline_keyboard for b in row]
    assert cbs == ["paid_pay_monthly", "paystars_monthly", "pay_plans"]


async def test_plan_without_card_shows_only_stars(monkeypatch):
    monkeypatch.setattr(bot, "CARD_NUMBER", "")
    update, context, query = make_callback("pay_yearly", USER)
    await bot.button_handler(update, context)
    _, args, kwargs = query.last("edit_message_text")
    assert "Karta" not in args[0]
    cbs = [b.callback_data for row in kwargs["reply_markup"].inline_keyboard for b in row]
    assert cbs == ["paystars_yearly", "pay_plans"]


# ---------- 4-5: chek yuborish ----------

async def test_receipt_photo_goes_to_admin():
    update, context, query = make_callback("paid_pay_quarterly", USER)
    await bot.button_handler(update, context)
    assert context.user_data["awaiting_payment_receipt"] == "quarterly"

    msg = Recorder()
    msg.photo = [SimpleNamespace(file_id="small"), SimpleNamespace(file_id="big")]
    photo_update = SimpleNamespace(message=msg, effective_user=query.from_user)
    await bot.photo_handler(photo_update, context)

    _, _, kw = context.bot.last("send_photo")
    assert kw["chat_id"] == ADMIN and kw["photo"] == "big"
    cbs = [b.callback_data for row in kw["reply_markup"].inline_keyboard for b in row]
    assert cbs == [f"adm_confirm_{USER}_90", f"adm_reject_{USER}"]
    assert "awaiting_payment_receipt" not in context.user_data
    assert "reply_text" in msg.names()


async def test_receipt_as_document():
    context = SimpleNamespace(bot=Recorder(), user_data={"awaiting_payment_receipt": "monthly"})
    msg = Recorder()
    msg.document = SimpleNamespace(file_id="doc1")
    upd = SimpleNamespace(message=msg,
                          effective_user=SimpleNamespace(id=USER, full_name="T"))
    await bot.receipt_document_handler(upd, context)
    assert context.bot.last("send_document")[2]["document"] == "doc1"


async def test_document_ignored_when_not_awaiting():
    context = SimpleNamespace(bot=Recorder(), user_data={})
    msg = Recorder()
    msg.document = SimpleNamespace(file_id="doc1")
    upd = SimpleNamespace(message=msg,
                          effective_user=SimpleNamespace(id=USER, full_name="T"))
    await bot.receipt_document_handler(upd, context)
    assert context.bot.calls == [] and msg.calls == []


# ---------- 6: Stars invoice ----------

async def test_stars_invoice():
    update, context, query = make_callback("paystars_monthly", USER)
    await bot.button_handler(update, context)
    _, _, kw = context.bot.last("send_invoice")
    assert kw["currency"] == "XTR"
    assert kw["provider_token"] == ""
    assert kw["prices"][0].amount == bot.STARS_MONTHLY
    assert bot.parse_stars_payload(kw["payload"]) == ("monthly", USER)


# ---------- 7: pre_checkout ----------

def make_precheckout(payload, amount, user_id=USER, currency="XTR"):
    q = Recorder()
    q.invoice_payload = payload
    q.total_amount = amount
    q.currency = currency
    q.from_user = SimpleNamespace(id=user_id)
    return SimpleNamespace(pre_checkout_query=q), q


@pytest.mark.parametrize("payload,amount,uid,ok", [
    (f"premium:monthly:{USER}", bot.STARS_MONTHLY, USER, True),
    (f"premium:monthly:{USER}", bot.STARS_MONTHLY - 1, USER, False),   # narx o'zgargan
    (f"premium:monthly:{USER}", bot.STARS_MONTHLY, 42, False),         # boshqa odam
    ("garbage", 1, USER, False),
])
async def test_precheckout(payload, amount, uid, ok):
    upd, q = make_precheckout(payload, amount, uid)
    await bot.precheckout_handler(upd, SimpleNamespace())
    assert q.last("answer")[2]["ok"] is ok


# ---------- 8: successful_payment ----------

def make_success(charge="ch_1"):
    msg = Recorder()
    msg.successful_payment = SimpleNamespace(
        invoice_payload=f"premium:yearly:{USER}", total_amount=bot.STARS_YEARLY,
        telegram_payment_charge_id=charge, currency="XTR")
    return SimpleNamespace(message=msg,
                           effective_user=SimpleNamespace(id=USER, full_name="T")), msg


async def test_successful_payment_activates(monkeypatch, activated):
    monkeypatch.setattr(bot, "db_pool", FakePool(FakeConn([7])))
    upd, msg = make_success()
    context = SimpleNamespace(bot=Recorder())
    await bot.successful_payment_handler(upd, context)
    assert activated == [(USER, 365)]
    assert "reply_text" in msg.names()
    assert context.bot.last("send_message")[2]["chat_id"] == ADMIN


async def test_duplicate_successful_payment_ignored(monkeypatch, activated):
    monkeypatch.setattr(bot, "db_pool", FakePool(FakeConn([None])))
    upd, msg = make_success()
    await bot.successful_payment_handler(upd, SimpleNamespace(bot=Recorder()))
    assert activated == []
    assert msg.calls == []
