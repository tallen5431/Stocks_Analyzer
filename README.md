# Stocks Analyzer

A small self-hosted dashboard for the S&P 500: a screener with returns, trend and
momentum indicators, a sector breakdown, per-stock charts, a watchlist, and a
read-only view of your Robinhood portfolio imported from CSV.

It's built to run as a program under
[HTTP Server Manager](https://github.com/tallen5431/HTTP_Server), and also runs fine
on its own.

> For information only, not financial advice. The app never logs into Robinhood
> and never places trades.

## Run it under HTTP Server Manager

1. In the manager UI click **📥 Import from Git** and paste
   `https://github.com/tallen5431/Stocks_Analyzer`.
2. The manager finds `Start.sh`, detects `PORT=8060`, and adds a **Stocks Analyzer** card.
3. Click **Start**. The first start creates `.venv` and installs requirements (about a minute).
   It then downloads ~2 years of daily bars for all ~500 members in the background,
   which takes about 1–2 minutes. The table fills in when that finishes.

Optional `config.json` settings for the program:

```json
{
  "id": "stocks-analyzer",
  "name": "Stocks Analyzer",
  "path": "/path/to/projects/Stocks_Analyzer",
  "env": { "PORT": "8060", "HOST": "0.0.0.0" },
  "autostart": true
}
```

## Run it standalone

```bash
./Start.sh                                   # http://localhost:8060
PORT=9000 ./Start.sh                         # different port
STOCKS_DATA_PROVIDER=demo ./Start.sh         # synthetic offline data (no internet)
```

## Features

| Tab | What it shows |
|---|---|
| **Screener** | Every S&P 500 member: price, 1D/1M/3M/YTD/1Y returns, 3-month return vs SPY, RSI(14), distance from 52-week high, 60-day volatility, and signal chips (above/below 200-day, golden/death cross, oversold/overbought, near 52w high). Sort on any column; filter by text, sector, signal or watchlist. |
| **Sectors** | Median returns per GICS sector and the share of each sector's stocks trading above their 200-day average (a quick breadth gauge). Click a sector to filter the screener. |
| **Portfolio** | Import a Robinhood CSV: holdings, cost basis, unrealized and realized P/L, dividends, position weights and sector concentration. ETFs and non-S&P names are priced too. |
| **Detail** (click any row) | Candlestick chart with SMA 50/200 and an RSI panel, key stats, and a watchlist toggle. |

### Getting your Robinhood data

In the Robinhood app or website: **Account → Reports and statements → Reports →
generate a report**. Download the CSV and use **Import Robinhood CSV** on the
Portfolio tab. Buys and sells are replayed into average-cost positions.

You can also import a CSV you write yourself:

```csv
symbol,shares,avg_cost
AAPL,10,150
VOO,3,400
```

## Configuration (environment variables)

| Variable | Default | Purpose |
|---|---|---|
| `PORT` / `HOST` | `8060` / `0.0.0.0` | Bind address (the manager sets these) |
| `STOCKS_DATA_PROVIDER` | `yfinance` | `yfinance` for real data, `demo` for synthetic offline data |
| `STOCKS_DATA_DIR` | `./data` | Cache, snapshot, watchlist and portfolio files |
| `STOCKS_HISTORY_PERIOD` | `2y` | Daily history to keep per symbol |
| `STOCKS_BENCHMARK` | `SPY` | Benchmark for relative strength |
| `STOCKS_UNIVERSE_MAX_AGE_DAYS` | `7` | How often to re-download the S&P 500 list |

## Privacy

The app has **no login of its own**. Your portfolio is stored in
`data/portfolio.json` on the server, and anyone who can reach the port can see it.
Keep the port on Tailscale or your LAN (the same advice as the manager's README),
and don't port-forward it. Adding a token is on the roadmap
([docs/PLAN.md](docs/PLAN.md)).

## Development

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest          # runs fully offline (demo provider)
```

Layout:

```
Start.sh            launcher used by the manager (venv + uvicorn)
app/main.py         FastAPI routes (/api/*) + serves static/
app/indicators.py   pure indicator math (SMA, RSI, MACD, returns, signals)
app/prices.py       data providers (yfinance, demo) + SQLite price cache
app/universe.py     S&P 500 constituents (Wikipedia, cached weekly)
app/screener.py     background refresh -> data/snapshot.json, sector stats
app/portfolio.py    Robinhood / simple CSV parsing + valuation
static/             single-page UI (plain JS, vendored Lightweight Charts)
tests/              pytest suite
```
