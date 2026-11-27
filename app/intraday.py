"""Intraday collector for short-dated (0-2 DTE) trading.

Runs on a background thread inside the app:

1. Option snapshots every 15 minutes, 9:45am-3:45pm ET plus 3:55pm, for each
   configured symbol (default SPY, QQQ): the 0DTE, 1DTE and 2DTE expiries' ATM
   straddle (move priced in), ATM IV, 25-delta skew where available, call/put
   volume, and a small grid of strikes within about +/-2%.
2. Price bars: after the close (from 4:10pm ET) it saves the last 5 days of
   1-minute bars for the symbols and ^VIX, ^VIX9D, ^VIX1D (catching up on missed
   days). On first start it also loads ~60 days of 5-minute bars, the most Yahoo
   keeps, so intraday statistics work immediately.

Everything goes to data/intraday.sqlite. Bars come from Yahoo (free; Robinhood
has no VIX). Option snapshots use Robinhood when connected, else Yahoo.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
import time
import zlib
from datetime import date, datetime, time as dtime, timedelta

import numpy as np
import pandas as pd

from . import config, options_data, prices, probability as pr, robinhood

VIX_SYMBOLS = ["^VIX", "^VIX9D", "^VIX1D"]
FIRST_SLOT, LAST_SLOT, FINAL_SLOT = dtime(9, 45), dtime(15, 45), dtime(15, 55)
BARS_AFTER = dtime(16, 10)
GRACE_MINUTES = 4
ENABLED = os.environ.get("STOCKS_INTRADAY", "1").lower() not in ("0", "false", "no", "off")
SYMBOL_RE = re.compile(r"^[A-Z][A-Z0-9.\-]{0,9}$")
PICK_PCTS = (-0.02, -0.015, -0.01, -0.0075, -0.005, -0.0025, 0, 0.0025, 0.005, 0.0075, 0.01, 0.015, 0.02)

state = {"running": False, "last_snapshot": None, "last_bars": None, "bars_date": None,
         "backfilled": False, "errors": [], "done_slots": set(), "open_cache": {}}
_lock = threading.Lock()


# ---- storage --------------------------------------------------------------------

def db_path():
    return config.ensure_data_dir() / "intraday.sqlite"


def _conn():
    c = sqlite3.connect(db_path())
    c.execute("""CREATE TABLE IF NOT EXISTS bars (symbol TEXT, ts TEXT, interval TEXT,
        open REAL, high REAL, low REAL, close REAL, volume REAL, PRIMARY KEY (symbol, ts, interval))""")
    c.execute("""CREATE TABLE IF NOT EXISTS snapshots (ts TEXT, symbol TEXT, expiry TEXT,
        dte INTEGER, spot REAL, atm_strike REAL, straddle REAL, atm_iv REAL, skew25 REAL,
        call_volume REAL, put_volume REAL, source TEXT, strikes TEXT,
        PRIMARY KEY (ts, symbol, expiry))""")
    c.execute("CREATE INDEX IF NOT EXISTS ix_snap_sym_ts ON snapshots(symbol, ts)")
    return c


# Bumped whenever bars / snapshots are written, so cached reads know when to reload.
GEN = {"bars": 0, "snaps": 0}
_bars_cache: dict[str, tuple[int, pd.DataFrame]] = {}
_snaps_cache: dict[str, tuple[int, pd.DataFrame]] = {}
_stats_cache: dict = {}
_today_cache: dict[str, tuple[float, pd.DataFrame]] = {}


def version(kind: str) -> tuple:
    """Cache key for data of `kind` ("bars"/"snaps"): which database, and its write count."""
    return (str(db_path()), GEN[kind])


# ---- config (editable from the UI) -----------------------------------------------

def _config_path():
    return config.ensure_data_dir() / "intraday_config.json"


def load_config() -> dict:
    cfg = {"symbols": ["SPY", "QQQ"], "interval_minutes": 15}
    cfg.update(config.read_json(_config_path(), {}))
    return cfg


def save_config(cfg: dict) -> dict:
    syms = []
    for s in cfg.get("symbols") or []:
        s = str(s).strip().upper()
        if SYMBOL_RE.match(s) and s not in syms:
            syms.append(s)
    if not 1 <= len(syms) <= 6:
        raise ValueError("Track 1 to 6 symbols")
    interval = int(cfg.get("interval_minutes", 15))
    if interval not in (5, 10, 15, 30):
        raise ValueError("Interval must be 5, 10, 15 or 30 minutes")
    clean = {"symbols": syms, "interval_minutes": interval}
    config.write_json(_config_path(), clean)
    return clean


def slots(interval: int) -> list[dtime]:
    out, t = [], datetime.combine(date.today(), FIRST_SLOT)
    end = datetime.combine(date.today(), LAST_SLOT)
    while t <= end:
        out.append(t.time())
        t += timedelta(minutes=interval)
    if FINAL_SLOT not in out:
        out.append(FINAL_SLOT)
    return out


def current_slot(now: datetime, interval: int) -> dtime | None:
    """The slot whose time just passed (within the grace window), else None."""
    now = now.astimezone(pr.ET)
    for s in slots(interval):
        start = datetime.combine(now.date(), s, pr.ET)
        if start <= now < start + timedelta(minutes=GRACE_MINUTES):
            return s
    return None


# ---- price bars -----------------------------------------------------------------

def _download_bars(symbols: list[str], period: str, interval: str) -> dict[str, pd.DataFrame]:
    if config.DATA_PROVIDER == "demo":
        return {s: demo_bars(s, period, interval) for s in symbols}
    import yfinance as yf
    raw = yf.download(symbols, period=period, interval=interval, auto_adjust=False,
                      group_by="ticker", progress=False, prepost=False, threads=True)
    out = {}
    for s in symbols:
        try:
            df = raw[s] if isinstance(raw.columns, pd.MultiIndex) else raw
        except KeyError:
            continue
        df = df.dropna(subset=["Close"])
        if df.empty:
            continue
        idx = pd.DatetimeIndex(df.index)
        idx = idx.tz_convert(pr.ET) if idx.tz is not None else idx.tz_localize(pr.ET)
        df.index = idx.tz_localize(None)
        out[s] = df
    return out


def save_bars(frames: dict[str, pd.DataFrame], interval: str) -> int:
    n = 0
    with _conn() as c:
        for sym, df in frames.items():
            rows = [(sym, ts.strftime("%Y-%m-%d %H:%M"), interval,
                     *(None if pd.isna(r.get(k)) else float(r.get(k))
                       for k in ("Open", "High", "Low", "Close", "Volume")))
                    for ts, r in zip(df.index, df.to_dict("records"))]
            c.executemany("INSERT OR REPLACE INTO bars VALUES (?,?,?,?,?,?,?,?)", rows)
            n += len(rows)
    GEN["bars"] += 1
    return n


def bar_symbols() -> list[str]:
    return load_config()["symbols"] + VIX_SYMBOLS


def backfill() -> int:
    """~60 days of 5-minute bars and 7 days of 1-minute bars (Yahoo's limits)."""
    syms = bar_symbols()
    n = save_bars(_download_bars(syms, "60d", "5m"), "5m")
    n += save_bars(_download_bars(syms, "7d", "1m"), "1m")
    state["backfilled"] = True
    print(f"[intraday] backfilled {n} bars")
    return n


def needs_backfill() -> bool:
    with _conn() as c:
        have = {r[0] for r in c.execute("SELECT DISTINCT symbol FROM bars WHERE interval = '5m'")}
    return not set(load_config()["symbols"]) <= have


def save_daily_bars() -> int:
    """After the close: last 5 days of 1-minute bars (fills any missed days)."""
    n = save_bars(_download_bars(bar_symbols(), "5d", "1m"), "1m")
    state["last_bars"] = datetime.now(pr.ET).isoformat(timespec="minutes")
    return n


def load_bars(symbol: str, since: str | None = None) -> pd.DataFrame:
    """Bars for a symbol, preferring 1-minute data for days that have it.
    Cached until bars are next written (they change after the close or on a reload).
    Callers must treat the returned frame as read-only."""
    hit = _bars_cache.get(symbol)
    if not hit or hit[0] != version("bars"):
        with _conn() as c:
            df = pd.read_sql_query("SELECT ts, interval, open, high, low, close FROM bars "
                                   "WHERE symbol = ? ORDER BY ts", c, params=[symbol])
        if not df.empty:
            df["date"] = df["ts"].str[:10]
            has_1m = set(df.loc[df["interval"] == "1m", "date"])
            df = df[(df["interval"] == "1m") | ~df["date"].isin(has_1m)].copy()
            df["time"] = df["ts"].str[11:16]
            df = df.reset_index(drop=True)
        hit = _bars_cache[symbol] = (version("bars"), df)
    df = hit[1]
    if since and not df.empty:
        df = df[df["ts"] >= since]
    return df


def today_bars(symbol: str) -> pd.DataFrame:
    """Live 1-minute bars for today (not stored until the close). Cached for 60 s."""
    hit = _today_cache.get(symbol)
    if hit and time.time() - hit[0] < 60:
        return hit[1]
    frames = _download_bars([symbol], "1d", "1m")
    df = frames.get(symbol, pd.DataFrame())
    _today_cache[symbol] = (time.time(), df)
    return df


# ---- option snapshots -----------------------------------------------------------

def snapshot_symbol(symbol: str, ts: str, today: date) -> list[dict]:
    exps = [e for e in options_data.expirations(symbol) if date.fromisoformat(e) >= today][:3]
    spot = options_data.spot(symbol)
    if not exps or not spot:
        raise ValueError("no expirations or price")
    rows = []
    for e in exps:
        c = options_data.chain(symbol, e, pick=[spot * (1 + p) for p in PICK_PCTS])
        s = c.get("spot") or spot
        em = c.get("expected_move") or robinhood.expected_move(c["rows"], s)
        grid = [{"k": r["strike"],
                 **{f"{t[0]}_{f}": (r.get(t) or {}).get(f) for t in ("call", "put")
                    for f in ("bid", "ask", "mark", "implied_volatility", "delta", "volume")}}
                for r in c["rows"]]
        rows.append({
            "ts": ts, "symbol": symbol, "expiry": e, "dte": (date.fromisoformat(e) - today).days,
            "spot": s, "atm_strike": em["strike"] if em else None,
            "straddle": em["dollars"] if em else None, "atm_iv": options_data.atm_iv(c),
            "skew25": options_data.skew25(c),
            "call_volume": sum((r.get("call") or {}).get("volume") or 0 for r in c["rows"]),
            "put_volume": sum((r.get("put") or {}).get("volume") or 0 for r in c["rows"]),
            "source": c.get("source"), "strikes": json.dumps(grid),
        })
    return rows


SNAP_COLS = ["ts", "symbol", "expiry", "dte", "spot", "atm_strike", "straddle", "atm_iv", "skew25",
             "call_volume", "put_volume", "source", "strikes"]


def save_snapshots(rows: list[dict], replace: bool = True) -> None:
    """Scheduled snapshots replace a row for their slot; manual ones never overwrite."""
    verb = "INSERT OR REPLACE" if replace else "INSERT OR IGNORE"
    with _conn() as c:
        c.executemany(f"{verb} INTO snapshots VALUES ({','.join('?' * len(SNAP_COLS))})",
                      [tuple(r.get(k) for k in SNAP_COLS) for r in rows])
    GEN["snaps"] += 1


def snapshot_all(slot: dtime | None = None) -> dict:
    with _lock:
        if state["running"]:
            return {"started": False, "reason": "already running"}
        state["running"] = True
    try:
        now = datetime.now(pr.ET)
        scheduled = slot is not None
        if slot is None:  # manual run: round down to 5 minutes so slots line up
            slot = now.replace(minute=now.minute // 5 * 5, second=0, microsecond=0).time()
        ts = f"{now.date().isoformat()} {slot.strftime('%H:%M')}"
        saved, errors = 0, []
        for sym in load_config()["symbols"]:
            try:
                rows = snapshot_symbol(sym, ts, now.date())
                save_snapshots(rows, replace=scheduled)
                saved += len(rows)
            except Exception as exc:
                errors.append(f"{sym} {ts[11:]}: {exc}")
        state["last_snapshot"] = ts
        state["errors"] = (state["errors"] + errors)[-20:]
        return {"started": True, "saved": saved, "errors": errors}
    finally:
        state["running"] = False


def load_snapshots(symbol: str, since: str | None = None, full: bool = False) -> pd.DataFrame:
    """Snapshot rows. The bulky per-strike grid is only read with full=True; the
    narrow read is cached until the next snapshot is saved."""
    if full:
        q, params = "SELECT * FROM snapshots WHERE symbol = ?", [symbol]
        if since:
            q += " AND ts >= ?"
            params.append(since)
        with _conn() as c:
            return pd.read_sql_query(q + " ORDER BY ts", c, params=params)
    hit = _snaps_cache.get(symbol)
    if not hit or hit[0] != version("snaps"):
        cols = ", ".join(k for k in SNAP_COLS if k != "strikes")
        with _conn() as c:
            df = pd.read_sql_query(f"SELECT {cols} FROM snapshots WHERE symbol = ? ORDER BY ts", c, params=[symbol])
        hit = _snaps_cache[symbol] = (version("snaps"), df)
    df = hit[1]
    return df[df["ts"] >= since] if since and not df.empty else df


# ---- scheduler ------------------------------------------------------------------

def market_open(day: date) -> bool:
    if day.weekday() >= 5:
        return False
    cache = state["open_cache"]
    if day.isoformat() not in cache:
        if config.DATA_PROVIDER == "demo":
            cache[day.isoformat()] = True
        else:
            try:
                bars = _download_bars(["SPY"], "1d", "5m").get("SPY")
                cache[day.isoformat()] = bars is not None and not bars.empty and bars.index[-1].date() == day
            except Exception:
                return True  # unknown: try anyway, don't cache
    return cache[day.isoformat()]


def tick(now: datetime) -> None:
    """One scheduler step (called every ~20 seconds)."""
    now = now.astimezone(pr.ET)
    if now.weekday() >= 5:
        return
    cfg = load_config()
    slot = current_slot(now, cfg["interval_minutes"])
    key = f"{now.date()} {slot}" if slot else None
    if slot and key not in state["done_slots"] and market_open(now.date()):
        result = snapshot_all(slot)
        if result and result.get("started"):  # busy with a manual run: retry on the next tick
            state["done_slots"].add(key)
    if (now.time() >= BARS_AFTER and state.get("bars_date") != now.date().isoformat()
            and market_open(now.date())):
        save_daily_bars()
        state["bars_date"] = now.date().isoformat()  # only the after-close save marks the day done


def next_slot_label(now: datetime) -> str:
    now = now.astimezone(pr.ET)
    for s in slots(load_config()["interval_minutes"]):
        if now.weekday() < 5 and datetime.combine(now.date(), s, pr.ET) > now:
            return f"today {s.strftime('%H:%M')} ET"
    d = now.date() + timedelta(days=1)
    while d.weekday() >= 5:
        d += timedelta(days=1)
    return f"{d.strftime('%a %b %d')} {FIRST_SLOT.strftime('%H:%M')} ET"


def _loop():
    try:
        if needs_backfill():
            backfill()
    except Exception as exc:
        state["errors"] = (state["errors"] + [f"backfill: {exc}"])[-20:]
    while True:
        try:
            tick(datetime.now(pr.ET))
        except Exception as exc:
            state["errors"] = (state["errors"] + [f"scheduler: {exc}"])[-20:]
        time.sleep(20)


def start_scheduler() -> None:
    if ENABLED:
        threading.Thread(target=_loop, daemon=True, name="intraday").start()


def stats() -> dict:
    key = (version("bars"), version("snaps"))
    if _stats_cache.get("key") == key:
        return _stats_cache["value"]
    _stats_cache["key"], _stats_cache["value"] = key, _stats_uncached()
    return _stats_cache["value"]


def _stats_uncached() -> dict:
    with _conn() as c:
        bars = c.execute("""SELECT symbol, interval, COUNT(DISTINCT substr(ts,1,10)), MIN(ts), MAX(ts)
                            FROM bars GROUP BY symbol, interval""").fetchall()
        snaps = c.execute("""SELECT symbol, COUNT(DISTINCT substr(ts,1,10)), COUNT(DISTINCT ts), MAX(ts)
                             FROM snapshots GROUP BY symbol""").fetchall()
    return {"bars": [{"symbol": r[0], "interval": r[1], "days": r[2], "first": r[3], "last": r[4]} for r in bars],
            "snapshots": [{"symbol": r[0], "days": r[1], "count": r[2], "last": r[3]} for r in snaps]}


# ---- demo bars (offline) ----------------------------------------------------------

def demo_bars(symbol: str, period: str, interval: str) -> pd.DataFrame:
    """Intraday paths that end at each demo day's close (Brownian bridge from open)."""
    days = {"1d": 1, "5d": 5, "7d": 7, "60d": 60}.get(period, 5)
    step = 1 if interval == "1m" else 5
    daily = prices.DemoProvider().history([symbol], "1y")[symbol].tail(days)
    frames = []
    for d, row in daily.iterrows():
        n = 390 // step
        rng = np.random.default_rng(zlib.crc32(f"{symbol}{d.date()}{step}".encode()))
        steps = rng.normal(0, 1, n)
        walk = np.cumsum(steps) - np.linspace(0, 1, n) * np.sum(steps)  # bridge: ends at 0
        vol = abs(np.log(row["Close"] / row["Open"])) + 0.004
        path = row["Open"] * np.exp(np.linspace(0, np.log(row["Close"] / row["Open"]), n)
                                    + walk * vol / np.sqrt(n))
        idx = pd.date_range(d + pd.Timedelta(hours=9, minutes=30), periods=n, freq=f"{step}min")
        hi = np.maximum(path, np.roll(path, 1)) * (1 + 0.0002)
        lo = np.minimum(path, np.roll(path, 1)) * (1 - 0.0002)
        opens = np.roll(path, 1)
        opens[0] = row["Open"]
        frames.append(pd.DataFrame({"Open": opens, "High": hi, "Low": lo, "Close": path,
                                    "Volume": 1000.0}, index=idx))
    return pd.concat(frames) if frames else pd.DataFrame()
