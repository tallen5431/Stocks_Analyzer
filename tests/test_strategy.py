import pytest

from app import options_data, probability as pr, strategy

from datetime import date, timedelta

EXP = (date.today() + timedelta(days=30)).isoformat()


def flat_chain(spot=100.0, iv=0.25, expiry=EXP):
    T = pr.years_to_expiry(expiry)
    rows = []
    for k in range(80, 121, 5):
        row = {"strike": float(k)}
        for kind in ("call", "put"):
            mid = float(pr.bs_price(spot, k, T, iv, kind))
            row[kind] = {"bid": mid - 0.05, "ask": mid + 0.05, "mark": mid, "implied_volatility": iv,
                         **pr.bs_greeks(spot, k, T, iv, kind)}
        rows.append(row)
    return {"symbol": "TEST", "expiration": expiry, "dte": 30, "spot": spot, "source": "test", "rows": rows}


def test_short_put_numbers():
    c = flat_chain()
    r = strategy.analyze([{"side": "sell", "type": "put", "strike": 90, "qty": 2}], c, paths=500)
    credit = c["rows"][2]["put"]["mark"] * 200
    assert r["kind"] == "credit" and r["net_premium"] == pytest.approx(credit)
    assert r["max_profit"] == pytest.approx(credit, rel=1e-6)
    assert r["max_loss"] == pytest.approx(credit - 90 * 200, rel=1e-3)
    assert r["breakevens"][0] == pytest.approx(90 - credit / 200, abs=0.05)
    # Fairly priced (same IV for price and distribution): expected value ~ 0
    assert abs(r["outcomes"]["implied"]["expected_pl"]) < 0.05 * credit + 5


def test_unlimited_flags():
    c = flat_chain()
    long_call = strategy.analyze([{"side": "buy", "type": "call", "strike": 100, "qty": 1}], c, paths=200)
    assert long_call["max_profit"] is None and long_call["max_loss"] < 0
    short_call = strategy.analyze([{"side": "sell", "type": "call", "strike": 110, "qty": 1}], c, paths=200)
    assert short_call["max_loss"] is None


def test_templates_and_iron_condor_shape():
    c = flat_chain()
    legs = strategy.build_template("iron_condor", c)
    assert [(l["side"], l["type"]) for l in legs] == [("sell", "put"), ("buy", "put"), ("sell", "call"), ("buy", "call")]
    assert legs[1]["strike"] < legs[0]["strike"] < 100 < legs[2]["strike"] < legs[3]["strike"]
    r = strategy.analyze(legs, c, paths=500)
    assert len(r["breakevens"]) == 2 and r["max_profit"] > 0 > r["max_loss"]
    for name in strategy.TEMPLATES:
        assert strategy.build_template(name, c)


def test_rules_simulation_is_consistent():
    c = flat_chain()
    r = strategy.analyze(strategy.build_template("iron_condor", c), c, take_profit=0.5, stop_loss=2.0, paths=1000)
    w = r["rules"]["with_rules"]
    assert 0 <= w["took_profit"] <= 1 and 0 <= w["stopped_out"] <= 1
    assert w["avg_days_held"] <= 30 + 1


def test_bad_legs_rejected():
    c = flat_chain()
    for legs in ([], [{"side": "buy", "type": "call", "strike": 101, "qty": 1}],
                 [{"side": "hold", "type": "call", "strike": 100, "qty": 1}]):
        with pytest.raises(ValueError):
            strategy.analyze(legs, c, paths=10)


def test_chain_stats():
    c = flat_chain(iv=0.3)
    assert options_data.atm_iv(c) == pytest.approx(0.3)
    assert options_data.skew25(c) == pytest.approx(0.0, abs=1e-9)  # flat smile -> no skew
    iv30 = options_data.constant_maturity_iv([(7, 0.20), (35, 0.30)], 30)
    assert 0.20 < iv30 < 0.30
    assert options_data.constant_maturity_iv([(45, 0.25)], 30) == 0.25


def test_exit_rules_really_run_for_0dte():
    from datetime import datetime, timedelta
    exp = datetime.now(pr.ET).date().isoformat()
    c = flat_chain(expiry=exp)
    c["spot"] = 100.0
    legs = [{"side": "sell", "type": "put", "strike": 95, "qty": 1}, {"side": "buy", "type": "put", "strike": 90, "qty": 1}]
    try:
        r = strategy.analyze(legs, c, paths=400, take_profit=0.5, stop_loss=2.0)
    except ValueError:  # after the close there may be no usable quotes for today; skip
        return
    assert r["rules"]["with_rules"]["checks"] >= 12   # intraday checks, not one per day


def test_debit_stop_of_1x_or_more_is_ignored_and_tp_counts_only_exits():
    c = flat_chain()
    r = strategy.analyze([{"side": "buy", "type": "call", "strike": 100, "qty": 1}], c,
                         take_profit=None, stop_loss=2.0, paths=300)
    assert r["rules"]["stop_loss"] is None
    ic = strategy.analyze(strategy.build_template("iron_condor", c), c, take_profit=0.5, stop_loss=None, paths=500)
    w = ic["rules"]["with_rules"]
    assert w["took_profit"] <= w["chance_of_profit"] + 1e-9
