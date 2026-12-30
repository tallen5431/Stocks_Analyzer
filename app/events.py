"""Market-moving event days, used to tag statistics (0DTE moves are much larger
on these days, so averages are shown with and without them).

Built in:
- FOMC rate-decision days (the 2nd day of each scheduled meeting), 2025-2026,
  from the Federal Reserve's published calendar.
- Jobs report (NFP) days, approximated as the first Friday of each month. The
  BLS occasionally shifts these; correct them with your own list.

Your own list lives in data/events.json and can be edited from the 0DTE tab:
  {"add": {"2026-12-10": "CPI"}, "remove": ["2026-12-04"]}
CPI dates are not built in: add them (bls.gov/schedule/news_release/cpi.htm).
"""
from __future__ import annotations

import json
import re
from datetime import date, timedelta

from . import config

FOMC = {
    "2025-01-29", "2025-03-19", "2025-05-07", "2025-06-18", "2025-07-30", "2025-09-17",
    "2025-10-29", "2025-12-10",
    "2026-01-28", "2026-03-18", "2026-04-29", "2026-06-17", "2026-07-29", "2026-09-16",
    "2026-10-28", "2026-12-09",
}
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


# NYSE full-day closures (published by NYSE). Extend as new years are announced.
MARKET_HOLIDAYS = {
    "2025-01-01", "2025-01-09", "2025-01-20", "2025-02-17", "2025-04-18", "2025-05-26", "2025-06-19",
    "2025-07-04", "2025-09-01", "2025-11-27", "2025-12-25",
    "2026-01-01", "2026-01-19", "2026-02-16", "2026-04-03", "2026-05-25", "2026-06-19", "2026-07-03",
    "2026-09-07", "2026-11-26", "2026-12-25",
    # 2027 from NYSE's holiday rules (verify against nyse.com/markets/hours-calendars)
    "2027-01-01", "2027-01-18", "2027-02-15", "2027-03-26", "2027-05-31", "2027-06-18", "2027-07-05",
    "2027-09-06", "2027-11-25", "2027-12-24",
}


def is_market_holiday(d) -> bool:
    return d.isoformat() in MARKET_HOLIDAYS


def _first_fridays(years):
    out = set()
    for y in years:
        for m in range(1, 13):
            d = date(y, m, 1)
            d += timedelta(days=(4 - d.weekday()) % 7)
            if d.month == 1 and d.day == 1:  # New Year's Day: released a week later
                d += timedelta(days=7)
            out.add(d.isoformat())
    return out


def _path():
    return config.ensure_data_dir() / "events.json"


def load_user() -> dict:
    data = config.read_json(_path(), {})
    add = data.get("add") if isinstance(data, dict) else None
    remove = data.get("remove") if isinstance(data, dict) else None
    return {"add": dict(add) if isinstance(add, dict) else {},
            "remove": list(remove) if isinstance(remove, list) else []}


def save_user(data: dict) -> dict:
    if not isinstance(data, dict) or not isinstance(data.get("add") or {}, dict) \
            or not isinstance(data.get("remove") or [], list):
        raise ValueError('Expected {"add": {"YYYY-MM-DD": "label"}, "remove": ["YYYY-MM-DD"]}')
    add, remove = {}, []
    for d, label in (data.get("add") or {}).items():
        if DATE_RE.match(str(d)):
            add[str(d)] = str(label)[:40] or "event"
    for d in data.get("remove") or []:
        if DATE_RE.match(str(d)):
            remove.append(str(d))
    clean = {"add": dict(sorted(add.items())), "remove": sorted(set(remove))}
    config.write_json(_path(), clean, indent=2)
    return clean


def warning() -> str | None:
    """Warn before the built-in FOMC list runs out, so event-day stats stay right."""
    last = max(FOMC)
    if date.today().isoformat() > (date.fromisoformat(last) - timedelta(days=45)).isoformat():
        return (f"Built-in Fed (FOMC) dates end on {last}. Add next year's decision days below "
                "(federalreserve.gov/monetarypolicy/fomccalendars.htm), or later ones will count as normal days.")
    return None


def all_events() -> dict[str, str]:
    """date -> label, built-in plus user additions, minus user removals."""
    years = range(2023, date.today().year + 2)
    ev = {d: "Jobs report (est.)" for d in _first_fridays(years)}
    for d in FOMC:
        ev[d] = "FOMC" if d not in ev else ev[d] + " + FOMC"
    user = load_user()
    for d in user["remove"]:
        ev.pop(d, None)
    for d, label in user["add"].items():
        ev[d] = label if d not in ev else f"{ev[d]} + {label}"
    return ev
