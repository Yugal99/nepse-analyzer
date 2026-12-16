"""Backtest the signal rules on history so you can see if they actually work on NEPSE."""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

ROUND_TRIP_COST = 0.0085  # ≈ 2×(0.36%+0.015%) commission/SEBON + DP; conservative


@dataclass
class Trade:
    entry_date: object
    exit_date: object
    entry: float
    exit: float
    ret: float  # net of costs
    bars: int
    reason: str


def run(scored: pd.DataFrame, buy_th: int, sell_th: int, max_hold: int = 30) -> list[Trade]:
    """Long-only: enter next bar's close after score >= buy_th; exit on sell signal, stop, target or time."""
    trades: list[Trade] = []
    closes = scored["close"].to_numpy()
    scores = scored["score"].to_numpy()
    stops = scored["stop_loss"].to_numpy()
    targets = scored["target"].to_numpy()
    idx = scored.index
    i, n = 0, len(scored)
    while i < n - 1:
        if scores[i] >= buy_th and not np.isnan(stops[i]):
            e_i = i + 1  # can't trade at the close that generated the signal
            entry, stop, target = closes[e_i], stops[i], targets[i]
            j, reason = e_i, "time"
            while j < n - 1 and j - e_i < max_hold:
                j += 1
                if closes[j] <= stop:
                    reason = "stop"
                    break
                if closes[j] >= target:
                    reason = "target"
                    break
                if scores[j] <= sell_th:
                    reason = "sell_signal"
                    break
            ret = closes[j] / entry - 1 - ROUND_TRIP_COST
            trades.append(Trade(idx[e_i], idx[j], float(entry), float(closes[j]), float(ret), j - e_i, reason))
            i = j + 1
        else:
            i += 1
    return trades


def summarize(trades: list[Trade]) -> dict:
    if not trades:
        return {"trades": 0, "win_rate": None, "avg_ret": None, "total_ret": None, "avg_bars": None}
    rets = np.array([t.ret for t in trades])
    return {
        "trades": len(trades),
        "win_rate": float((rets > 0).mean()),
        "avg_ret": float(rets.mean()),
        "total_ret": float(np.prod(1 + rets) - 1),
        "avg_bars": float(np.mean([t.bars for t in trades])),
    }


def component_edge(scored: pd.DataFrame, horizon: int = 10) -> pd.DataFrame:
    """For each rule: average forward return when it fires bullish vs bearish vs all days."""
    fwd = scored["close"].shift(-horizon) / scored["close"] - 1
    rows = []
    for col in [c for c in scored.columns if c.startswith("c_")]:
        bull, bear = scored[col] > 0, scored[col] < 0
        rows.append(
            {
                "rule": col[2:],
                "bull_n": int(bull.sum()),
                "bull_fwd": float(fwd[bull].mean()) if bull.any() else np.nan,
                "bear_n": int(bear.sum()),
                "bear_fwd": float(fwd[bear].mean()) if bear.any() else np.nan,
                "base_fwd": float(fwd.mean()),
            }
        )
    return pd.DataFrame(rows)
