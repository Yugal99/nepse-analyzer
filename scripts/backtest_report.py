"""Market-wide backtest of the signal rules over all liquid scrips.

    python -m scripts.backtest_report                 # thresholds 40/50/60
    python -m scripts.backtest_report --thresholds 50 60 70 --split 2025-06-15

Prints, per BUY threshold: trades, win rate, average net return per trade, and the average
10-session forward return after each rule fires (vs. the all-days baseline). Use this to tune
WEIGHTS in app/analysis/signals.py and BUY_THRESHOLD/SELL_THRESHOLD in .env.
"""
from __future__ import annotations

import argparse

import numpy as np
import pandas as pd

from app.analysis import backtest, signals
from app.config import get_settings
from app.db.session import session_scope
from app.jobs import _load_prices, market_up_series


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--thresholds", type=int, nargs="+", default=[40, 50, 60])
    ap.add_argument("--days", type=int, default=1200)
    ap.add_argument("--split", type=pd.Timestamp, default=None,
                    help="also show rule edges before/after this date (robustness check), e.g. 2025-06-15")
    args = ap.parse_args()
    cfg = get_settings()

    with session_scope() as s:
        prices = _load_prices(s, since_days=args.days)
        mkt = market_up_series(s, prices)

    scored_all = {}
    for sym, g in prices.groupby("symbol"):
        g = g.sort_values("date").set_index("date")
        if len(g) < 250 or g["turnover"].median() < cfg.min_turnover_for_signal:
            continue
        scored_all[sym] = signals.score_frame(g, mkt)
    print(f"{len(scored_all)} liquid scrips, {prices['date'].min().date()} → {prices['date'].max().date()}\n")

    print(f"{'BUY ≥':>6} {'trades':>7} {'win %':>6} {'avg net %':>10} {'median %':>9} {'avg days':>8}")
    for th in args.thresholds:
        rets, bars = [], []
        for sc in scored_all.values():
            for t in backtest.run(sc, th, -th):
                rets.append(t.ret)
                bars.append(t.bars)
        if not rets:
            print(f"{th:>6} {'0':>7}")
            continue
        r = np.array(rets)
        print(f"{th:>6} {len(r):>7} {100 * (r > 0).mean():>6.1f} {100 * r.mean():>10.2f} {100 * np.median(r):>9.2f} {np.mean(bars):>8.1f}")

    edges = pd.concat([backtest.component_edge(sc).assign(symbol=sym) for sym, sc in scored_all.items()])
    agg = edges.groupby("rule").apply(
        lambda d: pd.Series({
            "bull_n": d["bull_n"].sum(),
            "bull_fwd%": 100 * np.average(d["bull_fwd"].fillna(0), weights=d["bull_n"]) if d["bull_n"].sum() else np.nan,
            "bear_n": d["bear_n"].sum(),
            "bear_fwd%": 100 * np.average(d["bear_fwd"].fillna(0), weights=d["bear_n"]) if d["bear_n"].sum() else np.nan,
            "base_fwd%": 100 * d["base_fwd"].mean(),
        }),
        include_groups=False,
    )
    print("\nAverage 10-session forward return after each rule fires (bull should beat base, bear should trail it):")
    print(agg.round(2).to_string())

    if args.split is not None:
        # An edge that flips sign between periods is noise, not signal.
        rows = []
        for sc in scored_all.values():
            fwd = sc["close"].shift(-10) / sc["close"] - 1
            for half, mask in (("before", sc.index < args.split), ("after", sc.index >= args.split)):
                f = fwd[mask]
                for col in [c for c in sc.columns if c.startswith("c_")]:
                    v = sc.loc[mask, col]
                    rows += [(col[2:], half, "bull", f[v > 0].sum(), int((v > 0).sum())),
                             (col[2:], half, "bear", f[v < 0].sum(), int((v < 0).sum())),
                             (col[2:], half, "base", f.sum(), int(f.notna().sum()))]
        d = pd.DataFrame(rows, columns=["rule", "half", "side", "sum", "n"]).groupby(["rule", "half", "side"]).sum()
        d["fwd%"] = 100 * d["sum"] / d["n"].replace(0, np.nan)
        t = d["fwd%"].unstack(["half", "side"]).round(2)
        cols = [(h, x) for h in ("before", "after") for x in ("bull", "bear", "base")]
        print(f"\nRobustness: same table split at {args.split.date()}")
        print(t[[c for c in cols if c in t.columns]].to_string())


if __name__ == "__main__":
    main()
