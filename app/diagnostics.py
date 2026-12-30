"""Self-check: is every data source and background job doing its job?

run() returns a list of checks, each {"area", "level", "title", "detail", "fix"},
where level is "ok", "info", "warn" or "error". The Status tab shows them, and
the header badge turns amber/red when anything is warn/error, so a silent
failure (expired Robinhood session, a stalled collector, a full disk) is
visible without digging.
"""
from __future__ import annotations

import shutil
import sqlite3
import threading
import time
from datetime import date, datetime, timedelta
from importlib import metadata

from . import (config, events, intraday, iv_logger, journal, options_data, prices, probability as pr,
               robinhood, screener)

LEVELS = ["ok", "info", "warn", "error"]
_yahoo_cache: dict = {}


def _check(area, level, title, detail="", fix=""):
    return {"area": area, "level": level, "title": title, "detail": detail, "fix": fix}


def market_open_now(now: datetime) -> bool:
    hm = now.strftime("%H:%M")
    return now.weekday() < 5 and "09:30" <= hm < "16:00" and not events.is_market_holiday(now.date())


def last_session(now: datetime) -> date:
    """Most recent trading day whose close (plus 15 minutes) has passed."""
    d = now.date() if now.strftime("%H:%M") >= "16:15" else now.date() - timedelta(days=1)
    while d.weekday() >= 5 or events.is_market_holiday(d):
        d -= timedelta(days=1)
    return d


def _hours(h: float) -> str:
    if h >= 48:
        return f"{h / 24:.1f} days"
    if h >= 2:
        return f"{h:.0f} hours"
    m = max(round(h * 60), 1)
    return f"{m} minute{'s' if m != 1 else ''}"


# ---- individual checks -------------------------------------------------------------

def check_robinhood() -> dict:
    st = robinhood.client.status()
    fix_login = "On the server, in the Stocks_Analyzer folder: .venv/bin/python -m app.rh_login"
    if st.get("reason") == "not_logged_in":
        return _check("Robinhood", "info", "Not connected",
                      "Live data comes from Yahoo instead (about 15 minutes delayed). The journal needs Robinhood.",
                      fix_login)
    if st.get("reason") == "expired":
        return _check("Robinhood", "error", "Session expired: live data has fallen back to Yahoo (delayed)",
                      "Option quotes and positions are now about 15 minutes old.", fix_login)
    if st.get("reason") == "error":
        return _check("Robinhood", "error", "Robinhood rejected the session: using Yahoo (delayed)",
                      st.get("error") or "", fix_login)
    hours = st.get("expires_in_hours") or 0
    when = datetime.fromtimestamp(st["expires_at"], pr.ET).strftime("%a %b %d %H:%M ET")
    if st.get("expiring_soon"):
        renewal = (" Automatic renewal was tried and failed, so log in again before then."
                   if st.get("renewal_failed") else " Automatic renewal is tried during the last day.")
        return _check("Robinhood", "warn", f"Session expires in {_hours(hours)}",
                      f"Expires {when}.{renewal}", fix_login if st.get("renewal_failed") else "")
    return _check("Robinhood", "ok", f"Connected, session good for {_hours(hours)}", f"Expires {when}.")


def check_data_source() -> dict:
    src = options_data.source()
    if src == "demo":
        return _check("Data source", "info", "Demo data", "STOCKS_DATA_PROVIDER=demo: numbers are synthetic.")
    if src == "robinhood":
        return _check("Data source", "ok", "Live quotes from Robinhood")
    ok, detail = yahoo_reachable()
    if ok:
        return _check("Data source", "ok", "Quotes from Yahoo (about 15 minutes delayed)", detail)
    return _check("Data source", "error", "Yahoo Finance is not answering", detail,
                  "Check the server's internet connection. Yahoo also blocks for a while after too many requests.")


def yahoo_reachable() -> tuple[bool, str]:
    """One small request, cached for 5 minutes."""
    hit = _yahoo_cache.get("v")
    if hit and time.time() - hit[0] < 300:
        return hit[1]
    try:
        import requests
        r = requests.get("https://query1.finance.yahoo.com/v8/finance/chart/SPY?range=1d&interval=1d",
                         timeout=6, headers={"User-Agent": "Mozilla/5.0"})
        res = (r.ok, f"HTTP {r.status_code}")
    except Exception as exc:
        res = (False, str(exc)[:160])
    _yahoo_cache["v"] = (time.time(), res)
    return res


