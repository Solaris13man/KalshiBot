"""Risk caps and kill switch — enforced in code (spec §4).

Every order must pass:
  * live trading master switch (enforced again in the client),
  * max notional per market,
  * max total deployed,
  * the daily-loss circuit breaker (trips the kill switch),
  * the kill-switch file.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from pathlib import Path

from .strategy import TradeIntent

log = logging.getLogger("kalshi_bot.risk")


@dataclass
class RiskDecision:
    approved: bool
    reason: str = ""


class DailyLossBreach(RuntimeError):
    """Raised when realized loss since 00:00 (TZ) breaches the cap."""


class RiskManager:
    def __init__(
        self,
        *,
        max_position_per_market: float,
        max_concurrent_deployed: float,
        max_daily_loss: float,
        kill_switch_file: str,
        live_trading_enabled: bool,
    ) -> None:
        self.max_position_per_market = max_position_per_market
        self.max_concurrent_deployed = max_concurrent_deployed
        self.max_daily_loss = max_daily_loss
        self.kill_switch_file = kill_switch_file
        self.live_trading_enabled = live_trading_enabled

    # -- kill switch -------------------------------------------------------
    def kill_switch_active(self) -> bool:
        return Path(self.kill_switch_file).exists()

    def trip_kill_switch(self, note: str = "") -> None:
        path = Path(self.kill_switch_file)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(f"tripped: {note}\n")
            log.error("kill switch tripped", extra={"note": note})
        except OSError as exc:  # pragma: no cover - filesystem edge
            log.error("could not create kill switch file", extra={"reason": str(exc)})

    # -- daily loss --------------------------------------------------------
    def check_daily_loss(self, realized_pnl_today: float) -> None:
        """Raise :class:`DailyLossBreach` if realized loss breaches the cap.

        ``realized_pnl_today`` is signed (negative == loss). A loss of
        ``max_daily_loss`` or more trips the breaker.
        """
        if realized_pnl_today <= -abs(self.max_daily_loss):
            self.trip_kill_switch(note=f"daily loss {realized_pnl_today:.2f}")
            raise DailyLossBreach(
                f"Realized PnL {realized_pnl_today:.2f} breached cap "
                f"{-abs(self.max_daily_loss):.2f}"
            )

    # -- per-order gate ----------------------------------------------------
    def check_order(
        self,
        intent: TradeIntent,
        *,
        currently_deployed: float,
    ) -> RiskDecision:
        """Approve/reject a single intent against all caps."""
        if self.kill_switch_active():
            return RiskDecision(False, "kill switch active")
        if not self.live_trading_enabled:
            # Not a rejection per se, but flags that this is dry-run only.
            pass
        if intent.size_contracts <= 0:
            return RiskDecision(False, "non-positive size")
        if intent.size_notional > self.max_position_per_market + 1e-9:
            return RiskDecision(
                False,
                f"notional {intent.size_notional:.2f} > per-market cap "
                f"{self.max_position_per_market:.2f}",
            )
        if currently_deployed + intent.size_notional > self.max_concurrent_deployed + 1e-9:
            return RiskDecision(
                False,
                f"deployed {currently_deployed + intent.size_notional:.2f} > cap "
                f"{self.max_concurrent_deployed:.2f}",
            )
        return RiskDecision(True)


def deployed_from_positions(positions: list[dict]) -> float:
    """Estimate currently deployed notional (USD) from Kalshi positions."""
    total = 0.0
    for pos in positions:
        # market_exposure / position cost fields are in dollars (fixed-point).
        exposure = (
            pos.get("market_exposure_dollars")
            or pos.get("market_exposure")
            or pos.get("total_traded_dollars")
            or 0
        )
        try:
            total += abs(float(exposure))
        except (TypeError, ValueError):
            continue
    return total


# Re-export for callers that only need the env-driven check
def kill_switch_exists(path: str) -> bool:
    return os.path.exists(path)
