from __future__ import annotations

import time

import pytest

from kalshi_bot.auth import KalshiSigner
from kalshi_bot.client import KalshiClient, LiveTradingDisabledError, Quote, TokenBucket


def test_token_bucket_throttles():
    bucket = TokenBucket(rate_per_sec=10.0, capacity=2.0)
    # First two are free (capacity), the rest must wait ~0.1s each.
    bucket.acquire()
    bucket.acquire()
    start = time.monotonic()
    bucket.acquire()
    elapsed = time.monotonic() - start
    assert elapsed >= 0.05  # had to wait for a refill


def test_place_order_refuses_when_live_off(rsa_key):
    client = KalshiClient(
        "https://api.elections.kalshi.com/trade-api/v2",
        KalshiSigner("k", rsa_key),
        live_trading_enabled=False,
    )
    with pytest.raises(LiveTradingDisabledError):
        client.place_order({"ticker": "X", "count": 1})


def test_place_order_refuses_when_live_not_exactly_true(rsa_key):
    # Defensive: truthy-but-not-True must still refuse.
    client = KalshiClient(
        "https://api.elections.kalshi.com/trade-api/v2",
        KalshiSigner("k", rsa_key),
        live_trading_enabled=1,  # type: ignore[arg-type]
    )
    with pytest.raises(LiveTradingDisabledError):
        client.place_order({"ticker": "X", "count": 1})


def test_quote_from_orderbook(rsa_key):
    client = KalshiClient(
        "https://api.elections.kalshi.com/trade-api/v2",
        KalshiSigner("k", rsa_key),
    )
    ob = {
        "yes": [["0.40", 100], ["0.39", 50]],
        "no": [["0.55", 80], ["0.54", 20]],
    }
    quote = client.quote_from_orderbook(ob)
    assert quote.yes_bid == 0.40
    # best no bid 0.55 -> yes ask = 1 - 0.55 = 0.45
    assert quote.yes_ask == pytest.approx(0.45)
    assert quote.mid == pytest.approx(0.425)
    assert quote.spread == pytest.approx(0.05)


def test_quote_handles_empty_book():
    q = Quote(yes_bid=None, yes_ask=None)
    assert q.mid is None
    assert q.spread is None


def test_request_retries_on_429(monkeypatch, rsa_key):
    client = KalshiClient(
        "https://api.elections.kalshi.com/trade-api/v2",
        KalshiSigner("k", rsa_key),
        max_retries=2,
    )
    calls = {"n": 0}

    class FakeResp:
        def __init__(self, status, body=None):
            self.status_code = status
            self._body = body or {}
            self.content = b"{}" if body is None else b'{"ok":1}'
            self.text = ""

        def json(self):
            return self._body

    def fake_request(method, url, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            return FakeResp(429)
        return FakeResp(200, {"ok": 1})

    monkeypatch.setattr(client._session, "request", fake_request)
    monkeypatch.setattr("kalshi_bot.client.time.sleep", lambda *_: None)

    out = client._request("GET", "markets")
    assert out == {"ok": 1}
    assert calls["n"] == 2  # retried once after the 429
