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
    p = _path()
    if not p.exists():
        return {"add": {}, "remove": []}
    data = json.loads(p.read_text())
    return {"add": dict(data.get("add", {})), "remove": list(data.get("remove", []))}


def save_user(data: dict) -> dict:
    add, remove = {}, []
    for d, label in (data.get("add") or {}).items():
        if DATE_RE.match(str(d)):
            add[str(d)] = str(label)[:40] or "event"
    for d in data.get("remove") or []:
        if DATE_RE.match(str(d)):
            remove.append(str(d))
    clean = {"add": dict(sorted(add.items())), "remove": sorted(set(remove))}
    _path().write_text(json.dumps(clean, indent=2))
    return clean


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
