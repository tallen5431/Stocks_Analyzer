"""Grades your options trades from a Robinhood account activity CSV.

Option rows use these Trans Codes:
  BTO buy to open    STC sell to close    STO sell to open    BTC buy to close
  OEXP expired       OASGN assigned       OEXCS exercised
and the Description names the contract, e.g. "SPY 11/29/2024 Put $590.00"
(expiry rows read "Option Expiration for SPY 11/29/2024 Put $590.00").

Opens are matched to closes first-in-first-out per contract, producing one
"round trip" per closing event, with P/L from the Amount column (net of fees).
"""
from __future__ import annotations

import re
from collections import defaultdict
from datetime import date

import pandas as pd

CONTRACT_RE = re.compile(
    r"([A-Z][A-Z0-9.\-]*)\s+(\d{1,2}/\d{1,2}/\d{4})\s+(Call|Put)\s+\$([\d,]+(?:\.\d+)?)", re.I)
OPEN_CODES = {"BTO": "long", "STO": "short"}
CLOSE_CODES = {"STC": "long", "BTC": "short"}
TERMINAL_CODES = {"OEXP": "expired", "OASGN": "assigned", "OEXCS": "exercised"}
DTE_BUCKETS = [(0, 0, "0 DTE"), (1, 7, "1–7 DTE"), (8, 30, "8–30 DTE"), (31, 10_000, "31+ DTE")]


def _money(s) -> float:
    if s is None or (isinstance(s, float) and pd.isna(s)):
        return 0.0
    s = str(s).strip()
    neg = s.startswith("(") and s.endswith(")")
    s = re.sub(r"[^0-9.\-]", "", s)
    if s in ("", "-", "."):
        return 0.0
    return -float(s) if neg else float(s)


def _qty(s) -> float:
    return abs(_money(re.sub(r"[A-Za-z]+$", "", str(s)))) if s is not None else 0.0


def parse_contract(desc: str):
    m = CONTRACT_RE.search(str(desc or ""))
    if not m:
        return None
    month, day, year = (int(x) for x in m.group(2).split("/"))
    return (m.group(1).upper(), date(year, month, day).isoformat(),
            m.group(3).lower(), float(m.group(4).replace(",", "")))


def dte_bucket(dte: int) -> str:
    for lo, hi, label in DTE_BUCKETS:
        if lo <= dte <= hi:
            return label
    return "expired at open"


def _underlying_close(symbol: str, day: str) -> float | None:
    """Daily close of the underlying on `day` (for valuing assignments / exercises)."""
    from . import prices
    try:
        bars = prices.get_long_history(symbol)
    except Exception:
        return None
    if bars is None or bars.empty:
        return None
    hit = bars[bars.index.strftime("%Y-%m-%d") <= day]
    return float(hit["Close"].iloc[-1]) if not hit.empty else None


def match_trades(df: pd.DataFrame, settle=_underlying_close) -> dict:
    """df: activity rows already sorted oldest-first. Returns round trips + open lots.
    Assignments and exercises are valued at intrinsic value (underlying close that
    day), not as zero, so an assigned short isn't graded as 'kept the premium'."""
    lots: dict[tuple, list[dict]] = defaultdict(list)   # contract -> FIFO open lots
    trips: list[dict] = []
    unmatched = 0

    for rec in df.to_dict("records"):
        code = str(rec.get("Trans Code", "")).strip().upper()
        if code not in OPEN_CODES and code not in CLOSE_CODES and code not in TERMINAL_CODES:
            continue
        contract = parse_contract(rec.get("Description"))
        if not contract:
            unmatched += 1
            continue
        qty = _qty(rec.get("Quantity"))
        amount = _money(rec.get("Amount"))
        day = pd.to_datetime(rec.get("Activity Date"), errors="coerce")
        day = day.date().isoformat() if pd.notna(day) else None

        if code in OPEN_CODES:
            if qty <= 0:
                continue
            if not amount:  # fall back to premium x 100 when Amount is blank
                amount = _money(rec.get("Price")) * qty * 100 * (-1 if code == "BTO" else 1)
            lots[contract].append({"side": OPEN_CODES[code], "qty": qty,
                                   "cash_per": amount / qty, "date": day})
            continue

        # Closing event: consume lots FIFO.
        side = CLOSE_CODES.get(code)
        outcome = TERMINAL_CODES.get(code, "closed")
        open_lots = [l for l in lots[contract] if side is None or l["side"] == side]
        if not qty:  # expiry rows sometimes omit quantity: close everything open
            qty = sum(l["qty"] for l in open_lots)
        close_per = amount / qty if qty and code in CLOSE_CODES else 0.0
        if code in CLOSE_CODES and not amount:
            close_per = _money(rec.get("Price")) * 100 * (1 if code == "STC" else -1)
        intrinsic = None
        if code in ("OASGN", "OEXCS"):
            px = settle(contract[0], min(day, contract[1])) if day else None
            if px is not None:
                intrinsic = max(px - contract[3], 0) if contract[2] == "call" else max(contract[3] - px, 0)
        remaining = qty
        for lot in open_lots:
            if remaining <= 1e-9:
                break
            take = min(lot["qty"], remaining)
            per = close_per
            if code in ("OASGN", "OEXCS"):  # long receives intrinsic value, short pays it
                per = None if intrinsic is None else intrinsic * 100 * (1 if lot["side"] == "long" else -1)
            trips.append(_trip(contract, lot, take, per, day, outcome if per is not None or code not in ("OASGN", "OEXCS")
                               else outcome + " (no price)"))
            lot["qty"] -= take
            remaining -= take
        lots[contract] = [l for l in lots[contract] if l["qty"] > 1e-9]
        if remaining > 1e-9:
            unmatched += 1  # closing rows whose open is before the report's start

    open_positions = [
        {"underlying": c[0], "expiry": c[1], "type": c[2], "strike": c[3], "side": l["side"],
         "qty": l["qty"], "open_date": l["date"], "cost_per_contract": -l["cash_per"]}
        for c, ls in lots.items() for l in ls
    ]
    return {"trips": trips, "open": open_positions, "unmatched_rows": unmatched}


