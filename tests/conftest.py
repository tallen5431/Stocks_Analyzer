import os
import sys
from pathlib import Path

# Offline, isolated settings for every test (set before app modules import config).
os.environ["STOCKS_DATA_PROVIDER"] = "demo"
os.environ["STOCKS_APP_TOKEN"] = "test-token"
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
