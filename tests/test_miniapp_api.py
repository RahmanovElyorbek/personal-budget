"""
tests/test_miniapp_api.py — Mini App API (/api/app/*) integratsiya testlari.

Haqiqiy PostgreSQL kerak (tests/conftest.py'ga qarang), Telegram bot esa
soxta obyekt bilan almashtiriladi. initData test BOT_TOKEN'i bilan imzolanadi.

Qamrov:
  1. initData yo'q / imzo xato / muddati o'tgan -> 401.
  2. bootstrap: premium foydalanuvchi oy ma'lumotini oladi; muddati
     tugagan foydalanuvchi faqat tariflarni ko'radi.
  3. Amaliyot qo'shish / to'liq tahrirlash (hisob almashtirish bilan) /
     o'chirish — balanslar har qadamda to'g'ri.
  4. IDOR: boshqa foydalanuvchining amaliyotini o'zgartirib bo'lmaydi.
  5. Qarzni qaytarildi deb belgilash hisobga qo'shadi; takror — 404.
  6. Admin bo'limi faqat ADMIN_ID ga.
  7. CSV chatga yuboriladi; Stars invoice havolasi to'g'ri payload bilan;
     karta cheki adminga ketadi.

Ishga tushirish: python -m pytest tests/test_miniapp_api.py -v
"""

import json
import time

import pytest
from aiohttp import FormData, web
from aiohttp.test_utils import TestClient, TestServer

from services.tg_webapp_auth import sign_init_data
from tests.conftest import USER_A, USER_B, requires_db

import budget_bot_webhook as bot

pytestmark = requires_db


class FakeBot:
    def __init__(self):
        self.calls = []

    def __getattr__(self, name):
        async def _call(*args, **kwargs):
            self.calls.append((name, kwargs))
            if name == "create_invoice_link":
                return "https://t.me/$invoice-test"
        return _call

    def last(self, name):
        return [c for c in self.calls if c[0] == name][-1][1]


def auth(uid, first_name="Test", age=0):
    init = sign_init_data({
        "auth_date": str(int(time.time()) - age),
        "user": json.dumps({"id": uid, "first_name": first_name}),
        "query_id": "AAH-test",
    }, bot.BOT_TOKEN)
    return {"Authorization": f"tma {init}"}


@pytest.fixture
async def client(db, monkeypatch):
    monkeypatch.setattr(bot, "_app_last_action", {})
    fake = FakeBot()
    monkeypatch.setattr(bot, "_tg_bot", fake)
    app = web.Application(client_max_size=12 * 1024 * 1024)
    bot.setup_miniapp_routes(app)
    c = TestClient(TestServer(app))
    await c.start_server()
    c.fake_bot = fake
    yield c
    await c.close()


async def make_balance(uid, name, amount):
    async with bot.db_pool.acquire() as conn:
        return await conn.fetchval(
            "INSERT INTO balances (telegram_id, name, type, amount) VALUES ($1, $2, 'card', $3) RETURNING id",
            uid, name, amount)


async def balance_amount(bid):
    async with bot.db_pool.acquire() as conn:
        return float(await conn.fetchval("SELECT amount FROM balances WHERE id = $1", bid))


async def expense_category_id(client, uid):
    r = await client.get("/api/app/bootstrap", headers=auth(uid))
    data = await r.json()
    return next(c["id"] for c in data["categories"] if c["type"] == "expense")


# ---------- 1: auth ----------

async def test_requires_valid_init_data(client):
    assert (await client.get("/api/app/bootstrap")).status == 401
    bad = {"Authorization": auth(USER_A)["Authorization"][:-4] + "beef"}
    assert (await client.get("/api/app/bootstrap", headers=bad)).status == 401
    old = auth(USER_A, age=3 * 24 * 3600)
    assert (await client.get("/api/app/bootstrap", headers=old)).status == 401


# ---------- 2: bootstrap ----------

async def test_bootstrap_premium_user(client):
    bid = await make_balance(USER_A, "Infinbank", 1_000_000)
    await bot.add_transaction(USER_A, "expense", 25000, "🚌 Transport", "Taksi", bid)
    r = await client.get("/api/app/bootstrap", headers=auth(USER_A, "Elyorbek"))
    assert r.status == 200
    d = await r.json()
    assert d["premium"]["active"] is True and d["user"]["name"] == "Elyorbek"
    assert d["user"]["is_admin"] is False
    assert [t["n"] for t in d["tx"]] == ["Taksi"] and d["tx"][0]["t"] == "e"
    assert d["balances"][0]["amount"] == 975000
    assert any(c["type"] == "expense" for c in d["categories"])
    assert {p["k"] for p in d["plans"]} == {"monthly", "quarterly", "yearly"}


async def test_bootstrap_expired_user_gets_only_plans(client):
    async with bot.db_pool.acquire() as conn:
        await conn.execute(
            "UPDATE users SET is_premium = FALSE, premium_until = NULL, "
            "registered_at = NOW() - INTERVAL '30 days' WHERE telegram_id = $1", USER_B)
    d = await (await client.get("/api/app/bootstrap", headers=auth(USER_B))).json()
    assert d["premium"]["active"] is False and "tx" not in d and d["plans"]
    r = await client.get("/api/app/transactions", headers=auth(USER_B))
    assert r.status == 402


# ---------- 3-4: CRUD + balances + IDOR ----------

