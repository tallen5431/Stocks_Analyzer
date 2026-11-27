"""FastAPI app: JSON API under /api, single-page UI from /static.

Run: uvicorn app.main:app --host $HOST --port $PORT   (Start.sh does this)
"""
from __future__ import annotations

import json
from contextlib import asynccontextmanager
from datetime import datetime, timezone

from fastapi import Body, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from . import config, indicators, portfolio, prices, screener, universe

STATIC_DIR = config.BASE_DIR / "static"
cache: prices.PriceCache | None = None


@asynccontextmanager
async def lifespan(_app: FastAPI):
    global cache
    cache = prices.PriceCache()
    if not screener.load_snapshot()["rows"]:
        screener.start_refresh()  # first run: build the snapshot in the background
    yield


app = FastAPI(title="Stocks Analyzer", lifespan=lifespan)


@app.get("/api/health")
def health():
    snap = screener.get_snapshot()
    return {"ok": True, "provider": config.DATA_PROVIDER,
            "snapshot_updated_at": snap.get("updated_at"), "rows": len(snap.get("rows", []))}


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
def get_stock(symbol: str):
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
    }


# --- Watchlist ------------------------------------------------------------------

def _watchlist_path():
    return config.ensure_data_dir() / "watchlist.json"


def _load_watchlist() -> list[str]:
    p = _watchlist_path()
    return json.loads(p.read_text()) if p.exists() else []


@app.get("/api/watchlist")
def get_watchlist():
    return _load_watchlist()


@app.put("/api/watchlist")
def put_watchlist(symbols: list[str] = Body(...)):
    clean = sorted({s.strip().upper().replace(".", "-") for s in symbols if s.strip()})
    _watchlist_path().write_text(json.dumps(clean))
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


@app.delete("/api/portfolio")
def delete_portfolio():
    p = config.DATA_DIR / "portfolio.json"
    if p.exists():
        p.unlink()
    return {"deleted": True}


# --- UI -------------------------------------------------------------------------

app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/")
def index():
    return FileResponse(STATIC_DIR / "index.html")
