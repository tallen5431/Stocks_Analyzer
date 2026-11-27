import math
from datetime import date, datetime

import numpy as np
import pandas as pd
import pytest

from app import probability as pr


def test_ncdf_accuracy():
    for x, want in [(0, 0.5), (1, 0.841344746), (-1.96, 0.024997895), (3, 0.998650102)]:
        assert abs(float(pr.ncdf(x)) - want) < 2e-7


def test_black_scholes_put_call_parity_and_known_value():
    S, K, T, v = 100, 100, 0.25, 0.2
    c, p = float(pr.bs_price(S, K, T, v, "call")), float(pr.bs_price(S, K, T, v, "put"))
    assert c == pytest.approx(3.9878, abs=1e-3)       # textbook ATM value, r=0
    assert c - p == pytest.approx(S - K, abs=1e-9)
    g = pr.bs_greeks(S, K, T, v, "call")
    assert g["delta"] == pytest.approx(0.5199, abs=1e-3)
    assert g["theta"] < 0 and g["vega"] > 0
    assert pr.bs_greeks(S, K, T, v, "put")["delta"] == pytest.approx(g["delta"] - 1)


def test_implied_odds_symmetry_and_touch():
    o = pr.implied_odds(100, [100, 110, 90], 0.2, 0.25)
    assert o[0]["above"] == pytest.approx(0.48, abs=0.01)   # slightly < 50%: lognormal median below spot
    assert o[1]["touch"] == pytest.approx(2 * o[1]["above"])
    assert o[2]["touch"] == pytest.approx(2 * o[2]["below"])
    assert pr.implied_range(100, 90, 110, 0.2, 0.25) == pytest.approx(o[2]["above"] - o[1]["above"])


def test_historical_windows_on_known_path():
    idx = pd.bdate_range("2020-01-01", periods=60)
    close = np.full(60, 100.0)
    close[30:] = 110.0                                        # one +10% jump
    bars = pd.DataFrame({"Close": close, "High": close * 1.01, "Low": close * 0.99}, index=idx)
    win = pr.historical_windows(bars, 5)
    assert win["count"] == 55
    odds = pr.historical_odds(100, [105], win)[0]
    assert odds["above"] == pytest.approx(5 / 55)             # windows spanning the jump
    assert odds["touch"] >= odds["above"]


def test_trading_days_and_time_to_expiry():
    fri = date(2026, 11, 27)
    assert pr.trading_days_to("2026-11-27", today=fri) == 0
    assert pr.trading_days_to("2026-12-04", today=fri) == 5
    now = datetime(2026, 11, 27, 15, 0, tzinfo=pr.ET)
    assert pr.years_to_expiry("2026-11-27", now) == pytest.approx(3600 / (365 * 24 * 3600))


def test_cone_widens():
    c = pr.cone(100, 0.2, "2026-12-31", today=date(2026, 11, 27))
    assert c[0]["up1"] == pytest.approx(100)
    assert c[-1]["up2"] > c[-1]["up1"] > 100 > c[-1]["dn1"] > c[-1]["dn2"]
