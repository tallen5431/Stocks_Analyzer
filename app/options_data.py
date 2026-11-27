"""One interface for option chains, whatever the source:

- Robinhood (when connected): the same quotes you trade on, with Greeks.
- Yahoo Finance via yfinance (fallback): free, ~15 min delayed, IV but no Greeks,
  so Greeks are calculated here with Black-Scholes.
- Demo (STOCKS_DATA_PROVIDER=demo): synthetic chains, for tests and offline use.

Every source returns the same shape:
  {"symbol", "expiration", "dte", "spot", "source",
   "rows": [{"strike", "call": {...}, "put": {...}}]}
where each side has bid, ask, mark, implied_volatility, delta, gamma, theta,
vega, open_interest, volume.

Also: chain statistics used by the odds panel and the IV logger (ATM IV,
straddle / expected move, 25-delta skew, 30-day constant-maturity IV).
"""
from __future__ import annotations

import math
import time
import zlib
from datetime import date, datetime, timedelta

import numpy as np

from . import config, prices, probability as pr, robinhood


def source() -> str:
    if config.DATA_PROVIDER == "demo":
        return "demo"
    return "robinhood" if robinhood.client.status().get("connected") else "yfinance"


# ---- expirations / chains --------------------------------------------------------

_yf_exp_cache: dict[str, tuple[float, list[str]]] = {}


def expirations(symbol: str) -> list[str]:
    src = source()
    if src == "robinhood":
        return robinhood.client.expirations(symbol)["expirations"]
    if src == "demo":
        return _demo_expirations(symbol)
    hit = _yf_exp_cache.get(symbol)
    if hit and time.time() - hit[0] < 3600:
        return hit[1]
    import yfinance as yf
    exps = list(yf.Ticker(symbol).options)
    _yf_exp_cache[symbol] = (time.time(), exps)
    return exps


def spot(symbol: str) -> float | None:
    """Latest price: Robinhood quote when connected, else Yahoo/demo last close."""
    src = source()
    if src == "robinhood":
        return robinhood.client.spot(symbol)
    if src == "demo":
        return float(prices.get_history(symbol, prices.PriceCache())["Close"].iloc[-1])
    hit = _yf_spot_cache.get(symbol)
    if hit and time.time() - hit[0] < 30:
        return hit[1]
    import yfinance as yf
    hist = yf.Ticker(symbol).history(period="1d", interval="1m")
    value = float(hist["Close"].iloc[-1]) if not hist.empty else None
    _yf_spot_cache[symbol] = (time.time(), value)
    return value


_yf_spot_cache: dict[str, tuple[float, float | None]] = {}
_yf_chain_cache: dict[tuple, tuple[float, tuple]] = {}


def chain(symbol: str, expiration: str, strikes_each_side: int = 10,
          pick: list[float] | None = None) -> dict:
    symbol = symbol.strip().upper()
    src = source()
    if src == "robinhood":
        c = robinhood.client.chain(symbol, expiration, strikes_each_side, pick=pick)
        c = {**c, "source": "robinhood"}
        _fill_missing_greeks(c)
        return c
    if expiration not in expirations(symbol):
        raise ValueError("Unknown expiration for this symbol")
    if src == "demo":
        rows, spot = _demo_chain(symbol, expiration)
    else:
        rows, spot = _yf_chain(symbol, expiration)
    rows = _select_strikes(rows, spot, strikes_each_side, pick)
    c = {"symbol": symbol, "expiration": expiration, "dte": _dte(expiration),
         "spot": spot, "source": src, "rows": rows}
    _fill_missing_greeks(c)
    c["expected_move"] = robinhood.expected_move(rows, spot)
    return c


def _dte(expiry: str) -> int:
    return (date.fromisoformat(expiry) - datetime.now(pr.ET).date()).days


def _select_strikes(rows, spot, each_side, pick):
    rows = sorted(rows, key=lambda r: r["strike"])
    if not rows or not spot:
        return rows
    strikes = [r["strike"] for r in rows]
    if pick:
        keep = {min(strikes, key=lambda k: abs(k - p)) for p in pick}
    else:
        i = min(range(len(strikes)), key=lambda k: abs(strikes[k] - spot))
        each_side = max(2, min(int(each_side), 60))
        keep = set(strikes[max(0, i - each_side): i + each_side + 1])
    return [r for r in rows if r["strike"] in keep]


def _fill_missing_greeks(c: dict) -> None:
    """Black-Scholes Greeks wherever the source didn't provide them (Yahoo, demo)."""
    spot = c.get("spot")
    if not spot:
        return
    T = pr.years_to_expiry(c["expiration"])
    for row in c["rows"]:
        for kind in ("call", "put"):
            side = row.get(kind)
            if not side:
                continue
            iv = side.get("implied_volatility")
            if iv and iv > 0.01 and side.get("delta") is None:
                side.update(pr.bs_greeks(spot, row["strike"], T, iv, kind))


def _side(bid, ask, last, iv, oi, vol):
    def f(x):
        try:
            x = float(x)
            return None if math.isnan(x) else x
        except (TypeError, ValueError):
            return None
    bid, ask, last = f(bid), f(ask), f(last)
    # A 0 bid is a real quote (common far out of the money): use the mid, not a stale last trade.
    mark = (bid + ask) / 2 if bid is not None and ask else last
    return {"bid": bid, "ask": ask, "mark": mark, "implied_volatility": f(iv),
            "open_interest": f(oi), "volume": f(vol),
            "delta": None, "gamma": None, "theta": None, "vega": None}