async def test_create_update_delete_keeps_balances(client):
    b1 = await make_balance(USER_A, "Karta", 500_000)
    b2 = await make_balance(USER_A, "Naqd", 200_000)
    cid = await expense_category_id(client, USER_A)
    today = (await (await client.get("/api/app/bootstrap", headers=auth(USER_A))).json())["today"]

    r = await client.post("/api/app/transactions", headers=auth(USER_A),
                          json={"t": "e", "a": 40000, "cid": cid, "b": b1, "n": "Non", "d": today})
    assert r.status == 200, await r.text()
    tx_id = (await r.json())["transaction_id"]
    assert await balance_amount(b1) == 460000

    r = await client.put(f"/api/app/transactions/{tx_id}", headers=auth(USER_A),
                         json={"t": "e", "a": 50000, "cid": cid, "b": b2, "n": "Non, sut", "d": today})
    assert r.status == 200, await r.text()
    new_id = (await r.json())["id"]
    assert await balance_amount(b1) == 500000 and await balance_amount(b2) == 150000

    # IDOR: USER_B USER_A'ning amaliyotini o'zgartira/o'chira olmaydi
    r = await client.put(f"/api/app/transactions/{new_id}", headers=auth(USER_B),
                         json={"t": "e", "a": 1, "cid": cid, "n": "x"})
    assert r.status == 404
    assert (await client.delete(f"/api/app/transactions/{new_id}", headers=auth(USER_B))).status == 404
    assert await balance_amount(b2) == 150000

    assert (await client.delete(f"/api/app/transactions/{new_id}", headers=auth(USER_A))).status == 200
    assert await balance_amount(b2) == 200000
    lst = await (await client.get("/api/app/transactions", headers=auth(USER_A))).json()
    assert lst["tx"] == []


async def test_create_validates_amount(client):
    cid = await expense_category_id(client, USER_A)
    r = await client.post("/api/app/transactions", headers=auth(USER_A), json={"t": "e", "a": 0, "cid": cid})
    assert r.status == 400


# ---------- 5: debts ----------

async def test_debt_paid_to_balance(client):
    bid = await make_balance(USER_A, "Karta", 100_000)
    async with bot.db_pool.acquire() as conn:
        did = await conn.fetchval(
            "INSERT INTO debts (telegram_id, person_name, amount, direction) "
            "VALUES ($1, 'Sardor', 400000, 'gave') RETURNING id", USER_A)
    assert (await client.post(f"/api/app/debts/{did}/paid", headers=auth(USER_B), json={})).status == 404
    r = await client.post(f"/api/app/debts/{did}/paid", headers=auth(USER_A), json={"b": bid})
    assert r.status == 200
    assert await balance_amount(bid) == 500000
    assert (await client.post(f"/api/app/debts/{did}/paid", headers=auth(USER_A), json={})).status == 404


# ---------- 6: admin ----------

async def test_admin_only(client):
    assert (await client.get("/api/app/admin", headers=auth(USER_A))).status == 403
    r = await client.get("/api/app/admin", headers=auth(bot.ADMIN_ID))
    assert r.status == 200
    d = await r.json()
    assert len(d["newUsers"]) == 30 and len(d["txDaily"]) == 30 and d["total"] >= 2


# ---------- 7: CSV, Stars, karta ----------

async def test_export_csv_goes_to_chat(client):
    bid = await make_balance(USER_A, "Karta", 0)
    await bot.add_transaction(USER_A, "income", 6500000, "💼 Maosh", "Oylik", bid)
    r = await client.post("/api/app/export", headers=auth(USER_A), json={})
    assert r.status == 200 and (await r.json())["count"] == 1
    kw = client.fake_bot.last("send_document")
    text = kw["document"].decode("utf-8-sig")
    assert kw["chat_id"] == USER_A and text.splitlines()[0] == "Sana,Tur,Summa,Kategoriya,Hisob,Izoh"
    assert "Daromad,6500000,💼 Maosh,Karta,Oylik" in text
    # darhol qayta bosilsa — 429 (chatga spam bo'lmasin)
    assert (await client.post("/api/app/export", headers=auth(USER_A), json={})).status == 429


async def test_stars_invoice_link(client):
    r = await client.post("/api/app/pay/stars", headers=auth(USER_A), json={"plan": "yearly"})
    assert (await r.json())["link"].startswith("https://t.me/")
    kw = client.fake_bot.last("create_invoice_link")
    assert kw["currency"] == "XTR" and kw["provider_token"] == ""
    assert bot.parse_stars_payload(kw["payload"]) == ("yearly", USER_A)
    assert kw["prices"][0].amount == bot.PLANS["yearly"]["stars"]
    bad = await client.post("/api/app/pay/stars", headers=auth(USER_A), json={"plan": "weekly"})
    assert bad.status == 400


async def test_card_receipt_goes_to_admin(client, monkeypatch):
    monkeypatch.setattr(bot, "CARD_NUMBER", "8600 0000 0000 0000")
    form = FormData()
    form.add_field("plan", "monthly")
    form.add_field("file", b"\x89PNG fake", filename="chek.png", content_type="image/png")
    r = await client.post("/api/app/pay/card", headers=auth(USER_A), data=form)
    assert r.status == 200, await r.text()
    kw = client.fake_bot.last("send_photo")
    assert kw["chat_id"] == bot.ADMIN_ID and kw["photo"] == b"\x89PNG fake"
    cbs = [b.callback_data for row in kw["reply_markup"].inline_keyboard for b in row]
    assert cbs == [f"adm_confirm_{USER_A}_30", f"adm_reject_{USER_A}"]


async def test_card_disabled_without_card_number(client, monkeypatch):
    monkeypatch.setattr(bot, "CARD_NUMBER", "")
    form = FormData()
    form.add_field("plan", "monthly")
    form.add_field("file", b"x", filename="c.png", content_type="image/png")
    assert (await client.post("/api/app/pay/card", headers=auth(USER_A), data=form)).status == 400
