"""Automatic daily IV log: the history Robinhood doesn't show you.

Once per trading day, at 3:45pm ET (quotes are still live; 15 minutes before
the close), it records for each tracked symbol:

  spot, front expiry + its ATM IV and straddle (the expected move),
  30-day constant-maturity IV, 25-delta skew, 20-day realized volatility

into data/history.sqlite. It runs inside the app on a background thread, so with
the program on autostart in the manager it needs no attention. If the app was
down at 3:45 it catches up as soon as it starts (until 8pm ET). Market holidays
are skipped (no new price bar today means no session).

Tracked symbols: SPY, QQQ, IWM, your watchlist, stock holdings and option
underlyings (capped at STOCKS_IV_LOG_MAX, default 40).

From this history: IV rank / percentile, and how often the expected move held.
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from datetime import date, datetime, time as dtime

from . import config, options_data, portfolio, prices, probability as pr, robinhood

LOG_TIME = dtime(15, 45)
LATEST_CATCHUP = dtime(20, 0)
CORE_SYMBOLS = ["SPY", "QQQ", "IWM"]
MAX_SYMBOLS = int(os.environ.get("STOCKS_IV_LOG_MAX", "40"))
ENABLED = os.environ.get("STOCKS_IV_LOGGER", "1").lower() not in ("0", "false", "no", "off")

state = {"running": False, "last_run": None, "last_count": 0, "last_source": None,
         "errors": [], "scheduled_date": None}
_lock = threading.Lock()

COLUMNS = ["date", "symbol", "taken_at", "source", "spot", "front_exp", "front_dte",
           "front_iv", "front_straddle", "iv30", "skew25", "rv20"]


def db_path():
    return config.ensure_data_dir() / "history.sqlite"


def _conn():
    c = sqlite3.connect(db_path())
    c.execute(f"""CREATE TABLE IF NOT EXISTS iv_snapshots (
        date TEXT, symbol TEXT, taken_at TEXT, source TEXT, spot REAL, front_exp TEXT,
        front_dte INTEGER, front_iv REAL, front_straddle REAL, iv30 REAL, skew25 REAL,
        rv20 REAL, PRIMARY KEY (date, symbol))""")
    return c


def tracked_symbols() -> list[str]:
    syms = list(CORE_SYMBOLS)
    wl = config.DATA_DIR / "watchlist.json"
    if wl.exists():
        syms += json.loads(wl.read_text())
    pf = portfolio.load() or {}
    syms += [h["symbol"] for h in pf.get("holdings", [])]
    syms += [o["underlying"] for o in (pf.get("options") or {}).get("open", [])]
    if robinhood.client.status().get("connected"):
        try:
            syms += [p["symbol"] for p in robinhood.client.stock_positions()]
            syms += [p["underlying"] for p in robinhood.client.option_positions()]
        except Exception:
            pass
    out = []
    for s in syms:
        s = (s or "").upper()
        if s and s not in out:
            out.append(s)
    return out[:MAX_SYMBOLS]


def snapshot_symbol(symbol: str, today: date | None = None) -> dict:
    today = today or datetime.now(pr.ET).date()
    bars = prices.get_history(symbol, prices.PriceCache())
    rv20 = pr.realized_vol(bars["Close"], 20) if bars is not None else None
    exps = [e for e in options_data.expirations(symbol) if date.fromisoformat(e) >= today]
    if not exps:
        raise ValueError("no option expirations")
    dte = {e: (date.fromisoformat(e) - today).days for e in exps}
    front = next((e for e in exps if dte[e] >= 1), exps[0])
    below = [e for e in exps if dte[e] <= 30]
    above = [e for e in exps if dte[e] >= 30]
    picks = {front}
    if below:
        picks.add(below[-1])
    if above:
        picks.add(above[0])

    # Pick strikes around the live price; a stale daily close would pick the wrong strikes.
    spot = options_data.spot(symbol) or (float(bars["Close"].iloc[-1]) if bars is not None else None)
    chains = {}
    for e in sorted(picks):
        guess = spot or 100.0
        chains[e] = options_data.chain(symbol, e, pick=options_data.pick_prices(guess, rv20 or 0.25, dte[e]))
        spot = chains[e].get("spot") or spot
    fc = chains[front]
    em = fc.get("expected_move") or robinhood.expected_move(fc["rows"], fc.get("spot"))
    iv_points = [(max(dte[e], 0.5), options_data.atm_iv(c)) for e, c in chains.items()]
    near30 = min(chains, key=lambda e: abs(dte[e] - 30))
    return {
        "date": today.isoformat(), "symbol": symbol,
        "taken_at": datetime.now(pr.ET).isoformat(timespec="minutes"),
        "source": fc.get("source"), "spot": spot, "front_exp": front, "front_dte": dte[front],
        "front_iv": options_data.atm_iv(fc), "front_straddle": em["dollars"] if em else None,
        "iv30": options_data.constant_maturity_iv(iv_points), "skew25": options_data.skew25(chains[near30]),
        "rv20": rv20,
    }


def save(rows: list[dict]) -> None:
    with _conn() as c:
        c.executemany(f"INSERT OR REPLACE INTO iv_snapshots VALUES ({','.join('?' * len(COLUMNS))})",
                      [tuple(r.get(k) for k in COLUMNS) for r in rows])


def run(force: bool = False, scheduled: bool = False) -> dict:
    """Snapshot every tracked symbol now. Returns a summary.
    A manual run (force) saves today's row too, but the 3:45pm scheduled run
    still happens and replaces it, so the history stays near-close."""
    with _lock:
        if state["running"]:
            return {"started": False, "reason": "already running"}
        state["running"] = True
    rows, errors = [], []
    try:
        today = datetime.now(pr.ET).date()
        if not force and not market_open_today(today):
            return {"started": False, "reason": "market closed today"}
        for sym in tracked_symbols():
            try:
                rows.append(snapshot_symbol(sym, today))
            except Exception as exc:
                errors.append(f"{sym}: {exc}")
            time.sleep(0.5 if options_data.source() == "robinhood" else 0)
        save(rows)
        state.update(last_run=datetime.now(pr.ET).isoformat(timespec="minutes"),
                     last_count=len(rows), last_source=options_data.source(), errors=errors[-20:])
        if scheduled:
            state["scheduled_date"] = today.isoformat()
        if rows:
            print(f"[iv-log] saved {len(rows)} symbols ({len(errors)} errors)")
        return {"started": True, "saved": len(rows), "errors": errors}
    finally:
        state["running"] = False


def market_open_today(today: date) -> bool:
    if today.weekday() >= 5:
        return False
    if config.DATA_PROVIDER == "demo":
        return True
    try:  # a holiday leaves no price bar for today
        bars = prices.get_provider().history(["SPY"], "5d").get("SPY")
        return bars is not None and bars.index[-1].date() == today
    except Exception:
        return True  # can't tell; try anyway


def logged_near_close(today: date) -> bool:
    """True if today's SPY row was taken at or after 3:45pm ET (a scheduled-time snapshot)."""
    with _conn() as c:
        row = c.execute("SELECT taken_at FROM iv_snapshots WHERE date = ? AND symbol = 'SPY'",
                        (today.isoformat(),)).fetchone()
    if not row or not row[0]:
        return False
    try:
        return datetime.fromisoformat(row[0]).astimezone(pr.ET).time() >= LOG_TIME
    except ValueError:
        return False


