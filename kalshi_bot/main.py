"""Run-once entrypoint (spec §7).

``python -m kalshi_bot.main --once`` does exactly one pass and exits:

  1. Load + validate config/secrets; fail fast.
  2. Kill switch present -> log halt, ping success, exit 0.
  3. Reconcile positions + balance from Kalshi.
  4. Settle markets resolved since the last run; backfill PnL.
  5. Refresh NWS forecasts.
  6. Evaluate in-scope markets; place orders (or log intents when live is off),
     enforcing risk caps.
  7. Write a bot_runs summary row.
  8. Ping heartbeat success, exit 0.

Failure signaling:
  * Unhandled exception -> traceback, ping /fail, exit non-zero.
  * Daily-loss breach -> trip kill switch, ping success, exit 0.
"""

from __future__ import annotations

import argparse
import logging
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

from .auth import KalshiSigner
from .client import KalshiClient, LiveTradingDisabledError
from .config import Settings, get_settings
from .heartbeat import Heartbeat
from .logging_config import configure_logging
from .risk import DailyLossBreach, RiskManager, deployed_from_positions
from .secrets import load_private_key, require_env
from .store import SupabaseStore
from .strategy import TradeIntent, WeatherHighTempStrategy
from .weather import GaussianHighTempModel, NWSClient, get_city_config

log = logging.getLogger("kalshi_bot.main")


def _build_components(settings: Settings) -> tuple[KalshiClient, SupabaseStore, RiskManager]:
    key_id = require_env("KALSHI_KEY_ID")
    private_key = load_private_key()
    signer = KalshiSigner(key_id, private_key)
    client = KalshiClient(
        settings.kalshi_api_base,
        signer,
        live_trading_enabled=settings.live_trading_enabled,
    )
    store = SupabaseStore.from_credentials(
        require_env("SUPABASE_URL"), require_env("SUPABASE_SERVICE_KEY")
    )
    risk = RiskManager(
        max_position_per_market=settings.max_position_per_market,
        max_concurrent_deployed=settings.max_concurrent_deployed,
        max_daily_loss=settings.max_daily_loss,
        kill_switch_file=settings.kill_switch_file,
        live_trading_enabled=settings.live_trading_enabled,
    )
    return client, store, risk


def _midnight_iso(tz_name: str) -> str:
    tz = ZoneInfo(tz_name)
    now = datetime.now(tz)
    return now.replace(hour=0, minute=0, second=0, microsecond=0).isoformat()


def _settle_open_trades(
    client: KalshiClient, store: SupabaseStore, nws: NWSClient, settings: Settings
) -> float:
    """Settle any open trades whose market has resolved. Returns realized PnL."""
    realized = 0.0
    for row in store.open_trades():
        ticker = row["market_ticker"]
        try:
            market = client.get_market(ticker)
        except Exception as exc:  # noqa: BLE001
            log.warning(
                "could not fetch market for settlement",
                extra={"ticker": ticker, "reason": str(exc)},
            )
            continue
        if market.get("status") not in ("settled", "finalized", "closed"):
            continue

        result = market.get("result")  # 'yes' | 'no' | ''
        if result not in ("yes", "no"):
            continue

        won = (result == row["side"])
        contracts = int(row.get("size_contracts") or 0)
        price = float(row.get("fill_price") or 0.0)
        fee = float(row.get("modeled_fee") or 0.0) * contracts
        if won:
            pnl = contracts * (1.0 - price) - fee
        else:
            pnl = -contracts * price - fee

        settled_high = None
        try:
            city = next(
                (
                    c
                    for c in settings.target_cities
                    if get_city_config(c).station_id == row["station"]
                ),
                None,
            )
        except Exception:  # noqa: BLE001
            city = None
        if city:
            cfg = get_city_config(city)
            settled_high = nws.observed_high(cfg, datetime.now(ZoneInfo(cfg.tz)).date())

        store.mark_settled(
            row["client_order_id"],
            settled_high=settled_high if settled_high is not None else 0.0,
            outcome="win" if won else "loss",
            realized_pnl=round(pnl, 4),
        )
        realized += pnl
        log.info(
            "settled trade",
            extra={"ticker": ticker, "outcome": "win" if won else "loss", "pnl": pnl},
        )
    return realized


