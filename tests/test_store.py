from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from kalshi_bot.store import SupabaseStore
from kalshi_bot.strategy import TradeIntent


@dataclass
class FakeResult:
    data: list[dict[str, Any]]


class FakeQuery:
    """Records the last insert/update payload; returns canned select data."""

    def __init__(self, table: FakeTable) -> None:
        self._t = table

    # mutations
    def insert(self, row):
        self._t.inserted.append(row)
        # emulate Supabase returning the inserted row with a generated id
        return _Returning(FakeResult([{**row, "id": f"id-{len(self._t.inserted)}"}]))

    def update(self, payload):
        self._t.updated.append(payload)
        return _Chain(self._t, FakeResult([]))

    # reads
    def select(self, *_args, **_kw):
        return _Chain(self._t, FakeResult(self._t.select_data))


class _Chain:
    """Chainable no-op filters that eventually .execute()."""

    def __init__(self, table, result):
        self._t = table
        self._result = result
        self.not_ = self  # support `.not_.is_(...)`

    def eq(self, *_a, **_k):
        return self

    def gte(self, *_a, **_k):
        return self

    def is_(self, *_a, **_k):
        return self

    def order(self, *_a, **_k):
        return self

    def limit(self, *_a, **_k):
        return self

    def execute(self):
        return self._result


class _Returning:
    def __init__(self, result):
        self._result = result

    def execute(self):
        return self._result


class FakeTable:
    def __init__(self, select_data=None):
        self.inserted: list[dict] = []
        self.updated: list[dict] = []
        self.select_data = select_data or []

    # entrypoints used by SupabaseStore
    def insert(self, row):
        return FakeQuery(self).insert(row)

    def update(self, payload):
        return FakeQuery(self).update(payload)

    def select(self, *a, **k):
        return FakeQuery(self).select(*a, **k)


class FakeClient:
    def __init__(self, tables: dict[str, FakeTable]):
        self._tables = tables

    def table(self, name):
        return self._tables.setdefault(name, FakeTable())


def _intent():
    return TradeIntent(
        city="NYC", station="KNYC", market_ticker="T",
        range_low=79, range_high=81, modeled_prob=0.6, implied_prob=0.4,
        spread=0.02, modeled_fee=0.02, net_edge=0.15, side="yes",
        trade_price=0.4, size_contracts=10, size_notional=4.0,
        client_order_id="coid-1",
    )


def test_start_and_finish_run():
    tables = {"bot_runs": FakeTable()}
    store = SupabaseStore(FakeClient(tables))
    run_id = store.start_run()
    assert run_id == "id-1"
    assert tables["bot_runs"].inserted[0]["status"] == "running"

    store.finish_run(run_id, status="ok", orders_placed=2, realized_pnl=1.5)
    upd = tables["bot_runs"].updated[0]
    assert upd["status"] == "ok"
    assert upd["orders_placed"] == 2


def test_log_trade_writes_calibration_fields():
    tables = {"trade_log": FakeTable()}
    store = SupabaseStore(FakeClient(tables))
    store.log_trade("run-1", _intent(), fill_price=0.4)
    row = tables["trade_log"].inserted[0]
    assert row["client_order_id"] == "coid-1"
    assert row["modeled_prob"] == 0.6
    assert row["implied_prob"] == 0.4
    assert row["net_edge"] == 0.15
    assert row["fill_price"] == 0.4
    assert row["status"] == "filled"


def test_mark_settled():
    tables = {"trade_log": FakeTable()}
    store = SupabaseStore(FakeClient(tables))
    store.mark_settled("coid-1", settled_high=82, outcome="win", realized_pnl=6.0)
    upd = tables["trade_log"].updated[0]
    assert upd["status"] == "settled"
    assert upd["outcome"] == "win"
    assert upd["settled_high"] == 82


def test_realized_pnl_since_sums():
    tables = {"trade_log": FakeTable(select_data=[{"realized_pnl": 2.0}, {"realized_pnl": -1.5}])}
    store = SupabaseStore(FakeClient(tables))
    assert store.realized_pnl_since("2026-01-01T00:00:00Z") == 0.5


def test_open_trades_returns_rows():
    tables = {"trade_log": FakeTable(select_data=[{"client_order_id": "a"}])}
    store = SupabaseStore(FakeClient(tables))
    assert store.open_trades() == [{"client_order_id": "a"}]