def due(now: datetime) -> bool:
    now = now.astimezone(pr.ET)
    return (now.weekday() < 5 and LOG_TIME <= now.time() <= LATEST_CATCHUP
            and state.get("scheduled_date") != now.date().isoformat()
            and not logged_near_close(now.date()))


def next_run_label(now: datetime) -> str:
    now = now.astimezone(pr.ET)
    d = now.date()
    done_today = state.get("scheduled_date") == d.isoformat() or logged_near_close(d)
    if d.weekday() >= 5 or now.time() > LATEST_CATCHUP or done_today:
        d = date.fromordinal(d.toordinal() + 1)
        while d.weekday() >= 5:
            d = date.fromordinal(d.toordinal() + 1)
        return f"{d.strftime('%a %b %d')} 3:45pm ET"
    if now.time() >= LOG_TIME:
        return "within 5 minutes"
    return f"today {d.strftime('%a %b %d')} 3:45pm ET"


def _loop():
    while True:
        try:
            now = datetime.now(pr.ET)
            if due(now):
                result = run(scheduled=True)
                if result.get("reason") == "market closed today":
                    state["scheduled_date"] = now.date().isoformat()  # holiday: don't retry all evening
        except Exception as exc:
            state["errors"] = (state["errors"] + [f"scheduler: {exc}"])[-20:]
        time.sleep(300)


def start_scheduler() -> None:
    if ENABLED:
        threading.Thread(target=_loop, daemon=True, name="iv-logger").start()


# ---- reading the history ------------------------------------------------------------

def history(symbol: str, limit_days: int = 400) -> list[dict]:
    with _conn() as c:
        cur = c.execute("SELECT * FROM iv_snapshots WHERE symbol = ? ORDER BY date DESC LIMIT ?",
                        (symbol.upper(), limit_days))
        names = [d[0] for d in cur.description]
        return [dict(zip(names, r)) for r in cur.fetchall()][::-1]


def iv_rank(rows: list[dict], current: float | None, key: str = "iv30", lookback: int = 252) -> dict:
    vals = [r[key] for r in rows[-lookback:] if r.get(key)]
    out = {"days": len(vals), "rank": None, "percentile": None, "low": None, "high": None}
    if current is None or len(vals) < 20:  # too little history to mean anything
        return out
    lo, hi = min(vals), max(vals)
    out.update(low=lo, high=hi,
               rank=(current - lo) / (hi - lo) if hi > lo else None,
               percentile=sum(v < current for v in vals) / len(vals))
    return out


def expected_move_record(rows: list[dict], closes) -> dict:
    """For past snapshots whose front expiry has passed: did the price finish inside
    spot ± straddle? closes: pandas Series of daily closes indexed by date."""
    if closes is None or closes.empty:
        return {"samples": 0}
    by_day = {d.date().isoformat(): float(v) for d, v in closes.items()}
    inside = total = 0
    for r in rows:
        exp_close = by_day.get(r.get("front_exp"))
        if exp_close is None or not r.get("front_straddle") or not r.get("spot"):
            continue
        total += 1
        inside += abs(exp_close - r["spot"]) <= r["front_straddle"]
    return {"samples": total, "inside_rate": inside / total if total else None}
