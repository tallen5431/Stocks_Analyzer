import numpy as np
import pandas as pd
import pytest

from app import derivatives as dv


def series(logp):
    return pd.Series(np.exp(np.asarray(logp) / 100), index=pd.bdate_range("2026-01-01", periods=len(logp)))


def test_constant_growth_has_constant_speed_and_no_acceleration():
    s = series(0.2 * np.arange(60))                       # +0.2% per bar, exactly
    v, a = dv.speed_and_accel(s, 10, per=1)
    assert v.dropna().to_numpy() == pytest.approx(0.2, abs=1e-9)
    assert a.dropna().to_numpy() == pytest.approx(0.0, abs=1e-9)
    assert v.isna().sum() == 9                            # needs a full window first


def test_parabola_gives_exact_acceleration_and_endpoint_speed():
    t = np.arange(80, dtype=float)
    s = series(0.01 * t ** 2)                             # speed 0.02*t, acceleration 0.02 per bar^2
    v, a = dv.speed_and_accel(s, 11, per=1)
    assert a.dropna().to_numpy() == pytest.approx(0.02, abs=1e-9)
    # straight-line slope over the last 11 bars = speed at the window's middle (lags 5 bars)
    assert v.iloc[-1] == pytest.approx(0.02 * (79 - 5), rel=1e-9)


def test_no_look_ahead():
    rng = np.random.default_rng(0)
    s = series(np.cumsum(rng.normal(0, 1, 200)))
    v_full, a_full = dv.speed_and_accel(s, 15, per=1)
    v_cut, a_cut = dv.speed_and_accel(s.iloc[:120], 15, per=1)
    assert v_cut.dropna().to_numpy() == pytest.approx(v_full.iloc[:120].dropna().to_numpy())
    assert a_cut.dropna().to_numpy() == pytest.approx(a_full.iloc[:120].dropna().to_numpy())


def test_units_scale_per_hour():
    s = series(0.01 * np.arange(120))                     # 0.01% per 1-minute bar
    v, a = dv.speed_and_accel(s, 15, per=60)
    assert v.dropna().iloc[-1] == pytest.approx(0.6)      # = 0.6% per hour


def test_describe_states():
    idx = pd.bdate_range("2026-01-01", periods=30)
    up = pd.Series(np.linspace(0.1, 1.0, 30), index=idx)
    assert dv.describe(up, pd.Series(0.05, index=idx), "%/day")["state"] == "rising and speeding up"
    assert dv.describe(up, pd.Series(-0.05, index=idx), "%/day")["state"] == "rising but slowing"
    down = -up
    assert dv.describe(down, pd.Series(-0.05, index=idx), "%/day")["state"] == "falling and speeding up"
    flat = pd.Series(np.r_[np.ones(29), 0.01], index=idx)
    assert dv.describe(flat, pd.Series(0.0, index=idx), "%/day")["state"].startswith("flat")
    turn = pd.Series(np.r_[-np.ones(27), [0.5, 0.8, 1.0]], index=idx)
    d = dv.describe(turn, pd.Series(0.1, index=idx), "%/day")
    assert d["turned_recently"] and d["direction_since"].startswith(idx[27].strftime("%Y-%m-%d"))
