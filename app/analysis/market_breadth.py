"""Market-level context: regime (uptrend/downtrend), breadth, sector moves."""
from __future__ import annotations

import pandas as pd

from app.analysis.indicators import sma


def breadth_index(all_prices: pd.DataFrame) -> pd.Series:
    """Equal-weighted market proxy from every scrip's daily return (median, robust to outliers).

    all_prices: long frame with columns symbol, date, close. Works for full backfilled history
    even when official index values were not collected for those dates.
    """
    wide = all_prices.pivot_table(index="date", columns="symbol", values="close").sort_index()
    rets = wide.pct_change(fill_method=None).clip(-0.11, 0.11)  # NEPSE circuit is ±10%
    med = rets.median(axis=1).fillna(0)
    return (1 + med).cumprod() * 1000


def regime(index_series: pd.Series, n: int = 50) -> pd.Series:
    """True when the market is above its n-day average and that average is rising."""
    avg = sma(index_series, n)
    up = (index_series > avg) & (avg.diff(5) > 0)
    return up.where(avg.notna())


def advances_declines(day_prices: pd.DataFrame) -> dict[str, int]:
    chg = day_prices["close"] - day_prices["prev_close"]
    return {
        "advances": int((chg > 0).sum()),
        "declines": int((chg < 0).sum()),
        "unchanged": int((chg == 0).sum()),
    }


def sector_moves(day_prices: pd.DataFrame, sectors: dict[str, str]) -> pd.DataFrame:
    d = day_prices.copy()
    d["sector"] = d["symbol"].map(sectors).fillna("Other")
    d["chg_pct"] = (d["close"] / d["prev_close"] - 1) * 100
    g = d.groupby("sector").agg(avg_chg_pct=("chg_pct", "mean"), turnover=("turnover", "sum"), scrips=("symbol", "count"))
    return g.sort_values("avg_chg_pct", ascending=False)
