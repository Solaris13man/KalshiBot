"""Thin wrapper over the Kalshi v2 REST surface.

We implement transport directly (over ``requests``) rather than delegating to
the official SDK so we own retries, the token-bucket rate limiter, 429 backoff,
and structured observability (spec §5). The public surface here is deliberately
small and could be re-pointed at ``kalshi-python`` later without callers
noticing.

Price fields: legacy integer-cent fields were removed from Kalshi payloads in
March 2026. We read the fixed-point ``*_dollars`` fields and parse them into
floats in [0, 1] (a YES contract pays $1, so a dollar price *is* an implied
probability).
"""

from __future__ import annotations

import logging
import random
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode, urlsplit

import requests

from .auth import KalshiSigner

log = logging.getLogger("kalshi_bot.client")

# Conservative Basic-tier defaults if GET /account/limits is unavailable.
DEFAULT_READ_RPS = 20.0
DEFAULT_WRITE_RPS = 10.0


class LiveTradingDisabledError(RuntimeError):
    """Raised when an order is attempted while the master switch is off."""


class TokenBucket:
    """Simple thread-safe token-bucket rate limiter."""

    def __init__(self, rate_per_sec: float, capacity: float | None = None) -> None:
        self.rate = float(rate_per_sec)
        self.capacity = float(capacity if capacity is not None else rate_per_sec)
        self._tokens = self.capacity
        self._updated = time.monotonic()
        self._lock = threading.Lock()

    def _refill(self) -> None:
        now = time.monotonic()
        elapsed = now - self._updated
        self._tokens = min(self.capacity, self._tokens + elapsed * self.rate)
        self._updated = now

    def acquire(self, tokens: float = 1.0) -> float:
        """Block until ``tokens`` are available; return the time waited."""
        waited = 0.0
        while True:
            with self._lock:
                self._refill()
                if self._tokens >= tokens:
                    self._tokens -= tokens
                    return waited
                deficit = tokens - self._tokens
                sleep_for = deficit / self.rate if self.rate > 0 else 0.05
            time.sleep(sleep_for)
            waited += sleep_for


@dataclass
class Quote:
    """Best-of-book derived from a Kalshi orderbook for one contract."""

    yes_bid: float | None
    yes_ask: float | None

    @property
    def mid(self) -> float | None:
        if self.yes_bid is None and self.yes_ask is None:
            return None
        if self.yes_bid is None:
            return self.yes_ask
        if self.yes_ask is None:
            return self.yes_bid
        return (self.yes_bid + self.yes_ask) / 2.0

    @property
    def spread(self) -> float | None:
        if self.yes_bid is None or self.yes_ask is None:
            return None
        return max(0.0, self.yes_ask - self.yes_bid)


def _to_float(value: Any) -> float | None:
    """Parse a fixed-point dollar string/number to float, tolerating None."""
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


