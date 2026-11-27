"""0DTE / short-dated analysis built on the intraday collector's data.

- remaining_moves(): for every stored day, the move from a given time of day to
  the close, and the high/low reached in between. This is the intraday version
  of the Odds tab's "history" column: it uses the time actually left today
  instead of a full day.
- straddle_record(): for each snapshot time slot, the move the 0DTE straddle
  priced vs the move that actually happened by the close.
- vix_context(): VIX, VIX9D, VIX1D now and where they sit in the past year.
All split by event days (FOMC, jobs report, your own list) vs normal days.
"""
from __future__ import annotations

import math
from datetime import date, datetime

import numpy as np
import pandas as pd

from . import config, events, intraday, prices, probability as pr

MIN_LAST_BAR = "15:50"  # days ending earlier are half-days: skipped


def day_index(bars: pd.DataFrame) -> list[dict]:
    """Per complete day: bar start minutes, closes, and highs/lows from each bar to
    the close (running max/min from the end), so any time of day is a lookup."""
    out = []
    if bars.empty:
        return out
    mins_all = bars["time"].str[:2].astype(int).to_numpy() * 60 + bars["time"].str[3:].astype(int).to_numpy()
    length_all = np.where(bars["interval"].to_numpy() == "1m", 1, 5)
    close_all, high_all, low_all = (bars[c].to_numpy(float) for c in ("close", "high", "low"))
    dates = bars["date"].to_numpy()
    bounds = np.flatnonzero(np.r_[True, dates[1:] != dates[:-1], True])
    for a, b in zip(bounds[:-1], bounds[1:]):
        if bars["time"].iat[b - 1] < MIN_LAST_BAR:
            continue  # half day / incomplete
        out.append({"date": dates[a], "mins": mins_all[a:b], "len": length_all[a:b], "close": close_all[a:b],
                    "open": float(bars["open"].iat[a]),
                    "hi_to_close": np.maximum.accumulate(high_all[a:b][::-1])[::-1],
                    "lo_to_close": np.minimum.accumulate(low_all[a:b][::-1])[::-1]})
    return out


_index_cache: dict[str, tuple[int, list]] = {}
_moves_cache: dict[tuple, dict] = {}


def cached_index(symbol: str) -> list[dict]:
    hit = _index_cache.get(symbol)
    if not hit or hit[0] != intraday.version("bars"):
        hit = _index_cache[symbol] = (intraday.version("bars"), day_index(intraday.load_bars(symbol)))
    return hit[1]


def _events_version() -> float:
    p = config.DATA_DIR / "events.json"
    return p.stat().st_mtime if p.exists() else 0.0


def moves_for(symbol: str, at: str, days: str = "all") -> dict:
    """remaining_moves for a stored symbol, cached until bars or the event list change."""
    key = (symbol, at, days, intraday.version("bars"), _events_version())
    if key not in _moves_cache:
        if len(_moves_cache) > 2000:
            _moves_cache.clear()
        _moves_cache[key] = remaining_moves(None, at, exclude_events=days == "normal",
                                            only_events=days == "events", index=cached_index(symbol))
    return _moves_cache[key]


def remaining_moves(bars: pd.DataFrame | None, at: str, exclude_events: bool = False,
                    only_events: bool = False, index: list | None = None) -> dict:
    """Move from `at` ('HH:MM' ET) to the close on every complete stored day.
    Pass a load_bars() frame, or a precomputed day_index() as `index`."""
    idx = index if index is not None else day_index(bars if bars is not None else pd.DataFrame())
    if not idx:
        return {"count": 0}
    ev = events.all_events()
    h, m = map(int, at.split(":"))
    at_min = h * 60 + m
    end, hi, lo, days = [], [], [], []
    for d in idx:
        is_event = d["date"] in ev
        if (exclude_events and is_event) or (only_events and not is_event):
            continue
        k = int(np.searchsorted(d["mins"], at_min))   # first bar starting at/after `at`
        if k == 0 or k >= len(d["mins"]):
            continue
        p0 = d["close"][k - 1]                       # last bar that started before `at`
        end.append(d["close"][-1] / p0)
        hi.append(d["hi_to_close"][k] / p0)
        lo.append(d["lo_to_close"][k] / p0)
        days.append(d["date"])
    if not end:
        return {"count": 0}
    end, hi, lo = np.array(end), np.array(hi), np.array(lo)
    absmove = np.abs(end - 1)
    return {"count": len(end), "first": days[0], "last": days[-1], "end": end, "max": hi, "min": lo,
            "median_abs": float(np.median(absmove)), "mean_abs": float(absmove.mean()),
            "p80_abs": float(np.percentile(absmove, 80)), "p95_abs": float(np.percentile(absmove, 95))}


