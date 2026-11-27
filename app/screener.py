"""Builds the screener snapshot: one row of metrics per S&P 500 member.

A refresh downloads history for the whole universe (+ benchmark), caches it,
computes metrics and writes data/snapshot.json. It runs in a background thread
so the UI stays responsive; `state` exposes progress.
"""
from __future__ import annotations

import json
import threading
from datetime import datetime, timezone

import pandas as pd

from . import config, indicators, prices, universe

state = {"running": False, "started_at": None, "finished_at": None, "error": None, "count": 0}
_lock = threading.Lock()
_snapshot: dict = {"updated_at": None, "rows": []}


def _snapshot_path():
    return config.ensure_data_dir() / "snapshot.json"


def load_snapshot() -> dict:
    global _snapshot
    snap = config.read_json(_snapshot_path(), None)
    if isinstance(snap, dict) and isinstance(snap.get("rows"), list):
        _snapshot = snap
    return _snapshot


def get_snapshot() -> dict:
    return _snapshot


def build_rows(univ: pd.DataFrame, frames: dict[str, pd.DataFrame],
               benchmark: pd.Series | None) -> list[dict]:
    rows = []
    for rec in univ.to_dict("records"):
        df = frames.get(rec["symbol"])
        if df is None or df.empty:
            continue
        metrics = indicators.summarize(df, benchmark)
        if metrics:
            rows.append({**rec, **metrics})
    return rows


def refresh(cache: prices.PriceCache | None = None, provider=None) -> dict:
    """Synchronous full refresh. Use `start_refresh` from request handlers."""
    global _snapshot
    cache = cache or prices.PriceCache()
    provider = provider or prices.get_provider()
    univ = universe.load_universe()
    symbols = univ["symbol"].tolist() + [config.BENCHMARK]
    frames = provider.history(symbols, config.HISTORY_PERIOD)
    cache.put(frames)
    bench = frames.get(config.BENCHMARK)
    rows = build_rows(univ, frames, bench["Close"] if bench is not None else None)
    _snapshot = {"updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                 "provider": config.DATA_PROVIDER, "rows": rows}
    config.write_json(_snapshot_path(), _snapshot)
    return _snapshot


def _run():
    try:
        snap = refresh()
        state.update(count=len(snap["rows"]), error=None)
    except Exception as exc:
        state["error"] = str(exc)
    finally:
        state.update(running=False, finished_at=datetime.now(timezone.utc).isoformat(timespec="seconds"))


def start_refresh() -> bool:
    """Kick off a background refresh. Returns False if one is already running."""
    with _lock:
        if state["running"]:
            return False
        state.update(running=True, started_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
                     finished_at=None, error=None)
    threading.Thread(target=_run, daemon=True).start()
    return True


def sector_summary(rows: list[dict]) -> list[dict]:
    if not rows:
        return []
    df = pd.DataFrame(rows)
    cols = ["chg_1d", "ret_1w", "ret_1m", "ret_3m", "ret_ytd", "ret_1y"]
    for c in cols + ["price", "sma200"]:  # None (too little history) -> NaN, so comparisons work
        df[c] = pd.to_numeric(df[c], errors="coerce")
    g = df.groupby("sector")
    out = g[cols].median()
    out["count"] = g.size()
    out["pct_above_200d"] = g.apply(
        lambda x: float((x["price"] > x["sma200"]).sum() / max(x["sma200"].notna().sum(), 1)),
        include_groups=False)
    out = out.reset_index().sort_values("ret_3m", ascending=False)
    return json.loads(out.to_json(orient="records"))  # NaN -> null