class KalshiClient:
    """Authenticated REST client with rate limiting and retries."""

    def __init__(
        self,
        base_url: str,
        signer: KalshiSigner,
        *,
        live_trading_enabled: bool = False,
        session: requests.Session | None = None,
        max_retries: int = 4,
        timeout: float = 15.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self._path_prefix = urlsplit(self.base_url).path.rstrip("/")  # e.g. /trade-api/v2
        self._signer = signer
        self._live = live_trading_enabled
        self._session = session or requests.Session()
        self._max_retries = max_retries
        self._timeout = timeout
        self._read_bucket = TokenBucket(DEFAULT_READ_RPS)
        self._write_bucket = TokenBucket(DEFAULT_WRITE_RPS)

    # -- core transport ----------------------------------------------------
    def _request(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, Any] | None = None,
        json: Mapping[str, Any] | None = None,
        write: bool = False,
    ) -> dict[str, Any]:
        """Issue a signed request to ``path`` (relative to the API prefix)."""
        method = method.upper()
        full_path = f"{self._path_prefix}/{path.lstrip('/')}"
        url = self.base_url + "/" + path.lstrip("/")
        query = urlencode(params) if params else ""
        if query:
            url = f"{url}?{query}"

        bucket = self._write_bucket if write else self._read_bucket

        last_exc: Exception | None = None
        for attempt in range(self._max_retries + 1):
            bucket.acquire()
            # Sign the path WITHOUT the query string (verified Kalshi behavior).
            headers = self._signer.headers(method, full_path)
            headers["Content-Type"] = "application/json"
            try:
                resp = self._session.request(
                    method, url, headers=headers, json=json, timeout=self._timeout
                )
            except requests.RequestException as exc:
                last_exc = exc
                self._backoff(attempt, reason=f"network: {exc}")
                continue

            if resp.status_code == 429 or resp.status_code >= 500:
                last_exc = requests.HTTPError(f"{resp.status_code} {resp.text[:200]}")
                self._backoff(attempt, reason=f"http {resp.status_code}")
                continue

            if resp.status_code >= 400:
                raise requests.HTTPError(
                    f"Kalshi {method} {path} -> {resp.status_code}: {resp.text[:500]}"
                )
            if not resp.content:
                return {}
            return resp.json()

        raise RuntimeError(f"Kalshi {method} {path} failed after retries") from last_exc

    def _backoff(self, attempt: int, reason: str) -> None:
        if attempt >= self._max_retries:
            return
        delay = (2 ** attempt) * 0.5 + random.uniform(0, 0.5)
        log.warning("retrying Kalshi request", extra={"attempt": attempt, "reason": reason})
        time.sleep(delay)

    # -- account / limits --------------------------------------------------
    def configure_rate_limits(self) -> None:
        """Read tier limits from ``/account/limits``; fall back to Basic tier."""
        try:
            data = self._request("GET", "account/limits")
            reads = float(data.get("reads_per_second", DEFAULT_READ_RPS))
            writes = float(data.get("writes_per_second", DEFAULT_WRITE_RPS))
            self._read_bucket = TokenBucket(reads)
            self._write_bucket = TokenBucket(writes)
            log.info("rate limits configured", extra={"reads": reads, "writes": writes})
        except Exception as exc:  # noqa: BLE001 - limits are best-effort
            log.warning("using default rate limits", extra={"reason": str(exc)})

    def get_balance(self) -> dict[str, Any]:
        """Return portfolio balance (``balance`` is in dollars, fixed-point)."""
        return self._request("GET", "portfolio/balance")

    def get_positions(self) -> list[dict[str, Any]]:
        data = self._request("GET", "portfolio/positions")
        return data.get("market_positions", []) or data.get("positions", [])

    # -- markets -----------------------------------------------------------
    def get_markets(
        self,
        *,
        series_ticker: str | None = None,
        status: str | None = None,
        limit: int = 200,
        cursor: str | None = None,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {"limit": limit}
        if series_ticker:
            params["series_ticker"] = series_ticker
        if status:
            params["status"] = status
        if cursor:
            params["cursor"] = cursor
        return self._request("GET", "markets", params=params)

    def iter_markets(
        self, *, series_ticker: str | None = None, status: str | None = None
    ) -> list[dict[str, Any]]:
        """Page through all markets matching the filters."""
        out: list[dict[str, Any]] = []
        cursor: str | None = None
        while True:
            page = self.get_markets(series_ticker=series_ticker, status=status, cursor=cursor)
            out.extend(page.get("markets", []))
            cursor = page.get("cursor") or None
            if not cursor:
                break
        return out

    def get_market(self, ticker: str) -> dict[str, Any]:
        data = self._request("GET", f"markets/{ticker}")
        return data.get("market", data)

    def get_orderbook(self, ticker: str, depth: int = 10) -> dict[str, Any]:
        data = self._request("GET", f"markets/{ticker}/orderbook", params={"depth": depth})
        return data.get("orderbook", data)

    def quote_from_orderbook(self, orderbook: Mapping[str, Any]) -> Quote:
        """Derive best YES bid/ask (in dollars) from a Kalshi orderbook.

        Kalshi returns ``yes`` and ``no`` ladders of ``[price, size]`` levels.
        A NO bid at price ``p`` is equivalent to a YES offer at ``1 - p``.
        """
        yes_levels = orderbook.get("yes") or []
        no_levels = orderbook.get("no") or []

        yes_prices = [_to_float(lvl[0]) for lvl in yes_levels if lvl]
        no_prices = [_to_float(lvl[0]) for lvl in no_levels if lvl]
        yes_prices = [p for p in yes_prices if p is not None]
        no_prices = [p for p in no_prices if p is not None]

        yes_bid = max(yes_prices) if yes_prices else None
        best_no_bid = max(no_prices) if no_prices else None
        yes_ask = (1.0 - best_no_bid) if best_no_bid is not None else None
        return Quote(yes_bid=yes_bid, yes_ask=yes_ask)

    # -- orders ------------------------------------------------------------
    def place_order(self, order: Mapping[str, Any]) -> dict[str, Any]:
        """Place an order — HARD-REFUSES unless live trading is exactly enabled.

        With the switch off this raises :class:`LiveTradingDisabledError` so the
        bot is *incapable* of placing an order in dry-run mode (spec §4, §13).
        Callers log the intended order instead.
        """
        if self._live is not True:
            raise LiveTradingDisabledError(
                "LIVE_TRADING_ENABLED is not true; refusing to place order."
            )
        return self._request("POST", "portfolio/orders", json=order, write=True)

    # -- reconciliation ----------------------------------------------------
    def reconcile(self) -> dict[str, Any]:
        """Fetch live positions + balance; Kalshi is the source of truth."""
        balance = self.get_balance()
        positions = self.get_positions()
        log.info(
            "reconciled from Kalshi",
            extra={"position_count": len(positions), "balance": balance.get("balance")},
        )
        return {"balance": balance, "positions": positions}
