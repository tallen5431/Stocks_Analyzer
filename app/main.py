"""FastAPI app: JSON API under /api, single-page UI from /static.

Run: uvicorn app.main:app --host $HOST --port $PORT   (Start.sh does this)
"""
from __future__ import annotations

import json
from contextlib import asynccontextmanager
from datetime import datetime, timezone

from fastapi import Body, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

import math
import threading
from datetime import timezone

import numpy as np
import pandas as pd

from . import (auth, config, derivatives, diagnostics, events, indicators, intraday, iv_logger, journal, options_data,
               options_history,
               portfolio, prices, probability as pr, robinhood, screener, strategy, universe, zerodte)

STATIC_DIR = config.BASE_DIR / "static"
cache: prices.PriceCache | None = None
APP_TOKEN: str = ""


@asynccontextmanager
async def lifespan(_app: FastAPI):
    global cache, APP_TOKEN
    APP_TOKEN = auth.load_or_create_token()
    cache = prices.PriceCache()
    if not screener.load_snapshot()["rows"]:
        screener.start_refresh()  # first run: build the snapshot in the background
    iv_logger.start_scheduler()   # daily IV log at 3:45pm ET
    intraday.start_scheduler()    # 15-minute option snapshots + daily 1-minute bars
    yield


app = FastAPI(title="Stocks Analyzer", lifespan=lifespan)


@app.middleware("http")
async def require_app_token(request: Request, call_next):
    """Every /api/* call needs the app token; the static page itself is public."""
    if request.url.path.startswith("/api/"):
        ip = request.client.host if request.client else "?"
        code = auth.check(request.headers.get("authorization"), APP_TOKEN, ip)
        if code == 429:
            return JSONResponse({"detail": "Too many failed sign-ins; wait 10 minutes"}, status_code=429)
        if code != 200:
            return JSONResponse({"detail": "Sign in required"}, status_code=401)
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Frame-Options"] = "DENY"
    return response


@app.get("/api/auth/check")
def auth_check():
    return {"ok": True}


@app.get("/api/health")
def health():
    from datetime import datetime
    snap = screener.get_snapshot()
    now = datetime.now(pr.ET)
    hm = now.strftime("%H:%M")
    market_open = now.weekday() < 5 and "09:30" <= hm < "16:00" and not events.is_market_holiday(now.date())
    diag = diagnostics.run()
    return {"ok": True, "provider": config.DATA_PROVIDER, "source": options_data.source(),
            "market_open": market_open, "et_time": hm,
            "status": {"worst": diag["worst"], "headline": diag["headline"], "counts": diag["counts"]},
            "robinhood": robinhood.client.status(),
            "snapshot_updated_at": snap.get("updated_at"), "rows": len(snap.get("rows", []))}


@app.get("/api/diagnostics")
def get_diagnostics():
    return diagnostics.run()


# --- Screener -----------------------------------------------------------------

@app.get("/api/screener")
def get_screener():
    snap = screener.get_snapshot()
    return {"updated_at": snap.get("updated_at"), "rows": snap.get("rows", []),
            "refresh": screener.state}


@app.post("/api/refresh")
def post_refresh():
    started = screener.start_refresh()
    return {"started": started, "refresh": screener.state}


@app.get("/api/refresh")
def get_refresh():
    return screener.state


@app.get("/api/sectors")
def get_sectors():
    return screener.sector_summary(screener.get_snapshot().get("rows", []))


@app.get("/api/universe")
def get_universe():
    return universe.load_universe().to_dict("records")


# --- Single stock ---------------------------------------------------------------

