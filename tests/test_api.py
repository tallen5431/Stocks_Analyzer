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


def _exp(client, min_days=6):
    from datetime import date
    exps = client.get("/api/options/expirations/SPY").json()["expirations"]
    return next(e for e in exps if (date.fromisoformat(e) - date.today()).days >= min_days)


def test_odds_endpoint(client):
    exp = _exp(client)
    o = client.get(f"/api/odds/SPY?expiration={exp}&targets=1,abc,99999").json()
    assert o["iv"] > 0 and o["history_windows"] > 1000 and o["cone"] and o["recent"]
    labels = [r["label"] for r in o["odds"]]
    assert labels.count("your target") == 2           # "abc" ignored
    assert 0 < o["range"]["implied"] < 1
    assert o["recent"][-1]["value"] == pytest.approx(o["spot"], rel=0.05)  # same price series
    assert client.get("/api/odds/SPY?expiration=1999-01-01").status_code in (400, 404, 502)


def test_strategy_endpoint(client):
    exp = _exp(client)
    r = client.post("/api/strategy", json={"symbol": "SPY", "expiration": exp, "template": "bull_put_spread"})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["kind"] == "credit" and "historical" in d["outcomes"] and len(d["legs"]) == 2
    bad = client.post("/api/strategy", json={"symbol": "SPY", "expiration": exp,
                                             "legs": [{"side": "buy", "type": "call", "strike": 0.5, "qty": 1}]})
    assert bad.status_code == 400
    assert client.post("/api/strategy", json={"symbol": "SPY", "expiration": exp, "template": "x"}).status_code == 400


def test_ivlog_endpoints(client):
    s = client.get("/api/ivlog").json()
    assert s["symbols"][:3] == ["SPY", "QQQ", "IWM"]
    from app import iv_logger
    iv_logger.run(force=True)
    h = client.get("/api/iv/SPY").json()
    assert len(h["rows"]) == 1 and h["iv_rank"]["rank"] is None


def test_zerodte_and_intraday_endpoints(client):
    from app import intraday
    intraday.backfill()
    intraday.snapshot_all()
    d = client.get("/api/zerodte/SPY?at=11:30&targets=1").json()
    assert d["at"] == "11:30" and d["minutes_left"] == 270 and d["history"]["count"] > 30
    assert d["front"]["straddle"] > 0 and len(d["live"]) == 3 and d["vix"]["^VIX1D"]["value"] > 0
    assert [o["label"] for o in d["odds"]][:2] == ["straddle low", "straddle high"]
    assert client.get("/api/zerodte/SPY?at=17:00").status_code == 400
    assert client.get("/api/zerodte/SPY?days=bogus").status_code == 400
    assert client.get("/api/zerodte/SPY?days=normal").json()["history"]["count"] <= d["history"]["count"]
    st = client.get("/api/intraday").json()
    assert st["config"]["symbols"] == ["SPY", "QQQ"] and st["stats"]["snapshots"]
    assert client.put("/api/intraday/config", json={"symbols": [], "interval_minutes": 15}).status_code == 400
    ev = client.put("/api/events", json={"add": {"2026-12-10": "CPI"}, "remove": []}).json()
    assert ev["events"]["2026-12-10"] == "CPI"


def test_journal_endpoint(client):
    from app import intraday
    intraday.backfill()
    j = client.get("/api/journal?sync=1").json()
    assert j["connected"] and j["overall"]["trades"] > 20 and j["trades"][0]["conditions"]
    tid = j["trades"][0]["id"]
    assert client.put(f"/api/journal/note/{tid}", json={"text": "test"}).json() == {"ok": True}
    assert client.get("/api/journal").json()["trades"][0]["note"] == "test"



def test_review2_regressions(client, tmp_path):
    from app import config, events
    # 09:30 has no bars before it: rejected instead of silently returning no history
    assert client.get("/api/zerodte/SPY?at=09:30").status_code == 400
    # malformed event payloads are a 400, not a crash
    assert client.put("/api/events", json={"add": ["x"]}).status_code == 400
    # a corrupt events file falls back to defaults instead of breaking pages
    (config.DATA_DIR / "events.json").write_text("{not json")
    assert events.load_user() == {"add": {}, "remove": []}
    assert client.get("/api/events").status_code == 200
    # sector summary copes with rows that have no 200-day average
    from app import screener
    rows = [{"sector": "Tech", "price": 10.0, "sma200": None, "chg_1d": 0.01, "ret_1w": None,
             "ret_1m": None, "ret_3m": None, "ret_ytd": None, "ret_1y": None}]
    assert screener.sector_summary(rows)[0]["pct_above_200d"] == 0.0


def test_missing_token_does_not_count_toward_throttle(client):
    from app.main import app
    with TestClient(app) as anon:
        for _ in range(15):
            assert anon.get("/api/screener").status_code == 401          # no token at all
        assert anon.get("/api/screener", headers={"Authorization": "Bearer test-token"}).status_code == 200


def test_speed_and_acceleration_endpoints(client):
    d = client.get("/api/stock/SPY?window=20").json()
    t = d["trend"]
    assert t["window"] == 20 and t["unit"] == "%/day" and len(t["speed"]) > 400 and t["accel"]
    assert t["summary"]["state"] and "pace_vs_usual" in t["summary"]
    assert client.get("/api/stock/SPY?window=7").status_code == 400
    from app import intraday
    intraday.backfill()
    z = client.get("/api/zerodte/SPY?trend_window=30").json()
    assert z["trend"]["unit"] == "%/hour" and z["trend"]["speed"] and z["chart"]
    assert z["trend"]["speed"][-1]["time"] == z["chart"][-1]["time"]   # same time axis as the price
    assert client.get("/api/zerodte/SPY?trend_window=7").status_code == 400


def test_health_reports_market_state_and_source(client):
    h = client.get("/api/health").json()
    assert h["source"] == "demo" and isinstance(h["market_open"], bool) and len(h["et_time"]) == 5
    from datetime import date
    from app import events
    assert events.is_market_holiday(date(2026, 12, 25)) and not events.is_market_holiday(date(2026, 12, 30))


def test_diagnostics_endpoint_and_health_summary(client):
    d = client.get("/api/diagnostics").json()
    assert d["worst"] in ("ok", "info", "warn", "error") and d["checks"] and d["packages"]
    areas = {c["area"] for c in d["checks"]}
    assert {"Robinhood", "Data source", "Intraday collector", "Daily IV log", "Storage", "Packages"} <= areas
    h = client.get("/api/health").json()
    assert h["status"]["worst"] == d["worst"] and "headline" in h["status"]