def odds_from_moves(S: float, targets, win: dict) -> list[dict]:
    """Historical finish-above / touch odds from remaining_moves() output."""
    return pr.historical_odds(S, targets, win)


def straddle_record(symbol: str, since: str | None = None) -> list[dict]:
    """Per time slot: average 0DTE straddle (as % of price) vs the actual move to the close."""
    snaps = intraday.load_snapshots(symbol, since)
    if snaps.empty:
        return []
    snaps = snaps[(snaps["dte"] == 0) & snaps["straddle"].notna() & snaps["spot"].notna()]
    if snaps.empty:
        return []
    now = datetime.now(pr.ET)
    today_done = now.strftime("%H:%M") >= "16:05"
    closes = {d["date"]: float(d["close"][-1]) for d in cached_index(symbol)
              if not (d["date"] == now.date().isoformat() and not today_done)}  # today's close isn't final yet
    ev = events.all_events()
    rows = []
    for slot, g in snaps.assign(date=snaps["ts"].str[:10], slot=snaps["ts"].str[11:16]).groupby("slot"):
        g = g[g["date"].map(lambda d: d in closes)]
        if g.empty:
            continue
        priced = (g["straddle"] / g["spot"]).to_numpy()
        actual = np.array([abs(closes[d] - s) / s for d, s in zip(g["date"], g["spot"])])
        normal = ~g["date"].map(lambda d: d in ev).to_numpy()
        rows.append({
            "slot": slot, "days": len(g), "event_days": int((~normal).sum()),
            "avg_priced": float(priced.mean()), "avg_actual": float(actual.mean()),
            "ratio": float(actual.mean() / priced.mean()) if priced.mean() else None,
            "exceeded": float(np.mean(actual > priced)),
            "exceeded_normal_days": float(np.mean(actual[normal] > priced[normal])) if normal.any() else None,
        })
    return rows


def vix_context() -> dict:
    out = {}
    for sym in intraday.VIX_SYMBOLS:
        daily = prices.get_long_history(sym)
        if daily is None or daily.empty:
            continue
        year = daily["Close"].tail(252)
        last = float(year.iloc[-1])
        live = intraday.load_bars(sym, since=date.today().isoformat())
        if not live.empty:
            last = float(live["close"].iloc[-1])
        out[sym] = {"value": last, "percentile_1y": float((year < last).mean()),
                    "low_1y": float(year.min()), "high_1y": float(year.max())}
    if "^VIX9D" in out and "^VIX" in out:
        out["term"] = "inverted (short-term fear)" if out["^VIX9D"]["value"] > out["^VIX"]["value"] else "normal"
    return out


def slot_for(now: datetime) -> str:
    """Current time rounded down to 5 minutes, clamped to the session."""
    now = now.astimezone(pr.ET)
    m = (now.hour * 60 + now.minute) // 5 * 5
    m = min(max(m, 9 * 60 + 35), 15 * 60 + 55)
    return f"{m // 60:02d}:{m % 60:02d}"


def minutes_left(at: str) -> int:
    h, m = map(int, at.split(":"))
    return max(16 * 60 - (h * 60 + m), 1)


def implied_sigma_from_straddle(straddle: float, spot: float, years: float) -> float | None:
    """ATM straddle ~= spot * sigma * sqrt(T) * sqrt(2/pi)  =>  sigma."""
    if not straddle or not spot or years <= 0:
        return None
    return straddle / (spot * math.sqrt(years) * math.sqrt(2 / math.pi))