@app.get("/api/stock/{symbol}")
def get_stock(symbol: str, window: int = 10):
    symbol = symbol.strip().upper().replace(".", "-")
    if not symbol.replace("-", "").isalnum() or len(symbol) > 10:
        raise HTTPException(400, "Invalid symbol")
    bars = prices.get_history(symbol, cache)
    if bars is None:
        raise HTTPException(404, f"No price data for {symbol}")
    bench = prices.get_history(config.BENCHMARK, cache)
    info = next((r for r in screener.get_snapshot().get("rows", []) if r["symbol"] == symbol), {})
    return {
        "symbol": symbol,
        "name": info.get("name"), "sector": info.get("sector"), "industry": info.get("industry"),
        "summary": indicators.summarize(bars, bench["Close"] if bench is not None else None),
        "chart": indicators.chart_series(bars),
        "trend": _daily_trend(bars, window),
    }


def _daily_trend(bars, window: int) -> dict:
    if window not in (5, 10, 20, 50):
        raise HTTPException(400, "window must be 5, 10, 20 or 50 days")
    speed, accel = derivatives.speed_and_accel(bars["Close"], window, per=1)
    day = lambda t: t.strftime("%Y-%m-%d")
    return {"window": window, "unit": "%/day", "speed": derivatives.to_points(speed, day),
            "accel": derivatives.to_points(accel, day), "summary": derivatives.describe(speed, accel, "%/day")}


# --- Watchlist ------------------------------------------------------------------

def _watchlist_path():
    return config.ensure_data_dir() / "watchlist.json"


def _load_watchlist() -> list[str]:
    wl = config.read_json(_watchlist_path(), [])
    return wl if isinstance(wl, list) else []


@app.get("/api/watchlist")
def get_watchlist():
    return _load_watchlist()


@app.put("/api/watchlist")
def put_watchlist(symbols: list[str] = Body(...)):
    clean = sorted({s.strip().upper().replace(".", "-") for s in symbols if s.strip()})
    config.write_json(_watchlist_path(), clean)
    return clean


# --- Portfolio (Robinhood CSV) --------------------------------------------------

