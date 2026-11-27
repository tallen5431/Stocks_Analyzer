"""The S&P 500 constituent list (symbol, name, sector, industry).

Source: Wikipedia's "List of S&P 500 companies" table, cached to
data/sp500.csv and refreshed weekly. If the download fails we use the cached
copy; with no cache at all (or in demo mode) a small built-in sample is used so
the app still starts.
"""
from __future__ import annotations

import io
import time
import urllib.request

import pandas as pd

from . import config

WIKI_URL = "https://en.wikipedia.org/wiki/List_of_S%26P_500_companies"
COLUMNS = ["symbol", "name", "sector", "industry"]

# Fallback / demo universe: a spread of large caps across all 11 GICS sectors.
SAMPLE = [
    ("AAPL", "Apple Inc.", "Information Technology", "Technology Hardware"),
    ("MSFT", "Microsoft", "Information Technology", "Software"),
    ("NVDA", "Nvidia", "Information Technology", "Semiconductors"),
    ("AVGO", "Broadcom", "Information Technology", "Semiconductors"),
    ("GOOGL", "Alphabet Inc. (Class A)", "Communication Services", "Interactive Media"),
    ("META", "Meta Platforms", "Communication Services", "Interactive Media"),
    ("NFLX", "Netflix", "Communication Services", "Entertainment"),
    ("AMZN", "Amazon", "Consumer Discretionary", "Broadline Retail"),
    ("TSLA", "Tesla, Inc.", "Consumer Discretionary", "Automobiles"),
    ("HD", "Home Depot", "Consumer Discretionary", "Home Improvement Retail"),
    ("WMT", "Walmart", "Consumer Staples", "Consumer Staples Merchandise Retail"),
    ("PG", "Procter & Gamble", "Consumer Staples", "Household Products"),
    ("KO", "Coca-Cola Company", "Consumer Staples", "Soft Drinks"),
    ("JPM", "JPMorgan Chase", "Financials", "Diversified Banks"),
    ("BRK-B", "Berkshire Hathaway", "Financials", "Multi-Sector Holdings"),
    ("V", "Visa Inc.", "Financials", "Transaction & Payment Processing"),
    ("LLY", "Eli Lilly and Company", "Health Care", "Pharmaceuticals"),
    ("UNH", "UnitedHealth Group", "Health Care", "Managed Health Care"),
    ("JNJ", "Johnson & Johnson", "Health Care", "Pharmaceuticals"),
    ("XOM", "ExxonMobil", "Energy", "Integrated Oil & Gas"),
    ("CVX", "Chevron Corporation", "Energy", "Integrated Oil & Gas"),
    ("CAT", "Caterpillar Inc.", "Industrials", "Construction Machinery"),
    ("GE", "GE Aerospace", "Industrials", "Aerospace & Defense"),
    ("LIN", "Linde plc", "Materials", "Industrial Gases"),
    ("SHW", "Sherwin-Williams", "Materials", "Specialty Chemicals"),
    ("NEE", "NextEra Energy", "Utilities", "Multi-Utilities"),
    ("DUK", "Duke Energy", "Utilities", "Electric Utilities"),
    ("PLD", "Prologis", "Real Estate", "Industrial REITs"),
    ("AMT", "American Tower", "Real Estate", "Telecom Tower REITs"),
]


def _cache_path():
    return config.ensure_data_dir() / "sp500.csv"


def sample_universe() -> pd.DataFrame:
    return pd.DataFrame(SAMPLE, columns=COLUMNS)


def fetch_from_wikipedia() -> pd.DataFrame:
    req = urllib.request.Request(WIKI_URL, headers={"User-Agent": "stocks-analyzer/0.1"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        html = resp.read().decode("utf-8")
    table = pd.read_html(io.StringIO(html), attrs={"id": "constituents"})[0]
    df = table.rename(columns={
        "Symbol": "symbol", "Security": "name",
        "GICS Sector": "sector", "GICS Sub-Industry": "industry",
    })[COLUMNS]
    # Yahoo uses '-' for share classes (BRK.B -> BRK-B).
    df["symbol"] = df["symbol"].str.strip().str.replace(".", "-", regex=False)
    return df.sort_values("symbol").reset_index(drop=True)


def load_universe(force_refresh: bool = False) -> pd.DataFrame:
    if config.DATA_PROVIDER == "demo":
        return sample_universe()
    path = _cache_path()
    fresh = path.exists() and (time.time() - path.stat().st_mtime) < config.UNIVERSE_MAX_AGE_DAYS * 86400
    if fresh and not force_refresh:
        return pd.read_csv(path)
    try:
        df = fetch_from_wikipedia()
        df.to_csv(path, index=False)
        return df
    except Exception as exc:  # network down, layout changed, ...
        print(f"[universe] could not refresh S&P 500 list: {exc}")
        if path.exists():
            return pd.read_csv(path)
        print("[universe] falling back to the built-in sample list")
        return sample_universe()
