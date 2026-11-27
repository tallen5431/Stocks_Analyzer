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
| Unofficial API via `robin_stocks` (username + password + MFA) | Medium | Unofficial and may break; stores a session token for your brokerage on the server; ToS gray area | Optional Phase 3, read-only, behind an explicit opt-in |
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

### Phase 2: make it daily-useful
- [ ] **Access token** (`STOCKS_APP_TOKEN`), because portfolio data shouldn't be readable by anyone on the LAN
- [ ] **Scheduled refresh** after the US close (about 4:30pm ET, weekdays), so data is fresh without clicking
- [ ] **Incremental downloads** (fetch only bars newer than the cache) to make refreshes take seconds
- [ ] Fundamentals in the screener: market cap, P/E, dividend yield, next earnings date (yfinance `.info` or calendar, cached daily)
- [ ] Portfolio vs SPY performance chart, and "what you own is X% tech vs the index's Y%" comparison
- [ ] Saved screens (for example "uptrend + RSI < 40 pullback") and CSV export

### Phase 3: optional, higher effort
- [ ] Alerts (price crosses SMA, RSI thresholds, earnings tomorrow on a holding) via ntfy, Pushover or email
- [ ] Simple backtester for the signal rules against SPY buy-and-hold
- [ ] Opt-in read-only Robinhood sync via `robin_stocks`, with the token stored outside the repo
- [ ] Market breadth history (percent above 200D over time) and an advance/decline line

## Known limitations
- yfinance is an unofficial Yahoo scraper. Expect an occasional failed batch, and
  the refresh tolerates missing symbols. Prices are split- and dividend-adjusted.
- The S&P 500 list comes from Wikipedia and can lag index changes by a few days.
- Robinhood's CSV doesn't contain lots, so cost basis uses the average-cost method
  and may differ from your tax lots. Options and crypto rows are ignored.
