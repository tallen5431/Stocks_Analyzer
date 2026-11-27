"""Probability math: Black-Scholes pricing/Greeks, implied (option-market) odds,
historical (what the stock actually did) odds, and the probability cone.

Two views of the same question, deliberately side by side:
- implied:    a lognormal distribution using the option's implied volatility,
              with no drift (how options are priced). Odds the market is charging.
- historical: every past window of the same number of trading days, applied to
              today's price. Captures fat tails and the stock's real drift, but
              assumes the future resembles the sampled past.
"""
from __future__ import annotations

import math
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

ET = ZoneInfo("America/New_York")
SQRT2 = math.sqrt(2.0)


def _erf(x):
    """Vectorized erf (Abramowitz & Stegun 7.1.26, max error 1.5e-7): fast enough
    for Monte Carlo over thousands of paths."""
    x = np.asarray(x, dtype=float)
    sign = np.sign(x)
    a = np.abs(x)
    t = 1.0 / (1.0 + 0.3275911 * a)
    y = 1.0 - (((((1.061405429 * t - 1.453152027) * t) + 1.421413741) * t - 0.284496736) * t
               + 0.254829592) * t * np.exp(-a * a)
    return sign * y


def ncdf(x):
    return 0.5 * (1.0 + _erf(np.asarray(x, dtype=float) / SQRT2))


def npdf(x):
    x = np.asarray(x, dtype=float)
    return np.exp(-0.5 * x * x) / math.sqrt(2 * math.pi)


# ---- time to expiry --------------------------------------------------------------

def years_to_expiry(expiry: str, now: datetime | None = None) -> float:
    """Calendar time until 4pm ET on the expiry date, in years (min ~15 minutes)."""
    now = now or datetime.now(ET)
    close = datetime.combine(date.fromisoformat(expiry), time(16, 0), ET)
    seconds = (close - now.astimezone(ET)).total_seconds()
    return max(seconds, 900) / (365 * 24 * 3600)


def trading_days_to(expiry: str, today: date | None = None) -> int:
    """Trading sessions after today up to and including expiry (0 for same-day)."""
    today = today or datetime.now(ET).date()
    return int(np.busday_count(today + timedelta(days=1), date.fromisoformat(expiry) + timedelta(days=1)))


# ---- Black-Scholes (r = 0, no dividends: fine for short-dated estimates) ---------

def bs_price(S, K, T, sigma, kind: str):
    S, K = np.asarray(S, float), np.asarray(K, float)
    T = np.maximum(np.asarray(T, float), 1e-9)
    sigma = np.maximum(np.asarray(sigma, float), 1e-6)
    d1 = (np.log(S / K) + 0.5 * sigma ** 2 * T) / (sigma * np.sqrt(T))
    d2 = d1 - sigma * np.sqrt(T)
    if kind == "call":
        return S * ncdf(d1) - K * ncdf(d2)
    return K * ncdf(-d2) - S * ncdf(-d1)


def bs_greeks(S, K, T, sigma, kind: str) -> dict:
    """Per-share Greeks in the same units Robinhood uses:
    theta per calendar day, vega per 1 IV point (0.01)."""
    T = max(float(T), 1e-9)
    sigma = max(float(sigma), 1e-6)
    d1 = (math.log(S / K) + 0.5 * sigma ** 2 * T) / (sigma * math.sqrt(T))
    pdf = float(npdf(d1))
    delta = float(ncdf(d1)) if kind == "call" else float(ncdf(d1)) - 1
    gamma = pdf / (S * sigma * math.sqrt(T))
    theta = -S * pdf * sigma / (2 * math.sqrt(T)) / 365
    vega = S * pdf * math.sqrt(T) / 100
    return {"delta": delta, "gamma": gamma, "theta": theta, "vega": vega}


# ---- implied odds ------------------------------------------------------------------

def implied_odds(S: float, targets, sigma: float, T: float) -> list[dict]:
    """P(finish above/below) and P(touch before expiry) under a driftless lognormal."""
    out = []
    sd = sigma * math.sqrt(T)
    for K in targets:
        d2 = (math.log(S / K) - 0.5 * sd * sd) / sd
        above = float(ncdf(d2))
        finish_beyond = above if K >= S else 1 - above
        # Reflection principle: touching is ~2x as likely as finishing beyond.
        out.append({"target": K, "above": above, "below": 1 - above,
                    "touch": min(1.0, 2 * finish_beyond)})
    return out


def implied_range(S: float, lo: float, hi: float, sigma: float, T: float) -> float:
    a = implied_odds(S, [lo, hi], sigma, T)
    return max(0.0, a[0]["above"] - a[1]["above"])


def terminal_samples_implied(S: float, sigma: float, T: float, n: int = 20000, seed: int = 0):
    z = np.random.default_rng(seed).standard_normal(n)
    return S * np.exp(-0.5 * sigma ** 2 * T + sigma * math.sqrt(T) * z)


# ---- historical odds ---------------------------------------------------------------

def historical_windows(bars: pd.DataFrame, n: int) -> dict:
    """Every overlapping n-trading-day window: end return, and the highest high /
    lowest low reached along the way, all relative to the starting close."""
    n = max(int(n), 1)
    close = bars["Close"].to_numpy(float)
    high = bars["High"].to_numpy(float) if "High" in bars else close
    low = bars["Low"].to_numpy(float) if "Low" in bars else close
    if len(close) <= n + 20:
        return {"n": n, "count": 0}
    start = close[:-n]
    end = close[n:]
    hi_win = np.lib.stride_tricks.sliding_window_view(high[1:], n).max(axis=1)
    lo_win = np.lib.stride_tricks.sliding_window_view(low[1:], n).min(axis=1)
    return {"n": n, "count": len(start), "end": end / start,
            "max": hi_win[:len(start)] / start, "min": lo_win[:len(start)] / start,
            "years": round(len(close) / 252, 1)}


def historical_odds(S: float, targets, win: dict) -> list[dict]:
    if not win.get("count"):
        return [{"target": K, "above": None, "below": None, "touch": None} for K in targets]
    out = []
    for K in targets:
        r = K / S
        above = float(np.mean(win["end"] > r))
        touch = float(np.mean(win["max"] >= r)) if r >= 1 else float(np.mean(win["min"] <= r))
        out.append({"target": K, "above": above, "below": 1 - above, "touch": touch})
    return out


def historical_range(S: float, lo: float, hi: float, win: dict) -> dict | None:
    if not win.get("count"):
        return None
    end = win["end"] * S
    return {"at_expiry": float(np.mean((end >= lo) & (end <= hi))),
            "whole_time": float(np.mean((win["max"] * S <= hi) & (win["min"] * S >= lo)))}


def realized_vol(close: pd.Series, window: int = 20) -> float | None:
    r = np.log(close.astype(float)).diff().dropna().tail(window)
    return float(r.std() * math.sqrt(252)) if len(r) >= 5 else None


# ---- cone --------------------------------------------------------------------------

def cone(S: float, sigma: float, expiry: str, today: date | None = None) -> list[dict]:
    """68% / 95% price bands for each trading day up to expiry (driftless, implied vol)."""
    today = today or datetime.now(ET).date()
    days = pd.bdate_range(today, date.fromisoformat(expiry))
    out = []
    for d in days:
        t = max((d.date() - today).days, 0) / 365
        sd = sigma * math.sqrt(t)
        out.append({"time": d.strftime("%Y-%m-%d"),
                    "up1": S * math.exp(sd), "dn1": S * math.exp(-sd),
                    "up2": S * math.exp(2 * sd), "dn2": S * math.exp(-2 * sd)})
    return out
