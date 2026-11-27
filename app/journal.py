"""Trade journal: your Robinhood option trades with the market conditions when
you entered them, and which conditions your trades actually work in.

1. sync(): reads filled option orders (read-only) and keeps a local copy in
   data/journal_fills.json, so history survives even if Robinhood changes.
2. build_trades(): matches opening and closing fills per contract (first in,
   first out) and groups legs opened by the same order into one trade. Legs
   left open past expiry are settled at intrinsic value on the expiry close.
3. entry_conditions(): time of day, days to expiry, event day, VIX1D level,
   how far the stock had moved that day, and (once snapshots exist) whether
   options were expensive or cheap (0DTE straddle vs the average move from that time).
4. report(): results by each condition, plus plain-language "what's working".
"""
from __future__ import annotations

import json
import time
from collections import defaultdict
from datetime import date, datetime, timezone

import numpy as np
import pandas as pd

from . import config, events, intraday, prices, probability as pr, robinhood, zerodte

MULT = 100
MIN_SAMPLE = 5  # trades needed before a bucket is called out as working / not working
unmatched: list[dict] = []  # closing fills with no opening fill in the synced history

state = {"synced_at": None, "error": None}

DIMENSIONS = {
    "strategy": "Strategy", "direction": "Credit vs debit", "time_bucket": "Time of day",
    "dte_bucket": "Days to expiry", "vix1d_bucket": "VIX1D at entry", "straddle_bucket": "Option prices at entry",
    "day_trend": "Stock's move that day", "event": "Event day", "symbol": "Symbol", "weekday": "Weekday",
}


# ---- storage --------------------------------------------------------------------

def _fills_path():
    return config.ensure_data_dir() / "journal_fills.json"


def _notes_path():
    return config.ensure_data_dir() / "journal_notes.json"


def load_fills() -> list[dict]:
    fills = config.read_json(_fills_path(), [])
    return fills if isinstance(fills, list) else []


def merge_fills(new: list[dict]) -> list[dict]:
    key = lambda f: (f["order_id"], f["instrument"], f["time"], f["qty"], f["price"])
    merged = {key(f): f for f in load_fills()}
    for f in new:
        merged[key(f)] = f
    out = sorted(merged.values(), key=lambda f: f["time"] or "")
    config.write_json(_fills_path(), out)
    return out


def sync() -> int:
    if config.DATA_PROVIDER == "demo":
        merge_fills(demo_fills())
        state.update(synced_at=time.time(), error=None)
        return len(load_fills())
    if not robinhood.client.status().get("connected"):
        raise robinhood.NotConnected("Robinhood is not connected")
    existing = load_fills()
    since = None
    if existing:  # after the first full sync, only re-read the last few days
        last = max(f["time"] for f in existing if f.get("time"))[:10]
        since = (date.fromisoformat(last) - pd.Timedelta(days=3)).isoformat()
    fills = robinhood.client.option_order_history(since)
    merge_fills(fills)
    state.update(synced_at=time.time(), error=None)
    return len(fills)


def load_notes() -> dict:
    notes = config.read_json(_notes_path(), {})
    return notes if isinstance(notes, dict) else {}


def save_note(trade_id: str, text: str) -> None:
    notes = load_notes()
    text = (text or "").strip()[:1000]
    if text:
        notes[trade_id] = text
    else:
        notes.pop(trade_id, None)
    config.write_json(_notes_path(), notes, indent=1)


# ---- matching -------------------------------------------------------------------

def _et(ts: str) -> datetime:
    t = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    if t.tzinfo is None:
        t = t.replace(tzinfo=timezone.utc)
    return t.astimezone(pr.ET)


_settle_cache: dict[tuple, float | None] = {}


def settle_price(symbol: str, expiry: str) -> float | None:
    key = (intraday.version("bars"), symbol, expiry)
    if key not in _settle_cache:
        _settle_cache[key] = _settle_uncached(symbol, expiry)
    return _settle_cache[key]


