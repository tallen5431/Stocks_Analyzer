# Stocks Analyzer: plan

## Goal

A simple, self-hosted tool that answers three questions about the S&P 500 and
your Robinhood account:

1. **What's moving, and what's the trend?** (screener and signals)
2. **Where is the market strong or weak?** (sectors and breadth)
3. **How is my portfolio positioned against all that?** (holdings, P/L, concentration)

It deliberately does **not** trade, and it doesn't need your Robinhood password.

## How it plugs into HTTP Server Manager

The manager's contract is small: a folder in `projects/` with a `Start.sh` that
binds to `$HOST:$PORT`. This repo follows it exactly:

- `Start.sh` matches the manager's own scaffolded Python launcher. It creates a
  venv, reinstalls only when `requirements.txt` changes, then `exec`s uvicorn so
  Stop and Restart signal the real process.
- `${PORT:-8060}` is the pattern the manager's discovery parses, so the program
  card gets a URL automatically. 8060 avoids the manager's 3000 and the usual 8000/8080.
- `requirements.txt` names FastAPI, so discovery labels the card "FastAPI".
- All state lives in `data/`, which is git-ignored. **Import from Git** updates
  (`git reset --hard`) therefore never wipe your cache, watchlist or portfolio.
- Logs go to stdout and show in the manager's log viewer.

No changes to HTTP_Server are needed.

## Architecture

```
Browser (static/app.js) ──HTTP──> FastAPI (app/main.py)
                                   ├── screener.py   background refresh → data/snapshot.json
                                   │     ├── universe.py  S&P 500 list (Wikipedia → data/sp500.csv)
                                   │     ├── prices.py    provider (yfinance | demo) → data/prices.sqlite
                                   │     └── indicators.py pure math
                                   └── portfolio.py  CSV → data/portfolio.json → valuation
```

Design choices:

- **Python with FastAPI.** pandas makes the indicator math trivial, and FastAPI is
  light and already understood by the manager's launcher detection.
- **No database server or build step.** SQLite, JSON files, and plain JS. The chart
  library is vendored so the page works with no internet beyond the data source.
- **Batch, not streaming.** One refresh downloads daily bars for about 500 tickers,
  then every screen reads the precomputed snapshot. Daily bars are the right
  resolution for trend and swing analysis, and they keep the free data source happy.
- **Pluggable data provider.** `prices.py` defines `history(symbols, period)`.
  yfinance is the default (free, no key). The demo provider makes the app and tests
  run offline. Polygon, Tiingo or Alpha Vantage can be added later behind the same
  interface if Yahoo gets flaky.

## Robinhood integration options

| Option | Effort | Risk | Verdict |
|---|---|---|---|
| **CSV import** of the account activity report | Low | None: no credentials, read-only | **Phase 1 (built)** |
| Unofficial API via `robin_stocks` (username + password + device approval) | Medium | Unofficial and may break; the stored token has full account access; ToS gray area | Step 4, read-only by whitelist, opt-in (see below) |
| Official Robinhood API | — | Robinhood's official API covers crypto only, not equities | Not applicable today |
| Aggregators (Plaid, SnapTrade) | Medium | Third-party account and cost | Only if you want several brokers |

The CSV route also gives realized P/L and dividends, because it replays your full
transaction history.

## Roadmap

### Phase 1: groundwork (this commit)
- [x] Manager-compatible `Start.sh`, port, and data dir
- [x] S&P 500 universe with sectors, refreshed weekly, with offline fallback
- [x] Price cache plus yfinance and demo providers
- [x] Indicators: returns (1W to 1Y, YTD), SMA 50/200, RSI 14, MACD, 52-week range, volatility, relative strength vs SPY
- [x] Signals: above/below 200D, golden/death cross (last 10 days), oversold/overbought, near 52-week high
- [x] Screener, Sectors, and Portfolio tabs; detail chart; watchlist
- [x] Robinhood activity CSV and simple holdings CSV import (average cost, realized P/L, dividends)
- [x] Offline test suite (15 tests)

### Next phases, ranked by value added

Steps 2–6 and 8 are built (5, 6 and 8 as the Odds tab and the automatic IV log). Step 4 also includes a basic chain viewer (IV, Greeks, spread,
open interest, expected move) as a first piece of step 5.

Ordered by what most improves decisions per hour of work. Each step builds on the
one before it.

| # | Step | Value | Effort | Needs |
|---|---|---|---|---|
| 2 ✅ | **App access token** (`STOCKS_APP_TOKEN`) | Required before any brokerage access | S | — |
| 3 ✅ | **Options in the CSV import**: grade your own trades | Highest. Shows what actually works for you | M | Nothing new |
| 4 ✅ | **Robinhood read-only session** (see below) | Real-time chains with Greeks, plus live positions | M | Step 2 |
| 5 ✅ | **Options tab**: IV vs. realized volatility, IV rank, expected move, liquidity, event warnings | Stops overpaying for premium | M | Step 4 (or yfinance, delayed) |
| 6 ✅ | **Trade calculator**: breakeven, max loss, probability of profit/touch, theta per day, P/L curve | Better entries and sizing | M | Step 5 |
| 7 | **Open-position monitor**: live P/L, Greeks, days to expiry, "50% of max profit" and "breakeven breached" flags | Better exits | S | Step 4 |
| 8 ✅ | **Scheduled refresh and IV history**: snapshot IV daily so IV rank becomes your own data | Accurate IV rank | S | Step 4 |
| 9 | **Alerts** (ntfy or Pushover) for the step 7 flags and earnings-before-expiry | Acting in time | S | Step 7 |
| 10 | **Rule backtests** on the IV history collected by step 8 | Validates strategies before risking money | L | Months of step 8 data, or a paid history feed |

