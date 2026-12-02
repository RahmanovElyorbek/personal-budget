"""
tests/test_tg_webapp_auth.py — Telegram Mini App initData imzosi testlari
(DB va internet shart emas).
"""

import json
import time

import pytest

from services.tg_webapp_auth import InitDataError, sign_init_data, validate_init_data

TOKEN = "123456:TEST-token"
USER = {"id": 555000111, "first_name": "Elyorbek", "language_code": "uz"}


def make(**over):
    fields = {"auth_date": str(int(time.time())), "user": json.dumps(USER), "query_id": "AAH1"}
    fields.update(over)
    return sign_init_data(fields, TOKEN)


def test_valid():
    assert validate_init_data(make(), TOKEN)["id"] == USER["id"]


def test_signature_field_is_part_of_check_string():
    # Yangi Telegram klientlari "signature" maydonini ham yuboradi — u ham imzolanadi
    assert validate_init_data(make(signature="abc"), TOKEN)["id"] == USER["id"]


@pytest.mark.parametrize("mutate", [
    lambda s: s.replace("555000111", "555000112"),          # boshqa user id
    lambda s: s.replace("hash=", "hash=0"),                   # buzilgan hash
    lambda s: "&".join(p for p in s.split("&") if not p.startswith("hash=")),  # hash yo'q
])
def test_tampered_rejected(mutate):
    with pytest.raises(InitDataError):
        validate_init_data(mutate(make()), TOKEN)


def test_wrong_token_rejected():
    with pytest.raises(InitDataError):
        validate_init_data(make(), "999:OTHER")


def test_expired_rejected():
    old = make(auth_date=str(int(time.time()) - 2 * 24 * 3600))
    with pytest.raises(InitDataError):
        validate_init_data(old, TOKEN)


def test_missing_user_rejected():
    with pytest.raises(InitDataError):
        validate_init_data(sign_init_data({"auth_date": str(int(time.time()))}, TOKEN), TOKEN)


def test_empty():
    with pytest.raises(InitDataError):
        validate_init_data("", TOKEN)