def _settle_uncached(symbol: str, expiry: str) -> float | None:
    import sqlite3
    with sqlite3.connect(intraday.db_path()) as c:
        row = c.execute("SELECT ts, close FROM bars WHERE symbol = ? AND ts >= ? AND ts < ? "
                        "ORDER BY ts DESC LIMIT 1", (symbol, expiry, expiry + " 99")).fetchone() \
            if intraday.db_path().exists() else None
    if row and row[0][11:16] >= "15:50":
        return float(row[1])
    daily = prices.get_long_history(symbol)
    if daily is not None:
        hit = daily[daily.index.strftime("%Y-%m-%d") == expiry]
        if not hit.empty:
            return float(hit["Close"].iloc[-1])
    return None


def build_trades(fills: list[dict], settle=settle_price, now: datetime | None = None) -> list[dict]:
    now = (now or datetime.now(pr.ET)).astimezone(pr.ET)
    lots: dict[str, list[dict]] = defaultdict(list)
    legs: list[dict] = []
    unmatched.clear()
    for f in sorted(fills, key=lambda f: f["time"] or ""):
        if not f.get("qty"):
            continue
        t = _et(f["time"])
        if f["effect"] == "open":
            lots[f["instrument"]].append({**f, "side_pos": "long" if f["side"] == "buy" else "short",
                                          "open_time": t, "left": f["qty"]})
            continue
        closes = "long" if f["side"] == "sell" else "short"
        remaining = f["qty"]
        for lot in lots[f["instrument"]]:
            if remaining <= 1e-9:
                break
            if lot["side_pos"] != closes or lot["left"] <= 1e-9:
                continue
            take = min(lot["left"], remaining)
            legs.append(_leg(lot, take, f["price"], t, "closed"))
            lot["left"] -= take
            remaining -= take
        if remaining > 1e-9:  # a close with no matching open (opened before the history starts)
            unmatched.append({"symbol": f["symbol"], "strike": f["strike"], "type": f["type"],
                              "expiry": f["expiry"], "qty": remaining, "time": f["time"]})

    # Whatever is still open: expired (settle at intrinsic) or genuinely open.
    for inst_lots in lots.values():
        for lot in inst_lots:
            if lot["left"] <= 1e-9:
                continue
            exp_close = datetime.combine(date.fromisoformat(lot["expiry"]), datetime.min.time(),
                                         pr.ET).replace(hour=16)
            if now >= exp_close:
                px = settle(lot["symbol"], lot["expiry"])
                intrinsic = None if px is None else (max(px - lot["strike"], 0) if lot["type"] == "call"
                                                     else max(lot["strike"] - px, 0))
                outcome = ("expired (no settlement price)" if intrinsic is None
                           else "expired" if not intrinsic else "expired ITM")
                legs.append(_leg(lot, lot["left"], intrinsic, exp_close, outcome))
            else:
                legs.append(_leg(lot, lot["left"], None, None, "open"))

    by_order: dict[str, list[dict]] = defaultdict(list)
    for leg in legs:
        by_order[leg["order_id"]].append(leg)
    return sorted((_trade(oid, ls) for oid, ls in by_order.items()), key=lambda t: t["open_time"], reverse=True)


def _leg(lot, qty, close_price, close_time, outcome) -> dict:
    sign = 1 if lot["side_pos"] == "long" else -1
    pl = None if close_price is None else sign * (close_price - lot["price"]) * qty * MULT
    return {"order_id": lot["order_id"], "symbol": lot["symbol"], "type": lot["type"], "strike": lot["strike"],
            "expiry": lot["expiry"], "side": lot["side_pos"], "qty": qty, "open_price": lot["price"],
            "close_price": close_price, "open_time": lot["open_time"], "close_time": close_time,
            "outcome": outcome, "pl": pl, "strategy": lot.get("strategy")}


