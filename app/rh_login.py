"""One-time Robinhood login, run in a terminal on the server:

    cd /path/to/Stocks_Analyzer
    .venv/bin/python -m app.rh_login            # log in (approve on your phone)
    .venv/bin/python -m app.rh_login --status   # show whether a session is saved
    .venv/bin/python -m app.rh_login --logout   # delete the saved session

Your password is typed here, sent only to Robinhood, and never stored. The
session token is saved to data/secrets/robinhood.json (mode 600). The web app
reads it with GET-only calls and has no code that can place orders.

The handshake is done here step by step, so every response Robinhood can give is
handled: a token, device approval (push/SMS/email via robin_stocks' verification
helper), an authenticator-app/SMS code (`mfa_required`), an older-style
`challenge`, or an error message, which is printed instead of crashing.
"""
from __future__ import annotations

import argparse
import getpass
import json
import os
import sys
import time

from . import auth

LOGIN_URL = "https://api.robinhood.com/oauth2/token/"
CHALLENGE_URL = "https://api.robinhood.com/challenge/{}/respond/"
CLIENT_ID = "c82SH0WZOsabOXGP2sxqcj34FxkvfnWRZBKlBjFS"  # Robinhood web client id
MAX_STEPS = 8
MAX_CODE_TRIES = 3


class LoginError(Exception):
    pass


def session_file():
    return auth.secrets_dir() / "robinhood.json"


def write_session(data: dict) -> None:
    path = session_file()
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp, path)


def describe(status: int | None, data) -> str:
    """Safe summary of a response: status, Robinhood's message, key names. Never token values."""
    if not isinstance(data, dict):
        return f"HTTP {status}, unexpected response"
    msg = data.get("detail") or data.get("error_description") or data.get("error") or data.get("message")
    if isinstance(msg, (list, dict)):
        msg = json.dumps(msg)[:300]
    keys = ", ".join(sorted(data.keys())) or "none"
    return f"HTTP {status}: {msg or 'no message'} (fields: {keys})"


def handshake(username: str, password: str, hours: float, post, ask, verify_device,
              device_token: str, log=print) -> dict:
    """Runs the OAuth password login until Robinhood returns a token.

    post(url, payload, headers=None) -> (status, json)   ask(prompt) -> str
    verify_device(device_token, workflow_id)              raises LoginError on failure
    """
    payload = {
        "client_id": CLIENT_ID, "expires_in": int(hours * 3600), "grant_type": "password",
        "password": password, "scope": "internal", "username": username,
        "device_token": device_token, "try_passkeys": False, "token_request_path": "/login",
        "create_read_only_secondary_token": True,
    }
    headers: dict = {}
    code_tries = 0
    for _ in range(MAX_STEPS):
        status, data = post(LOGIN_URL, payload, headers)
        data = data if isinstance(data, dict) else {}

        if data.get("access_token"):
            return data

        if status == 429:
            raise LoginError("Robinhood says too many login attempts. Wait 15–30 minutes and try again.")

        if "verification_workflow" in data:
            log("Robinhood wants to verify this device. Check the Robinhood app for an approval "
                "prompt (or enter the SMS/email code when asked)...")
            verify_device(device_token, data["verification_workflow"]["id"])
            continue  # log in again now that the device is approved

        if data.get("mfa_required"):
            if code_tries >= MAX_CODE_TRIES:
                raise LoginError("Too many wrong codes.")
            kind = data.get("mfa_type") or "authenticator app or SMS"
            payload["mfa_code"] = ask(f"Enter the 6-digit 2FA code ({kind}): ").strip()
            code_tries += 1
            continue

        if "challenge" in data and isinstance(data["challenge"], dict):
            ch = data["challenge"]
            code = ask(f"Enter the {ch.get('type', 'verification')} code Robinhood sent you: ").strip()
            post(CHALLENGE_URL.format(ch["id"]), {"response": code}, headers)
            headers = {**headers, "X-ROBINHOOD-CHALLENGE-RESPONSE-ID": ch["id"]}
            continue

        # A wrong 2FA code comes back as an error while mfa_code is set: let them retry.
        if "mfa_code" in payload and code_tries < MAX_CODE_TRIES and status in (400, 401):
            log(f"Robinhood rejected the code: {describe(status, data)}")
            payload["mfa_code"] = ask("Enter the 6-digit 2FA code again: ").strip()
            code_tries += 1
            continue

        raise LoginError(f"Robinhood did not log you in. {describe(status, data)}")
    raise LoginError("Login did not finish after several steps; Robinhood may have changed its login flow.")


def _real_transport():
    """post / verify_device built on robin_stocks' HTTP session and device-approval helper."""
    from robin_stocks.robinhood import authentication as rh_auth
    from robin_stocks.robinhood.globals import SESSION

    def post(url, payload, headers=None):
        # Only the login and its verification-code endpoints may ever be POSTed to.
        if not (url == LOGIN_URL or (url.startswith("https://api.robinhood.com/challenge/")
                                     and url.endswith("/respond/"))):
            raise LoginError(f"refusing to POST to {url}")
        res = SESSION.post(url, data=payload, headers=headers or None, timeout=20)
        try:
            return res.status_code, res.json()
        except ValueError:
            return res.status_code, {"detail": f"non-JSON response ({res.text[:120]!r})"}

    def verify_device(device_token, workflow_id):
        try:
            rh_auth._validate_sherrif_id(device_token, workflow_id)
        except TimeoutError as exc:
            # robin_stocks raises this after polling, even when approval went through;
            # the next login attempt tells us for sure.
            print(f"(verification: {exc})")
        except Exception as exc:
            raise LoginError(f"Device verification failed: {exc}") from exc

    return post, verify_device, rh_auth.generate_device_token()


def login(hours: float) -> int:
    try:
        post, verify_device, device_token = _real_transport()
    except ImportError:
        print("robin_stocks is not installed. Start the app once (Start.sh installs it), "
              "or run: .venv/bin/pip install -r requirements.txt")
        return 1

    print("Robinhood login. Your password is not stored; only the session token is.")
    try:
        username = input("Robinhood email/username: ").strip()
        password = getpass.getpass("Robinhood password: ")
        print("\nIf asked, approve the login in the Robinhood app on your phone, or type the "
              "code you're sent. You have about 2 minutes.\n")
        resp = handshake(username, password, hours, post, input, verify_device, device_token)
    except LoginError as exc:
        print(f"\nLogin failed: {exc}\nNothing was saved.")
        return 1
    except (KeyboardInterrupt, EOFError):
        print("\nCancelled. Nothing was saved.")
        return 1
    finally:
        password = None  # noqa: F841

    expires_in = int(resp.get("expires_in") or hours * 3600)
    write_session({
        "token_type": resp.get("token_type") or "Bearer",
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
