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

from . import events, intraday, prices, probability as pr

MIN_LAST_BAR = "15:50"  # days ending earlier are half-days: skipped


def remaining_moves(bars: pd.DataFrame, at: str, exclude_events: bool = False,
                    only_events: bool = False) -> dict:
    """bars: intraday.load_bars() frame. at: 'HH:MM' ET."""
    if bars.empty:
        return {"count": 0}
    ev = events.all_events()
    end, hi, lo, days = [], [], [], []
    for d, g in bars.groupby("date", sort=True):
        is_event = d in ev
        if (exclude_events and is_event) or (only_events and not is_event):
            continue
        if g["time"].iloc[-1] < MIN_LAST_BAR:
            continue
        before = g[g["time"] < at]          # bars that finished by `at`
        after = g[g["time"] >= at]
        if before.empty or after.empty:
            continue
        p0 = float(before["close"].iloc[-1])
        end.append(float(after["close"].iloc[-1]) / p0)
        hi.append(float(after["high"].max()) / p0)
        lo.append(float(after["low"].min()) / p0)
        days.append(d)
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
    bars = intraday.load_bars(symbol, since)
    now = datetime.now(pr.ET)
    today_done = now.strftime("%H:%M") >= "16:05"
    closes = {}
    if not bars.empty:
        for d, g in bars.groupby("date"):
            if d == now.date().isoformat() and not today_done:
                continue  # today's close isn't final yet
            if g["time"].iloc[-1] >= MIN_LAST_BAR:
                closes[d] = float(g["close"].iloc[-1])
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
