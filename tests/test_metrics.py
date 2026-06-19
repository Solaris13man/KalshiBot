from __future__ import annotations

from kalshi_bot.metrics import build_report


def _row(side, modeled, outcome, pnl, net_edge):
    return {
        "side": side,
        "modeled_prob": modeled,
        "outcome": outcome,
        "realized_pnl": pnl,
        "net_edge": net_edge,
    }


def test_insufficient_data_verdict():
    rep = build_report([_row("yes", 0.6, "win", 4.0, 0.1)], min_trades=30)
    assert rep.n_settled == 1
    assert "INSUFFICIENT DATA" in rep.verdict


def test_cumulative_and_edge_split():
    rows = [
        _row("yes", 0.6, "win", 4.0, 0.1),    # positive edge, win
        _row("yes", 0.6, "loss", -6.0, -0.1),  # negative edge, loss
    ]
    rep = build_report(rows, min_trades=1)
    assert rep.cumulative_pnl == -2.0
    assert rep.edge_positive_pnl == 4.0
    assert rep.edge_negative_pnl == -6.0


def test_calibration_buckets_count_no_side():
    # NO trade: side prob = 1 - modeled = 0.7 -> bucket [0.6,0.8)
    rep = build_report([_row("no", 0.3, "win", 1.0, 0.1)], min_trades=1)
    bucket = next(b for b in rep.buckets if b.low == 0.6)
    assert bucket.n == 1
    assert bucket.wins == 1


def test_scale_verdict_when_profitable():
    rows = [_row("yes", 0.6, "win", 2.0, 0.1) for _ in range(5)]
    rep = build_report(rows, min_trades=5)
    assert "SCALE" in rep.verdict


def test_render_runs():
    rep = build_report([_row("yes", 0.6, "win", 2.0, 0.1)], min_trades=1)
    text = rep.render()
    assert "calibration report" in text
    assert "VERDICT" in text
