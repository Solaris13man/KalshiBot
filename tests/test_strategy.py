from __future__ import annotations

import math

import pytest

from kalshi_bot.client import Quote
from kalshi_bot.strategy import (
    WeatherHighTempStrategy,
    contract_range,
    kalshi_taker_fee,
    modeled_probability,
)
from kalshi_bot.weather import HighTempDistribution


def test_fee_formula_peaks_at_half():
    # ceil(0.07 * 0.5 * 0.5 * 100)/100 = ceil(1.75)/100 = 0.02
    assert kalshi_taker_fee(0.5) == pytest.approx(0.02)
    # Symmetric and smaller at the tails.
    assert kalshi_taker_fee(0.1) == pytest.approx(math.ceil(0.07 * 0.1 * 0.9 * 100) / 100)
    assert kalshi_taker_fee(0.9) == kalshi_taker_fee(0.1)
    # Clamped at the boundaries.
    assert kalshi_taker_fee(0.0) == 0.0
    assert kalshi_taker_fee(1.0) == 0.0


def test_contract_range_and_modeled_prob():
    market = {"ticker": "T", "floor_strike": 79, "cap_strike": 81}
    assert contract_range(market) == (79.0, 81.0)
    dist = HighTempDistribution(mean=80.0, sigma=2.0)
    # continuity correction widens to [78.5, 81.5]
    p = modeled_probability(dist, market)
    expected = dist.cdf(81.5) - dist.cdf(78.5)
    assert p == pytest.approx(expected)


def _strategy():
    return WeatherHighTempStrategy(
        min_net_edge=0.08, max_position_per_market=10.0, fee_coefficient=0.07
    )


def test_emits_yes_intent_when_underpriced():
    strat = _strategy()
    market = {"ticker": "KXHIGHNY-24JUN19-B80", "floor_strike": 79, "cap_strike": 81}
    dist = HighTempDistribution(mean=80.0, sigma=2.0)  # modeled ~0.547
    # yes_bid 0.40, no best bid 0.58 -> yes_ask 0.42, mid 0.41, spread 0.02
    quote = Quote(yes_bid=0.40, yes_ask=0.42)

    intent = strat.evaluate(
        city="NYC", station="KNYC", market=market, quote=quote, dist=dist
    )
    assert intent is not None
    assert intent.side == "yes"
    fee = kalshi_taker_fee(0.42)
    expected_net = modeled_probability(dist, market) - 0.41 - fee - 0.02 / 2
    assert intent.net_edge == pytest.approx(round(expected_net, 6))
    assert intent.net_edge > 0.08
    # Sized to the per-market cap.
    assert intent.size_contracts == int(10.0 // 0.42)
    assert intent.size_notional == pytest.approx(intent.size_contracts * 0.42)


def test_emits_no_intent_when_overpriced():
    strat = _strategy()
    market = {"ticker": "T", "floor_strike": 79, "cap_strike": 81}
    # Model says unlikely (mean far away) but market prices it high.
    dist = HighTempDistribution(mean=70.0, sigma=2.0)  # modeled ~0
    quote = Quote(yes_bid=0.55, yes_ask=0.57)  # NO is cheap & underpriced
    intent = strat.evaluate(city="NYC", station="KNYC", market=market, quote=quote, dist=dist)
    assert intent is not None
    assert intent.side == "no"
    assert intent.net_edge > 0.08


def test_gate_blocks_thin_edge():
    strat = _strategy()
    market = {"ticker": "T", "floor_strike": 79, "cap_strike": 81}
    dist = HighTempDistribution(mean=80.0, sigma=2.0)  # modeled ~0.547
    # Price it right at fair value -> edge below threshold after fees/spread.
    quote = Quote(yes_bid=0.54, yes_ask=0.56)
    intent = strat.evaluate(city="NYC", station="KNYC", market=market, quote=quote, dist=dist)
    assert intent is None


def test_no_intent_without_two_sided_market():
    strat = _strategy()
    market = {"ticker": "T", "floor_strike": 79, "cap_strike": 81}
    dist = HighTempDistribution(mean=80.0, sigma=2.0)
    quote = Quote(yes_bid=None, yes_ask=None)
    assert strat.evaluate(city="NYC", station="KNYC", market=market, quote=quote, dist=dist) is None


def test_order_payload_has_idempotent_id():
    strat = _strategy()
    market = {"ticker": "T", "floor_strike": 79, "cap_strike": 81}
    dist = HighTempDistribution(mean=80.0, sigma=2.0)
    quote = Quote(yes_bid=0.40, yes_ask=0.42)
    intent = strat.evaluate(city="NYC", station="KNYC", market=market, quote=quote, dist=dist)
    payload = intent.to_kalshi_order()
    assert payload["client_order_id"] == intent.client_order_id
    assert payload["count"] == intent.size_contracts
    assert payload["side"] == "yes"
    assert payload["yes_price_dollars"] is not None
