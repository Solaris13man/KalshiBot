"""Supabase persistence (spec §8).

The bot connects with the **service role key** (bypasses RLS) and is the only
writer. ``trade_log`` is the calibration record that proves whether the edge is
real: every order writes a row at fill time with modeled vs implied vs net_edge,
and settlement backfills the outcome.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any

from .strategy import TradeIntent

log = logging.getLogger("kalshi_bot.store")


def _utcnow_iso() -> str:
    return datetime.now(UTC).isoformat()


class SupabaseStore:
    """Thin wrapper over the supabase-py client for our two tables."""

    def __init__(self, client: Any) -> None:
        self._c = client

    @classmethod
    def from_credentials(cls, url: str, service_key: str) -> SupabaseStore:
        from supabase import create_client  # imported lazily

        return cls(create_client(url, service_key))

    # -- bot_runs ----------------------------------------------------------
    def start_run(self) -> str:
        row = {"started_at": _utcnow_iso(), "status": "running"}
        res = self._c.table("bot_runs").insert(row).execute()
        run_id = res.data[0]["id"]
        log.info("started run", extra={"run_id": run_id})
        return run_id

    def finish_run(
        self,
        run_id: str,
        *,
        status: str,
        orders_placed: int = 0,
        realized_pnl: float | None = None,
        notes: str | None = None,
    ) -> None:
        update = {
            "finished_at": _utcnow_iso(),
            "status": status,
            "orders_placed": orders_placed,
            "realized_pnl": realized_pnl,
            "notes": notes,
        }
        self._c.table("bot_runs").update(update).eq("id", run_id).execute()
        log.info("finished run", extra={"run_id": run_id, "status": status})

    # -- trade_log ---------------------------------------------------------
    def log_trade(
        self,
        run_id: str,
        intent: TradeIntent,
        *,
        fill_price: float | None,
        status: str = "filled",
    ) -> None:
        row = {
            "run_id": run_id,
            "city": intent.city,
            "station": intent.station,
            "market_ticker": intent.market_ticker,
            "range_low": intent.range_low,
            "range_high": intent.range_high,
            "modeled_prob": intent.modeled_prob,
            "implied_prob": intent.implied_prob,
            "spread": intent.spread,
            "modeled_fee": intent.modeled_fee,
            "net_edge": intent.net_edge,
            "side": intent.side,
            "size_contracts": intent.size_contracts,
            "size_notional": intent.size_notional,
            "fill_price": fill_price,
            "client_order_id": intent.client_order_id,
            "status": status,
        }
        self._c.table("trade_log").insert(row).execute()

    def mark_settled(
        self,
        client_order_id: str,
        *,
        settled_high: float,
        outcome: str,
        realized_pnl: float,
    ) -> None:
        update = {
            "status": "settled",
            "settled_high": settled_high,
            "outcome": outcome,
            "realized_pnl": realized_pnl,
        }
        self._c.table("trade_log").update(update).eq(
            "client_order_id", client_order_id
        ).execute()

    # -- queries -----------------------------------------------------------
    def open_trades(self) -> list[dict[str, Any]]:
        res = self._c.table("trade_log").select("*").eq("status", "filled").execute()
        return res.data or []

    def realized_pnl_since(self, since_iso: str) -> float:
        res = (
            self._c.table("trade_log")
            .select("realized_pnl")
            .gte("created_at", since_iso)
            .not_.is_("realized_pnl", "null")
            .execute()
        )
        return float(sum((r.get("realized_pnl") or 0.0) for r in (res.data or [])))

    def last_run_finished_at(self) -> str | None:
        res = (
            self._c.table("bot_runs")
            .select("finished_at")
            .eq("status", "ok")
            .order("finished_at", desc=True)
            .limit(1)
            .execute()
        )
        if res.data and res.data[0].get("finished_at"):
            return res.data[0]["finished_at"]
        return None