def _trip(contract, lot, qty, close_per, close_date, outcome) -> dict:
    underlying, expiry, typ, strike = contract
    open_cash = lot["cash_per"] * qty
    close_cash = None if close_per is None else close_per * qty
    dte = (date.fromisoformat(expiry) - date.fromisoformat(lot["date"])).days if lot["date"] else None
    hold = ((date.fromisoformat(close_date) - date.fromisoformat(lot["date"])).days
            if lot["date"] and close_date else None)
    return {
        "underlying": underlying, "expiry": expiry, "type": typ, "strike": strike,
        "side": lot["side"], "qty": qty, "open_date": lot["date"], "close_date": close_date,
        "outcome": outcome, "dte_at_open": dte, "dte_bucket": dte_bucket(dte) if dte is not None else None,
        "hold_days": hold, "weekday": pd.Timestamp(lot["date"]).day_name() if lot["date"] else None,
        "premium": round(abs(open_cash), 2),
        "pl": None if close_cash is None else round(open_cash + close_cash, 2),
        "pl_pct": round((open_cash + close_cash) / abs(open_cash), 4) if open_cash and close_cash is not None else None,
    }


def stats(trips: list[dict]) -> dict:
    trips = [t for t in trips if t.get("pl") is not None]  # unpriced assignments are left out
    if not trips:
        return {"trades": 0}
    pls = [t["pl"] for t in trips]
    wins = [p for p in pls if p > 0]
    losses = [p for p in pls if p <= 0]
    longs = [t for t in trips if t["side"] == "long"]
    return {
        "trades": len(trips),
        "win_rate": len(wins) / len(trips),
        "total_pl": round(sum(pls), 2),
        "expectancy": round(sum(pls) / len(trips), 2),
        "avg_win": round(sum(wins) / len(wins), 2) if wins else None,
        "avg_loss": round(sum(losses) / len(losses), 2) if losses else None,
        "largest_loss": round(min(losses), 2) if losses else None,
        "largest_win": round(max(pls), 2),
        "profit_factor": round(sum(wins) / -sum(losses), 2) if losses and sum(losses) < 0 else None,
        "long_expired_worthless": (sum(1 for t in longs if t["outcome"] == "expired") / len(longs))
        if longs else None,
    }


GROUPS = {
    "side": lambda t: "bought (long)" if t["side"] == "long" else "sold (short)",
    "type": lambda t: t["type"],
    "dte_bucket": lambda t: t["dte_bucket"] or "unknown",
    "underlying": lambda t: t["underlying"],
    "weekday": lambda t: t["weekday"] or "unknown",
    "outcome": lambda t: t["outcome"],
    "strategy": lambda t: f"{'long' if t['side'] == 'long' else 'short'} {t['type']}",
}


def report(trips: list[dict]) -> dict:
    by = {}
    for name, key in GROUPS.items():
        buckets: dict[str, list] = defaultdict(list)
        for t in trips:
            buckets[key(t)].append(t)
        by[name] = sorted(({"group": g, **stats(ts)} for g, ts in buckets.items()),
                          key=lambda r: -r["trades"])
    return {"overall": stats(trips), "by": by}
