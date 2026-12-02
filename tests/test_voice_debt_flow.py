"""
tests/test_voice_debt_flow.py — ovoz/matndan kelgan qarz uchun to'liq so'rov
oqimi (haqiqiy PostgreSQL kerak, Telegram soxta).

Ssenariy: "Sardorga 400 ming qarz berdim, 20 ming taksi"
  1. Qarz darhol saqlanmaydi — avval muddat so'raladi (tezkor "1 hafta").
  2. Keyin "pul qaysi hisobdan chiqdi" so'raladi -> hisob tanlanadi.
  3. Qarz muddat va hisob bilan saqlanadi, hisobdan 400 000 ayriladi.
  4. So'ng xuddi shu xabardagi taksi uchun hisob so'raladi va saqlanadi.
  + Bekor qilish hammasini tozalaydi; qarz eslatmasida "qaytardi" tugmasi bor.
"""

from datetime import datetime, timedelta
from types import SimpleNamespace

import pytz

import budget_bot_webhook as bot
from tests.conftest import USER_A, requires_db
from tests.test_payments import Recorder

pytestmark = requires_db


def ctx():
    return SimpleNamespace(bot=Recorder(), user_data={})


async def press(context, data):
    query = Recorder()
    query.data = data
    query.from_user = SimpleNamespace(id=USER_A, full_name="T")
    query.message = SimpleNamespace(photo=[], document=None)
    upd = SimpleNamespace(callback_query=query, message=None, effective_user=query.from_user)
    await bot.button_handler(upd, context)
    return query


def buttons(markup):
    return [b.callback_data for row in markup.inline_keyboard for b in row]


async def setup_balance(amount=1_000_000):
    async with bot.db_pool.acquire() as conn:
        return await conn.fetchval(
            "INSERT INTO balances (telegram_id, name, type, amount) VALUES ($1, 'Naqd', 'cash', $2) RETURNING id",
            USER_A, amount)


async def bal(bid):
    async with bot.db_pool.acquire() as conn:
        return float(await conn.fetchval("SELECT amount FROM balances WHERE id = $1", bid))


async def parse_with(monkeypatch, items, context):
    async def fake_parse(_text):
        return items
    monkeypatch.setattr(bot, "parse_voice_transactions", fake_parse)
    status = Recorder()
    status.chat_id = USER_A
    await bot._process_parsed_text(USER_A, context, "matn", status, label="Eshitdim", emoji_prefix="🎧")
    return status


async def test_voice_debt_asks_due_then_balance_then_txns(db, monkeypatch):
    bid = await setup_balance()
    c = ctx()
    await parse_with(monkeypatch, [
        {"type": "debt_gave", "amount": 400000, "person": "Sardor", "note": "Telefon uchun"},
        {"type": "expense", "amount": 20000, "category": "🚌 Transport", "note": "Taksi"},
    ], c)

    # 1) qarz hali saqlanmagan, muddat so'ralgan
    async with bot.db_pool.acquire() as conn:
        assert await conn.fetchval("SELECT COUNT(*) FROM debts WHERE telegram_id = $1", USER_A) == 0
    kw = c.bot.last("send_message")[2]
    assert "qachon qaytaradi" in kw["text"]
    assert {"dbt_q_7", "dbt_q_14", "dbt_q_30", "debt_skip_date", "dbt_cancel"} <= set(buttons(kw["reply_markup"]))

    # 2) "1 hafta" -> hisob so'raladi
    q = await press(c, "dbt_q_7")
    _, args, kw = q.last("edit_message_text")
    assert "qaysi hisobdan chiqdi" in args[0]
    assert f"debt_sel_bal_{bid}" in buttons(kw["reply_markup"])

    # 3) hisob tanlandi -> qarz muddat va hisob bilan saqlandi
    await press(c, f"debt_sel_bal_{bid}")
    async with bot.db_pool.acquire() as conn:
        d = await conn.fetchrow("SELECT * FROM debts WHERE telegram_id = $1", USER_A)
    today = datetime.now(pytz.timezone("Asia/Tashkent")).date()
    assert d["person_name"] == "Sardor" and float(d["amount"]) == 400000
    assert d["due_date"] == today + timedelta(days=7) and d["balance_id"] == bid
    assert d["note"] == "Telefon uchun"
    assert await bal(bid) == 600000

    # 4) endi taksi uchun hisob so'raladi
    kw = c.bot.last("send_message")[2]
    assert "Endi 1 ta amaliyot" in kw["text"] and f"selbal_{bid}" in buttons(kw["reply_markup"])
    await press(c, f"selbal_{bid}")
    assert await bal(bid) == 580000
    assert "debt_queue" not in c.user_data and "pending_txns" not in c.user_data


async def test_two_debts_go_one_by_one(db, monkeypatch):
    bid = await setup_balance()
    c = ctx()
    await parse_with(monkeypatch, [
        {"type": "debt_gave", "amount": 100000, "person": "Ali"},
        {"type": "debt_took", "amount": 50000, "person": "Vali"},
    ], c)
    await press(c, "debt_skip_date")
    await press(c, f"debt_sel_bal_{bid}")
    kw = c.bot.last("send_message")[2]
    assert "Vali" in kw["text"] and "qachon qaytarasiz" in kw["text"]
    q = await press(c, "debt_skip_date")
    assert "qaysi hisobga tushdi" in q.last("edit_message_text")[1][0]
    await press(c, "debt_skip_bal")
    async with bot.db_pool.acquire() as conn:
        rows = await conn.fetch("SELECT person_name, direction, balance_id FROM debts WHERE telegram_id = $1 ORDER BY id", USER_A)
    assert [(r["person_name"], r["direction"]) for r in rows] == [("Ali", "gave"), ("Vali", "took")]
    assert rows[1]["balance_id"] is None
    assert await bal(bid) == 900000


async def test_cancel_clears_everything(db, monkeypatch):
    await setup_balance()
    c = ctx()
    await parse_with(monkeypatch, [
        {"type": "debt_gave", "amount": 100000, "person": "Ali"},
        {"type": "expense", "amount": 5000, "category": "🍔 Oziq-ovqat", "note": "Non"},
    ], c)
    await press(c, "dbt_cancel")
    assert not any(k in c.user_data for k in ("debt_amount", "pending_txns", "debt_queue", "voice_debt_active"))
    async with bot.db_pool.acquire() as conn:
        assert await conn.fetchval("SELECT COUNT(*) FROM debts WHERE telegram_id = $1", USER_A) == 0


async def test_stale_quick_date_is_harmless(db):
    c = ctx()
    q = await press(c, "dbt_q_7")
    assert "eskirgan" in q.last("edit_message_text")[1][0]


async def test_reminder_has_returned_button(db, monkeypatch):
    async with bot.db_pool.acquire() as conn:
        did = await conn.fetchval(
            "INSERT INTO debts (telegram_id, person_name, amount, direction, due_date) "
            "VALUES ($1, 'Sardor', 400000, 'gave', CURRENT_DATE) RETURNING id", USER_A)
    fake = Recorder()
    await bot.send_debt_reminders(fake)
    sent = [k for n, a, k in fake.calls if n == "send_message" and k["chat_id"] == USER_A]
    assert sent and f"mark_paid_{did}" in buttons(sent[0]["reply_markup"])
