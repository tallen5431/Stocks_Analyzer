# Stocks Analyzer

A small self-hosted dashboard for the S&P 500: a screener with returns, trend and
momentum indicators, a sector breakdown, per-stock charts, a watchlist, and a
read-only view of your Robinhood portfolio imported from CSV.

It's built to run as a program under
[HTTP Server Manager](https://github.com/tallen5431/HTTP_Server), and also runs fine
on its own.

> For information only, not financial advice. The app has no code that can place
> trades or move money. Connecting Robinhood is optional and read-only by design.

## Run it under HTTP Server Manager

1. In the manager UI click **📥 Import from Git** and paste
   `https://github.com/tallen5431/Stocks_Analyzer`.
2. The manager finds `Start.sh`, detects `PORT=8060`, and adds a **Stocks Analyzer** card.
3. Click **Start**. The first start creates `.venv` and installs requirements (about a minute).
   It then downloads ~2 years of daily bars for all ~500 members in the background,
   which takes about 1–2 minutes. The table fills in when that finishes.
4. Open the app and sign in with the **app token**. It is generated on first start; on
   the server run `cat data/secrets/app_token` in the Stocks_Analyzer folder. Each
   browser remembers it after the first sign-in. (Or set your own with the
   `STOCKS_APP_TOKEN` environment variable in the program's `env`.)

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
| **Journal** | Your Robinhood option trades (read from your order history), each with the conditions when you entered: time of day, days to expiry, VIX1D, the stock's move that day, event day, and whether options were expensive or cheap. Shows "working for you / not working" in plain language (with a "could be chance" warning on thin samples), results by any condition, and a note field per trade. The older CSV grading is folded in at the bottom. |
| **0DTE** | Opens with a one-line verdict: options EXPENSIVE / FAIRLY PRICED / CHEAP (the 0DTE straddle's cost vs the average move it has had to cover from this time of day), and who that favors. For short-dated trading in SPY/QQQ (editable list): the live 0DTE, 1DTE and 2DTE straddles (move priced in), the typical move from this time of day to the close, how often that move beat the straddle, odds by the close for any strike (option market vs. history from this time of day), VIX/VIX9D/VIX1D with their 1-year percentiles, today's chart with the straddle range (the last session after hours), intraday speed and acceleration (5/15/30/60-minute windows), and the straddle's track record by time slot. Filter to normal or event days. |
| **Odds** | For any symbol and expiry: the expected move, a probability cone on the chart, and the odds of finishing above/below or touching any price, shown two ways: what option prices imply, and what the stock actually did over every past window of the same length (10 years of history). Includes a **strategy builder** (templates or your own 1–4 legs) with a P/L chart, max profit/loss, breakevens, Greeks, chance of profit and average P/L under both kinds of odds, and a simulation of take-profit / stop-loss exits. Also shows IV history and IV rank from the automatic log. |
| **Options** | Grades your options trades from the Robinhood activity CSV: win rate, P/L, average win vs. loss, profit factor and largest loss, grouped by strategy, days to expiry, bought vs. sold, call vs. put, underlying, weekday or outcome. Lists every round trip and contracts still open. |
| **Positions** | Optional live, read-only Robinhood connection, refreshed every minute: option positions with plain-language flags (short strike breached, price near short strike, 50%+ of max profit, expires today, long down 50%), distance to strike, live P/L, IV and Greeks; stock positions; plus an option chain viewer (bid/ask, spread %, IV, delta, theta, open interest, chance of profit, and the expected move). |
| **Detail** (click any row) | Candlestick chart with SMA 50/200 and an RSI panel, **speed and acceleration** panels (the 1st and 2nd derivative of price over a 5/10/20/50-day window, with a plain-language reading such as "rising but slowing"), key stats, and a watchlist toggle. |

### Getting around

- The badge next to the title shows whether the market is open and where live data comes
  from (Robinhood live, Yahoo ~15 min delayed, or demo).
- When something needs attention (an expiring or expired Robinhood session, a stalled
  collector, missed bars, low disk space, outdated event dates, package versions that differ
  from the tested ones) the badge turns amber or red; click it for the **Status** tab, which
  lists every check with what to do about it.
- Keyboard (desktop): **1–8** switch tabs, **R** refreshes the current tab.
- The app reopens on the tab you used last.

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

## Automatic IV log

Robinhood doesn't show implied-volatility history, so the app records its own.
Every trading day at **3:45pm ET** (while quotes are still live) it saves, for
SPY, QQQ, IWM, your watchlist and your holdings (up to 40 symbols):
front-expiry ATM IV and straddle (the expected move), 30-day IV, 25-delta skew,
and 20-day realized volatility, into `data/history.sqlite`.

- It runs inside the app, so keep **autostart** on for the program in the manager.
  If the app was down at 3:45 it catches up when it starts (until 8pm ET).
- Holidays are skipped. Robinhood is used when connected, otherwise Yahoo Finance.
- **Log now** on the Odds tab takes an extra snapshot, which the 3:45pm one replaces.
- IV rank appears after 20 logged days; the expected-move track record fills in as
  logged expiries pass.
- `STOCKS_IV_LOGGER=0` turns it off; `STOCKS_IV_LOG_MAX` changes the symbol cap.

## Intraday collector (for 0DTE)

Also inside the app, on its own schedule (data in `data/intraday.sqlite`):

- **Option snapshots** every 15 minutes, 9:45am–3:55pm ET, for SPY and QQQ
  (change the symbols and interval on the 0DTE tab): the 0, 1 and 2 DTE expiries'
  straddle, ATM IV, skew, volume and a grid of strikes within about ±2%. With
  Robinhood connected that's roughly 200 requests a day.
- **Price bars:** after each close (4:10pm ET) it saves the last 5 days of 1-minute
  bars for the symbols and ^VIX, ^VIX9D, ^VIX1D. Yahoo only keeps 1-minute bars for
  about 7 days, so this builds history Yahoo throws away. On first start it loads
  ~60 days of 5-minute bars so the 0DTE stats work immediately.
- **Event days:** FOMC decision days (2025–2026) and estimated jobs-report days are
  built in; add CPI and other dates (and fix any jobs dates) on the 0DTE tab.
- `STOCKS_INTRADAY=0` turns the collector off.

## Connecting Robinhood (optional, read-only)

Robinhood has no official stock or options API, so this uses the unofficial
`robin_stocks` library for the login handshake only.

1. Open a terminal on the server (SSH is fine) and go to the program's folder, e.g.
   `cd ~/HTTP_Server/projects/Stocks_Analyzer`.
2. Run `.venv/bin/python -m app.rh_login`.
3. Enter your Robinhood email and password, then **approve the login in the
   Robinhood app** (or type the SMS/email code if asked). You have about 2 minutes.
4. Open the app's **Robinhood** tab. No restart needed.

Other commands: `--status` shows when the session expires, and `--logout` deletes
it. The **Disconnect** button in the Robinhood tab also deletes it.

What to know:
- Your password is typed into the terminal and sent only to Robinhood. It is never
  stored. The session token is saved in `data/secrets/robinhood.json`, readable only
  by your user account, and is never sent to the browser.
- **The token has full account access** (Robinhood offers no read-only kind). The
  safety comes from the app: its Robinhood client can only send GET requests (plus
  the token-renewal call), and a test fails if any order-placing, cancel or transfer
  code appears in the app. The journal reads your order *history* with GET only.
- Sessions have lasted about 10 days. During the last day the app tries to renew the
  session automatically (hourly); the badge warns from two days out, and says so if renewal
  failed. If it expires, live quotes fall back to Yahoo (delayed) until you run `app.rh_login`.
- This is unofficial: Robinhood can change its API or login at any time. Requests are
  cached (30–60 seconds) to keep the volume low.

## Configuration (environment variables)

| Variable | Default | Purpose |
|---|---|---|
| `PORT` / `HOST` | `8060` / `0.0.0.0` | Bind address (the manager sets these) |
| `STOCKS_DATA_PROVIDER` | `yfinance` | `yfinance` for real data, `demo` for synthetic offline data |
| `STOCKS_DATA_DIR` | `./data` | Cache, snapshot, watchlist and portfolio files |
| `STOCKS_HISTORY_PERIOD` | `2y` | Daily history to keep per symbol |
| `STOCKS_BENCHMARK` | `SPY` | Benchmark for relative strength |
| `STOCKS_UNIVERSE_MAX_AGE_DAYS` | `7` | How often to re-download the S&P 500 list |
| `STOCKS_APP_TOKEN` | generated | App sign-in token (otherwise read from or created in `data/secrets/app_token`) |

## Privacy and security

- Every API call needs the app token. Repeated wrong tokens from one address are
  blocked for 10 minutes.
- The token travels as a header, so keep the app on Tailscale or your home network,
  where traffic is private, and don't port-forward it.
- Everything personal (portfolio, Robinhood session, app token) lives in `data/`,
  which is git-ignored and survives manager updates.

## Package versions

`requirements.txt` pins the app's direct dependencies and `requirements.lock` pins every
package, at versions tested together. `Start.sh` installs from the lock file (falling back to
`requirements.txt` if it can't), so a restart never pulls in a surprise upgrade of Yahoo's or
Robinhood's libraries. To upgrade: change a pin, run the tests, and regenerate the lock file
(instructions at its top).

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
app/options_history.py  options round trips + stats from the activity CSV
app/auth.py         app token check + sign-in throttle
app/robinhood.py    read-only Robinhood client (GET only, cached)
app/rh_login.py     terminal login command (python -m app.rh_login)
app/probability.py  Black-Scholes, implied vs historical odds, probability cone
app/options_data.py option chains from Robinhood / Yahoo / demo in one shape
app/strategy.py     strategy P/L, breakevens, expected value, exit-rule simulation
app/derivatives.py  price speed / acceleration (rolling least-squares, no look-ahead)
app/iv_logger.py    daily IV snapshot scheduler + IV rank / expected-move record
app/intraday.py     15-minute option snapshots, 1-minute bar saving, backfill
app/zerodte.py      move-to-close stats, straddle track record, VIX context
app/events.py       FOMC / jobs-report / your event days
static/             single-page UI (plain JS, vendored Lightweight Charts)
tests/              pytest suite
```
