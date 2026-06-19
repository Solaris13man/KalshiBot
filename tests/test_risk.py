from __future__ import annotations

import pytest

from kalshi_bot.risk import DailyLossBreach, RiskManager
from kalshi_bot.strategy import TradeIntent


def _intent(notional: float, contracts: int = 10) -> TradeIntent:
    return TradeIntent(
        city="NYC",
        station="KNYC",
        market_ticker="T",
        range_low=79,
        range_high=81,
        modeled_prob=0.6,
        implied_prob=0.4,
        spread=0.02,
        modeled_fee=0.02,
        net_edge=0.15,
        side="yes",
        trade_price=notional / contracts if contracts else 0.0,
        size_contracts=contracts,
        size_notional=notional,
    )


def _rm(tmp_path):
    return RiskManager(
        max_position_per_market=10.0,
        max_concurrent_deployed=120.0,
        max_daily_loss=20.0,
        kill_switch_file=str(tmp_path / "KILL"),
        live_trading_enabled=True,
    )


def test_approves_normal_order(tmp_path):
    rm = _rm(tmp_path)
    assert rm.check_order(_intent(9.0), currently_deployed=0.0).approved


def test_rejects_oversize_per_market(tmp_path):
    rm = _rm(tmp_path)
    d = rm.check_order(_intent(11.0), currently_deployed=0.0)
    assert not d.approved
    assert "per-market cap" in d.reason


def test_rejects_over_deployed(tmp_path):
    rm = _rm(tmp_path)
    d = rm.check_order(_intent(10.0), currently_deployed=115.0)
    assert not d.approved
    assert "cap" in d.reason


def test_rejects_when_kill_switch_present(tmp_path):
    rm = _rm(tmp_path)
    rm.trip_kill_switch("test")
    d = rm.check_order(_intent(5.0), currently_deployed=0.0)
    assert not d.approved
    assert "kill switch" in d.reason


def test_rejects_nonpositive_size(tmp_path):
    rm = _rm(tmp_path)
    d = rm.check_order(_intent(0.0, contracts=0), currently_deployed=0.0)
    assert not d.approved


def test_daily_loss_breach_trips_switch(tmp_path):
    rm = _rm(tmp_path)
    with pytest.raises(DailyLossBreach):
        rm.check_daily_loss(-20.0)
    assert rm.kill_switch_active()


def test_daily_loss_within_cap_is_fine(tmp_path):
    rm = _rm(tmp_path)
    rm.check_daily_loss(-19.99)  # must not raise
    assert not rm.kill_switch_active()
