"""Fair-value -> trade-intent strategy for daily-high-temperature markets.

For each in-scope contract we:
  1. Integrate the day's-high distribution over the contract's temperature range
     to get ``modeled_prob``.
  2. Derive ``implied_prob`` (mid) and ``spread`` from the live orderbook.
  3. Compute ``net_edge = edge - modeled_fee - spread/2`` using Kalshi's current
     fee formula expressed in probability terms.
  4. Emit a buy intent (YES if underpriced, NO if overpriced) when
     ``net_edge > MIN_NET_EDGE``, sized to ``MAX_POSITION_PER_MARKET``.
"""

from __future__ import annotations

import math
import uuid
from dataclasses import dataclass, field
from typing import Any

from .client import Quote
from .weather import HighTempDistribution

# Continuity correction: a contract for integer high == N covers [N-0.5, N+0.5).
_CC = 0.5


def kalshi_taker_fee(price: float, coefficient: float = 0.07) -> float:
    """Per-contract taker fee in dollars (== fee in probability terms).

    Verified 2026 formula: ``ceil(coefficient * P * (1-P) * 100) / 100`` — a
    parabola peaking near $0.50 and rounded up to the next cent. A YES contract
    pays $1, so this dollar fee is also the fee as a fraction of $1 notional.
    """
    p = min(max(price, 0.0), 1.0)
    raw = coefficient * p * (1.0 - p)
    return math.ceil(raw * 100.0) / 100.0


def contract_range(market: dict[str, Any]) -> tuple[float | None, float | None]:
    """Extract the (inclusive) integer temperature bounds for a contract.

    Returns ``(low, high)`` in degrees F where either may be ``None`` for an
    open-ended ("X or above" / "X or below") contract. Reads Kalshi
    ``floor_strike`` / ``cap_strike`` fields.
    """
    floor = market.get("floor_strike")
    cap = market.get("cap_strike")
    low = float(floor) if floor is not None else None
    high = float(cap) if cap is not None else None
    return low, high


def modeled_probability(dist: HighTempDistribution, market: dict[str, Any]) -> float:
    """P(contract resolves YES) under ``dist``, with continuity correction."""
    low, high = contract_range(market)
    lo = None if low is None else low - _CC
    hi = None if high is None else high + _CC
    return dist.prob_in_range(lo, hi)


@dataclass
class TradeIntent:
    """A would-be order (logged in dry-run, placed when live)."""

    city: str
    station: str
    market_ticker: str
    range_low: float | None
    range_high: float | None
    modeled_prob: float
    implied_prob: float
    spread: float
    modeled_fee: float
    net_edge: float
    side: str            # 'yes' | 'no'
    trade_price: float   # executable price in dollars for the chosen side
    size_contracts: int
    size_notional: float
    client_order_id: str = field(default_factory=lambda: str(uuid.uuid4()))

    def to_kalshi_order(self) -> dict[str, Any]:
        """Build a Kalshi order payload (limit buy at the executable price)."""
        return {
            "ticker": self.market_ticker,
            "client_order_id": self.client_order_id,
            "side": self.side,
            "action": "buy",
            "count": self.size_contracts,
            "type": "limit",
            "yes_price_dollars": str(round(self.trade_price, 3))
            if self.side == "yes"
            else None,
            "no_price_dollars": str(round(self.trade_price, 3))
            if self.side == "no"
            else None,
        }


class WeatherHighTempStrategy:
    """Turns market + orderbook + distribution into trade intents."""

    def __init__(
        self,
        *,
        min_net_edge: float,
        max_position_per_market: float,
        fee_coefficient: float = 0.07,
    ) -> None:
        self.min_net_edge = min_net_edge
        self.max_position_per_market = max_position_per_market
        self.fee_coefficient = fee_coefficient

    def evaluate(
        self,
        *,
        city: str,
        station: str,
        market: dict[str, Any],
        quote: Quote,
        dist: HighTempDistribution,
    ) -> TradeIntent | None:
        """Return a :class:`TradeIntent` if the edge clears the gate, else None."""
        implied = quote.mid
        spread = quote.spread
        if implied is None or spread is None:
            return None  # no two-sided market; skip

        modeled = modeled_probability(dist, market)
        low, high = contract_range(market)

        # Executable prices: buy YES at the ask, buy NO at (1 - yes_bid).
        yes_price = quote.yes_ask
        no_price = None if quote.yes_bid is None else (1.0 - quote.yes_bid)

        candidates: list[TradeIntent] = []

        if yes_price is not None and 0.0 < yes_price < 1.0:
            fee = kalshi_taker_fee(yes_price, self.fee_coefficient)
            net = modeled - implied - fee - spread / 2.0
            candidates.append(
                self._make_intent(
                    city, station, market, low, high, modeled, implied, spread, fee,
                    net, "yes", yes_price,
                )
            )

        if no_price is not None and 0.0 < no_price < 1.0:
            fee = kalshi_taker_fee(no_price, self.fee_coefficient)
            # NO wins when the contract resolves NO: modeled_no = 1 - modeled.
            net = (1.0 - modeled) - (1.0 - implied) - fee - spread / 2.0
            candidates.append(
                self._make_intent(
                    city, station, market, low, high, modeled, implied, spread, fee,
                    net, "no", no_price,
                )
            )

        candidates = [
            c for c in candidates if c.net_edge > self.min_net_edge and c.size_contracts > 0
        ]
        if not candidates:
            return None
        return max(candidates, key=lambda c: c.net_edge)

    def _make_intent(
        self,
        city: str,
        station: str,
        market: dict[str, Any],
        low: float | None,
        high: float | None,
        modeled: float,
        implied: float,
        spread: float,
        fee: float,
        net: float,
        side: str,
        trade_price: float,
    ) -> TradeIntent:
        contracts = int(self.max_position_per_market // trade_price) if trade_price > 0 else 0
        notional = round(contracts * trade_price, 4)
        return TradeIntent(
            city=city,
            station=station,
            market_ticker=market.get("ticker", ""),
            range_low=low,
            range_high=high,
            modeled_prob=round(modeled, 6),
            implied_prob=round(implied, 6),
            spread=round(spread, 6),
            modeled_fee=round(fee, 6),
            net_edge=round(net, 6),
            side=side,
            trade_price=trade_price,
            size_contracts=contracts,
            size_notional=notional,
        )
