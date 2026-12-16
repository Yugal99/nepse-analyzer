"""Technical indicators in plain pandas (no TA-library dependency; Wilder smoothing where standard)."""
from __future__ import annotations

import numpy as np
import pandas as pd


def sma(s: pd.Series, n: int) -> pd.Series:
    return s.rolling(n, min_periods=n).mean()


def ema(s: pd.Series, n: int) -> pd.Series:
    return s.ewm(span=n, adjust=False, min_periods=n).mean()


def _wilder(s: pd.Series, n: int) -> pd.Series:
    """Wilder's smoothing exactly as charting platforms compute it: seed with the SMA of the
    first n valid values, then avg = (prev*(n-1) + x) / n."""
    vals = s.to_numpy(dtype=float)
    out = np.full(len(vals), np.nan)
    valid = np.flatnonzero(~np.isnan(vals))
    if len(valid) < n:
        return pd.Series(out, index=s.index)
    start = valid[0]
    seed_end = start + n  # assumes no gaps after the first valid value (true for price series)
    avg = np.nanmean(vals[start:seed_end])
    out[seed_end - 1] = avg
    for i in range(seed_end, len(vals)):
        x = vals[i]
        if not np.isnan(x):
            avg = (avg * (n - 1) + x) / n
        out[i] = avg
    return pd.Series(out, index=s.index)


def rsi(close: pd.Series, n: int = 14) -> pd.Series:
    delta = close.diff()
    gain = _wilder(delta.clip(lower=0), n)
    loss = _wilder(-delta.clip(upper=0), n)
    rs = gain / loss.replace(0, np.nan)
    out = 100 - 100 / (1 + rs)
    # No losses in window -> RSI 100; no gains and no losses -> 50
    fallback = pd.Series(np.where(gain > 0, 100.0, 50.0), index=close.index)
    out = out.where(loss != 0, fallback)
    return out.where(gain.notna())


def macd(close: pd.Series, fast: int = 12, slow: int = 26, signal: int = 9) -> pd.DataFrame:
    line = ema(close, fast) - ema(close, slow)
    sig = line.ewm(span=signal, adjust=False, min_periods=signal).mean()
    return pd.DataFrame({"macd": line, "macd_signal": sig, "macd_hist": line - sig})


def bollinger(close: pd.Series, n: int = 20, k: float = 2.0) -> pd.DataFrame:
    mid = sma(close, n)
    sd = close.rolling(n, min_periods=n).std(ddof=0)
    upper, lower = mid + k * sd, mid - k * sd
    return pd.DataFrame({"bb_mid": mid, "bb_upper": upper, "bb_lower": lower, "bb_width": (upper - lower) / mid})


def atr(high: pd.Series, low: pd.Series, close: pd.Series, n: int = 14) -> pd.Series:
    prev = close.shift(1)
    tr = pd.concat([high - low, (high - prev).abs(), (low - prev).abs()], axis=1).max(axis=1)
    return _wilder(tr, n)


def obv(close: pd.Series, volume: pd.Series) -> pd.Series:
    direction = np.sign(close.diff()).fillna(0)
    return (direction * volume.fillna(0)).cumsum()


def add_all(df: pd.DataFrame) -> pd.DataFrame:
    """df needs columns open/high/low/close/volume indexed by date (ascending)."""
    out = df.copy()
    c = out["close"]
    # Missing intraday OHLC (rare in history) -> fall back to close
    h = out["high"].fillna(c)
    lo = out["low"].fillna(c)
    out["sma20"], out["sma50"], out["sma200"] = sma(c, 20), sma(c, 50), sma(c, 200)
    out["ema20"], out["ema50"] = ema(c, 20), ema(c, 50)
    out["rsi14"] = rsi(c, 14)
    out = out.join(macd(c)).join(bollinger(c))
    out["atr14"] = atr(h, lo, c, 14)
    out["vol_avg20"] = sma(out["volume"], 20)
    out["obv"] = obv(c, out["volume"])
    return out