def _yf_chain(symbol, expiration):
    """Yahoo chain for one expiry, cached 60 s (each call is a slow network request)."""
    hit = _yf_chain_cache.get((symbol, expiration))
    if hit and time.time() - hit[0] < 60:
        return hit[1]
    result = _yf_chain_fetch(symbol, expiration)
    _yf_chain_cache[(symbol, expiration)] = (time.time(), result)
    return result


def _yf_chain_fetch(symbol, expiration):
    import yfinance as yf
    oc = yf.Ticker(symbol).option_chain(expiration)
    spot_px = spot(symbol)
    rows: dict[float, dict] = {}
    for kind, df in (("call", oc.calls), ("put", oc.puts)):
        for r in df.to_dict("records"):
            k = float(r["strike"])
            rows.setdefault(k, {"strike": k})[kind] = _side(
                r.get("bid"), r.get("ask"), r.get("lastPrice"), r.get("impliedVolatility"),
                r.get("openInterest"), r.get("volume"))
    return list(rows.values()), spot_px


# ---- demo source (deterministic, offline) -------------------------------------------

def _demo_expirations(symbol: str) -> list[str]:
    today = datetime.now(pr.ET).date()
    days = [today] if today.weekday() < 5 else []
    friday = today + timedelta(days=(4 - today.weekday()) % 7 or 7)
    days += [friday + timedelta(weeks=w) for w in range(8)]
    days += [friday + timedelta(weeks=w) for w in (12, 16, 26)]
    return sorted({d.isoformat() for d in days})


def _demo_chain(symbol: str, expiration: str):
    bars = prices.get_history(symbol, prices.PriceCache())
    spot = float(bars["Close"].iloc[-1])
    base = (pr.realized_vol(bars["Close"], 30) or 0.25) * 1.15
    T = pr.years_to_expiry(expiration)
    step = 1.0 if spot < 200 else 5.0
    rng = np.random.default_rng(zlib.crc32(f"{symbol}{expiration}".encode()))
    rows = []
    for k in np.arange(round(spot * 0.8 / step) * step, spot * 1.2, step):
        k = float(k)
        iv = base * (1 + 0.8 * max(0.0, 1 - k / spot) + 0.2 * max(0.0, k / spot - 1))  # put skew
        row = {"strike": k}
        for kind in ("call", "put"):
            mid = float(pr.bs_price(spot, k, T, iv, kind))
            half = max(0.01, mid * 0.02)
            row[kind] = _side(max(mid - half, 0.0), mid + half, mid, iv,
                              int(rng.integers(50, 20000)), int(rng.integers(0, 5000)))
        rows.append(row)
    return rows, spot


# ---- chain statistics -------------------------------------------------------------

def atm_iv(c: dict) -> float | None:
    rows, spot = c.get("rows") or [], c.get("spot")
    if not rows or not spot:
        return None
    atm = min(rows, key=lambda r: abs(r["strike"] - spot))
    ivs = [atm.get(k, {}).get("implied_volatility") for k in ("call", "put")]
    ivs = [v for v in ivs if v and v > 0.01]
    return sum(ivs) / len(ivs) if ivs else None


def skew25(c: dict) -> float | None:
    """IV of the ~25-delta put minus the ~25-delta call (positive = downside fear)."""
    puts = [(r["put"], r["strike"]) for r in c.get("rows", []) if r.get("put", {}).get("delta") is not None]
    calls = [(r["call"], r["strike"]) for r in c.get("rows", []) if r.get("call", {}).get("delta") is not None]
    if not puts or not calls:
        return None
    p = min(puts, key=lambda x: abs(x[0]["delta"] + 0.25))[0]
    q = min(calls, key=lambda x: abs(x[0]["delta"] - 0.25))[0]
    if abs(p["delta"] + 0.25) > 0.15 or abs(q["delta"] - 0.25) > 0.15:
        return None  # strikes too far from 25 delta to be meaningful
    if not p.get("implied_volatility") or not q.get("implied_volatility"):
        return None
    return p["implied_volatility"] - q["implied_volatility"]


def constant_maturity_iv(points: list[tuple[float, float]], target_days: float = 30) -> float | None:
    """Interpolate ATM IV to a fixed horizon in total variance (sigma^2 * t).
    points: (days_to_expiry, atm_iv)."""
    pts = sorted((d, v) for d, v in points if v and d > 0)
    if not pts:
        return None
    below = [p for p in pts if p[0] <= target_days]
    above = [p for p in pts if p[0] >= target_days]
    if not below or not above:
        return min(pts, key=lambda p: abs(p[0] - target_days))[1]
    (d1, v1), (d2, v2) = below[-1], above[0]
    if d1 == d2:
        return v1
    w = (target_days - d1) / (d2 - d1)
    var = (1 - w) * v1 ** 2 * d1 + w * v2 ** 2 * d2
    return math.sqrt(var / target_days)


def pick_prices(spot: float, sigma: float, days: float) -> list[float]:
    """Prices at -1.5..+1.5 standard moves, enough to locate ATM and 25-delta strikes."""
    sd = max(sigma, 0.05) * math.sqrt(max(days, 1) / 365)
    return [spot * math.exp(k * sd) for k in (-1.5, -1.0, -0.67, -0.33, 0, 0.33, 0.67, 1.0, 1.5)]
