import pytest

from app import portfolio

# Shape of a Robinhood activity report (newest first, trailing disclaimer row).
RH_CSV = '''"Activity Date","Process Date","Settle Date","Instrument","Description","Trans Code","Quantity","Price","Amount"
"3/15/2025","3/15/2025","3/17/2025","AAPL","Apple Sell","Sell","5","$200.00","$1,000.00"
"2/10/2025","2/10/2025","2/10/2025","AAPL","Cash Div: R/D 2025-02-07","CDIV","","","$2.50"
"1/10/2025","1/10/2025","1/13/2025","AAPL","Apple Buy","Buy","5","$180.00","($900.00)"
"1/02/2025","1/02/2025","1/03/2025","AAPL","Apple Buy","Buy","10","$150.00","($1,500.00)"
"1/02/2025","1/02/2025","1/03/2025","BRK.B","Berkshire Buy","Buy","2","$450.00","($900.00)"
"1/01/2025","1/01/2025","1/01/2025","","ACH Deposit","ACH","","","$5,000.00"
"","","","","","","","","The data provided is for informational purposes only."
'''


def test_robinhood_activity_average_cost():
    pf = portfolio.parse_csv(RH_CSV)
    assert pf["source"] == "robinhood_activity"
    h = {x["symbol"]: x for x in pf["holdings"]}
    # 10 @150 + 5 @180 = 15 sh, avg 160; sell 5 @200 -> 10 sh @160, realized +200
    assert h["AAPL"]["shares"] == 10
    assert h["AAPL"]["avg_cost"] == 160
    assert pf["realized_pl"] == 200
    assert pf["dividends"] == 2.5
    assert h["BRK-B"]["shares"] == 2


def test_simple_holdings_csv():
    pf = portfolio.parse_csv("Symbol,Shares,Avg_Cost\nmsft,3,$400\nVOO,1.5,500\n")
    assert pf["holdings"] == [
        {"symbol": "MSFT", "shares": 3.0, "avg_cost": 400.0},
        {"symbol": "VOO", "shares": 1.5, "avg_cost": 500.0},
    ]


def test_unknown_csv_rejected():
    with pytest.raises(ValueError):
        portfolio.parse_csv("a,b\n1,2\n")


def test_valuate_totals_and_weights():
    pf = {"holdings": [{"symbol": "A", "shares": 10, "avg_cost": 10},
                       {"symbol": "B", "shares": 5, "avg_cost": 20},
                       {"symbol": "C", "shares": 1, "avg_cost": 1}]}
    v = portfolio.valuate(pf, {"A": {"price": 15, "sector": "Tech", "in_sp500": True},
                               "B": {"price": 10, "sector": "Energy", "in_sp500": True}})
    assert v["total_value"] == 200 and v["total_cost"] == 200 and v["total_pl"] == 0
    assert v["sector_weights"] == {"Tech": 0.75, "Energy": 0.25}
    assert next(h for h in v["holdings"] if h["symbol"] == "C")["price"] is None
