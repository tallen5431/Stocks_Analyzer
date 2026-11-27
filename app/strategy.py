"""Strategy analysis for single-expiry option positions (1-4 legs).

For a set of legs priced off the chain, computes:
- P/L at expiry and at the halfway point (Black-Scholes with each leg's IV)
- net debit/credit, breakevens, max profit / max loss (flags unlimited)
- combined position Greeks
- chance of profit and average P/L (expected value) at expiry under the implied
  distribution AND the stock's historical distribution
- a simulation of exit rules (take profit at X% of max profit, stop at Y x
  premium) vs holding to expiry, on implied-volatility random paths

All money figures are per position (contracts x 100 shares).
"""
from __future__ import annotations

import math

import numpy as np

from . import probability as pr

MULT = 100
MAX_LEGS = 4

TEMPLATES = {
    # name: list of (side, type, strike_offset_in_steps_from_ATM) or delta targets
    "long_call": [("buy", "call", {"delta": 0.50})],
    "long_put": [("buy", "put", {"delta": -0.50})],
    "short_put": [("sell", "put", {"delta": -0.20})],
    "bull_put_spread": [("sell", "put", {"delta": -0.25}), ("buy", "put", {"delta": -0.12})],
    "bear_call_spread": [("sell", "call", {"delta": 0.25}), ("buy", "call", {"delta": 0.12})],
    "bull_call_spread": [("buy", "call", {"delta": 0.50}), ("sell", "call", {"delta": 0.30})],
    "bear_put_spread": [("buy", "put", {"delta": -0.50}), ("sell", "put", {"delta": -0.30})],
    "iron_condor": [("sell", "put", {"delta": -0.20}), ("buy", "put", {"delta": -0.10}),
                    ("sell", "call", {"delta": 0.20}), ("buy", "call", {"delta": 0.10})],
    "long_straddle": [("buy", "call", {"delta": 0.50}), ("buy", "put", {"delta": -0.50})],
    "short_strangle": [("sell", "put", {"delta": -0.16}), ("sell", "call", {"delta": 0.16})],
}


def build_template(name: str, chain: dict) -> list[dict]:
    if name not in TEMPLATES:
        raise ValueError("Unknown template")
    legs = []
    for side, kind, target in TEMPLATES[name]:
        cands = [r for r in chain["rows"] if r.get(kind, {}).get("delta") is not None]
        if not cands:
            raise ValueError("Chain has no deltas to pick strikes from")
        row = min(cands, key=lambda r: abs(r[kind]["delta"] - target["delta"]))
        legs.append({"side": side, "type": kind, "strike": row["strike"], "qty": 1})
    # Spreads need distinct strikes; nudge the long wing outward if they collided.
    strikes = sorted({r["strike"] for r in chain["rows"]})
    for i in range(1, len(legs)):
        a, b = legs[i - 1], legs[i]
        if a["type"] == b["type"] and a["strike"] == b["strike"] and a["side"] != b["side"]:
            j = strikes.index(b["strike"])
            j = j - 1 if b["type"] == "put" else j + 1
            if 0 <= j < len(strikes):
                b["strike"] = strikes[j]
    return legs


def price_legs(legs: list[dict], chain: dict) -> list[dict]:
    """Attach mark price, IV and Greeks from the chain to each leg."""
    by_strike = {r["strike"]: r for r in chain["rows"]}
    out = []
    if not 1 <= len(legs) <= MAX_LEGS:
        raise ValueError(f"Use 1 to {MAX_LEGS} legs")
    for leg in legs:
        side, kind = leg.get("side"), leg.get("type")
        if side not in ("buy", "sell") or kind not in ("call", "put"):
            raise ValueError("Each leg needs side buy/sell and type call/put")
        qty = int(leg.get("qty") or 1)
        if not 1 <= qty <= 100:
            raise ValueError("Quantity must be 1-100")
        row = by_strike.get(float(leg.get("strike")))
        quote = (row or {}).get(kind)
        if not quote or quote.get("mark") is None:
            raise ValueError(f"No quote for the {leg.get('strike')} {kind}")
        iv = quote.get("implied_volatility") or 0
        if iv <= 0.01:
            raise ValueError(f"No implied volatility for the {leg.get('strike')} {kind}")
        out.append({"side": side, "type": kind, "strike": float(leg["strike"]), "qty": qty,
                    "sign": 1 if side == "buy" else -1, "price": quote["mark"], "iv": iv,
                    "bid": quote.get("bid"), "ask": quote.get("ask"),
                    **{g: quote.get(g) for g in ("delta", "gamma", "theta", "vega")}})
    return out


