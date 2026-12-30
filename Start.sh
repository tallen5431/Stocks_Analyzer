#!/usr/bin/env bash
# Launcher for HTTP Server Manager (and for running by hand).
# The manager passes PORT/HOST from config.json; these are only fallbacks.
set -euo pipefail
APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$APP_DIR"

VENV_PY="$APP_DIR/.venv/bin/python"
if [[ ! -x "$VENV_PY" ]]; then
  SYS_PY="$(command -v python3 || true)"
  [[ -n "$SYS_PY" ]] || { echo "[ERROR] python3 not found"; exit 1; }
  echo "[SETUP] Creating virtualenv at .venv..."
  "$SYS_PY" -m venv "$APP_DIR/.venv"
fi

# Reinstall only when requirements.txt changed (e.g. after a git update).
REQ_STAMP="$APP_DIR/.venv/.requirements-installed"
if [[ ! -f "$REQ_STAMP" || requirements.txt -nt "$REQ_STAMP" || requirements.lock -nt "$REQ_STAMP" ]]; then
  echo "[SETUP] Installing pinned requirements..."
  "$VENV_PY" -m pip install --upgrade pip >/dev/null
  # Exact tested versions of everything; fall back to the direct pins if the lock can't install here.
  if ! "$VENV_PY" -m pip install -r requirements.lock; then
    echo "[SETUP] requirements.lock failed to install; falling back to requirements.txt"
    "$VENV_PY" -m pip install -r requirements.txt
  fi
  touch "$REQ_STAMP"
fi

export HOST="${HOST:-0.0.0.0}"
export PORT="${PORT:-8060}"

echo "[RUN] Stocks Analyzer on http://$HOST:$PORT (provider=${STOCKS_DATA_PROVIDER:-yfinance})"
exec "$VENV_PY" -m uvicorn app.main:app --host "$HOST" --port "$PORT"