def check_intraday(now: datetime) -> list[dict]:
    out = []
    if not intraday.ENABLED:
        return [_check("Intraday collector", "warn", "Turned off (STOCKS_INTRADAY=0)",
                       "0DTE snapshots and 1-minute bars are not being saved.")]
    if not _thread_alive("intraday"):
        out.append(_check("Intraday collector", "error", "Background collector is not running",
                          "Its thread stopped, so nothing is being saved.", "Restart Stocks Analyzer in the manager."))
    cfg = intraday.load_config()
    st = intraday.stats()
    today = now.date().isoformat()
    snaps = {s["symbol"]: s for s in st["snapshots"]}
    if market_open_now(now):
        passed = [s for s in intraday.slots(cfg["interval_minutes"])
                  if now >= datetime.combine(now.date(), s, pr.ET) + timedelta(minutes=intraday.GRACE_MINUTES)]
        for sym in cfg["symbols"]:
            last = (snaps.get(sym) or {}).get("last")
            if passed and (not last or not last.startswith(today)):
                out.append(_check("Intraday collector", "error", f"No {sym} snapshot yet today",
                                  f"{len(passed)} scheduled snapshot times have passed.",
                                  "Open the 0DTE tab's Options section to see collector errors."))
            elif last:
                age = (now.replace(tzinfo=None) - datetime.strptime(last, "%Y-%m-%d %H:%M")).total_seconds() / 60
                if age > cfg["interval_minutes"] + 10:
                    out.append(_check("Intraday collector", "warn", f"{sym} snapshots stalled",
                                      f"Last one at {last[11:]} ET ({age:.0f} minutes ago)."))
    done_day = last_session(now).isoformat()
    for sym in cfg["symbols"]:
        bars = [b for b in st["bars"] if b["symbol"] == sym and b["interval"] == "1m"]
        last_bar = bars[0]["last"][:10] if bars else None
        if not last_bar:
            out.append(_check("Intraday collector", "warn", f"No 1-minute bars saved for {sym} yet",
                              "They are saved after each close (4:10pm ET).", "0DTE tab → Options → Reload bars."))
        elif last_bar < done_day:
            out.append(_check("Intraday collector", "warn", f"{sym} 1-minute bars are behind",
                              f"Latest saved day is {last_bar}; the last completed session was {done_day}.",
                              "0DTE tab → Options → Reload bars (fetches the last 5 days)."))
    errs = intraday.state.get("errors") or []
    if errs:
        out.append(_check("Intraday collector", "warn", f"{len(errs)} recent collector error(s)",
                          " · ".join(errs[-3:])))
    if not out:
        n = sum((snaps.get(s) or {}).get("count", 0) for s in cfg["symbols"])
        out.append(_check("Intraday collector", "ok", "Snapshots and bars up to date",
                          f"{', '.join(cfg['symbols'])} every {cfg['interval_minutes']} min · {n} snapshots stored."))
    return out


def check_iv_logger(now: datetime) -> dict:
    if not iv_logger.ENABLED:
        return _check("Daily IV log", "warn", "Turned off (STOCKS_IV_LOGGER=0)")
    if not _thread_alive("iv-logger"):
        return _check("Daily IV log", "error", "Background logger is not running", "",
                      "Restart Stocks Analyzer in the manager.")
    rows = iv_logger.history("SPY", limit_days=1)
    last = rows[-1]["date"] if rows else None
    done = last_session(now).isoformat()
    errs = iv_logger.state.get("errors") or []
    if not last:
        return _check("Daily IV log", "info", "Nothing logged yet", "The first snapshot is taken at 3:45pm ET.")
    if last < done:
        return _check("Daily IV log", "warn", "Missed the latest daily snapshot",
                      f"Last logged day {last}; expected {done}." + (f" Errors: {' · '.join(errs[-2:])}" if errs else ""),
                      "Odds tab → Log now (it is replaced by the next 3:45pm snapshot).")
    n = len(iv_logger.history("SPY"))
    return _check("Daily IV log", "ok", f"Logged through {last}", f"{n} day{'s' if n != 1 else ''} of SPY history.")