@app.post("/api/portfolio/import")
async def import_portfolio(request: Request):
    """Body: the raw CSV text (the UI reads the file and POSTs it as text/csv)."""
    raw = await request.body()
    if len(raw) > 5_000_000:
        raise HTTPException(413, "CSV too large")
    try:
        parsed = portfolio.parse_csv(raw.decode("utf-8-sig"))
    except Exception as exc:
        raise HTTPException(400, str(exc))
    parsed["imported_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    portfolio.save(parsed)
    return {"holdings": len(parsed["holdings"]), "source": parsed["source"]}


@app.get("/api/portfolio")
def get_portfolio():
    pf = portfolio.load()
    if not pf:
        return {"holdings": [], "total_value": 0, "empty": True}
    rows = {r["symbol"]: {**r, "in_sp500": True} for r in screener.get_snapshot().get("rows", [])}
    quotes = {}
    for h in pf["holdings"]:
        sym = h["symbol"]
        if sym in rows:
            quotes[sym] = rows[sym]
        else:  # ETFs / non-S&P names: price them on demand from the cache/provider
            try:
                bars = prices.get_history(sym, cache)
            except Exception:
                bars = None
            if bars is not None and len(bars) >= 2:
                close = bars["Close"]
                quotes[sym] = {"price": float(close.iloc[-1]),
                               "chg_1d": float(close.iloc[-1] / close.iloc[-2] - 1)}
    return portfolio.valuate(pf, quotes)


@app.get("/api/options/history")
def get_options_history():
    pf = portfolio.load() or {}
    opts = pf.get("options")
    if not opts:
        return {"empty": True, "has_portfolio": bool(pf), "source": pf.get("source")}
    return {**options_history.report(opts["trips"]), "trips": opts["trips"],
            "open": opts["open"], "unmatched_rows": opts.get("unmatched_rows", 0),
            "imported_at": pf.get("imported_at")}


# --- Robinhood (read-only) --------------------------------------------------------

def _rh(fn):
    try:
        return fn()
    except robinhood.NotConnected as exc:
        raise HTTPException(409, str(exc))
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    except Exception as exc:  # network / API changes: report, don't crash
        raise HTTPException(502, f"Robinhood request failed: {exc}")


@app.get("/api/robinhood/status")
def rh_status():
    return robinhood.client.status()


@app.get("/api/robinhood/positions")
def rh_positions():
    return _rh(lambda: {"stocks": robinhood.client.stock_positions(),
                        "options": robinhood.client.option_positions()})


@app.get("/api/robinhood/expirations/{symbol}")
def rh_expirations(symbol: str):
    return _rh(lambda: robinhood.client.expirations(symbol))


@app.get("/api/robinhood/chain/{symbol}")
def rh_chain(symbol: str, expiration: str, strikes: int = 10):
    return _rh(lambda: robinhood.client.chain(symbol, expiration, strikes))


@app.delete("/api/robinhood/session")
def rh_disconnect():
    """Kill switch: delete the saved Robinhood session from this server."""
    p = robinhood.client.path
    if p.exists():
        p.unlink()
    return {"deleted": True}


@app.delete("/api/portfolio")
def delete_portfolio():
    p = config.DATA_DIR / "portfolio.json"
    if p.exists():
        p.unlink()
    return {"deleted": True}


# --- Options analysis: odds, strategies, IV history ------------------------------

CHAIN_WIDTH = 30  # strikes each side: enough for 10-delta wings on most names


def _sym(symbol: str) -> str:
    symbol = symbol.strip().upper()
    if not robinhood.SYMBOL_RE.match(symbol):
        raise HTTPException(400, "Invalid symbol")
    return symbol


def _chain(symbol: str, expiration: str) -> dict:
    c = _rh(lambda: options_data.chain(symbol, expiration, CHAIN_WIDTH))
    if not c.get("rows") or not c.get("spot"):
        raise HTTPException(404, "No option quotes for that expiration")
    return c


@app.get("/api/options/expirations/{symbol}")
def opt_expirations(symbol: str):
    symbol = _sym(symbol)
    return {"symbol": symbol, "source": options_data.source(),
            "expirations": _rh(lambda: options_data.expirations(symbol))}


@app.get("/api/options/chain/{symbol}")
def opt_chain(symbol: str, expiration: str):
    return _chain(_sym(symbol), expiration)


def _parse_targets(targets: str | None) -> list[float]:
    out = []
    for t in (targets or "").split(","):
        try:
            v = float(t)
        except ValueError:
            continue
        if v > 0:
            out.append(v)
    return out[:10]


@app.get("/api/odds/{symbol}")
def get_odds(symbol: str, expiration: str, targets: str | None = None):
    symbol = _sym(symbol)
    c = _chain(symbol, expiration)
    spot, T = c["spot"], pr.years_to_expiry(expiration)
    long_bars = prices.get_long_history(symbol)
    rv20 = pr.realized_vol(long_bars["Close"], 20) if long_bars is not None else None
    iv = options_data.atm_iv(c)
    iv_source = "option chain (at-the-money IV)"
    if not iv:
        iv, iv_source = rv20 or 0.25, "20-day realized volatility (no usable IV in the chain)"
    sd = iv * math.sqrt(T)
    em = c.get("expected_move") or {"dollars": spot * sd, "pct": sd,
                                    "low": spot - spot * sd, "high": spot + spot * sd}
    n = max(1, pr.trading_days_to(expiration))
    win = pr.historical_windows(long_bars, n) if long_bars is not None else {"count": 0}

    preset = [("expected move low", em["low"]), ("expected move high", em["high"]),
              ("-2 sd", spot * math.exp(-2 * sd)), ("+2 sd", spot * math.exp(2 * sd))]
    custom = [("your target", t) for t in _parse_targets(targets)]
    labels = preset + custom
    imp = pr.implied_odds(spot, [t for _, t in labels], iv, T)
    hist = pr.historical_odds(spot, [t for _, t in labels], win)
    rows = [{"label": lab, "target": t, "distance": t / spot - 1, "implied": i, "historical": h}
            for (lab, t), i, h in zip(labels, imp, hist)]

    log = iv_logger.history(symbol)
    current_iv30 = log[-1]["iv30"] if log else None
    return {
        "symbol": symbol, "expiration": expiration, "dte": c.get("dte"), "trading_days": n,
        "spot": spot, "source": c.get("source"), "iv": iv, "iv_source": iv_source, "rv20": rv20,
        "expected_move": em,
        "range": {"low": em["low"], "high": em["high"],
                  "implied": pr.implied_range(spot, em["low"], em["high"], iv, T),
                  "historical": pr.historical_range(spot, em["low"], em["high"], win)},
        "odds": rows,
        "history_years": win.get("years"), "history_windows": win.get("count", 0),
        "cone": pr.cone(spot, iv, expiration),
        "recent": [{"time": d.strftime("%Y-%m-%d"), "value": round(float(v), 4)}
                   for d, v in long_bars["Close"].tail(130).items()] if long_bars is not None else [],
        "iv_rank": iv_logger.iv_rank(log, current_iv30),
        "expected_move_record": iv_logger.expected_move_record(
            log, long_bars["Close"] if long_bars is not None else None),
    }


@app.post("/api/strategy")
def post_strategy(body: dict = Body(...)):
    symbol = _sym(str(body.get("symbol", "")))
    expiration = str(body.get("expiration", ""))
    c = _chain(symbol, expiration)
    try:
        legs = (strategy.build_template(body["template"], c) if body.get("template")
                else body.get("legs") or [])
        win = None
        bars = prices.get_long_history(symbol)
        if bars is not None:
            win = pr.historical_windows(bars, max(1, pr.trading_days_to(expiration)))

        def num(key, default, lo, hi):
            v = body.get(key, default)
            if v in (None, "", 0, "0"):
                return None
            v = float(v)
            if not lo <= v <= hi:
                raise ValueError(f"{key} must be between {lo} and {hi}")
            return v

        return strategy.analyze(legs, c, win, take_profit=num("take_profit", 0.5, 0.05, 1.0),
                                stop_loss=num("stop_loss", 2.0, 0.1, 10.0))
    except (ValueError, KeyError) as exc:
        raise HTTPException(400, str(exc))


@app.get("/api/iv/{symbol}")
def get_iv_history(symbol: str):
    symbol = _sym(symbol)
    rows = iv_logger.history(symbol)
    bars = prices.get_long_history(symbol) if rows else None
    return {"symbol": symbol, "rows": rows,
            "iv_rank": iv_logger.iv_rank(rows, rows[-1]["iv30"] if rows else None),
            "expected_move_record": iv_logger.expected_move_record(
                rows, bars["Close"] if bars is not None else None)}


@app.get("/api/ivlog")
def get_ivlog():
    from datetime import datetime
    return {**iv_logger.state, "enabled": iv_logger.ENABLED, "source": options_data.source(),
            "next_run": iv_logger.next_run_label(datetime.now(pr.ET)) if iv_logger.ENABLED else None,
            "symbols": iv_logger.tracked_symbols(), "max_symbols": iv_logger.MAX_SYMBOLS}


@app.post("/api/ivlog/run")
def post_ivlog_run():
    if iv_logger.state["running"]:
        return {"started": False, "reason": "already running"}
    threading.Thread(target=iv_logger.run, kwargs={"force": True}, daemon=True).start()
    return {"started": True}


# --- Trade journal ------------------------------------------------------------------

@app.get("/api/journal")
def get_journal(sync: bool = False):
    import time as _t
    can_sync = config.DATA_PROVIDER == "demo" or robinhood.client.status().get("connected")
    stale = not journal.state["synced_at"] or _t.time() - journal.state["synced_at"] > 900
    if can_sync and (sync or stale):
        try:
            journal.sync()
        except Exception as exc:
            journal.state["error"] = str(exc)
    fills = journal.load_fills()
    rep = journal.report(journal.build_trades(fills)) if fills else {
        "overall": {"trades": 0}, "by": {}, "insights": {"working": [], "not_working": []},
        "dimensions": journal.DIMENSIONS, "trades": [], "open": []}
    return {**rep, "connected": bool(can_sync), "fills": len(fills),
            "synced_at": journal.state["synced_at"], "error": journal.state["error"]}


@app.put("/api/journal/note/{trade_id}")
def put_journal_note(trade_id: str, body: dict = Body(...)):
    if len(trade_id) > 80:
        raise HTTPException(400, "Bad trade id")
    journal.save_note(trade_id, str(body.get("text", "")))
    return {"ok": True}


# --- 0DTE / intraday ----------------------------------------------------------------

def _hhmm(at: str | None) -> str | None:
    if not at:
        return None
    import re
    if not re.match(r"^\d{2}:\d{2}$", at) or not "09:35" <= at <= "15:55":
        raise HTTPException(400, "Time must be HH:MM between 09:35 and 15:55 ET")
    return at


@app.get("/api/zerodte/{symbol}")
def get_zerodte(symbol: str, at: str | None = None, targets: str | None = None, days: str = "all",
                trend_window: int = 15):
    from datetime import date, datetime
    symbol = _sym(symbol)
    if days not in ("all", "normal", "events"):
        raise HTTPException(400, "days must be all, normal or events")
    now = datetime.now(pr.ET)
    in_session = now.weekday() < 5 and "09:30" <= now.strftime("%H:%M") < "16:00"
    at = _hhmm(at) or (zerodte.slot_for(now) if in_session else "10:00")
    today = now.date().isoformat()

    spot = _rh(lambda: options_data.spot(symbol))
    if not spot:
        raise HTTPException(404, "No price for that symbol")
    exps = [e for e in _rh(lambda: options_data.expirations(symbol)) if e >= today][:3]
    live = []
    for e in exps:
        try:
            c = options_data.chain(symbol, e, pick=[spot * (1 + p) for p in intraday.PICK_PCTS])
        except Exception as exc:
            live.append({"expiry": e, "error": str(exc)})
            continue
        em = c.get("expected_move") or robinhood.expected_move(c["rows"], c.get("spot") or spot)
        live.append({"expiry": e, "dte": (date.fromisoformat(e) - now.date()).days,
                     "straddle": em["dollars"] if em else None, "pct": em["pct"] if em else None,
                     "atm_iv": options_data.atm_iv(c), "source": c.get("source")})
    front = next((x for x in live if x.get("straddle")), None)

    win = zerodte.moves_for(symbol, at, days)
    straddle = front["straddle"] if front else None
    labels = []
    if straddle:
        labels += [("straddle low", spot - straddle), ("straddle high", spot + straddle)]
    labels += [("-1%", spot * 0.99), ("-0.5%", spot * 0.995), ("+0.5%", spot * 1.005), ("+1%", spot * 1.01)]
    labels += [("your target", t) for t in _parse_targets(targets)]
    tgt = [t for _, t in labels]
    years = pr.years_to_expiry(front["expiry"]) if front else None
    sigma = front.get("atm_iv") if front else None
    if not sigma and straddle and years:
        sigma = zerodte.implied_sigma_from_straddle(straddle, spot, years)
    imp = pr.implied_odds(spot, tgt, sigma, years) if sigma and years else [None] * len(tgt)
    hist = zerodte.odds_from_moves(spot, tgt, win)
    odds = [{"label": l, "target": t, "distance": t / spot - 1, "implied": i, "historical": h}
            for (l, t), i, h in zip(labels, imp, hist)]

    exceed = None
    if straddle and win.get("count"):
        exceed = float(np.mean(np.abs(win["end"] - 1) > straddle / spot))

    if trend_window not in (5, 15, 30, 60):
        raise HTTPException(400, "trend_window must be 5, 15, 30 or 60 minutes")
    chart, trend, chart_date = [], None, None
    try:
        closes = _session_closes(symbol, in_session)
        if closes is not None and len(closes):
            chart_date = closes.index[-1].strftime("%Y-%m-%d")
            # ET clock times shown as-is: lightweight-charts displays UTC, so label ET as UTC.
            et_time = lambda ts: int(ts.replace(tzinfo=timezone.utc).timestamp())
            chart = [{"time": et_time(ts), "value": round(float(v), 4)} for ts, v in closes.items()]
            step = max(int(round((closes.index[1] - closes.index[0]).total_seconds() / 60)), 1) if len(closes) > 1 else 1
            n = max(3, int(round(trend_window / step)))
            speed, accel = derivatives.speed_and_accel(closes, n, per=60 / step)
            trend = {"window_minutes": trend_window, "unit": "%/hour", "bar_minutes": step,
                     "speed": derivatives.to_points(speed, et_time), "accel": derivatives.to_points(accel, et_time),
                     "summary": derivatives.describe(speed, accel, "%/hour")}
    except Exception as exc:
        print(f"[zerodte] chart/trend unavailable: {exc}")

    ev = events.all_events()
    return {
        "symbol": symbol, "spot": spot, "at": at, "in_session": in_session,
        "minutes_left": zerodte.minutes_left(at), "today_event": ev.get(today),
        "live": live, "front": front,
        "history": {k: win.get(k) for k in ("count", "first", "last", "median_abs", "mean_abs", "p80_abs", "p95_abs")},
        "straddle_exceeded_hist": exceed, "days_filter": days,
        "odds": odds, "record": zerodte.straddle_record(symbol), "vix": zerodte.vix_context(),
        "chart": chart, "chart_date": chart_date, "trend": trend,
    }


def _session_closes(symbol: str, in_session: bool):
    """Today's 1-minute closes while the market is open (or in demo mode); otherwise the
    last complete stored session, so the chart isn't blank after hours."""
    if in_session or config.DATA_PROVIDER == "demo":
        tb = intraday.today_bars(symbol)
        if tb is not None and not tb.empty:
            return tb["Close"]
    bars = intraday.load_bars(symbol)
    if bars.empty:
        return None
    last = bars[bars["date"] == bars["date"].iloc[-1]]
    return pd.Series(last["close"].to_numpy(), index=pd.to_datetime(last["ts"]))


@app.get("/api/intraday")
def get_intraday_status():
    from datetime import datetime
    st = {k: v for k, v in intraday.state.items() if k not in ("done_slots", "open_cache")}
    return {**st, "enabled": intraday.ENABLED, "config": intraday.load_config(),
            "source": options_data.source(), "next_slot": intraday.next_slot_label(datetime.now(pr.ET)),
            "stats": intraday.stats()}


@app.put("/api/intraday/config")
def put_intraday_config(body: dict = Body(...)):
    try:
        return intraday.save_config(body)
    except (ValueError, TypeError) as exc:
        raise HTTPException(400, str(exc))


@app.post("/api/intraday/snapshot")
def post_intraday_snapshot():
    if intraday.state["running"]:
        return {"started": False, "reason": "already running"}
    threading.Thread(target=intraday.snapshot_all, daemon=True).start()
    return {"started": True}


@app.post("/api/intraday/backfill")
def post_intraday_backfill():
    def job():
        try:
            intraday.backfill()
            intraday.save_daily_bars()
        except Exception as exc:
            intraday.state["errors"] = (intraday.state["errors"] + [f"backfill: {exc}"])[-20:]
    threading.Thread(target=job, daemon=True).start()
    return {"started": True}


@app.get("/api/events")
def get_events():
    return {"events": events.all_events(), "user": events.load_user(), "warning": events.warning()}


@app.put("/api/events")
def put_events(body: dict = Body(...)):
    try:
        return {"user": events.save_user(body), "events": events.all_events(), "warning": events.warning()}
    except ValueError as exc:
        raise HTTPException(400, str(exc))


# --- UI -------------------------------------------------------------------------

app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/")
def index():
    return FileResponse(STATIC_DIR / "index.html")
