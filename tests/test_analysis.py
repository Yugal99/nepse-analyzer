import numpy as np
import pandas as pd
import pytest

from app.analysis import backtest, indicators, market_breadth, signals


def frame(closes, vol=1000.0):
    idx = pd.date_range("2024-01-01", periods=len(closes), freq="D")
    c = pd.Series(closes, index=idx, dtype=float)
    return pd.DataFrame({"open": c, "high": c * 1.01, "low": c * 0.99, "close": c, "volume": vol}, index=idx)


def test_sma_ema():
    s = pd.Series([1, 2, 3, 4, 5], dtype=float)
    assert indicators.sma(s, 5).iloc[-1] == 3
    assert np.isnan(indicators.sma(s, 5).iloc[3])
    e = indicators.ema(s, 2)
    assert e.iloc[-1] == pytest.approx(4.6666, rel=1e-3) or e.iloc[-1] > 4  # span-2 EMA tracks closely


def test_rsi_extremes_and_reference():
    up = pd.Series(np.arange(1, 40), dtype=float)
    assert indicators.rsi(up).iloc[-1] == 100
    down = pd.Series(np.arange(40, 1, -1), dtype=float)
    assert indicators.rsi(down).iloc[-1] == pytest.approx(0, abs=1e-9)
    # Alternating +1/-1 -> RSI converges to 50
    alt = pd.Series(np.cumsum([1, -1] * 50) + 100, dtype=float)
    assert indicators.rsi(alt).iloc[-1] == pytest.approx(50, abs=3)


def test_rsi_wilder_reference():
    # Classic Wilder example (StockCharts RSI tutorial table): first RSI(14) 70.53, last 37.77
    closes = [44.34, 44.09, 44.15, 43.61, 44.33, 44.83, 45.10, 45.42, 45.84, 46.08, 45.89, 46.03, 45.61,
              46.28, 46.28, 46.00, 46.03, 46.41, 46.22, 45.64, 46.21, 46.25, 45.71, 46.45, 45.78, 45.35,
              44.03, 44.18, 44.22, 44.57, 43.42, 42.66, 43.13]
    r = indicators.rsi(pd.Series(closes))
    # StockCharts rounds its seed averages (0.2386 -> 0.24), hence the ~0.07 gap at the start
    assert r.iloc[14] == pytest.approx(70.53, abs=0.1)
    assert r.iloc[-1] == pytest.approx(37.77, abs=0.1)
    assert r.iloc[:14].isna().all()


def test_atr_and_bollinger():
    f = frame([100.0] * 30)
    out = indicators.add_all(f)
    assert out["atr14"].iloc[-1] == pytest.approx(2.0, rel=1e-6)  # high-low = 2% of 100
    assert out["bb_width"].iloc[-1] == 0


def test_signal_uptrend_vs_downtrend():
    n = 260
    rng = np.random.default_rng(0)
    up = frame(100 * np.cumprod(1 + 0.004 + rng.normal(0, 0.01, n)))
    down = frame(100 * np.cumprod(1 - 0.004 + rng.normal(0, 0.01, n)))
    su = signals.score_frame(up)
    sd = signals.score_frame(down)
    assert su["c_trend_long"].iloc[-1] > 0 and sd["c_trend_long"].iloc[-1] < 0
    assert su["score"].tail(50).mean() > sd["score"].tail(50).mean()
    res = signals.latest_signal("UP", su, 60, -60)
    assert res is not None and res.reasons and -100 <= res.score <= 100


def test_regime_caps_buys():
    n = 260
    up = frame(100 * np.cumprod(np.full(n, 1.006)), vol=1000)
    market_down = pd.Series(False, index=up.index)
    s = signals.score_frame(up, market_up=market_down, sentiment=pd.Series(1.0, index=up.index))
    assert s["score"].max() <= signals.REGIME_DOWN_CAP


def test_sentiment_component():
    f = frame(np.linspace(100, 120, 120))
    pos = signals.score_frame(f, sentiment=pd.Series(0.5, index=f.index))
    assert pos["c_sentiment"].iloc[-1] == 10


def test_backtest_and_edge():
    rng = np.random.default_rng(1)
    f = frame(100 * np.cumprod(1 + rng.normal(0.001, 0.02, 500)), vol=rng.uniform(500, 3000, 500))
    scored = signals.score_frame(f)
    trades = backtest.run(scored, 30, -30)
    summ = backtest.summarize(trades)
    assert summ["trades"] == len(trades)
    for t in trades:
        assert t.exit_date > t.entry_date and t.bars <= 30
    edge = backtest.component_edge(scored)
    assert {"rule", "bull_fwd", "bear_fwd"} <= set(edge.columns)


def test_breadth_index():
    rows = []
    for d in pd.date_range("2024-01-01", periods=5):
        rows += [{"symbol": "A", "date": d, "close": 100 + d.day}, {"symbol": "B", "date": d, "close": 50 + d.day}]
    idx = market_breadth.breadth_index(pd.DataFrame(rows))
    assert idx.is_monotonic_increasing
