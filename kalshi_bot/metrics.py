"""Calibration / PnL reporting from ``trade_log`` (spec §8).

Answers the questions that decide whether to scale or kill:
  * Is the model calibrated? (modeled_prob vs actual hit rate, bucketed.)
  * Did net_edge predict realized PnL?
  * What is cumulative PnL net of fees?
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

_BUCKETS = [(0.0, 0.2), (0.2, 0.4), (0.4, 0.6), (0.6, 0.8), (0.8, 1.0)]


@dataclass
class CalibrationBucket:
    low: float
    high: float
    n: int = 0
    wins: int = 0

    @property
    def predicted_mid(self) -> float:
        return (self.low + self.high) / 2.0

    @property
    def actual_hit_rate(self) -> float | None:
        return self.wins / self.n if self.n else None


@dataclass
class MetricsReport:
    n_settled: int
    cumulative_pnl: float
    edge_positive_pnl: float
    edge_negative_pnl: float
    buckets: list[CalibrationBucket] = field(default_factory=list)
    verdict: str = ""

    def render(self) -> str:
        lines = ["=== Kalshi bot calibration report ==="]
        lines.append(f"settled trades: {self.n_settled}")
        lines.append(f"cumulative PnL (net of fees): {self.cumulative_pnl:+.2f}")
        lines.append("")
        lines.append("calibration (modeled_prob bucket -> actual hit rate):")
        for b in self.buckets:
            hr = "n/a" if b.actual_hit_rate is None else f"{b.actual_hit_rate:.2f}"
            lines.append(
                f"  [{b.low:.1f},{b.high:.1f})  predicted~{b.predicted_mid:.2f}  "
                f"actual={hr}  (n={b.n})"
            )
        lines.append("")
        lines.append(f"PnL on positive-edge trades: {self.edge_positive_pnl:+.2f}")
        lines.append(f"PnL on negative-edge trades: {self.edge_negative_pnl:+.2f}")
        lines.append("")
        lines.append(f"VERDICT: {self.verdict}")
        return "\n".join(lines)


def build_report(settled_rows: list[dict[str, Any]], min_trades: int = 30) -> MetricsReport:
    """Build a :class:`MetricsReport` from settled ``trade_log`` rows.

    A row is a settled trade if it has an ``outcome`` of ``win``/``loss``.
    For YES trades the modeled probability of the taken side is ``modeled_prob``;
    for NO trades it is ``1 - modeled_prob``.
    """
    buckets = [CalibrationBucket(lo, hi) for lo, hi in _BUCKETS]
    cumulative = 0.0
    edge_pos = 0.0
    edge_neg = 0.0
    n = 0

    for r in settled_rows:
        outcome = r.get("outcome")
        if outcome not in ("win", "loss"):
            continue
        n += 1
        pnl = float(r.get("realized_pnl") or 0.0)
        cumulative += pnl

        net_edge = float(r.get("net_edge") or 0.0)
        if net_edge >= 0:
            edge_pos += pnl
        else:
            edge_neg += pnl

        modeled = float(r.get("modeled_prob") or 0.0)
        side_prob = modeled if r.get("side") == "yes" else (1.0 - modeled)
        won = 1 if outcome == "win" else 0
        for b in buckets:
            if b.low <= side_prob < b.high or (b.high == 1.0 and side_prob == 1.0):
                b.n += 1
                b.wins += won
                break

    verdict = _verdict(n, cumulative, edge_pos, min_trades)
    return MetricsReport(
        n_settled=n,
        cumulative_pnl=round(cumulative, 4),
        edge_positive_pnl=round(edge_pos, 4),
        edge_negative_pnl=round(edge_neg, 4),
        buckets=buckets,
        verdict=verdict,
    )


def _verdict(n: int, cumulative: float, edge_pos: float, min_trades: int) -> str:
    if n < min_trades:
        return f"INSUFFICIENT DATA — need {min_trades} settled trades, have {n}."
    if cumulative > 0 and edge_pos > 0:
        return "SCALE — edge is real (positive cumulative PnL, edge predicts PnL)."
    return "KILL — no demonstrated edge net of fees; do not increase size."
