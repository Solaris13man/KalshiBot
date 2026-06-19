"""End-to-end dry-run of the run-once pipeline with fakes (spec §14 bullet 1).

Proves: with LIVE_TRADING_ENABLED=false the bot reconciles, builds NWS-based
probabilities, logs the intents it *would* place, writes a bot_runs row, and
exits 0 — placing ZERO orders.
"""

from __future__ import annotations

import pytest

from kalshi_bot import main as main_mod
from kalshi_bot.client import LiveTradingDisabledError, Quote
from kalshi_bot.config import Settings
from kalshi_bot.risk import RiskManager


class FakeClient:
    def __init__(self):
        self.orders_attempted = 0

    def configure_rate_limits(self):
        pass

    def reconcile(self):
        return {"balance": {"balance": "200.00"}, "positions": []}

    def iter_markets(self, *, series_ticker=None, status=None):
        # One clearly-underpriced YES market.
        return [{"ticker": f"{series_ticker}-T1", "floor_strike": 79, "cap_strike": 81}]

    def get_orderbook(self, ticker, depth=10):
        return {"yes": [["0.20", 100]], "no": [["0.78", 100]]}

    def quote_from_orderbook(self, ob):
        # Deeply underpriced YES vs a ~0.45 modeled prob -> clears the gate.
        return Quote(yes_bid=0.20, yes_ask=0.22)

    def get_market(self, ticker):
        return {"ticker": ticker, "status": "open"}

    def place_order(self, order):  # must never be called in dry-run
        self.orders_attempted += 1
        raise LiveTradingDisabledError("should not happen in dry-run")


class FakeStore:
    def __init__(self):
        self.runs = []
        self.trades = []
        self.finished = None

    def start_run(self):
        self.runs.append("run-1")
        return "run-1"

    def realized_pnl_since(self, since_iso):
        return 0.0

    def open_trades(self):
        return []

    def finish_run(self, run_id, *, status, orders_placed=0, realized_pnl=None, notes=None):
        self.finished = {"status": status, "orders_placed": orders_placed}

    def log_trade(self, *a, **k):
        self.trades.append((a, k))


class FakeNWS:
    def __init__(self, *a, **k):
        pass

    def forecast_high(self, cfg, target_day=None):
        return 80.0

    def observed_high(self, cfg, target_day):
        return 80


@pytest.fixture
def dry_run_settings(tmp_path):
    return Settings(
        _env_file=None,
        KALSHI_API_BASE="https://example/trade-api/v2",
        LIVE_TRADING_ENABLED="false",
        TARGET_CITIES="NYC",
        KILL_SWITCH_FILE=str(tmp_path / "KILL"),
        HEALTHCHECK_URL="",
        MIN_NET_EDGE=0.08,
        MAX_POSITION_PER_MARKET=10,
        MAX_CONCURRENT_DEPLOYED=120,
        MAX_DAILY_LOSS=20,
    )


def test_dry_run_full_pass_places_zero_orders(monkeypatch, dry_run_settings, caplog):
    fake_client = FakeClient()
    fake_store = FakeStore()
    risk = RiskManager(
        max_position_per_market=10,
        max_concurrent_deployed=120,
        max_daily_loss=20,
        kill_switch_file=dry_run_settings.kill_switch_file,
        live_trading_enabled=False,
    )

    monkeypatch.setattr(
        main_mod, "_build_components", lambda s: (fake_client, fake_store, risk)
    )
    monkeypatch.setattr(main_mod, "NWSClient", FakeNWS)

    with caplog.at_level("INFO"):
        rc = main_mod.run_once(dry_run_settings)

    assert rc == 0
    assert fake_client.orders_attempted == 0           # ZERO orders placed
    assert fake_store.trades == []                       # nothing logged as filled
    assert fake_store.finished == {"status": "ok", "orders_placed": 0}
    # The DRY-RUN intent was surfaced.
    assert any("DRY-RUN intent" in r.message for r in caplog.records)


def test_kill_switch_makes_run_a_noop(monkeypatch, dry_run_settings):
    open(dry_run_settings.kill_switch_file, "w").close()

    called = {"build": False}

    def _should_not_build(_s):
        called["build"] = True
        raise AssertionError("must not build components when halted")

    monkeypatch.setattr(main_mod, "_build_components", _should_not_build)
    rc = main_mod.run_once(dry_run_settings)
    assert rc == 0
    assert called["build"] is False
