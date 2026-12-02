"""
services/tg_webapp_auth.py — Telegram Mini App `initData` tekshiruvi.

Mini App Telegram ichida ochilganda Telegram sahifaga `initData` satrini beradi
(foydalanuvchi ma'lumoti + `hash`). Sahifa uni har API so'roviga
`Authorization: tma <initData>` sarlavhasi bilan yuboradi. Server esa imzoni
bot tokeni bilan tekshiradi — soxta foydalanuvchi ID'si bilan kirib bo'lmaydi.

Algoritm (core.telegram.org/bots/webapps#validating-data-received-via-the-mini-app):
  data_check_string = "hash"dan boshqa barcha maydonlar, kalit bo'yicha
                      tartiblangan, "kalit=qiymat" ko'rinishida "\\n" bilan
  secret_key        = HMAC_SHA256(key="WebAppData", msg=bot_token)
  hash              = hex(HMAC_SHA256(key=secret_key, msg=data_check_string))
"""

import hashlib
import hmac
import json
import time
from urllib.parse import parse_qsl

# initData qancha vaqt amal qiladi. Mini App ochiq turgan paytda foydalanuvchi
# uni qayta ochmasligi mumkin — bir sutka yetarli va xavfsiz.
DEFAULT_MAX_AGE = 24 * 3600


class InitDataError(Exception):
    """initData yaroqsiz: imzo xato, muddati o'tgan yoki maydon yo'q."""


def _secret_key(bot_token: str) -> bytes:
    return hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()


def sign_init_data(fields: dict, bot_token: str) -> str:
    """Test va demo uchun: berilgan maydonlardan imzolangan initData satri."""
    from urllib.parse import urlencode
    dcs = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
    h = hmac.new(_secret_key(bot_token), dcs.encode(), hashlib.sha256).hexdigest()
    return urlencode({**fields, "hash": h})


def validate_init_data(init_data: str, bot_token: str,
                       max_age: int = DEFAULT_MAX_AGE, now: float = None) -> dict:
    """Imzoni tekshiradi va Telegram `user` obyektini (dict) qaytaradi.
    Yaroqsiz bo'lsa InitDataError ko'taradi."""
    if not init_data or not bot_token:
        raise InitDataError("initData yo'q")
    pairs = parse_qsl(init_data, keep_blank_values=True, strict_parsing=False)
    data = dict(pairs)
    received = data.pop("hash", None)
    if not received:
        raise InitDataError("hash yo'q")

    dcs = "\n".join(f"{k}={v}" for k, v in sorted(data.items()))
    expected = hmac.new(_secret_key(bot_token), dcs.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, received):
        raise InitDataError("imzo mos kelmadi")

    try:
        auth_date = int(data.get("auth_date", "0"))
    except ValueError:
        raise InitDataError("auth_date noto'g'ri")
    now = time.time() if now is None else now
    if max_age and (auth_date <= 0 or now - auth_date > max_age):
        raise InitDataError("initData muddati o'tgan")

    try:
        user = json.loads(data.get("user", ""))
    except ValueError:
        raise InitDataError("user maydoni noto'g'ri")
    if not isinstance(user, dict) or not isinstance(user.get("id"), int):
        raise InitDataError("user.id yo'q")
    return user