def _intrinsic(kind, S, K):
    return np.maximum(S - K, 0) if kind == "call" else np.maximum(K - S, 0)


def pl_at_expiry(legs, S):
    S = np.asarray(S, float)
    total = np.zeros_like(S)
    for l in legs:
        total += l["sign"] * l["qty"] * MULT * (_intrinsic(l["type"], S, l["strike"]) - l["price"])
    return total


def pl_before_expiry(legs, S, T_left):
    S = np.asarray(S, float)
    total = np.zeros_like(S)
    for l in legs:
        val = pr.bs_price(S, l["strike"], T_left, l["iv"], l["type"])
        total += l["sign"] * l["qty"] * MULT * (val - l["price"])
    return total


def analyze(legs_in: list[dict], chain: dict, hist_window: dict | None = None,
            take_profit: float | None = 0.5, stop_loss: float | None = 2.0,
            paths: int = 3000) -> dict:
    legs = price_legs(legs_in, chain)
    S0 = chain["spot"]
    T = pr.years_to_expiry(chain["expiration"])
    iv_atm = _atm_iv(chain) or float(np.mean([l["iv"] for l in legs]))
    net = -sum(l["sign"] * l["qty"] * MULT * l["price"] for l in legs)  # + credit / - debit

    # P/L curves over a +/- 3.5 standard-move range (at least +/-10%)
    sd = iv_atm * math.sqrt(T)
    lo, hi = S0 * math.exp(-max(3.5 * sd, 0.10)), S0 * math.exp(max(3.5 * sd, 0.10))
    grid = np.linspace(lo, hi, 241)
    at_exp = pl_at_expiry(legs, grid)
    half = pl_before_expiry(legs, grid, T / 2)

    # Unlimited if P/L keeps sloping at the edges (net long/short calls beyond top strike).
    call_net = sum(l["sign"] * l["qty"] for l in legs if l["type"] == "call")
    wide = pl_at_expiry(legs, np.array([1e-6, S0 * 50]))
    max_profit = None if call_net > 0 else float(max(at_exp.max(), wide.max()))
    max_loss = None if call_net < 0 else float(min(at_exp.min(), wide.min()))

    sign_change = np.where(np.diff(np.sign(at_exp)) != 0)[0]
    breakevens = [float(grid[i] - at_exp[i] * (grid[i + 1] - grid[i]) / (at_exp[i + 1] - at_exp[i]))
                  for i in sign_change if at_exp[i + 1] != at_exp[i]]

    greeks = {}
    for g in ("delta", "gamma", "theta", "vega"):
        vals = [l[g] for l in legs]
        greeks[g] = (sum(l["sign"] * l["qty"] * MULT * l[g] for l in legs)
                     if all(v is not None for v in vals) else None)

    implied_terminal = pr.terminal_samples_implied(S0, iv_atm, T)
    outcomes = {"implied": _outcome(pl_at_expiry(legs, implied_terminal))}
    if hist_window and hist_window.get("count"):
        outcomes["historical"] = _outcome(pl_at_expiry(legs, S0 * hist_window["end"]))
        outcomes["historical"]["windows"] = hist_window["count"]
        outcomes["historical"]["years"] = hist_window.get("years")

    return {
        "symbol": chain["symbol"], "expiration": chain["expiration"], "spot": S0,
        "dte": chain.get("dte"), "iv_used": iv_atm, "source": chain.get("source"),
        "legs": legs, "net_premium": net, "kind": "credit" if net > 0 else "debit",
        "max_profit": max_profit, "max_loss": max_loss, "breakevens": breakevens,
        "greeks": greeks,
        "curve": {"price": grid.round(2).tolist(), "at_expiry": at_exp.round(2).tolist(),
                  "halfway": half.round(2).tolist()},
        "outcomes": outcomes,
        "rules": simulate_rules(legs, S0, T, iv_atm, net, max_profit, take_profit, stop_loss, paths),
    }


