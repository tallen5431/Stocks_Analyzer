"""Price derivatives: speed (1st derivative) and acceleration (2nd derivative).

Raw price changes are mostly noise, so each derivative is estimated with a
rolling least-squares polynomial fit over the last `window` bars:

- speed: slope of a straight line through log-price over the window
  (percent per bar, then scaled to % per day or % per hour);
- acceleration: curvature (2 x the squared term) of a parabola through the
  same window: positive = the slope is increasing.

Each value uses only the bars up to that point (the window ENDS at the bar),
so the chart shows what was knowable at the time: no look-ahead. The price is
smoothed over the window, so turns show up a little after they happen.
"""
from __future__ import annotations

import math

import numpy as np
import pandas as pd


def _weights(n: int, deg: int, deriv: int) -> np.ndarray:
    """Linear filter giving the `deriv`-th derivative, at the window's last point,
    of a degree-`deg` least-squares fit to the last n values."""
    t = np.arange(-(n - 1), 1, dtype=float)          # window ends at the current bar
    V = np.vander(t, deg + 1, increasing=True)        # columns: 1, t, t^2...
    coeffs = np.linalg.pinv(V)                        # coefficients = coeffs @ y
    return coeffs[deriv] * math.factorial(deriv)


def rolling_derivative(y: np.ndarray, n: int, deg: int, deriv: int) -> np.ndarray:
    y = np.asarray(y, dtype=float)
    out = np.full(len(y), np.nan)
    if len(y) < n or n < deg + 2:
        return out
    w = _weights(n, deg, deriv)
    out[n - 1:] = np.convolve(y, w[::-1], mode="valid")
    return out


def speed_and_accel(close: pd.Series, window: int, per: float) -> tuple[pd.Series, pd.Series]:
    """close: prices indexed by time. per: bars per output unit (1 for %/day on daily
    bars, 60 for %/hour on 1-minute bars). Returns (speed, acceleration) in % per unit
    and % per unit per unit."""
    y = 100 * np.log(close.astype(float).to_numpy())
    v = rolling_derivative(y, window, 1, 1) * per
    a = rolling_derivative(y, max(window, 4), 2, 2) * per * per
    return pd.Series(v, index=close.index), pd.Series(a, index=close.index)


def describe(speed: pd.Series, accel: pd.Series, unit: str) -> dict:
    """Plain-language state of the latest values, relative to this series' own norms."""
    v = speed.dropna()
    a = accel.dropna()
    if v.empty or a.empty:
        return {"state": "not enough data"}
    v_now, a_now = float(v.iloc[-1]), float(a.iloc[-1])
    usual = float(v.abs().median()) or 1e-12
    pace = abs(v_now) / usual
    if pace < 0.25:
        state = "flat (barely moving)"
    elif v_now > 0:
        state = "rising and speeding up" if a_now > 0 else "rising but slowing"
    else:
        state = "falling and speeding up" if a_now < 0 else "falling but slowing"
    # Did the speed change sign recently? (a turn in the smoothed price)
    signs = np.sign(v.tail(5).to_numpy())
    turned = bool(len(signs) >= 2 and np.any(signs[:-1] != signs[-1]) and signs[-1] != 0)
    return {"speed": v_now, "accel": a_now, "unit": unit, "pace_vs_usual": pace,
            "usual_speed": usual, "state": state, "turned_recently": turned,
            "direction_since": _since(v)}


def _since(v: pd.Series) -> str | None:
    """When the current up/down run in speed started (last sign change)."""
    s = np.sign(v.to_numpy())
    if not len(s) or s[-1] == 0:
        return None
    flips = np.flatnonzero(s != s[-1])
    i = flips[-1] + 1 if len(flips) else 0
    t = v.index[i]
    return t.strftime("%Y-%m-%d %H:%M") if hasattr(t, "strftime") else str(t)


def to_points(s: pd.Series, time_fn) -> list[dict]:
    return [{"time": time_fn(t), "value": round(float(x), 5)} for t, x in s.dropna().items()]
