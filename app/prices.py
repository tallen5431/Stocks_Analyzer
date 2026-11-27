"""Daily price history: providers + a SQLite cache.

Providers implement `history(symbols, period) -> {symbol: DataFrame}` where each
DataFrame has Open/High/Low/Close/Volume columns and an ascending DatetimeIndex.
Swap or add providers (Polygon, Alpha Vantage, Tiingo...) here without touching
the rest of the app.
"""
from __future__ import annotations

import sqlite3
import time
import zlib

import numpy as np
import pandas as pd

from . import config

FIELDS = ["Open", "High", "Low", "Close", "Volume"]


class YFinanceProvider:
    """Free Yahoo Finance data via yfinance. No API key; unofficial, so be gentle."""

    def history(self, symbols: list[str], period: str) -> dict[str, pd.DataFrame]:
        import yfinance as yf

        out: dict[str, pd.DataFrame] = {}
        # Chunk so one bad batch doesn't sink a whole S&P 500 refresh.
        for i in range(0, len(symbols), 100):
            chunk = symbols[i:i + 100]
            raw = yf.download(chunk, period=period, interval="1d", auto_adjust=True,
                              group_by="ticker", threads=True, progress=False)
            for sym in chunk:
                try:
                    df = raw[sym] if isinstance(raw.columns, pd.MultiIndex) else raw
                except KeyError:
                    continue
                df = df[[c for c in FIELDS if c in df.columns]].dropna(subset=["Close"])
                if not df.empty:
                    df.index = pd.DatetimeIndex(df.index).tz_localize(None)
                    out[sym] = df
        return out


class DemoProvider:
    """Deterministic synthetic random walks — works offline, used by tests."""

    def history(self, symbols: list[str], period: str) -> dict[str, pd.DataFrame]:
        years = {"5d": 1, "1y": 1, "2y": 2, "5y": 5, "10y": 10}.get(period, 2)
        # Always simulate 10 years and keep the tail, so every period of a symbol
        # is the same price path (2y is the last 2 years of the 10y series).
        full = pd.bdate_range(end=pd.Timestamp.today().normalize(), periods=252 * 10)
        out = {}
        for sym in symbols:
            rng = np.random.default_rng(zlib.crc32(sym.encode()))
            drift, vol = rng.uniform(-0.0002, 0.0012), rng.uniform(0.010, 0.025)
            n = len(full)
            if sym.startswith("^"):  # volatility index: mean-reverting around ~18
                x = np.zeros(n)
                for i in range(1, n):
                    x[i] = x[i - 1] * 0.97 + rng.normal(0, 0.06)
                close = 18 * np.exp(x)
            else:
                close = rng.uniform(40, 400) * np.exp(np.cumsum(rng.normal(drift, vol, n)))
            open_ = close * (1 + rng.normal(0, vol / 3, n))
            high = np.maximum(open_, close) * (1 + np.abs(rng.normal(0, vol / 2, n)))
            low = np.minimum(open_, close) * (1 - np.abs(rng.normal(0, vol / 2, n)))
            volume = rng.integers(1_000_000, 50_000_000, n).astype(float)
            keep = slice(n - 252 * years, n)
            idx = full[keep]
            open_, high, low, close, volume = open_[keep], high[keep], low[keep], close[keep], volume[keep]
            out[sym] = pd.DataFrame({"Open": open_, "High": high, "Low": low,
                                     "Close": close, "Volume": volume}, index=idx)
        return out


def get_provider():
    return DemoProvider() if config.DATA_PROVIDER == "demo" else YFinanceProvider()


class PriceCache:
    """One SQLite table of daily bars, so restarts don't re-download everything."""

    def __init__(self, path=None):
        self.path = path or (config.ensure_data_dir() / "prices.sqlite")
        with self._conn() as c:
            c.execute("""CREATE TABLE IF NOT EXISTS bars (
                symbol TEXT, date TEXT, Open REAL, High REAL, Low REAL,
                Close REAL, Volume REAL, PRIMARY KEY (symbol, date))""")

    def _conn(self):
        return sqlite3.connect(self.path)

    def put(self, frames: dict[str, pd.DataFrame]) -> None:
        with self._conn() as c:
            for sym, df in frames.items():
                c.execute("DELETE FROM bars WHERE symbol = ?", (sym,))
                vals = df.reindex(columns=FIELDS).astype(float)
                rows = [(sym, d.strftime("%Y-%m-%d"), *(None if pd.isna(v) else v for v in r))
                        for d, r in zip(vals.index, vals.itertuples(index=False))]
                c.executemany("INSERT INTO bars VALUES (?,?,?,?,?,?,?)", rows)

    def get(self, symbol: str) -> pd.DataFrame | None:
        with self._conn() as c:
            df = pd.read_sql_query(
                "SELECT date, Open, High, Low, Close, Volume FROM bars WHERE symbol = ? ORDER BY date",
                c, params=(symbol,), parse_dates=["date"], index_col="date")
        return None if df.empty else df

    def get_many(self, symbols: list[str]) -> dict[str, pd.DataFrame]:
        return {s: df for s in symbols if (df := self.get(s)) is not None}


_hist_attempts: dict[str, float] = {}


def get_history(symbol: str, cache: PriceCache, provider=None) -> pd.DataFrame | None:
    """Cached daily bars for one symbol; re-downloaded once a newer session has closed
    (ETFs and non-S&P names aren't covered by the screener refresh)."""
    df = cache.get(symbol)
    stale = df is None or df.index[-1].date() < last_completed_session()
    if stale and (df is None or time.time() - _hist_attempts.get(symbol, 0) > 3600):
        _hist_attempts[symbol] = time.time()
        try:
            fetched = (provider or get_provider()).history([symbol], config.HISTORY_PERIOD)
        except Exception:
            fetched = {}
        if symbol in fetched:
            fresh = fetched[symbol][fetched[symbol].index.date <= last_completed_session()]
            if not fresh.empty:
                cache.put({symbol: fresh})
                df = fresh
    return df


LONG_PERIOD = "10y"
_long_cache: PriceCache | None = None


def get_long_history(symbol: str, provider=None) -> pd.DataFrame | None:
    """~10 years of daily bars for historical odds (cached; refreshed when stale)."""
    global _long_cache
    if _long_cache is None:
        _long_cache = PriceCache(config.ensure_data_dir() / "prices_long.sqlite")
    df = _long_cache.get(symbol)
    done = last_completed_session()
    stale = df is None or df.index[-1].date() < done
    recently_tried = time.time() - _long_attempts.get(symbol, 0) < 3600  # holidays: don't refetch every call
    if stale and not recently_tried:
        _long_attempts[symbol] = time.time()
        try:
            fetched = (provider or get_provider()).history([symbol], LONG_PERIOD)
        except Exception:
            fetched = {}
        if symbol in fetched:
            # Drop any row for a session that hasn't finished: its "Close" is just the latest price.
            fresh = fetched[symbol][fetched[symbol].index.date <= done]
            _long_cache.put({symbol: fresh})
            df = fresh
    return df


_long_attempts: dict[str, float] = {}


def last_completed_session():
    """The most recent weekday whose close (+15 min for final prints) has passed, in New York."""
    from datetime import datetime as _dt, timedelta, time as _t
    from zoneinfo import ZoneInfo
    now = _dt.now(ZoneInfo("America/New_York"))
    d = now.date() if now.time() >= _t(16, 15) else now.date() - timedelta(days=1)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d