def _outcome(pl: np.ndarray) -> dict:
    wins, losses = pl[pl > 0], pl[pl <= 0]
    return {"chance_of_profit": float(np.mean(pl > 0)), "expected_pl": float(pl.mean()),
            "avg_win": float(wins.mean()) if len(wins) else None,
            "avg_loss": float(losses.mean()) if len(losses) else None,
            "p5": float(np.percentile(pl, 5)), "p95": float(np.percentile(pl, 95))}


def _atm_iv(chain):
    from .options_data import atm_iv
    return atm_iv(chain)


def simulate_rules(legs, S0, T, sigma, net, max_profit, take_profit, stop_loss, paths=3000, seed=1):
    """Random price paths (implied vol, no drift), checked every ~15 minutes of
    calendar time (at least 12 checks, at most 200), so 0-2 DTE trades get real
    intraday checks. Exits at take_profit x max profit, or when the loss reaches
    stop_loss x the premium. For a debit trade the most you can lose is the debit,
    so a stop of 1x or more can never trigger and is treated as "no stop"."""
    steps = max(12, min(int(T * 365 * 24 * 4), 200))
    dt = T / steps
    rng = np.random.default_rng(seed)
    z = rng.standard_normal((paths, steps))
    S = S0 * np.exp(np.cumsum(-0.5 * sigma ** 2 * dt + sigma * math.sqrt(dt) * z, axis=1))

    hold = pl_at_expiry(legs, S[:, -1])
    tp_level = take_profit * max_profit if take_profit and max_profit and max_profit > 0 else None
    if stop_loss and net and net < 0 and stop_loss >= 1:
        stop_loss = None  # debit trade: a stop at >= 1x the debit can never be hit
    sl_level = -stop_loss * abs(net) if stop_loss and net else None
    exit_pl = hold.copy()
    exit_day = np.full(paths, steps, dtype=float)
    done = np.zeros(paths, dtype=bool)
    if tp_level is not None or sl_level is not None:
        for i in range(steps - 1):  # the last step is expiry itself
            t_left = T - (i + 1) * dt
            pl = pl_before_expiry(legs, S[:, i], t_left)
            hit = np.zeros(paths, dtype=bool)
            if tp_level is not None:
                hit |= pl >= tp_level
            if sl_level is not None:
                hit |= pl <= sl_level
            new = hit & ~done
            exit_pl[new] = pl[new]
            exit_day[new] = i + 1
            done |= new
    return {
        "paths": paths, "take_profit": take_profit if tp_level is not None else None,
        "stop_loss": stop_loss if sl_level is not None else None,
        "hold": {"chance_of_profit": float(np.mean(hold > 0)), "expected_pl": float(hold.mean())},
        "with_rules": {"chance_of_profit": float(np.mean(exit_pl > 0)), "expected_pl": float(exit_pl.mean()),
                       "avg_days_held": float(exit_day.mean() * T * 365 / steps),
                       "took_profit": float(np.mean(done & (exit_pl >= tp_level))) if tp_level is not None else None,
                       "stopped_out": float(np.mean(done & (exit_pl <= sl_level))) if sl_level is not None else None,
                       "checks": steps},
    }
