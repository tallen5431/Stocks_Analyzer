"""Runtime settings, all from environment variables (the manager passes these)."""
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("STOCKS_DATA_DIR", BASE_DIR / "data"))

# "yfinance" (real data, default) or "demo" (synthetic, offline — for tests/dev).
DATA_PROVIDER = os.environ.get("STOCKS_DATA_PROVIDER", "yfinance").lower()

# How much daily history to keep per symbol. 2y covers 52-week stats + SMA200.
HISTORY_PERIOD = os.environ.get("STOCKS_HISTORY_PERIOD", "2y")

# Benchmark used for relative strength.
BENCHMARK = os.environ.get("STOCKS_BENCHMARK", "SPY")

# Re-download the S&P 500 constituent list when the cached copy is older than this.
UNIVERSE_MAX_AGE_DAYS = int(os.environ.get("STOCKS_UNIVERSE_MAX_AGE_DAYS", "7"))


def ensure_data_dir() -> Path:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    return DATA_DIR
