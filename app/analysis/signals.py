"""Explainable rule-based signal engine.

Every component is a column with a small signed score; the total is clipped to [-100, 100].
`score_frame` is vectorised over full history, so the backtest and today's signal use the
exact same logic. Weights live in WEIGHTS so they can be tuned from backtest evidence.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from app.analysis.indicators import add_all

WEIGHTS = {
    "trend_price": 10,   # close vs SMA50
    "trend_long": 10,    # SMA50 vs SMA200
    "ema_cross": 10,     # EMA20 x EMA50 within last 3 bars
    "rsi": 15,           # oversold & turning up / overbought & turning down
    "macd": 10,          # histogram crosses zero within last 3 bars
    "volume": 10,        # volume spike in direction of the day's move
    "obv": 5,            # 10-day OBV slope
    "bollinger": 10,     # breakout from a volatility squeeze
    "regime": 10,        # market (NEPSE / breadth) trend
    "sentiment": 20,     # Claude-scored news, impact weighted
}
REGIME_DOWN_CAP = 40  # in a falling market, a stock cannot score a BUY


def _crossed_up(a: pd.Series, b: pd.Series, within: int = 3) -> pd.Series:
    up = (a > b) & (a.shift(1) <= b.shift(1))
    return up.astype(int).rolling(within, min_periods=1).max().astype(bool)


def _crossed_down(a: pd.Series, b: pd.Series, within: int = 3) -> pd.Series:
    return _crossed_up(b, a, within)


def score_frame(
    prices: pd.DataFrame,
    market_up: pd.Series | None = None,
    sentiment: pd.Series | None = None,
) -> pd.DataFrame:
    """prices: date-indexed OHLCV. market_up: bool Series by date. sentiment: float [-1,1] by date."""
    df = add_all(prices)
    W = WEIGHTS
    c = df["close"]

    df["c_trend_price"] = np.where(df["sma50"].isna(), 0, np.where(c > df["sma50"], W["trend_price"], -W["trend_price"]))
    df["c_trend_long"] = np.where(
        df["sma200"].isna(), 0, np.where(df["sma50"] > df["sma200"], W["trend_long"], -W["trend_long"])
    )
    df["c_ema_cross"] = np.select(
        [_crossed_up(df["ema20"], df["ema50"]), _crossed_down(df["ema20"], df["ema50"])],
        [W["ema_cross"], -W["ema_cross"]], 0,
    )
    r, r_prev = df["rsi14"], df["rsi14"].shift(1)
    df["c_rsi"] = np.select(
        [(r < 30) & (r > r_prev), (r > 70) & (r < r_prev), (r.between(50, 65)) & (r > r_prev)],
        [W["rsi"], -W["rsi"], W["rsi"] // 3], 0,
    )
    zero = pd.Series(0.0, index=df.index)
    df["c_macd"] = np.select(
        [_crossed_up(df["macd_hist"], zero), _crossed_down(df["macd_hist"], zero)],
        [W["macd"], -W["macd"]], 0,
    )
    spike = df["volume"] > 2 * df["vol_avg20"]
    chg = c.diff()
    df["c_volume"] = np.select([spike & (chg > 0), spike & (chg < 0)], [W["volume"], -W["volume"]], 0)
    obv_slope = df["obv"].diff(10)
    df["c_obv"] = np.select([obv_slope > 0, obv_slope < 0], [W["obv"], -W["obv"]], 0)

    squeeze = df["bb_width"] <= df["bb_width"].rolling(120, min_periods=60).quantile(0.2)
    squeeze_recent = squeeze.astype(int).rolling(5, min_periods=1).max().astype(bool)
    df["c_bollinger"] = np.select(
        [squeeze_recent & (c > df["bb_upper"]), squeeze_recent & (c < df["bb_lower"])],
        [W["bollinger"], -W["bollinger"]], 0,
    )

    if market_up is not None:
        mu = market_up.reindex(df.index).ffill()
        df["market_up"] = mu
        df["c_regime"] = np.select([mu == True, mu == False], [W["regime"] // 2, -W["regime"]], 0)  # noqa: E712
    else:
        df["market_up"] = np.nan
        df["c_regime"] = 0

    if sentiment is not None:
        sent = sentiment.reindex(df.index).fillna(0.0).clip(-1, 1)
        df["sentiment"] = sent
        df["c_sentiment"] = (sent * W["sentiment"]).round()
    else:
        df["sentiment"] = 0.0
        df["c_sentiment"] = 0

    comp_cols = [col for col in df.columns if col.startswith("c_")]
    total = df[comp_cols].sum(axis=1)
    total = total.where(~(df["market_up"] == False), total.clip(upper=REGIME_DOWN_CAP))  # noqa: E712
    df["score"] = total.clip(-100, 100)
    df["stop_loss"] = c - 2 * df["atr14"]
    df["target"] = c + 3 * df["atr14"]
    return df


REASON_TEXT = {
    "c_trend_price": ("Price above 50-day average", "Price below 50-day average"),
    "c_trend_long": ("50-day average above 200-day (uptrend)", "50-day average below 200-day (downtrend)"),
    "c_ema_cross": ("EMA20 crossed above EMA50", "EMA20 crossed below EMA50"),
    "c_rsi": ("RSI {rsi:.0f} — oversold and turning up / healthy momentum", "RSI {rsi:.0f} — overbought and turning down"),
    "c_macd": ("MACD turned positive", "MACD turned negative"),
    "c_volume": ("Volume {volx:.1f}× 20-day average on an up day", "Volume {volx:.1f}× 20-day average on a down day"),
    "c_obv": ("Accumulation (OBV rising)", "Distribution (OBV falling)"),
    "c_bollinger": ("Breakout above Bollinger band after a squeeze", "Breakdown below Bollinger band after a squeeze"),
    "c_regime": ("Overall market in uptrend", "Overall market in downtrend — buys suppressed"),
    "c_sentiment": ("Positive recent news (sentiment {sent:+.2f})", "Negative recent news (sentiment {sent:+.2f})"),
}


@dataclass
class SignalResult:
    symbol: str
    date: object
    score: float
    action: str
    close: float
    stop_loss: float | None
    target: float | None
    reasons: list[str] = field(default_factory=list)
    components: dict[str, float] = field(default_factory=dict)


def action_for(score: float, buy_th: int, sell_th: int) -> str:
    if score >= buy_th:
        return "BUY"
    if score <= sell_th:
        return "SELL"
    return "HOLD"


def latest_signal(symbol: str, scored: pd.DataFrame, buy_th: int, sell_th: int) -> SignalResult | None:
    if scored.empty or pd.isna(scored["sma50"].iloc[-1]):
        return None  # not enough history (need ~50 sessions)
    row = scored.iloc[-1]
    vals = {
        "rsi": row.get("rsi14") or 0,
        "volx": (row["volume"] / row["vol_avg20"]) if row.get("vol_avg20") else 0,
        "sent": row.get("sentiment") or 0,
    }
    reasons, comps = [], {}
    for col, (pos, neg) in REASON_TEXT.items():
        v = float(row.get(col, 0) or 0)
        comps[col[2:]] = v
        if v > 0:
            reasons.append(pos.format(**vals))
        elif v < 0:
            reasons.append(neg.format(**vals))
    score = float(row["score"])
    _f = lambda x: None if pd.isna(x) else round(float(x), 2)  # noqa: E731
    return SignalResult(
        symbol=symbol,
        date=scored.index[-1],
        score=score,
        action=action_for(score, buy_th, sell_th),
        close=float(row["close"]),
        stop_loss=_f(row["stop_loss"]),
        target=_f(row["target"]),
        reasons=reasons,
        components=comps,
    )