def check_journal() -> dict | None:
    if not robinhood.client.status().get("connected") and config.DATA_PROVIDER != "demo":
        return None
    st = journal.state
    if st.get("error"):
        return _check("Journal", "warn", "Last sync failed", st["error"], "Journal tab → Sync from Robinhood.")
    if not st.get("synced_at"):
        return _check("Journal", "info", "Not synced since the app started", "It syncs when you open the Journal tab.")
    ago = (time.time() - st["synced_at"]) / 3600
    return _check("Journal", "ok", f"Synced {_hours(ago)} ago", f"{len(journal.load_fills())} fills stored.")


def check_screener() -> dict:
    snap = screener.get_snapshot()
    if screener.state.get("error"):
        return _check("Screener", "warn", "Last refresh failed", screener.state["error"],
                      "Screener tab → Refresh data.")
    if not snap.get("updated_at"):
        return _check("Screener", "info", "No data yet", "The first refresh runs in the background on start.")
    age = (datetime.now().astimezone() - datetime.fromisoformat(snap["updated_at"])).total_seconds() / 86400
    if age > 7:
        return _check("Screener", "info", f"Data is {age:.0f} days old", "",
                      "Screener tab → Refresh data (takes 1–2 minutes).")
    return _check("Screener", "ok", f"{len(snap.get('rows', []))} stocks, updated {_hours(age * 24)} ago")


def check_events() -> dict:
    w = events.warning()
    return _check("Event days", "warn", "Fed dates need updating", w,
                  "0DTE tab → Options section → Event days.") if w else _check("Event days", "ok", "Event calendar current")


def check_storage() -> tuple[dict, dict]:
    d = config.ensure_data_dir()
    files = {p.name: p.stat().st_size for p in d.glob("*") if p.is_file()}
    total = sum(files.values())
    free = shutil.disk_usage(d).free
    sizes = {"data_dir": str(d), "total_bytes": total, "free_bytes": free,
             "files": dict(sorted(files.items(), key=lambda kv: -kv[1])[:8])}
    if free < 1 << 30:
        return _check("Storage", "error" if free < 200 << 20 else "warn",
                      f"Low disk space: {free / 1e9:.2f} GB free",
                      "Collectors stop working when the disk is full.", "Free up space on the server."), sizes
    return _check("Storage", "ok", f"{total / 1e6:.0f} MB of app data, {free / 1e9:.0f} GB free"), sizes


def check_packages() -> tuple[dict, list]:
    pins = {}
    for line in (config.BASE_DIR / "requirements.txt").read_text().splitlines():
        line = line.split("#")[0].strip()
        if "==" in line:
            name, ver = line.split("==", 1)
            pins[name.strip()] = ver.strip()
    rows, mismatched = [], []
    for name, want in pins.items():
        try:
            have = metadata.version(name)
        except metadata.PackageNotFoundError:
            have = None
        rows.append({"package": name, "pinned": want, "installed": have})
        if have != want:
            mismatched.append(f"{name} {have or 'missing'} (pinned {want})")
    if mismatched:
        return _check("Packages", "warn", "Installed versions differ from the tested ones", ", ".join(mismatched),
                      "Restart the app from the manager: Start.sh reinstalls the pinned versions."), rows
    return _check("Packages", "ok", "Installed versions match the tested pins"), rows


def _thread_alive(name: str) -> bool:
    return any(t.name == name and t.is_alive() for t in threading.enumerate())


# ---- all together --------------------------------------------------------------------

def run(include_network: bool = True) -> dict:
    now = datetime.now(pr.ET)
    checks = [check_robinhood()]
    if include_network:
        checks.append(check_data_source())
    checks += check_intraday(now)
    checks.append(check_iv_logger(now))
    j = check_journal()
    if j:
        checks.append(j)
    checks += [check_screener(), check_events()]
    storage, sizes = check_storage()
    packages, versions = check_packages()
    checks += [storage, packages]
    worst = max((c["level"] for c in checks), key=LEVELS.index)
    problems = [c for c in checks if c["level"] in ("warn", "error")]
    problems.sort(key=lambda c: -LEVELS.index(c["level"]))
    return {"checked_at": now.isoformat(timespec="seconds"), "worst": worst,
            "headline": problems[0]["title"] if problems else "All good",
            "counts": {lv: sum(c["level"] == lv for c in checks) for lv in LEVELS},
            "checks": checks, "storage": sizes, "packages": versions,
            "app": {"provider": config.DATA_PROVIDER, "source": options_data.source(),
                    "market_open": market_open_now(now)}}
