"""
tests/test_sverka.py — /sverka: hisoblarni haqiqiy pul bilan tenglashtirish.

Ssenariy: botda Naqd 1 250 000, aslida 980 000 (270 000 xarajat yozilmay
qolgan); Karta to'g'ri. Farq "yozilmagan xarajat" sifatida yoziladi —
balans ham, statistika ham to'g'ri bo'ladi. Boshqa holatlar: faqat balansni
to'g'rilash (tranzaksiyasiz), teng summa, eskirgan tugma, summani o'qish.
"""

from types import SimpleNamespace

import pytest

import budget_bot_webhook as bot
from tests.conftest import USER_A, requires_db
from tests.test_payments import Recorder


@pytest.mark.parametrize("text,val", [
    ("1 250 000", 1250000), ("980 ming", 980000), ("1,5 mln", 1500000), ("350k", 350000),
    ("1.250.000", 1250000), ("500000 so'm", 500000), ("abc", None), ("", None),
])
def test_parse_money_text(text, val):
    assert bot.parse_money_text(text) == val


def ctx():
    return SimpleNamespace(bot=Recorder(), user_data={})


async def type_text(context, text):
    msg = Recorder()
    msg.text = text
    upd = SimpleNamespace(message=msg, effective_user=SimpleNamespace(id=USER_A, first_name="T"))
    await bot.message_handler(upd, context)
    return msg


async def press(context, data):
    q = Recorder()
    q.data = data
    q.from_user = SimpleNamespace(id=USER_A, full_name="T")
    q.message = SimpleNamespace(photo=[], document=None)
    await bot.button_handler(SimpleNamespace(callback_query=q, message=None, effective_user=q.from_user), context)
    return q


def btns(markup):
    return [b.callback_data for row in markup.inline_keyboard for b in row]


async def balances():
    async with bot.db_pool.acquire() as conn:
        await conn.execute("DELETE FROM balances WHERE telegram_id = $1", USER_A)
        naqd = await conn.fetchval("INSERT INTO balances (telegram_id, name, type, amount) VALUES ($1,'Naqd','cash',1250000) RETURNING id", USER_A)
        karta = await conn.fetchval("INSERT INTO balances (telegram_id, name, type, amount) VALUES ($1,'Karta','card',500000) RETURNING id", USER_A)
    return naqd, karta


async def amount(bid):
    async with bot.db_pool.acquire() as conn:
        return float(await conn.fetchval("SELECT amount FROM balances WHERE id = $1", bid))




@requires_db
async def test_missing_expense_recorded(db):
    naqd, karta = await balances()
    c = ctx()
    start = Recorder()
    await bot.sverka_command(SimpleNamespace(message=start, effective_user=SimpleNamespace(id=USER_A)), c)
    assert "Naqd" in start.calls[-1][1][0] and "rec_ok" in btns(start.calls[-1][2]["reply_markup"])

    m = await type_text(c, "980 ming")
    _, args, kw = m.last("reply_text")
    assert "270,000" in args[0] and "kam" in args[0]
    assert btns(kw["reply_markup"]) == ["rec_as_tx", "rec_only_bal", "rec_cancel"]

    await press(c, "rec_as_tx")
    assert await amount(naqd) == 980000
    async with bot.db_pool.acquire() as conn:
        tx = await conn.fetchrow("SELECT type, amount, note, category_id, balance_id FROM transactions WHERE telegram_id = $1", USER_A)
    assert tx["type"] == "expense" and float(tx["amount"]) == 270000 and tx["balance_id"] == naqd
    assert tx["note"].startswith("Sverka") and tx["category_id"] is not None

    # keyingisi — Karta so'raladi, "to'g'ri" bosiladi -> yakuniy xulosa
    assert "Karta" in c.bot.last("send_message")[1][1]
    await press(c, "rec_ok")
    final = c.bot.last("send_message")[1][1]
    assert "tenglashdi" in final and "980,000" in final
    assert await amount(karta) == 500000
    assert "rec_queue" not in c.user_data


@requires_db
async def test_only_balance_no_transaction(db):
    naqd, karta = await balances()
    c = ctx()
    await bot.start_reconcile(USER_A, c, Recorder().reply_text)
    await press(c, "rec_ok")                 # Naqd'ni o'tkazib yuboramiz
    m = await type_text(c, "600000")         # Karta: 100 000 ko'p
    assert "ko'p" in m.last("reply_text")[1][0]
    await press(c, "rec_only_bal")
    assert await amount(karta) == 600000 and await amount(naqd) == 1250000
    async with bot.db_pool.acquire() as conn:
        assert await conn.fetchval("SELECT COUNT(*) FROM transactions WHERE telegram_id = $1", USER_A) == 0


@requires_db
async def test_equal_amount_and_bad_input(db):
    naqd, _ = await balances()
    c = ctx()
    await bot.start_reconcile(USER_A, c, Recorder().reply_text)
    m = await type_text(c, "salom")
    assert "tushunmadim" in m.last("reply_text")[1][0]
    m = await type_text(c, "1 250 000")
    assert "to'g'ri ekan" in m.calls[0][1][0]
    assert c.user_data["rec_queue"] and len(c.user_data["rec_queue"]) == 1


@requires_db
async def test_stale_button_and_menu_entry(db):
    await balances()
    q = await press(ctx(), "rec_as_tx")
    assert "eskirgan" in q.last("edit_message_text")[1][0]
    q = await press(ctx(), "balances")
    assert "rec_start" in btns(q.last("edit_message_text")[2]["reply_markup"])
