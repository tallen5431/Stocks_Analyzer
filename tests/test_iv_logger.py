from datetime import date, datetime

import pandas as pd
import pytest

from app import config, iv_logger, probability as pr


@pytest.fixture()
def tmpdata(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    iv_logger.state.update(scheduled_date=None, running=False)
    return tmp_path


def row(day, taken, iv30=0.2, spot=100.0, straddle=5.0, front_exp=None):
    return {"date": day, "symbol": "SPY", "taken_at": taken, "source": "demo", "spot": spot,
            "front_exp": front_exp or day, "front_dte": 7, "front_iv": iv30, "front_straddle": straddle,
            "iv30": iv30, "skew25": 0.03, "rv20": 0.15}


def test_schedule_window(tmpdata):
    fri = date(2026, 11, 27)
    at = lambda h, m: datetime(2026, 11, 27, h, m, tzinfo=pr.ET)
    assert not iv_logger.due(at(15, 30))
    assert iv_logger.due(at(15, 50))
    assert not iv_logger.due(at(20, 30))
    assert not iv_logger.due(datetime(2026, 11, 28, 16, 0, tzinfo=pr.ET))  # Saturday
    # A manual snapshot earlier in the day does NOT satisfy the near-close run...
    iv_logger.save([row(fri.isoformat(), "2026-11-27T11:00-05:00")])
    assert iv_logger.due(at(15, 50))
    # ...but one taken at/after 3:45 does.
    iv_logger.save([row(fri.isoformat(), "2026-11-27T15:46-05:00")])
    assert not iv_logger.due(at(16, 0))
    assert iv_logger.next_run_label(at(16, 0)).startswith("Mon Nov 30")


def test_run_saves_and_reads_back(tmpdata):
    r = iv_logger.run(force=True)
    assert r["saved"] == 3 and not r["errors"]
    h = iv_logger.history("SPY")
    assert len(h) == 1 and h[0]["front_iv"] > 0 and h[0]["front_straddle"] > 0 and h[0]["iv30"] > 0


def test_iv_rank_needs_history_then_ranks():
    rows = [{"iv30": 0.10 + i * 0.01} for i in range(30)]   # 0.10 .. 0.39
    assert iv_logger.iv_rank(rows[:10], 0.2)["rank"] is None
    r = iv_logger.iv_rank(rows, 0.39)
    assert r["rank"] == pytest.approx(1.0) and r["days"] == 30
    assert iv_logger.iv_rank(rows, 0.10)["rank"] == pytest.approx(0.0)


def test_expected_move_record():
    rows = [row("2026-11-02", "x", spot=100, straddle=5, front_exp="2026-11-06"),
            row("2026-11-09", "x", spot=100, straddle=5, front_exp="2026-11-13")]
    closes = pd.Series([103.0, 107.0], index=pd.to_datetime(["2026-11-06", "2026-11-13"]))
    rec = iv_logger.expected_move_record(rows, closes)
    assert rec == {"samples": 2, "inside_rate": 0.5}
