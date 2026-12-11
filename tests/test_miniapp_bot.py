"""
tests/test_miniapp_bot.py — Mini App'ning botga ulanishi (DB shart emas):
eski "Web-kabinet" tugmasi o'rnida web_app tugma, eski xabarlardagi
web_cabinet callback'i Mini App'ga yo'naltiradi, /app sahifasi beriladi.
"""

from types import SimpleNamespace

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

import budget_bot_webhook as bot
from tests.test_payments import Recorder


def test_miniapp_button_uses_web_app(monkeypatch):
    monkeypatch.setattr(bot, "WEBHOOK_URL", "https://bot.example.com")
    b = bot.miniapp_button()
    assert b.web_app.url == "https://bot.example.com/app#rep" and b.callback_data is None


def test_miniapp_button_falls_back_without_https(monkeypatch):
    monkeypatch.setattr(bot, "WEBHOOK_URL", "")
    assert bot.miniapp_button().callback_data == "web_cabinet"


def test_menus_have_no_old_web_cabinet_button(monkeypatch):
    monkeypatch.setattr(bot, "WEBHOOK_URL", "https://bot.example.com")
    kb = bot.hisobot_keyboard()
    urls = [b.web_app.url for row in kb.inline_keyboard for b in row if b.web_app]
    assert urls == ["https://bot.example.com/app#rep"]


async def test_old_web_cabinet_callback_points_to_mini_app(monkeypatch):
    monkeypatch.setattr(bot, "WEBHOOK_URL", "https://bot.example.com")

    async def premium(_uid):
        return True
    monkeypatch.setattr(bot, "is_user_premium", premium)
    query = Recorder()
    query.data = "web_cabinet"
    query.from_user = SimpleNamespace(id=555, full_name="T")
    update = SimpleNamespace(callback_query=query, message=None, effective_user=query.from_user)
    await bot.button_handler(update, SimpleNamespace(bot=Recorder(), user_data={}))
    _, _, kw = query.last("edit_message_text")
    btn = kw["reply_markup"].inline_keyboard[0][0]
    assert btn.web_app.url == "https://bot.example.com/app#rep"


async def test_app_page_and_assets_served():
    app = web.Application()
    bot.setup_miniapp_routes(app)
    c = TestClient(TestServer(app))
    await c.start_server()
    try:
        r = await c.get("/app")
        html = await r.text()
        assert r.status == 200 and "telegram-web-app.js" in html and "/app/assets/app.js" in html
        for f in ("app.js", "app.css"):
            assert (await c.get(f"/app/assets/{f}")).status == 200
        assert (await c.get("/app/assets/../../budget_bot_webhook.py")).status in (403, 404)
    finally:
        await c.close()


def test_public_url_gets_https_scheme(monkeypatch):
    # Railway'da WEBHOOK_URL domen sifatida (https'siz) yozilgan holat
    monkeypatch.setenv("WEBHOOK_URL", "personal-budget-production.up.railway.app/")
    assert bot._resolve_public_url() == "https://personal-budget-production.up.railway.app"
    monkeypatch.setenv("WEBHOOK_URL", "https://x.example.com")
    assert bot._resolve_public_url() == "https://x.example.com"
    monkeypatch.delenv("WEBHOOK_URL")
    monkeypatch.setenv("RAILWAY_PUBLIC_DOMAIN", "abc.up.railway.app")
    assert bot._resolve_public_url() == "https://abc.up.railway.app"


def test_menu_button_text_default():
    assert bot.MINIAPP_MENU_TEXT == "Oson Byudjet AI"