#### Step 3: grading your options history
Robinhood's activity report already lists options trades. Codes: `BTO` (buy to open),
`STC` (sell to close), `STO` (sell to open), `BTC` (buy to close), `OEXP` (expired),
`OASGN` (assigned), `OEXCS` (exercised). The Description field carries the contract,
for example `SPY 11/29/2024 Put $590.00`.

- Match opens to closes or expiries, giving one row per round trip: P/L, holding time,
  and days to expiry at entry.
- Report results by bought vs. sold, call vs. put, days to expiry (0, 1–7, 8–30, 30+),
  underlying, and weekday.
- Report win rate, average win and loss, expectancy per trade, largest loss, and how
  often bought contracts expire worthless.

#### Step 4: Robinhood read-only session
Robinhood has no official stock or options API. The common route is the unofficial
[`robin_stocks`](https://github.com/jmfernandes/robin_stocks) library, which uses the
same API as Robinhood's website.

How its login works (checked against the code of version 3.4.0):
- `rh.login(username, password)` posts your credentials. Robinhood answers with a
  device verification: approve the push notification in the Robinhood app, or type
  an SMS or email code. You get about 2 minutes.
- On success it saves the access token, refresh token and a device ID to a pickle
  file, `~/.tokens/robinhood.pickle` by default (override with `pickle_path`). Later
  calls reuse the file without your password, until the token expires.
- The token is requested for 1 day by default (`expiresIn=86400`). The library does
  not use the refresh token on its own. Once the token expires, you log in again and
  re-approve on your phone. Requesting a longer `expiresIn` may or may not be honored.
  Test it.

**The token is not read-only.** It grants the same access as your Robinhood login,
trading and transfers included. The app's protection is that it simply contains no
order code. That makes these safeguards mandatory:

1. **Interactive, one-time login from a terminal** on the server (over SSH or the
   console): `.venv/bin/python -m app.rh_login`. You type your password there, and it
   is never stored or sent to the browser.
2. **Never store your password or your authenticator (TOTP) secret** on the server.
   Storing the secret would allow unattended re-login, but it turns 2-factor into
   1-factor for anyone who gets the file. Re-approving on your phone once a day (or
   less often, if a longer expiry is honored) is the price.
3. **Token file outside the repo**: `data/secrets/robinhood.pickle`, `chmod 600`, under
   the git-ignored data dir. Python pickles can run code when loaded, so nothing else
   may be able to write to that file.
4. **A whitelist wrapper** (`app/robinhood.py`) that imports only read functions:
   - `get_open_stock_positions`, `get_open_option_positions`, `build_holdings`
   - `get_chains`, `find_options_by_expiration`, `get_option_market_data`. These return
     bid/ask, `implied_volatility`, `delta`/`gamma`/`theta`/`vega`, and
     `chance_of_profit_long`/`short`.

   Tests fail if any `order_*` or transfer function is ever referenced.
5. **Graceful expiry.** The UI shows "Robinhood session expired, run `app.rh_login`"
   and falls back to CSV positions and yfinance chains.
6. **Gentle polling**: cache chains for 1–5 minutes and fetch only symbols you ask
   for. Hammering an unofficial API is the fastest way to get the account flagged.
7. **App token required.** Robinhood mode refuses to start unless `STOCKS_APP_TOKEN`
   is set (step 2).

Fallbacks if Robinhood login breaks or you'd rather not hold a token: yfinance chains
(free, about 15 minutes delayed, IV but no Greeks; the app calculates Greeks), or
Tradier's API (official and real-time with Greeks, but needs a Tradier account).

### 0DTE data (built)
- [x] 1-minute bars saved daily for SPY, QQQ and VIX/VIX9D/VIX1D; 60-day 5-minute backfill
- [x] 15-minute 0/1/2 DTE option snapshots (straddle, ATM IV, skew, volume, strike grid)
- [x] 0DTE tab: priced vs typical move to the close, intraday odds, straddle track record, VIX context
- [x] Event-day tags (FOMC, jobs report, user list)

### Journal and readability (built)
- [x] Trade journal from Robinhood order history with entry conditions and "what's working"
- [x] Position flags (breached / near strike / take-profit / expiring / long down 50%)
- [x] Tabs reordered for trading (0DTE, Positions, Journal, Odds first); last tab remembered
- [x] 0DTE verdict line, auto-refresh with stale warning, outlined market-vs-history gaps

### Next candidates
- [ ] Phone alerts (ntfy/Pushover) for position flags and expensive/cheap options
- [ ] End-of-day report
- [ ] Rule testing on logged snapshots

### Also worth doing
- [ ] Incremental price downloads (only bars newer than the cache)
- [ ] Fundamentals in the screener: market cap, P/E, dividend yield, next earnings date
- [ ] Portfolio vs. SPY performance chart and sector weights vs. the index
- [ ] Saved screens and CSV export

## Known limitations
- yfinance is an unofficial Yahoo scraper. Expect an occasional failed batch, and
  the refresh tolerates missing symbols. Prices are split- and dividend-adjusted.
- The S&P 500 list comes from Wikipedia and can lag index changes by a few days.
- Robinhood's CSV doesn't contain lots, so cost basis uses the average-cost method
  and may differ from your tax lots. Options rows are ignored until step 3, and crypto
  rows are ignored.
- Options analysis improves the odds of individual decisions. It can't make
  short-dated options returns reliable. Expiries of 7 days or less carry high
  variance whatever tools you use.
