from datetime import datetime, timezone

import pytest

from app import config, journal, probability as pr, robinhood


def fill(oid, inst, side, effect, qty, price, t, typ="put", strike=600.0, expiry="2026-11-20", sym="SPY"):
    return {"order_id": oid, "symbol": sym, "instrument": inst, "type": typ, "strike": strike, "expiry": expiry,
            "side": side, "effect": effect, "qty": qty, "price": price, "time": t, "strategy": None}


NOW = datetime(2026, 11, 27, 12, 0, tzinfo=pr.ET)


def test_spread_round_trip_groups_into_one_trade():
    fills = [  # put credit spread opened 10:15 ET, closed 13:00 ET
        fill("o1", "p600", "sell", "open", 2, 1.50, "2026-11-20T15:15:00Z"),
        fill("o1", "p595", "buy", "open", 2, 0.60, "2026-11-20T15:15:00Z", strike=595.0),
        fill("c1", "p600", "buy", "close", 2, 0.40, "2026-11-20T18:00:00Z"),
        fill("c1", "p595", "sell", "close", 2, 0.10, "2026-11-20T18:00:00Z", strike=595.0),
    ]
    [t] = journal.build_trades(fills, settle=lambda s, e: None, now=NOW)
    assert t["direction"] == "credit" and t["premium"] == pytest.approx((1.50 - 0.60) * 200)
    # short leg +1.10*200, long leg -0.50*200
    assert t["pl"] == pytest.approx(220 - 100) and t["status"] == "closed"
    assert t["hold_minutes"] == 165 and t["strategy"] == "put spread"
    assert t["open_time"].startswith("2026-11-20T10:15")


def test_expired_legs_settle_at_intrinsic_and_partial_close():
    fills = [
        fill("o2", "c610", "buy", "open", 3, 2.00, "2026-11-20T16:00:00Z", typ="call", strike=610.0),
        fill("c2", "c610", "sell", "close", 1, 3.00, "2026-11-20T17:00:00Z", typ="call", strike=610.0),
    ]
    # 1 closed at +1.00, 2 expired with SPY at 611 -> intrinsic 1.00 (loss of 1.00 each)
    [t] = journal.build_trades(fills, settle=lambda s, e: 611.0, now=NOW)
    assert t["pl"] == pytest.approx(100 - 200) and "expired ITM" in t["outcome"]
    open_fills = [fill("o3", "p590", "sell", "open", 1, 1.0, "2026-11-27T15:00:00Z", expiry="2026-11-27")]
    [o] = journal.build_trades(open_fills, settle=lambda s, e: None, now=NOW)
    assert o["status"] == "open" and o["pl"] is None


def test_report_conditions_and_insights(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    from app import intraday
    intraday.backfill()
    assert journal.sync() > 0                                  # demo fills
    rep = journal.report(journal.build_trades(journal.load_fills()))
    assert rep["overall"]["trades"] > 20
    t = rep["trades"][0]
    assert t["conditions"]["dte_bucket"] and t["conditions"]["time_bucket"][0] in "1234"
    assert t["conditions"]["vix1d"] is not None and t["conditions"]["day_trend"] != "unknown"
    for r in rep["insights"]["working"] + rep["insights"]["not_working"]:
        assert r["trades"] >= journal.MIN_SAMPLE and "reliable" in r
    assert set(rep["by"]) == set(journal.DIMENSIONS)


def test_notes(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    journal.save_note("o1", " faded the open ")
    assert journal.load_notes() == {"o1": "faded the open"}
    journal.save_note("o1", "")
    assert journal.load_notes() == {}


def test_position_flags():
    short_put = {"type": "put", "side": "short", "strike": 600.0, "underlying_price": 598.0, "dte": 0, "pl_pct": -0.4}
    f = robinhood.position_flags(short_put)
    assert f["itm"] and "short strike breached" in f["flags"] and "expires today" in f["flags"]
    winner = {"type": "call", "side": "short", "strike": 620.0, "underlying_price": 600.0, "dte": 2, "pl_pct": 0.62}
    assert any("max profit" in x for x in robinhood.position_flags(winner)["flags"])
    loser = {"type": "call", "side": "long", "strike": 610.0, "underlying_price": 600.0, "dte": 1, "pl_pct": -0.55}
    assert robinhood.position_flags(loser)["flags"] == ["down 55%"]


def test_incremental_sync(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "DATA_PROVIDER", "yfinance")
    monkeypatch.setattr(robinhood.client, "status", lambda: {"connected": True})
    calls = []
    first = [fill("o1", "p600", "sell", "open", 1, 1.0, "2026-11-20T15:15:00Z")]
    later = [fill("c1", "p600", "buy", "close", 1, 0.5, "2026-11-24T15:15:00Z")]
    monkeypatch.setattr(robinhood.client, "option_order_history",
                        lambda since=None: calls.append(since) or (first if since is None else later))
    journal.sync(); journal.sync()
    assert calls == [None, "2026-11-17"]
    assert len(journal.load_fills()) == 2


def test_partly_closed_and_unsettled_trades_have_no_pl():
    partial = [fill("o2", "c610", "buy", "open", 2, 2.00, "2026-11-27T16:00:00Z", typ="call", strike=610.0, expiry="2026-11-30"),
               fill("c2", "c610", "sell", "close", 1, 3.00, "2026-11-27T16:30:00Z", typ="call", strike=610.0, expiry="2026-11-30")]
    [t] = journal.build_trades(partial, settle=lambda s, e: None, now=NOW)
    assert t["status"] == "partly closed" and t["pl"] is None and t["realized_pl"] == 100
    unsettled = [fill("o4", "p595", "sell", "open", 1, 1.0, "2026-11-20T15:00:00Z", strike=595.0)]
    [u] = journal.build_trades(unsettled, settle=lambda s, e: None, now=NOW)
    assert u["pl"] is None and "no settlement price" in u["outcome"]


def test_unmatched_closes_are_reported():
    journal.build_trades([fill("c9", "p600", "buy", "close", 1, 0.5, "2026-11-20T15:00:00Z")],
                         settle=lambda s, e: None, now=NOW)
    assert journal.unmatched and journal.unmatched[0]["qty"] == 1
