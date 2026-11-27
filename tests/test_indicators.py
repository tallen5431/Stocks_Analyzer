import numpy as np
import pandas as pd

from app import indicators as ind
from app.prices import DemoProvider


def series(values, start="2024-01-01"):
    return pd.Series(values, index=pd.bdate_range(start, periods=len(values)), dtype=float)


def test_sma_and_returns():
    s = series(range(1, 301))
    assert ind.sma(s, 50).iloc[-1] == np.mean(range(251, 301))
    assert ind.pct_return(s, 1) == 300 / 299 - 1
    assert ind.pct_return(s, 1000) is None


def test_rsi_bounds_and_monotonic_up():
    up = series(range(1, 60))
    assert ind.rsi(up).iloc[-1] == 100.0
    noisy = series(100 + np.random.default_rng(0).normal(0, 1, 300).cumsum())
    r = ind.rsi(noisy).dropna()
    assert ((r >= 0) & (r <= 100)).all()


def test_ytd_uses_prior_year_close():
    s = pd.Series([100.0, 110.0, 121.0],
                  index=pd.to_datetime(["2024-12-30", "2024-12-31", "2025-01-02"]))
    assert abs(ind.ytd_return(s) - 0.1) < 1e-12


def test_recent_cross_detects_golden():
    fast = series([1, 1, 1, 3, 3])
    slow = series([2, 2, 2, 2, 2])
    assert ind.recent_cross(fast, slow) == "golden"
    assert ind.recent_cross(slow, fast) == "death"
    assert ind.recent_cross(fast, slow, within=1) is None


def test_summarize_is_json_safe():
    bars = DemoProvider().history(["AAPL", "SPY"], "2y")
    row = ind.summarize(bars["AAPL"], bars["SPY"]["Close"])
    for key in ("price", "sma200", "rsi14", "ret_1y", "rel_3m", "off_high"):
        assert isinstance(row[key], float)
    assert row["off_high"] <= 0
    assert isinstance(row["signals"], list)
    chart = ind.chart_series(bars["AAPL"])
    assert len(chart["candles"]) == len(bars["AAPL"])
