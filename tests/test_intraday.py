import json
from datetime import date, datetime

import pandas as pd
import pytest

from app import config, events, intraday, probability as pr, zerodte


@pytest.fixture()
def tmpdata(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    intraday.state.update(running=False, done_slots=set(), open_cache={}, bars_date=None, errors=[])
    return tmp_path


def at(h, m, day=27):
    return datetime(2026, 11, day, h, m, tzinfo=pr.ET)


def test_slots_and_current_slot():
    s = intraday.slots(15)
    assert s[0].strftime("%H:%M") == "09:45" and s[-2].strftime("%H:%M") == "15:45"
    assert s[-1].strftime("%H:%M") == "15:55" and len(s) == 26
    assert intraday.current_slot(at(10, 1), 15).strftime("%H:%M") == "10:00"
    assert intraday.current_slot(at(10, 7), 15) is None            # outside the grace window
    assert intraday.current_slot(at(9, 40), 15) is None


def test_config_validation(tmpdata):
    assert intraday.load_config() == {"symbols": ["SPY", "QQQ"], "interval_minutes": 15}
    assert intraday.save_config({"symbols": ["spy", "SPY", "iwm"], "interval_minutes": 5})["symbols"] == ["SPY", "IWM"]
    for bad in ({"symbols": []}, {"symbols": ["SPY"], "interval_minutes": 7}, {"symbols": ["A"] * 0 + ["X$"]}):
        with pytest.raises(ValueError):
            intraday.save_config(bad)


def test_tick_runs_each_slot_once_and_saves_bars_after_close(tmpdata, monkeypatch):
    calls = {"snap": 0, "bars": 0}
    def snap(slot=None):
        calls["snap"] += 1
        return {"started": True}
    monkeypatch.setattr(intraday, "snapshot_all", snap)
    monkeypatch.setattr(intraday, "save_daily_bars", lambda: calls.__setitem__("bars", calls["bars"] + 1))
    intraday.tick(at(10, 0)); intraday.tick(at(10, 1)); intraday.tick(at(10, 2))
    assert calls["snap"] == 1
    intraday.tick(at(10, 15))
    assert calls["snap"] == 2
    intraday.tick(at(16, 5)); assert calls["bars"] == 0
    intraday.tick(at(16, 11)); intraday.tick(at(16, 30))
    assert calls["bars"] == 1
    intraday.tick(datetime(2026, 11, 28, 10, 0, tzinfo=pr.ET))   # Saturday: nothing
    assert calls["snap"] == 2


def test_backfill_snapshot_and_stats(tmpdata):
    assert intraday.needs_backfill()
    assert intraday.backfill() > 0 and not intraday.needs_backfill()
    r = intraday.snapshot_all()
    assert r["saved"] == 6 and not r["errors"]                    # 2 symbols x 3 expiries
    snaps = intraday.load_snapshots("SPY", full=True)
    assert set(snaps["dte"]) >= {0} and snaps["straddle"].notna().all()
    assert "strikes" not in intraday.load_snapshots("SPY").columns   # narrow read by default
    assert snaps["ts"].iloc[0][-1] in "05"                        # manual run rounded to 5 minutes
    grid = json.loads(snaps["strikes"].iloc[0])
    assert grid and {"k", "c_mark", "p_mark"} <= grid[0].keys()
    st = intraday.stats()
    assert {b["symbol"] for b in st["bars"]} >= {"SPY", "QQQ", "^VIX1D"}


def make_bars(days):
    """days: list of (date, open, close, high, low) -> load_bars-shaped frame (5-min bars)."""
    rows = []
    for d, o, c, hi, lo in days:
        times = pd.date_range(f"{d} 09:30", f"{d} 15:55", freq="5min")
        for i, t in enumerate(times):
            p = o + (c - o) * i / (len(times) - 1)
            rows.append({"ts": t.strftime("%Y-%m-%d %H:%M"), "interval": "5m", "open": p, "close": p,
                         "high": hi if t.strftime("%H:%M") == "14:00" else p,
                         "low": lo if t.strftime("%H:%M") == "14:00" else p})
    df = pd.DataFrame(rows)
    df["date"], df["time"] = df["ts"].str[:10], df["ts"].str[11:16]
    return df


def test_remaining_moves_and_event_filter(tmpdata):
    bars = make_bars([("2026-11-02", 100, 100, 101, 99), ("2026-11-03", 100, 102, 102, 100),
                      ("2026-11-06", 100, 97, 100, 96)])            # Nov 6 = first Friday (jobs report)
    w = zerodte.remaining_moves(bars, "09:35")
    assert w["count"] == 3 and w["max"].max() == pytest.approx(1.02, rel=0.01)
    assert zerodte.remaining_moves(bars, "09:35", exclude_events=True)["count"] == 2
    assert zerodte.remaining_moves(bars, "09:35", only_events=True)["count"] == 1
    odds = zerodte.odds_from_moves(100, [101], w)[0]
    assert odds["touch"] >= odds["above"]


def test_events_merge(tmpdata):
    ev = events.all_events()
    assert ev["2026-12-09"] == "FOMC" and ev["2026-12-04"] == "Jobs report (est.)"
    assert "2027-01-01" not in ev and ev["2027-01-08"].startswith("Jobs report")
    events.save_user({"add": {"2026-12-10": "CPI", "bad": "x"}, "remove": ["2026-12-04"]})
    ev = events.all_events()
    assert ev["2026-12-10"] == "CPI" and "2026-12-04" not in ev and "bad" not in ev


def test_straddle_sigma_roundtrip():
    S, sigma, T = 600, 0.15, 3 / (365 * 24)
    straddle = float(pr.bs_price(S, S, T, sigma, "call") + pr.bs_price(S, S, T, sigma, "put"))
    assert zerodte.implied_sigma_from_straddle(straddle, S, T) == pytest.approx(sigma, rel=0.01)
    assert zerodte.slot_for(at(11, 33)) == "11:30" and zerodte.slot_for(at(8, 0)) == "09:35"
    assert zerodte.minutes_left("15:30") == 30


def test_busy_slot_is_retried_and_manual_runs_do_not_overwrite(tmpdata, monkeypatch):
    results = iter([{"started": False, "reason": "already running"}, {"started": True}])
    calls = []
    monkeypatch.setattr(intraday, "snapshot_all", lambda slot=None: calls.append(slot) or next(results))
    intraday.tick(at(10, 0)); intraday.tick(at(10, 1)); intraday.tick(at(10, 2))
    assert len(calls) == 2                        # retried once, then done
    row = {k: None for k in intraday.SNAP_COLS}
    row.update(ts="2026-11-27 10:00", symbol="SPY", expiry="2026-11-27", straddle=1.0)
    intraday.save_snapshots([row])                               # scheduled
    intraday.save_snapshots([{**row, "straddle": 9.9}], replace=False)  # manual, same slot
    assert intraday.load_snapshots("SPY")["straddle"].tolist() == [1.0]


def test_manual_bar_reload_does_not_skip_after_close_save(tmpdata, monkeypatch):
    monkeypatch.setattr(intraday, "_download_bars", lambda syms, period, interval: {})
    intraday.save_daily_bars()                    # e.g. "Reload bars" at 11am
    assert intraday.state["bars_date"] is None



def test_caches_refresh_after_writes(tmpdata):
    from app import zerodte
    intraday.backfill()
    a = intraday.load_bars("SPY")
    assert intraday.load_bars("SPY") is a                      # cached
    w1 = zerodte.moves_for("SPY", "11:30")
    assert zerodte.moves_for("SPY", "11:30") is w1
    intraday.save_bars(intraday._download_bars(["SPY"], "1d", "1m"), "1m")
    assert intraday.load_bars("SPY") is not a                  # reloaded after a write
    fast = zerodte.remaining_moves(intraday.load_bars("SPY"), "11:30")
    assert fast["count"] == zerodte.moves_for("SPY", "11:30")["count"]
