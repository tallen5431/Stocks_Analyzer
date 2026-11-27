"""Pure technical-indicator functions. Input: a DataFrame of daily bars with
columns Open/High/Low/Close/Volume and an ascending DatetimeIndex.

Nothing here touches the network, so it is the easiest part to unit-test and
extend (add a function, then surface it in `summarize`).
"""
from __future__ import annotations

import math

import numpy as np
import pandas as pd

TRADING_DAYS = 252
LOOKBACKS = {"1w": 5, "1m": 21, "3m": 63, "6m": 126, "1y": 252}


def sma(close: pd.Series, n: int) -> pd.Series:
    return close.rolling(n, min_periods=n).mean()


def ema(close: pd.Series, n: int) -> pd.Series:
    return close.ewm(span=n, adjust=False, min_periods=n).mean()


def rsi(close: pd.Series, n: int = 14) -> pd.Series:
    """Wilder's RSI."""
    delta = close.diff()
    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)
    avg_gain = gain.ewm(alpha=1 / n, adjust=False, min_periods=n).mean()
    avg_loss = loss.ewm(alpha=1 / n, adjust=False, min_periods=n).mean()
    out = 100 - 100 / (1 + avg_gain / avg_loss)
    # No losses in the window: RSI is 100 by definition (avoid inf/NaN).
    out[(avg_loss == 0) & avg_gain.notna()] = 100.0
    return out


def macd(close: pd.Series, fast: int = 12, slow: int = 26, signal: int = 9) -> pd.DataFrame:
    line = ema(close, fast) - ema(close, slow)
    sig = line.ewm(span=signal, adjust=False, min_periods=signal).mean()
    return pd.DataFrame({"macd": line, "signal": sig, "hist": line - sig})


def pct_return(close: pd.Series, bars: int) -> float | None:
    if len(close) <= bars:
        return None
    return float(close.iloc[-1] / close.iloc[-1 - bars] - 1)


def ytd_return(close: pd.Series) -> float | None:
    if close.empty:
        return None
    year = close.index[-1].year
    prior = close[close.index.year < year]
    # Base on the last close of the previous year; fall back to the first bar of
    # this year when history doesn't reach back that far.
    base = prior.iloc[-1] if not prior.empty else close[close.index.year == year].iloc[0]
    return float(close.iloc[-1] / base - 1)


def annualized_volatility(close: pd.Series, window: int = 60) -> float | None:
    rets = np.log(close).diff().dropna().tail(window)
    if len(rets) < 2:
        return None
    return float(rets.std() * math.sqrt(TRADING_DAYS))


def recent_cross(fast: pd.Series, slow: pd.Series, within: int = 10) -> str | None:
    """'golden' / 'death' if fast crossed slow within the last `within` bars."""
    diff = (fast - slow).dropna()
    if len(diff) < 2:
        return None
    sign = np.sign(diff)
    flips = sign.ne(sign.shift()) & sign.shift().notna()
    recent = flips.tail(within)
    if not recent.any():
        return None
    last_flip = recent[recent].index[-1]
    return "golden" if sign.loc[last_flip] > 0 else "death"


def _f(x) -> float | None:
    """Float or None (JSON-safe; NaN becomes None)."""
    if x is None:
        return None
    x = float(x)
    return None if math.isnan(x) or math.isinf(x) else x


def summarize(bars: pd.DataFrame, benchmark_close: pd.Series | None = None) -> dict:
    """One row of screener metrics for a symbol."""
    close = bars["Close"].dropna()
    if len(close) < 2:
        return {}
    last = close.iloc[-1]
    s50, s200 = sma(close, 50), sma(close, 200)
    r = rsi(close)
    year = close.tail(TRADING_DAYS)
    hi, lo = year.max(), year.min()

    row = {
        "price": _f(last),
        "as_of": close.index[-1].strftime("%Y-%m-%d"),
        "chg_1d": _f(pct_return(close, 1)),
        **{f"ret_{k}": _f(pct_return(close, n)) for k, n in LOOKBACKS.items()},
        "ret_ytd": _f(ytd_return(close)),
        "sma50": _f(s50.iloc[-1]),
        "sma200": _f(s200.iloc[-1]),
        "rsi14": _f(r.iloc[-1]),
        "high_52w": _f(hi),
        "low_52w": _f(lo),
        "off_high": _f(last / hi - 1),
        "vol_60d": _f(annualized_volatility(close)),
        "avg_volume": _f(bars["Volume"].tail(20).mean()) if "Volume" in bars else None,
        "cross": recent_cross(s50, s200),
    }
    if benchmark_close is not None and row["ret_3m"] is not None:
        b = pct_return(benchmark_close.dropna(), LOOKBACKS["3m"])
        row["rel_3m"] = _f(row["ret_3m"] - b) if b is not None else None
    row["signals"] = signals(row)
    return row


def signals(row: dict) -> list[str]:
    """Plain-language tags shown as chips in the UI."""
    tags = []
    price, s200, rsi14 = row.get("price"), row.get("sma200"), row.get("rsi14")
    if price is not None and s200 is not None:
        tags.append("above 200D" if price > s200 else "below 200D")
    if row.get("cross") == "golden":
        tags.append("golden cross")
    elif row.get("cross") == "death":
        tags.append("death cross")
    if rsi14 is not None:
        if rsi14 < 30:
            tags.append("oversold")
        elif rsi14 > 70:
            tags.append("overbought")
    if row.get("off_high") is not None and row["off_high"] > -0.03:
        tags.append("near 52w high")
    return tags


def chart_series(bars: pd.DataFrame) -> dict:
    """Bars plus overlay series for the detail chart."""
    close = bars["Close"]
    s50, s200, r, m = sma(close, 50), sma(close, 200), rsi(close), macd(close)

    def line(s: pd.Series):
        return [{"time": t.strftime("%Y-%m-%d"), "value": round(float(v), 4)}
                for t, v in s.dropna().items()]

    candles = [
        {"time": t.strftime("%Y-%m-%d"), "open": float(o), "high": float(h),
         "low": float(l), "close": float(c)}
        for t, o, h, l, c in zip(bars.index, bars["Open"], bars["High"], bars["Low"], close)
        if not any(math.isnan(float(x)) for x in (o, h, l, c))
    ]
    return {
        "candles": candles,
        "sma50": line(s50),
        "sma200": line(s200),
        "rsi14": line(r),
        "macd": line(m["macd"]),
        "macd_signal": line(m["signal"]),
    }
