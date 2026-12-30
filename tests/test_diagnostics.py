import json
import time
from datetime import datetime

import pytest

from app import config, diagnostics as dg, intraday, probability as pr, robinhood


@pytest.fixture()
def tmpdata(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    intraday.state.update(errors=[], running=False)
    return tmp_path


def session(tmp_path, hours_left, refresh_ok=None):
    p = tmp_path / "rh.json"
    p.write_text(json.dumps({"access_token": "good", "token_type": "Bearer", "refresh_token": "r",
                             "created_at": int(time.time()), "expires_at": int(time.time() + hours_left * 3600)}))
    c = robinhood.Client(session_path=p)
    if refresh_ok is not None:
        c.last_refresh = {"at": time.time(), "ok": refresh_ok, "detail": ""}
    return c


def test_robinhood_states(tmpdata, monkeypatch):
    for hours, ok, level, words in [(240, None, "ok", "Connected"), (30, None, "warn", "expires in 30 hours"),
                                    (30, False, "warn", "expires in"), (-1, None, "error", "expired")]:
        monkeypatch.setattr(robinhood, "client", session(tmpdata, hours, ok))
        c = dg.check_robinhood()
        assert c["level"] == level and words in c["title"], c
        if ok is False:
            assert "failed" in c["detail"] and "rh_login" in c["fix"]
    monkeypatch.setattr(robinhood, "client", robinhood.Client(session_path=tmpdata / "none.json"))
    assert dg.check_robinhood()["level"] == "info"


def test_status_fields_for_expiry(tmpdata):
    st = session(tmpdata, 30, refresh_ok=False).status()
    assert st["expiring_soon"] and st["renewal_failed"] and st["connected"]
    assert not session(tmpdata, 100).status()["expiring_soon"]


def test_renewal_starts_a_day_early_and_retries_hourly(tmpdata):
    c = session(tmpdata, 20)
    calls = []
    c._refresh_inner = lambda s: calls.append(1) or None
    assert c._may_retry_refresh()
    c._refresh({})
    assert c.last_refresh["ok"] is False and not c._may_retry_refresh()   # wait an hour before retrying
    c.last_refresh["at"] -= 3601
    assert c._may_retry_refresh()


def test_collector_problems_during_market_hours(tmpdata, monkeypatch):
    monkeypatch.setattr(intraday, "ENABLED", True)
    monkeypatch.setattr(dg, "_thread_alive", lambda name: True)
    intraday.backfill()
    now = datetime(2026, 12, 30, 11, 0, tzinfo=pr.ET)          # a Wednesday, market open
    checks = dg.check_intraday(now)
    titles = " | ".join(c["title"] for c in checks)
    assert "No SPY snapshot yet today" in titles and any(c["level"] == "error" for c in checks)
    monkeypatch.setattr(dg, "_thread_alive", lambda name: False)
    assert any("not running" in c["title"] for c in dg.check_intraday(now))


def test_bars_behind(tmpdata, monkeypatch):
    monkeypatch.setattr(intraday, "ENABLED", True)
    monkeypatch.setattr(dg, "_thread_alive", lambda name: True)
    intraday.backfill()
    later = datetime(2027, 1, 12, 18, 0, tzinfo=pr.ET)          # weeks after the stored bars
    assert any("behind" in c["title"] for c in dg.check_intraday(later))


def test_package_mismatch(monkeypatch):
    from importlib import metadata
    real = metadata.version
    monkeypatch.setattr(dg.metadata, "version", lambda n: "0.0.1" if n == "pandas" else real(n))
    c, rows = dg.check_packages()
    assert c["level"] == "warn" and "pandas 0.0.1" in c["detail"]
    assert {r["package"] for r in rows} >= {"fastapi", "yfinance", "robin_stocks"}


def test_market_calendar():
    assert dg.last_session(datetime(2026, 12, 28, 10, 0, tzinfo=pr.ET)).isoformat() == "2026-12-24"  # Mon morning; Fri 25th closed
    assert not dg.market_open_now(datetime(2026, 12, 25, 11, 0, tzinfo=pr.ET))
