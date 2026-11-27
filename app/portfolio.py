"""Robinhood portfolio import — read-only, from CSV. No credentials, no trading.

Two accepted formats:

1. Robinhood account activity report (Account -> Reports and statements ->
   Reports -> generate a CSV). Columns include:
   Activity Date, Process Date, Settle Date, Instrument, Description,
   Trans Code, Quantity, Price, Amount
   Buys/sells are replayed oldest-first into average-cost positions; splits
   (SPL) add shares; dividends (CDIV) are totalled.

2. A simple holdings CSV you write yourself: symbol, shares, avg_cost
"""
from __future__ import annotations

import io
import json
import re

import pandas as pd

from . import config, options_history


def _money(s) -> float:
    """'$1,234.56' -> 1234.56, '($12.00)' -> -12.0, '' -> 0.0"""
    if s is None or (isinstance(s, float) and pd.isna(s)):
        return 0.0
    s = str(s).strip()
    neg = s.startswith("(") and s.endswith(")")
    s = re.sub(r"[^0-9.\-]", "", s)
    if s in ("", "-", "."):
        return 0.0
    v = float(s)
    return -v if neg else v


def _qty(s) -> float:
    # Robinhood sometimes suffixes quantities (e.g. "5S" on split rows).
    return _money(re.sub(r"[A-Za-z]+$", "", str(s))) if s is not None else 0.0


def parse_robinhood_activity(df: pd.DataFrame) -> dict:
    df = df.rename(columns=lambda c: str(c).strip())
    df = df[df["Trans Code"].notna()].copy()
    df["_date"] = pd.to_datetime(df["Activity Date"], errors="coerce", format="mixed")
    df["_order"] = range(len(df))
    # Reports list newest first; replay oldest first, keeping same-day order reversed.
    df = df.sort_values(["_date", "_order"], ascending=[True, False])
    options = options_history.match_trades(df)
    df = df[df["Instrument"].notna()]

    positions: dict[str, dict] = {}
    dividends = 0.0
    realized = 0.0
    for rec in df.to_dict("records"):
        sym = str(rec["Instrument"]).strip().upper().replace(".", "-")
        code = str(rec["Trans Code"]).strip().upper()
        qty = abs(_qty(rec.get("Quantity")))
        price = _money(rec.get("Price"))
        pos = positions.setdefault(sym, {"shares": 0.0, "cost": 0.0})
        if code == "BUY":
            pos["shares"] += qty
            pos["cost"] += qty * price
        elif code == "SELL" and pos["shares"] > 0:
            qty = min(qty, pos["shares"])
            avg = pos["cost"] / pos["shares"]
            realized += qty * (price - avg)
            pos["cost"] -= qty * avg
            pos["shares"] -= qty
        elif code == "SPL":
            pos["shares"] += qty
        elif code == "CDIV":
            dividends += _money(rec.get("Amount"))

    holdings = [
        {"symbol": s, "shares": round(p["shares"], 6), "avg_cost": round(p["cost"] / p["shares"], 4)}
        for s, p in sorted(positions.items()) if p["shares"] > 1e-6
    ]
    return {"source": "robinhood_activity", "holdings": holdings,
            "dividends": round(dividends, 2), "realized_pl": round(realized, 2),
            "options": options}


def parse_simple_holdings(df: pd.DataFrame) -> dict:
    df = df.rename(columns=lambda c: str(c).strip().lower())
    holdings = [
        {"symbol": str(r["symbol"]).strip().upper().replace(".", "-"),
         "shares": _qty(r["shares"]),
         "avg_cost": _money(r.get("avg_cost", 0))}
        for r in df.to_dict("records") if str(r.get("symbol", "")).strip()
    ]
    return {"source": "simple_csv", "holdings": [h for h in holdings if h["shares"] > 0],
            "dividends": None, "realized_pl": None}


def parse_csv(text: str) -> dict:
    df = pd.read_csv(io.StringIO(text), dtype=str, on_bad_lines="skip")
    cols = {str(c).strip().lower() for c in df.columns}
    if {"trans code", "instrument"} <= cols:
        return parse_robinhood_activity(df)
    if {"symbol", "shares"} <= cols:
        return parse_simple_holdings(df)
    raise ValueError("Unrecognized CSV. Expected a Robinhood activity report "
                     "or columns: symbol, shares, avg_cost")


def _path():
    return config.ensure_data_dir() / "portfolio.json"


def save(portfolio: dict) -> None:
    config.write_json(_path(), portfolio, indent=2)


def load() -> dict | None:
    pf = config.read_json(_path(), None)
    return pf if isinstance(pf, dict) else None


def valuate(portfolio: dict, quotes: dict[str, dict]) -> dict:
    """Join holdings with latest prices. quotes: symbol -> {price, chg_1d, sector, name}."""
    rows, total_value, total_cost = [], 0.0, 0.0
    for h in portfolio["holdings"]:
        q = quotes.get(h["symbol"], {})
        price = q.get("price")
        value = price * h["shares"] if price is not None else None
        cost = h["avg_cost"] * h["shares"]
        if value is not None:
            total_value += value
            total_cost += cost
        rows.append({
            **h, "name": q.get("name"), "sector": q.get("sector") or "Other / not in S&P 500",
            "price": price, "chg_1d": q.get("chg_1d"), "value": value, "cost": cost,
            "pl": value - cost if value is not None else None,
            "pl_pct": (value / cost - 1) if value is not None and cost else None,
            "in_sp500": bool(q.get("in_sp500")),
        })
    for r in rows:
        r["weight"] = r["value"] / total_value if r["value"] and total_value else None
    sectors: dict[str, float] = {}
    for r in rows:
        if r["value"]:
            sectors[r["sector"]] = sectors.get(r["sector"], 0) + r["value"]
    return {
        "holdings": sorted(rows, key=lambda r: -(r["value"] or 0)),
        "total_value": total_value, "total_cost": total_cost,
        "total_pl": total_value - total_cost,
        "sector_weights": {k: v / total_value for k, v in sorted(sectors.items(), key=lambda kv: -kv[1])}
        if total_value else {},
        "dividends": portfolio.get("dividends"), "realized_pl": portfolio.get("realized_pl"),
        "source": portfolio.get("source"), "imported_at": portfolio.get("imported_at"),
    }