def _trade(order_id: str, legs: list[dict]) -> dict:
    first = min(legs, key=lambda l: l["open_time"])
    open_time = first["open_time"]
    net_open = sum((-1 if l["side"] == "long" else 1) * l["open_price"] * l["qty"] * MULT for l in legs)
    closed = [l for l in legs if l["outcome"] != "open"]
    status = "open" if not closed else ("closed" if len(closed) == len(legs) else "partly closed")
    pls = [l["pl"] for l in closed if l["pl"] is not None]
    complete = status == "closed" and len(pls) == len(closed)  # every leg finished AND priced
    times = [l["close_time"] for l in closed if l["close_time"]]
    outcomes = sorted({l["outcome"] for l in closed})
    return {
        "id": order_id, "symbol": first["symbol"], "open_time": open_time.isoformat(timespec="minutes"),
        "close_time": max(times).isoformat(timespec="minutes") if times else None,
        "expiry": min(l["expiry"] for l in legs),
        "strategy": _strategy_label(first.get("strategy"), legs),
        "direction": "credit" if net_open > 0 else "debit", "premium": round(abs(net_open), 2),
        "legs": [{k: l[k] for k in ("side", "type", "strike", "expiry", "qty", "open_price", "close_price", "outcome")}
                 for l in sorted(legs, key=lambda l: (l["type"], l["strike"]))],
        "status": status, "outcome": "/".join(outcomes) if outcomes else "open",
        # Only fully closed, fully priced trades get a P/L; that's what the stats use.
        "pl": round(sum(pls), 2) if complete else None,
        "pl_pct": round(sum(pls) / abs(net_open), 4) if complete and net_open else None,
        "realized_pl": round(sum(pls), 2) if pls else None,
        "hold_minutes": int((max(times) - open_time).total_seconds() // 60) if times else None,
    }


def _strategy_label(rh_name: str | None, legs: list[dict]) -> str:
    if rh_name:
        return rh_name.replace("_", " ")
    kinds = sorted({(l["side"], l["type"]) for l in legs})
    if len(legs) == 1:
        return f"{legs[0]['side']} {legs[0]['type']}"
    if len(kinds) == 2 and all(k[1] == kinds[0][1] for k in kinds):
        return f"{kinds[0][1]} spread"
    return f"{len(legs)}-leg"


# ---- entry conditions -----------------------------------------------------------

def _bucket_time(t: datetime) -> str:
    hm = t.strftime("%H:%M")
    if hm < "10:30":
        return "1 open (9:30-10:30)"
    if hm < "12:00":
        return "2 morning (10:30-12)"
    if hm < "14:00":
        return "3 midday (12-2)"
    return "4 afternoon (2-4)"


def _bucket_dte(d: int) -> str:
    return "0 DTE" if d <= 0 else "1-2 DTE" if d <= 2 else "3-7 DTE" if d <= 7 else "8+ DTE"


class _Context:
    """Caches the data needed to describe conditions at many entry times."""

    def __init__(self):
        self.events = events.all_events()
        self.bars: dict[str, pd.DataFrame] = {}
        self.snaps: dict[str, pd.DataFrame] = {}
        self.typical: dict[tuple, float | None] = {}
        self.days: dict[str, dict] = {}
        vix = prices.get_long_history("^VIX1D")
        year = vix["Close"].tail(252) if vix is not None and not vix.empty else pd.Series(dtype=float)
        self.vix_cuts = (float(year.quantile(1 / 3)), float(year.quantile(2 / 3))) if len(year) > 20 else None

    def bar(self, symbol):
        if symbol not in self.bars:
            self.bars[symbol] = intraday.load_bars(symbol)
        return self.bars[symbol]

    def snap(self, symbol):
        if symbol not in self.snaps:
            self.snaps[symbol] = intraday.load_snapshots(symbol)
        return self.snaps[symbol]

    def price_at(self, symbol, t: datetime):
        if symbol not in self.days:
            self.days[symbol] = {d["date"]: d for d in zerodte.cached_index(symbol)}
        day = self.days[symbol].get(t.strftime("%Y-%m-%d"))
        if day is None:
            return None, None
        # Bar times are START times: only use bars that had finished by the entry.
        done = np.flatnonzero(day["mins"] + day["len"] <= t.hour * 60 + t.minute)
        if not len(done):
            return None, None
        return float(day["close"][done[-1]]), day["open"]

    def typical_move(self, symbol, slot):
        key = (symbol, slot)
        if key not in self.typical:
            w = zerodte.moves_for(symbol, slot)
            # A straddle prices the average absolute move, so compare with the mean.
            self.typical[key] = w.get("mean_abs") if w.get("count", 0) >= 10 else None
        return self.typical[key]


def entry_conditions(trade: dict, ctx: _Context) -> dict:
    t = datetime.fromisoformat(trade["open_time"])
    d = t.strftime("%Y-%m-%d")
    dte = (date.fromisoformat(trade["expiry"]) - t.date()).days
    c = {"time_bucket": _bucket_time(t), "dte": dte, "dte_bucket": _bucket_dte(dte),
         "event": ctx.events.get(d) or "normal day", "weekday": t.strftime("%a"),
         "vix1d": None, "vix1d_bucket": "unknown", "straddle_ratio": None, "straddle_bucket": "no snapshot",
         "day_move": None, "day_trend": "unknown"}

    vix, _ = ctx.price_at("^VIX1D", t)
    if vix is not None:
        c["vix1d"] = vix
        if ctx.vix_cuts:
            c["vix1d_bucket"] = ("low" if vix < ctx.vix_cuts[0] else "high" if vix > ctx.vix_cuts[1] else "middle")

    px, day_open = ctx.price_at(trade["symbol"], t)
    if px and day_open:
        mv = px / day_open - 1
        c["day_move"] = mv
        c["day_trend"] = "up > 0.3%" if mv > 0.003 else "down > 0.3%" if mv < -0.003 else "flat (±0.3%)"

    snaps = ctx.snap(trade["symbol"])
    if not snaps.empty and dte == 0:
        same = snaps[(snaps["expiry"] == trade["expiry"]) & (snaps["ts"].str[:10] == d)
                     & (snaps["ts"].str[11:16] <= t.strftime("%H:%M"))]
        if not same.empty:
            s = same.iloc[-1]
            slot_t = datetime.strptime(s["ts"], "%Y-%m-%d %H:%M").replace(tzinfo=pr.ET)
            if (t - slot_t).total_seconds() <= 30 * 60 and s["straddle"] and s["spot"]:
                typical = ctx.typical_move(trade["symbol"], s["ts"][11:16])
                if typical:
                    ratio = (s["straddle"] / s["spot"]) / typical
                    c["straddle_ratio"] = ratio
                    c["straddle_bucket"] = ("options expensive (over 1.15×)" if ratio > 1.15 else
                                            "options cheap (under 0.85×)" if ratio < 0.85 else "options fairly priced")
    return c


# ---- report ---------------------------------------------------------------------

def _stats(trades: list[dict]) -> dict:
    pls = np.array([t["pl"] for t in trades if t["pl"] is not None], dtype=float)
    if not len(pls):
        return {"trades": 0}
    wins, losses = pls[pls > 0], pls[pls <= 0]
    # t-statistic of the average P/L: |t| < 2 means the result could easily be luck.
    tstat = float(pls.mean() / (pls.std(ddof=1) / np.sqrt(len(pls)))) if len(pls) > 2 and pls.std(ddof=1) > 0 else None
    return {"trades": int(len(pls)), "win_rate": float(np.mean(pls > 0)), "total_pl": float(pls.sum()),
            "tstat": tstat, "reliable": tstat is not None and abs(tstat) >= 2,
            "avg_pl": float(pls.mean()), "avg_win": float(wins.mean()) if len(wins) else None,
            "avg_loss": float(losses.mean()) if len(losses) else None,
            "profit_factor": float(wins.sum() / -losses.sum()) if len(losses) and losses.sum() < 0 else None,
            "largest_loss": float(losses.min()) if len(losses) else None}


def report(trades: list[dict]) -> dict:
    ctx = _Context()
    notes = load_notes()
    for t in trades:
        t["conditions"] = entry_conditions(t, ctx)
        t["note"] = notes.get(t["id"])
    done = [t for t in trades if t["pl"] is not None]
    by = {}
    for dim in DIMENSIONS:
        groups: dict[str, list] = defaultdict(list)
        for t in done:
            key = t["symbol"] if dim == "symbol" else t["strategy"] if dim == "strategy" else \
                t["direction"] if dim == "direction" else t["conditions"][dim]
            groups[key].append(t)
        by[dim] = sorted(({"group": g, **_stats(ts)} for g, ts in groups.items()), key=lambda r: str(r["group"]))
    return {"overall": _stats(done), "by": by, "insights": insights(by, _stats(done)),
            "dimensions": DIMENSIONS, "trades": trades, "unmatched_closes": list(unmatched),
            "open": [t for t in trades if t["status"] != "closed"]}


def insights(by: dict, overall: dict) -> dict:
    """Best and worst condition buckets with enough trades, in plain language."""
    if not overall.get("trades"):
        return {"working": [], "not_working": [], "min_sample": MIN_SAMPLE}
    rows = []
    for dim, groups in by.items():
        if dim in ("symbol",):
            continue
        for g in groups:
            if g["trades"] >= MIN_SAMPLE and str(g["group"]) not in ("unknown", "no snapshot"):
                rows.append({"dimension": DIMENSIONS[dim], "group": g["group"], **g})
    rows.sort(key=lambda r: r["avg_pl"], reverse=True)
    good = [r for r in rows if r["avg_pl"] > 0 and r["avg_pl"] > overall["avg_pl"]][:4]
    bad = [r for r in reversed(rows) if r["avg_pl"] < 0 or r["avg_pl"] < overall["avg_pl"] - abs(overall["avg_pl"])][:4]
    return {"working": good, "not_working": bad, "min_sample": MIN_SAMPLE}


def demo_fills(n: int = 45) -> list[dict]:
    """Synthetic SPY 0-2 DTE trades over the stored bar history (demo mode only)."""
    rng = np.random.default_rng(7)
    bars = intraday.load_bars("SPY")
    if bars.empty:
        return []
    days = sorted(bars["date"].unique())[:-1]
    out = []
    for i in range(n):
        d = days[int(rng.integers(0, len(days)))]
        day = bars[bars["date"] == d]
        row = day.iloc[int(rng.integers(5, len(day) - 20))]
        spot = float(row["close"])
        hm = row["time"]
        t_open = datetime.strptime(f"{d} {hm}", "%Y-%m-%d %H:%M").replace(tzinfo=pr.ET)
        dte = int(rng.choice([0, 0, 0, 1, 2]))
        expiry = pd.bdate_range(d, periods=dte + 1)[-1].strftime("%Y-%m-%d")
        kind = rng.choice(["put credit", "call credit", "long call", "long put"])
        oid = f"demo-{i}"
        step = 5.0
        atm = round(spot / step) * step
        if kind == "put credit":
            legs = [("sell", "put", atm - step, 1.2), ("buy", "put", atm - 2 * step, 0.5)]
        elif kind == "call credit":
            legs = [("sell", "call", atm + step, 1.1), ("buy", "call", atm + 2 * step, 0.45)]
        elif kind == "long call":
            legs = [("buy", "call", atm, 2.5)]
        else:
            legs = [("buy", "put", atm, 2.4)]
        close_after = int(rng.integers(20, 240))
        t_close = t_open + pd.Timedelta(minutes=close_after)
        closes_early = rng.random() < 0.7 and t_close.strftime("%H:%M") < "15:59"
        for side, typ, k, px in legs:
            inst = f"demo://{typ}/{k}/{expiry}"
            base = {"order_id": oid, "symbol": "SPY", "instrument": inst, "type": typ, "strike": k,
                    "expiry": expiry, "strategy": None}
            out.append({**base, "side": side, "effect": "open", "qty": 1.0, "price": px,
                        "time": t_open.astimezone(timezone.utc).isoformat()})
            if closes_early:
                out.append({**base, "order_id": oid + "-c", "side": "sell" if side == "buy" else "buy",
                            "effect": "close", "qty": 1.0,
                            "price": round(max(px * rng.uniform(0.1, 1.9), 0.01), 2),
                            "time": t_close.astimezone(timezone.utc).isoformat()})
    return out
