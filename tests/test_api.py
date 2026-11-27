import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def client(tmp_path, monkeypatch):
    from app import config, screener
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    screener._snapshot = {"updated_at": None, "rows": []}
    screener.refresh()  # synchronous demo refresh so tests are deterministic
    from app.main import app
    from app import auth
    auth._failures.clear()
    with TestClient(app, headers={"Authorization": "Bearer test-token"}) as c:
        yield c


def test_health_and_screener(client):
    assert client.get("/api/health").json()["ok"]
    snap = client.get("/api/screener").json()
    assert len(snap["rows"]) >= 25
    assert {"symbol", "sector", "ret_3m", "rsi14", "signals"} <= snap["rows"][0].keys()


def test_sectors(client):
    sectors = client.get("/api/sectors").json()
    assert len(sectors) == 11
    assert all(0 <= s["pct_above_200d"] <= 1 for s in sectors)


def test_stock_detail_and_validation(client):
    d = client.get("/api/stock/aapl").json()
    assert d["symbol"] == "AAPL" and d["sector"] == "Information Technology"
    assert d["chart"]["candles"]
    assert client.get("/api/stock/bad$sym").status_code == 400


def test_watchlist_roundtrip(client):
    assert client.put("/api/watchlist", json=["msft", "aapl", "msft"]).json() == ["AAPL", "MSFT"]
    assert client.get("/api/watchlist").json() == ["AAPL", "MSFT"]


def test_portfolio_import_and_valuation(client):
    r = client.post("/api/portfolio/import", content="symbol,shares,avg_cost\nAAPL,2,100\nQQQ,1,300\n",
                    headers={"Content-Type": "text/csv"})
    assert r.status_code == 200 and r.json()["holdings"] == 2
    pf = client.get("/api/portfolio").json()
    syms = {h["symbol"]: h for h in pf["holdings"]}
    assert syms["AAPL"]["in_sp500"] and not syms["QQQ"]["in_sp500"]
    assert syms["QQQ"]["price"] is not None  # priced on demand (non-S&P / ETF)
    assert pf["total_value"] > 0
    assert client.post("/api/portfolio/import", content="nope\n1\n").status_code == 400


def test_index_served(client):
    assert "Stocks Analyzer" in client.get("/").text


def test_api_requires_token(client):
    from app.main import app
    with TestClient(app) as anon:
        assert anon.get("/api/screener").status_code == 401
        assert anon.get("/api/screener", headers={"Authorization": "Bearer wrong"}).status_code == 401
        assert anon.get("/").status_code == 200  # the page itself loads, then asks to sign in
    assert client.get("/api/auth/check").json() == {"ok": True}


def test_failed_sign_ins_are_throttled(client):
    from app.main import app
    with TestClient(app) as anon:
        for _ in range(10):
            anon.get("/api/screener", headers={"Authorization": "Bearer nope"})
        assert anon.get("/api/screener", headers={"Authorization": "Bearer test-token"}).status_code == 429


def test_options_history_endpoint(client):
    from test_options_history import RH_OPTIONS_CSV
    assert client.get("/api/options/history").json()["empty"]
    client.post("/api/portfolio/import", content=RH_OPTIONS_CSV, headers={"Content-Type": "text/csv"})
    h = client.get("/api/options/history").json()
    assert h["overall"]["trades"] == 3
    assert {g["group"] for g in h["by"]["side"]} == {"bought (long)", "sold (short)"}


def test_robinhood_not_connected(client):
    st = client.get("/api/robinhood/status").json()
    assert st == {"connected": False, "reason": "not_logged_in"}
    assert client.get("/api/robinhood/positions").status_code == 409
