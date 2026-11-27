from app import options_history as oh
from app import portfolio

# Newest first, like Robinhood's report. Covers: a long call closed for a profit,
# a long put that expired worthless, a short put spread leg bought back, a
# partially closed position, and an opening row that is still open.
RH_OPTIONS_CSV = '''"Activity Date","Process Date","Settle Date","Instrument","Description","Trans Code","Quantity","Price","Amount"
"3/10/2025","3/10/2025","3/11/2025","SPY","SPY 3/21/2025 Call $580.00","BTO","1","$2.00","($200.04)"
"3/07/2025","3/07/2025","3/10/2025","QQQ","QQQ 3/14/2025 Call $500.00","STC","1","$3.00","$299.95"
"3/03/2025","3/03/2025","3/04/2025","QQQ","QQQ 3/14/2025 Call $500.00","BTO","2","$1.50","($300.08)"
"3/01/2025","3/01/2025","3/03/2025","AAPL","AAPL 3/07/2025 Put $220.00","BTC","1","$0.20","($20.03)"
"2/28/2025","2/28/2025","2/28/2025","SPY","Option Expiration for SPY 2/28/2025 Put $590.00","OEXP","2S","",""
"2/27/2025","2/27/2025","2/28/2025","AAPL","AAPL 3/07/2025 Put $220.00","STO","1","$1.00","$99.97"
"2/28/2025","2/28/2025","3/03/2025","SPY","SPY 2/28/2025 Put $590.00","BTO","2","$0.50","($100.06)"
"2/20/2025","2/20/2025","2/21/2025","MSFT","MSFT 2/21/2025 Call $410.00","STC","1","$1.00","$99.95"
"2/18/2025","2/18/2025","2/19/2025","AAPL","Apple Buy","Buy","1","$230.00","($230.00)"
'''


def test_parse_contract():
    assert oh.parse_contract("Option Expiration for SPY 11/29/2024 Put $590.00") == \
        ("SPY", "2024-11-29", "put", 590.0)
    assert oh.parse_contract("BRK.B 1/17/2025 Call $1,000.00")[3] == 1000.0
    assert oh.parse_contract("Apple Buy") is None


def test_round_trips_and_open_positions():
    pf = portfolio.parse_csv(RH_OPTIONS_CSV)
    o = pf["options"]
    trips = {(t["underlying"], t["outcome"], t["side"]): t for t in o["trips"]}
    assert len(o["trips"]) == 3

    spy = trips[("SPY", "expired", "long")]          # bought 2 puts, expired same day
    assert spy["qty"] == 2 and spy["pl"] == -100.06 and spy["dte_at_open"] == 0
    assert spy["dte_bucket"] == "0 DTE" and spy["pl_pct"] == -1.0

    aapl = trips[("AAPL", "closed", "short")]        # sold for 99.97, bought back for 20.03
    assert aapl["pl"] == 79.94 and aapl["premium"] == 99.97

    qqq = trips[("QQQ", "closed", "long")]           # bought 2, sold 1: half the cost matched
    assert qqq["qty"] == 1 and qqq["pl"] == round(299.95 - 150.04, 2)

    still_open = {(p["underlying"], p["qty"]) for p in o["open"]}
    assert still_open == {("QQQ", 1.0), ("SPY", 1.0)}
    assert o["unmatched_rows"] == 1                  # MSFT close with no open in the report
    # Stock rows are unaffected
    assert pf["holdings"] == [{"symbol": "AAPL", "shares": 1.0, "avg_cost": 230.0}]


def test_report_stats():
    trips = portfolio.parse_csv(RH_OPTIONS_CSV)["options"]["trips"]
    r = oh.report(trips)
    o = r["overall"]
    assert o["trades"] == 3 and abs(o["win_rate"] - 2 / 3) < 1e-9
    assert o["total_pl"] == round(-100.06 + 79.94 + 149.91, 2)
    assert o["largest_loss"] == -100.06 and o["long_expired_worthless"] == 0.5
    assert {g["group"] for g in r["by"]["strategy"]} == {"long put", "short put", "long call"}


def test_group_without_losses_has_no_largest_loss():
    s = oh.stats([{"pl": 10.0, "side": "short", "outcome": "closed"},
                  {"pl": 5.0, "side": "short", "outcome": "closed"}])
    assert s["largest_loss"] is None and s["avg_loss"] is None and s["win_rate"] == 1.0


def test_assignment_is_valued_at_intrinsic(monkeypatch):
    import pandas as pd
    csv = """"Activity Date","Process Date","Settle Date","Instrument","Description","Trans Code","Quantity","Price","Amount"
"3/24/2025","3/24/2025","3/25/2025","AAPL","Option Assigned AAPL 3/21/2025 Put $220.00","OASGN","1","",""
"3/03/2025","3/03/2025","3/04/2025","AAPL","AAPL 3/21/2025 Put $220.00","STO","1","$2.00","$199.95"
"""
    df = pd.read_csv(__import__("io").StringIO(csv), dtype=str)
    df["_date"] = pd.to_datetime(df["Activity Date"])
    df = df.sort_values("_date")
    res = oh.match_trades(df, settle=lambda sym, day: 210.0)   # AAPL closed at 210 on expiry
    [t] = res["trips"]
    assert t["pl"] == round(199.95 - 1000, 2) and t["outcome"] == "assigned"   # not a +$200 "win"
    res = oh.match_trades(df, settle=lambda sym, day: None)
    assert res["trips"][0]["pl"] is None and oh.stats(res["trips"]) == {"trades": 0}
