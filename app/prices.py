"""Daily price history: providers + a SQLite cache.

Providers implement `history(symbols, period) -> {symbol: DataFrame}` where each
DataFrame has Open/High/Low/Close/Volume columns and an ascending DatetimeIndex.
Swap or add providers (Polygon, Alpha Vantage, Tiingo...) here without touching
the rest of the app.
"""
from __future__ import annotations

import sqlite3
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
        years = {"1y": 1, "2y": 2, "5y": 5}.get(period, 2)
        idx = pd.bdate_range(end=pd.Timestamp.today().normalize(), periods=252 * years)
        out = {}
        for sym in symbols:
            rng = np.random.default_rng(zlib.crc32(sym.encode()))
            drift, vol = rng.uniform(-0.0002, 0.0012), rng.uniform(0.010, 0.025)
            close = rng.uniform(40, 400) * np.exp(np.cumsum(rng.normal(drift, vol, len(idx))))
            open_ = close * (1 + rng.normal(0, vol / 3, len(idx)))
            high = np.maximum(open_, close) * (1 + np.abs(rng.normal(0, vol / 2, len(idx))))
            low = np.minimum(open_, close) * (1 - np.abs(rng.normal(0, vol / 2, len(idx))))
            volume = rng.integers(1_000_000, 50_000_000, len(idx)).astype(float)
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


def get_history(symbol: str, cache: PriceCache, provider=None) -> pd.DataFrame | None:
    """Cached bars for one symbol, fetching (and caching) on a miss."""
    df = cache.get(symbol)
    if df is None:
        fetched = (provider or get_provider()).history([symbol], config.HISTORY_PERIOD)
        if symbol in fetched:
            cache.put({symbol: fetched[symbol]})
            df = fetched[symbol]
    return df
