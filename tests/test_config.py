from __future__ import annotations

import base64

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from kalshi_bot.config import Settings
from kalshi_bot.secrets import MissingSecretError, load_private_key, require_env


def test_live_switch_only_true_enables(monkeypatch):
    for raw, expected in [("true", True), ("True", True), ("TRUE", True),
                          ("false", False), ("1", False), ("yes", False), ("", False)]:
        monkeypatch.setenv("LIVE_TRADING_ENABLED", raw)
        s = Settings(_env_file=None)
        assert s.live_trading_enabled is expected, raw


def test_target_cities_split(monkeypatch):
    monkeypatch.setenv("TARGET_CITIES", "NYC, Chicago ,Austin")
    s = Settings(_env_file=None)
    assert s.target_cities == ["NYC", "Chicago", "Austin"]


def test_require_env_raises_with_name(monkeypatch):
    monkeypatch.delenv("SOME_MISSING_VAR", raising=False)
    with pytest.raises(MissingSecretError) as exc:
        require_env("SOME_MISSING_VAR")
    assert "SOME_MISSING_VAR" in str(exc.value)


def test_load_private_key_from_b64(monkeypatch):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    b64 = base64.b64encode(pem).decode()
    monkeypatch.setenv("KALSHI_PRIVATE_KEY_B64", b64)
    loaded = load_private_key()
    assert loaded.key_size == 2048


def test_load_private_key_rejects_garbage(monkeypatch):
    monkeypatch.setenv("KALSHI_PRIVATE_KEY_B64", base64.b64encode(b"not a key").decode())
    with pytest.raises(MissingSecretError):
        load_private_key()