def _evaluate_and_trade(
    client: KalshiClient,
    store: SupabaseStore,
    risk: RiskManager,
    settings: Settings,
    nws: NWSClient,
    run_id: str,
    deployed_start: float,
) -> int:
    strategy = WeatherHighTempStrategy(
        min_net_edge=settings.min_net_edge,
        max_position_per_market=settings.max_position_per_market,
        fee_coefficient=settings.kalshi_fee_coefficient,
    )
    model = GaussianHighTempModel()
    deployed = deployed_start
    orders_placed = 0

    for city_name in settings.target_cities:
        try:
            cfg = get_city_config(city_name)
        except KeyError as exc:
            log.warning("skipping city", extra={"city": city_name, "reason": str(exc)})
            continue

        target_day = datetime.now(ZoneInfo(cfg.tz)).date()
        try:
            forecast_high = nws.forecast_high(cfg, target_day)
        except Exception as exc:  # noqa: BLE001
            log.warning("forecast failed", extra={"city": city_name, "reason": str(exc)})
            continue
        dist = model.build(forecast_high, lead_time_days=0.0)

        markets = client.iter_markets(series_ticker=cfg.series_ticker, status="open")
        log.info("evaluating city", extra={"city": city_name, "markets": len(markets)})

        for market in markets:
            ticker = market.get("ticker", "")
            try:
                ob = client.get_orderbook(ticker)
            except Exception as exc:  # noqa: BLE001
                log.warning("orderbook failed", extra={"ticker": ticker, "reason": str(exc)})
                continue
            quote = client.quote_from_orderbook(ob)
            intent = strategy.evaluate(
                city=city_name, station=cfg.station_id, market=market, quote=quote, dist=dist
            )
            if intent is None:
                continue

            decision = risk.check_order(intent, currently_deployed=deployed)
            if not decision.approved:
                log.info(
                    "intent rejected by risk",
                    extra={
                        "ticker": ticker,
                        "reason": decision.reason,
                        "net_edge": intent.net_edge,
                    },
                )
                continue

            if settings.live_trading_enabled:
                placed = _place_live(client, store, run_id, intent)
                if placed:
                    orders_placed += 1
                    deployed += intent.size_notional
            else:
                log.info(
                    "DRY-RUN intent (no order placed)",
                    extra={
                        "ticker": ticker,
                        "side": intent.side,
                        "net_edge": intent.net_edge,
                        "modeled_prob": intent.modeled_prob,
                        "implied_prob": intent.implied_prob,
                        "size_contracts": intent.size_contracts,
                        "size_notional": intent.size_notional,
                    },
                )
    return orders_placed


def _place_live(
    client: KalshiClient, store: SupabaseStore, run_id: str, intent: TradeIntent
) -> bool:
    try:
        resp = client.place_order(intent.to_kalshi_order())
    except LiveTradingDisabledError:
        log.error("client refused order (live switch off)", extra={"ticker": intent.market_ticker})
        return False
    except Exception as exc:  # noqa: BLE001
        log.error("order failed", extra={"ticker": intent.market_ticker, "reason": str(exc)})
        return False
    fill_price = intent.trade_price
    store.log_trade(run_id, intent, fill_price=fill_price, status="filled")
    log.info("order placed", extra={"ticker": intent.market_ticker, "order": resp.get("order_id")})
    return True


def run_once(settings: Settings | None = None) -> int:
    settings = settings or get_settings()
    heartbeat = Heartbeat(settings.healthcheck_url)

    # Kill switch short-circuit BEFORE building money-path components.
    from .risk import kill_switch_exists

    if kill_switch_exists(settings.kill_switch_file):
        log.warning("halted by kill switch", extra={"file": settings.kill_switch_file})
        heartbeat.ping_success()
        return 0

    run_id: str | None = None
    store: SupabaseStore | None = None
    try:
        client, store, risk = _build_components(settings)
        client.configure_rate_limits()
        run_id = store.start_run()

        reconciled = client.reconcile()
        deployed = deployed_from_positions(reconciled["positions"])

        nws = NWSClient()
        realized_today = store.realized_pnl_since(_midnight_iso(settings.tz))
        realized_today += _settle_open_trades(client, store, nws, settings)

        # Circuit breaker — controlled stop on daily-loss breach.
        risk.check_daily_loss(realized_today)

        orders_placed = _evaluate_and_trade(
            client, store, risk, settings, nws, run_id, deployed
        )

        store.finish_run(
            run_id,
            status="ok",
            orders_placed=orders_placed,
            realized_pnl=round(realized_today, 4),
            notes=f"live={settings.live_trading_enabled}",
        )
        heartbeat.ping_success()
        log.info(
            "run complete",
            extra={"orders_placed": orders_placed, "live": settings.live_trading_enabled},
        )
        return 0

    except DailyLossBreach as exc:
        log.error("daily loss breach — controlled stop", extra={"reason": str(exc)})
        if store and run_id:
            store.finish_run(run_id, status="halted", notes=str(exc))
        heartbeat.ping_success()  # controlled stop is not a failure
        return 0

    except Exception as exc:  # noqa: BLE001
        log.exception("unhandled error in run_once")
        if store and run_id:
            try:
                store.finish_run(run_id, status="error", notes=str(exc))
            except Exception:  # noqa: BLE001
                pass
        heartbeat.ping_fail()
        return 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Kalshi weather trading bot (run-once).")
    parser.add_argument("--once", action="store_true", help="Perform exactly one pass and exit.")
    args = parser.parse_args(argv)

    configure_logging()
    if not args.once:
        log.info("no --once flag; this bot only runs in single-pass mode. Pass --once.")
        return 2
    return run_once()


if __name__ == "__main__":
    sys.exit(main())
