"""One-time Robinhood login, run in a terminal on the server:

    cd /path/to/Stocks_Analyzer
    .venv/bin/python -m app.rh_login            # log in (approve on your phone)
    .venv/bin/python -m app.rh_login --status   # show whether a session is saved
    .venv/bin/python -m app.rh_login --logout   # delete the saved session

Your password is typed here, sent only to Robinhood, and never stored. The
session token is saved to data/secrets/robinhood.json (mode 600). The web app
reads it with GET-only calls and has no code that can place orders.

Uses the unofficial robin_stocks library for the login and device-verification
handshake only.
"""
from __future__ import annotations

import argparse
import getpass
import json
import os
import pickle
import sys
import tempfile
import time

from . import auth


def session_file():
    return auth.secrets_dir() / "robinhood.json"


def write_session(data: dict) -> None:
    path = session_file()
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp, path)


def login(hours: float) -> int:
    try:
        import robin_stocks.robinhood as rh
    except ImportError:
        print("robin_stocks is not installed. Start the app once (Start.sh installs it), "
              "or run: .venv/bin/pip install -r requirements.txt")
        return 1

    print("Robinhood login. Your password is not stored; only the session token is.")
    username = input("Robinhood email/username: ").strip()
    password = getpass.getpass("Robinhood password: ")
    print("\nAfter submitting, approve the login in the Robinhood app on your phone "
          "(or type the SMS/email code if asked). You have about 2 minutes.\n")

    # robin_stocks only returns the token when it also pickles the session, so let it
    # write to a throwaway directory, copy what we need to JSON, then delete the pickle.
    with tempfile.TemporaryDirectory() as tmp:
        try:
            resp = rh.login(username, password, expiresIn=int(hours * 3600),
                            store_session=True, pickle_path=tmp)
        finally:
            password = None  # noqa: F841 (drop the reference promptly)
        pkl = os.path.join(tmp, "robinhood.pickle")
        device_token = None
        if os.path.exists(pkl):
            with open(pkl, "rb") as f:  # we just wrote this file ourselves
                device_token = pickle.load(f).get("device_token")

    if not resp or "access_token" not in resp:
        print("\nLogin failed (wrong password, approval timed out, or Robinhood changed its login). "
              "Nothing was saved.")
        return 1

    expires_in = int(resp.get("expires_in") or hours * 3600)
    write_session({
        "token_type": resp.get("token_type", "Bearer"),
        "access_token": resp["access_token"],
        "refresh_token": resp.get("refresh_token"),
        "device_token": device_token,
        "created_at": int(time.time()),
        "expires_at": int(time.time()) + expires_in,
        # Key names only (no values), to learn what Robinhood returns, e.g. whether
        # a read-only secondary token is offered.
        "response_keys": sorted(resp.keys()),
    })
    print(f"\nLogged in. Session saved to {session_file()} (expires in about {expires_in / 3600:.1f} h).")
    print(f"Robinhood returned these fields: {', '.join(sorted(resp.keys()))}")
    print("Open the app's Robinhood tab; no restart needed.")
    return 0


def status() -> int:
    path = session_file()
    if not path.exists():
        print("No Robinhood session saved.")
        return 1
    data = json.loads(path.read_text())
    left = data.get("expires_at", 0) - time.time()
    print(f"Session file: {path}")
    print(f"Expires in: {left / 3600:.1f} h" if left > 0 else "Expired; run app.rh_login again.")
    return 0


def logout() -> int:
    path = session_file()
    if path.exists():
        path.unlink()
        print("Deleted the saved Robinhood session. To also end it on Robinhood's side, "
              "review devices in the Robinhood app (Security and privacy -> Devices).")
    else:
        print("No Robinhood session saved.")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Log the Stocks Analyzer into Robinhood (read-only use).")
    ap.add_argument("--status", action="store_true", help="show saved session state")
    ap.add_argument("--logout", action="store_true", help="delete the saved session")
    ap.add_argument("--hours", type=float, default=24,
                    help="session length to request (default 24; Robinhood may cap it)")
    args = ap.parse_args(argv)
    if args.status:
        return status()
    if args.logout:
        return logout()
    return login(args.hours)


if __name__ == "__main__":
    sys.exit(main())
