"""Read-only Robinhood client used by the web app.

Safety design:
- This module can only send GET requests to api.robinhood.com. The single
  exception is the OAuth token-refresh call in `_refresh`, which renews the
  session without your password.
- It contains no order, cancel or transfer code, and tests fail if any is added
  anywhere in app/.
- The session token is read from data/secrets/robinhood.json, written by
  `python -m app.rh_login` in a terminal. It is never sent to the browser.

Responses are cached briefly to keep request volume low on an unofficial API.
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from datetime import date, datetime

import requests

from . import auth

API = "https://api.robinhood.com"
CLIENT_ID = "c82SH0WZOsabOXGP2sxqcj34FxkvfnWRZBKlBjFS"  # Robinhood web client id (as used by robin_stocks)
SYMBOL_RE = re.compile(r"^[A-Z][A-Z0-9.\-]{0,9}$")
QUOTE_TTL, CHAIN_TTL, POSITIONS_TTL, INSTRUMENTS_TTL = 30, 60, 60, 6 * 3600
RENEW_BEFORE = 24 * 3600     # start trying to renew the session a day before it expires...
RENEW_RETRY = 3600           # ...at most once an hour
WARN_BEFORE_HOURS = 48       # warn in the UI from two days out


class NotConnected(Exception):
    """No usable session: not logged in, expired, or rejected by Robinhood."""


class Client:
    def __init__(self, session_path=None, http=None):
        self._path = session_path
        self.http = http or requests.Session()
        self.http.headers.update({"Accept": "application/json", "User-Agent": "stocks-analyzer"})
        self._cache: dict[str, tuple[float, object]] = {}
        self._instruments: dict[str, dict] = {}  # url -> instrument, never changes
        self._lock = threading.Lock()
        self.last_error: str | None = None
        self._error_mtime: float | None = None  # session-file mtime when the error happened
        self.last_refresh: dict | None = None    # {"at", "ok", "detail"} of the latest renewal attempt

    # ---- session ---------------------------------------------------------------
    @property
    def path(self):
        return self._path or (auth.secrets_dir() / "robinhood.json")

    def _session(self) -> dict | None:
        try:
            return json.loads(self.path.read_text())
        except (FileNotFoundError, json.JSONDecodeError):
            return None

    def _clear_stale_error(self):
        """A fresh login (new session file) clears a previous rejection."""
        try:
            if self.last_error and self.path.stat().st_mtime != self._error_mtime:
                self.last_error = None
        except FileNotFoundError:
            pass

    def status(self) -> dict:
        self._clear_stale_error()
        s = self._session()
        if not s:
            return {"connected": False, "reason": "not_logged_in"}
        left = s.get("expires_at", 0) - time.time()
        lr = self.last_refresh
        return {"connected": left > 0 and not self.last_error,
                "reason": "expired" if left <= 0 else ("error" if self.last_error else None),
                "expires_at": s.get("expires_at"), "expires_in_hours": round(left / 3600, 1),
                "expiring_soon": 0 < left < WARN_BEFORE_HOURS * 3600,
                "renewal_failed": bool(lr and not lr["ok"]),
                "last_renewal": lr, "error": self.last_error}

    def _may_retry_refresh(self) -> bool:
        lr = self.last_refresh
        return not lr or lr["ok"] or time.time() - lr["at"] > RENEW_RETRY

    def _refresh(self, s: dict) -> dict | None:
        """Best effort: renew the token with the refresh token. Returns new session or None."""
        result = self._refresh_inner(s)
        self.last_refresh = {"at": time.time(), "ok": result is not None,
                             "detail": "renewed" if result else "Robinhood did not renew the session"}
        return result

    def _refresh_inner(self, s: dict) -> dict | None:
        if not s.get("refresh_token"):
            return None
        payload = {"grant_type": "refresh_token", "refresh_token": s["refresh_token"],
                   "scope": "internal", "client_id": CLIENT_ID,
                   "expires_in": max(int(s.get("expires_at", 0) - s.get("created_at", 0)), 3600)}
        if s.get("device_token"):
            payload["device_token"] = s["device_token"]
        try:
            r = self.http.post(f"{API}/oauth2/token/", data=payload, timeout=15)
            data = r.json() if r.ok else {}
        except (requests.RequestException, ValueError):
            return None
        if "access_token" not in data:
            return None
        s = {**s, "access_token": data["access_token"],
             "refresh_token": data.get("refresh_token", s["refresh_token"]),
             "token_type": data.get("token_type", s.get("token_type", "Bearer")),
             "created_at": int(time.time()),
             "expires_at": int(time.time()) + int(data.get("expires_in", 86400))}
        tmp = self.path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(s, f, indent=2)
        os.replace(tmp, self.path)
        print("[robinhood] session renewed with refresh token")
        return s

    def _get(self, url: str, params: dict | None = None, _retry: bool = True):
        s = self._session()
        if not s:
            raise NotConnected("Not logged in. Run: .venv/bin/python -m app.rh_login")
        if s.get("expires_at", 0) - time.time() < RENEW_BEFORE and self._may_retry_refresh():
            s = self._refresh(s) or s
        if not url.startswith(API + "/"):
            raise ValueError("refusing non-Robinhood URL")
        headers = {"Authorization": f"{s.get('token_type', 'Bearer')} {s['access_token']}"}
        r = self.http.get(url, params=params, headers=headers, timeout=15)
        if r.status_code == 401:
            if _retry and self._refresh(s):
                return self._get(url, params, _retry=False)
            self.last_error = "Robinhood rejected the session (expired or revoked). Run app.rh_login again."
            self._error_mtime = self.path.stat().st_mtime
            raise NotConnected(self.last_error)
        if r.status_code == 429:
            raise RuntimeError("Robinhood rate limit hit; try again in a minute")
        r.raise_for_status()
        self.last_error = None
        return r.json()

    def _get_all(self, url, params=None) -> list:
        data = self._get(url, params)
        out = list(data.get("results", []))
        pages = 0
        while data.get("next") and pages < 50:
            data = self._get(data["next"])
            out.extend(data.get("results", []))
            pages += 1
        return out

    def _cached(self, key: str, ttl: int, fn):
        with self._lock:
            hit = self._cache.get(key)
            if hit and time.time() - hit[0] < ttl:
                return hit[1]
        val = fn()
        with self._lock:
            self._cache[key] = (time.time(), val)
        return val

    def _instrument(self, url: str) -> dict:
        if url not in self._instruments:
            self._instruments[url] = self._get(url)
        return self._instruments[url]

    # ---- read-only data ----------------------------------------------------------
    def spot(self, symbol: str) -> float | None:
        q = self.quotes([symbol]).get(symbol, {})
        return _f(q.get("last_extended_hours_trade_price")) or _f(q.get("last_trade_price"))

    def quotes(self, symbols: list[str]) -> dict[str, dict]:
        symbols = sorted({s for s in symbols if SYMBOL_RE.match(s)})
        if not symbols:
            return {}
        def fetch():
            out = {}
            for i in range(0, len(symbols), 50):
                data = self._get(f"{API}/quotes/", {"symbols": ",".join(symbols[i:i + 50])})
                for q in data.get("results", []):
                    if q:
                        out[q["symbol"]] = q
            return out
        return self._cached("quotes:" + ",".join(symbols), QUOTE_TTL, fetch)

    def _option_marketdata(self, instrument_urls: list[str]) -> dict[str, dict]:
        out = {}
        for i in range(0, len(instrument_urls), 25):
            batch = instrument_urls[i:i + 25]
            data = self._get(f"{API}/marketdata/options/", {"instruments": ",".join(batch)})
            for m in data.get("results", []):
                if m:
                    out[m.get("instrument")] = m
        return out

    def stock_positions(self) -> list[dict]:
        def fetch():
            rows = []
            for p in self._get_all(f"{API}/positions/", {"nonzero": "true"}):
                qty = float(p.get("quantity") or 0)
                if qty <= 0:
                    continue
                inst = self._instrument(p["instrument"])
                rows.append({"symbol": inst.get("symbol"), "name": inst.get("simple_name") or inst.get("name"),
                             "shares": qty, "avg_cost": float(p.get("average_buy_price") or 0)})
            q = self.quotes([r["symbol"] for r in rows])
            for r in rows:
                quote = q.get(r["symbol"], {})
                last = _f(quote.get("last_extended_hours_trade_price")) or _f(quote.get("last_trade_price"))
                prev = _f(quote.get("adjusted_previous_close")) or _f(quote.get("previous_close"))
                r["price"] = last
                r["chg_1d"] = (last / prev - 1) if last and prev else None
                r["value"] = last * r["shares"] if last else None
                r["pl"] = (last - r["avg_cost"]) * r["shares"] if last else None
            return rows
        return self._cached("stock_positions", POSITIONS_TTL, fetch)

    def option_positions(self) -> list[dict]:
        def fetch():
            pos = [p for p in self._get_all(f"{API}/options/positions/", {"nonzero": "True"})
                   if float(p.get("quantity") or 0) > 0]
            md = self._option_marketdata([p["option"] for p in pos])
            rows = []
            for p in pos:
                inst = self._instrument(p["option"])
                m = md.get(p["option"], {})
                qty = float(p["quantity"])
                side = p.get("type", "long")              # long / short
                mult = float(p.get("trade_value_multiplier") or 100)
                # Robinhood stores the per-contract price (premium x 100); shorts may be negative.
                avg = abs(float(p.get("average_price") or 0)) / mult
                mark = _f(m.get("adjusted_mark_price")) or _f(m.get("mark_price"))
                sign = 1 if side == "long" else -1
                pl = (mark - avg) * qty * mult * sign if mark is not None else None
                rows.append({
                    "underlying": p.get("chain_symbol"), "type": inst.get("type"),
                    "strike": _f(inst.get("strike_price")), "expiry": inst.get("expiration_date"),
                    "dte": _dte(inst.get("expiration_date")), "side": side, "qty": qty,
                    "avg_price": avg, "mark": mark, "pl": pl,
                    "pl_pct": (pl / (avg * qty * mult)) if pl is not None and avg else None,
                    **_greeks(m),
                })
            spots = self.quotes([r["underlying"] for r in rows if r["underlying"]])
            for r in rows:
                q = spots.get(r["underlying"], {})
                r["underlying_price"] = _f(q.get("last_extended_hours_trade_price")) or _f(q.get("last_trade_price"))
                r.update(position_flags(r))
            return sorted(rows, key=lambda r: (r["expiry"] or "", r["underlying"] or ""))
        return self._cached("option_positions", POSITIONS_TTL, fetch)

    def option_order_history(self, since: str | None = None) -> list[dict]:
        """Filled option orders, flattened to one row per leg fill (read-only GET).
        since: ISO date; only orders updated on/after it."""
        def fetch():
            params = {"updated_at[gte]": since} if since else None
            raw = self._get_all(f"{API}/options/orders/", params)
            out = []
            for o in raw:
                # Keep anything that actually traded, including a partial fill that was
                # then cancelled (state "cancelled" but processed_quantity > 0).
                legs_filled = any(leg.get("executions") for leg in o.get("legs", []))
                if o.get("state") != "filled" and not legs_filled and not (_f(o.get("processed_quantity")) or 0) > 0:
                    continue
                for leg in o.get("legs", []):
                    inst = self._instrument(leg["option"])
                    execs = leg.get("executions") or [{
                        "price": o.get("price"),
                        "quantity": o.get("processed_quantity") if o.get("state") != "filled"
                        else (o.get("processed_quantity") or o.get("quantity")),
                        "timestamp": o.get("updated_at")}]
                    for ex in execs:
                        out.append({
                            "order_id": o.get("id"), "symbol": o.get("chain_symbol"),
                            "instrument": leg["option"], "type": inst.get("type"),
                            "strike": _f(inst.get("strike_price")), "expiry": inst.get("expiration_date"),
                            "side": leg.get("side"), "effect": leg.get("position_effect"),
                            "qty": _f(ex.get("quantity")) or 0.0, "price": _f(ex.get("price")) or 0.0,
                            "time": ex.get("timestamp") or o.get("updated_at"),
                            "strategy": o.get("opening_strategy") or o.get("closing_strategy"),
                        })
            return out
        return self._cached(f"orders:{since}", 300, fetch)

    def expirations(self, symbol: str) -> dict:
        symbol = _check_symbol(symbol)
        def fetch():
            inst = self._get(f"{API}/instruments/", {"symbol": symbol}).get("results", [])
            chain_id = inst[0].get("tradable_chain_id") if inst else None
            if not chain_id:
                raise ValueError(f"{symbol} has no listed options on Robinhood")
            chain = self._get(f"{API}/options/chains/{chain_id}/")
            return {"chain_id": chain_id, "expirations": sorted(chain.get("expiration_dates", []))}
        return self._cached(f"exp:{symbol}", 3600, fetch)

    def chain(self, symbol: str, expiration: str, strikes_each_side: int = 10,
              pick: list[float] | None = None) -> dict:
        """Calls and puts for one expiry, limited to strikes near the current price,
        or (with `pick`) to the strikes nearest each given price."""
        symbol = _check_symbol(symbol)
        meta = self.expirations(symbol)
        if expiration not in meta["expirations"]:
            raise ValueError("Unknown expiration for this symbol")
        strikes_each_side = max(2, min(int(strikes_each_side), 30))

        def fetch():
            quote = self.quotes([symbol]).get(symbol, {})
            spot = _f(quote.get("last_extended_hours_trade_price")) or _f(quote.get("last_trade_price"))
            # The contract list for an expiry barely changes intraday: cache it for
            # hours so repeated snapshots only fetch quotes (one request per ~25 strikes).
            insts = self._cached(f"insts:{symbol}:{expiration}", INSTRUMENTS_TTL, lambda: self._get_all(
                f"{API}/options/instruments/",
                {"chain_id": meta["chain_id"], "expiration_dates": expiration, "state": "active"}))
            strikes = sorted({_f(i["strike_price"]) for i in insts})
            if pick and strikes:
                keep = {min(strikes, key=lambda k: abs(k - p)) for p in pick}
            elif spot:
                nearest = min(range(len(strikes)), key=lambda k: abs(strikes[k] - spot)) if strikes else 0
                keep = set(strikes[max(0, nearest - strikes_each_side): nearest + strikes_each_side + 1])
            else:
                keep = set(strikes)
            insts = [i for i in insts if _f(i["strike_price"]) in keep]
            md = self._option_marketdata([i["url"] for i in insts])
            rows: dict[float, dict] = {}
            for i in insts:
                k = _f(i["strike_price"])
                m = md.get(i["url"], {})
                rows.setdefault(k, {"strike": k})[i["type"]] = {
                    "bid": _f(m.get("bid_price")), "ask": _f(m.get("ask_price")),
                    "mark": _f(m.get("adjusted_mark_price")) or _f(m.get("mark_price")),
                    "volume": _f(m.get("volume")), "open_interest": _f(m.get("open_interest")),
                    "break_even": _f(m.get("break_even_price")),
                    "chance_long": _f(m.get("chance_of_profit_long")),
                    "chance_short": _f(m.get("chance_of_profit_short")),
                    **_greeks(m),
                }
            table = [rows[k] for k in sorted(rows)]
            return {"symbol": symbol, "expiration": expiration, "dte": _dte(expiration),
                    "spot": spot, "expected_move": expected_move(table, spot), "rows": table}
        key = f"chain:{symbol}:{expiration}:{strikes_each_side}:{','.join(f'{p:.2f}' for p in pick or [])}"
        return self._cached(key, CHAIN_TTL, fetch)


def position_flags(p: dict) -> dict:
    """Distance to strike and plain-language flags for one option position."""
    spot, k = p.get("underlying_price"), p.get("strike")
    out = {"distance_pct": None, "itm": None, "flags": []}
    if spot and k:
        out["distance_pct"] = (k - spot) / spot           # + = strike above the price
        out["itm"] = spot > k if p.get("type") == "call" else spot < k
    flags = out["flags"]
    plp = p.get("pl_pct")
    if p.get("dte") is not None and p["dte"] <= 0:
        flags.append("expires today")
    if p.get("side") == "short":
        if out["itm"]:
            flags.append("short strike breached")
        elif out["distance_pct"] is not None and abs(out["distance_pct"]) < 0.003:
            flags.append("price within 0.3% of short strike")
        if plp is not None and plp >= 0.5:
            flags.append(f"{plp:.0%} of max profit: consider taking it")
    else:
        if plp is not None and plp <= -0.5:
            flags.append(f"down {abs(plp):.0%}")
        if plp is not None and plp >= 1.0:
            flags.append(f"up {plp:.0%}")
    return out


# ---- helpers ---------------------------------------------------------------------

def _f(x):
    try:
        return None if x in (None, "") else float(x)
    except (TypeError, ValueError):
        return None


def _dte(expiry: str | None):
    # Expiry dates are US market dates: count days in New York time, not the server's.
    from zoneinfo import ZoneInfo
    today = datetime.now(ZoneInfo("America/New_York")).date()
    return (date.fromisoformat(expiry) - today).days if expiry else None


def _greeks(m: dict) -> dict:
    return {k: _f(m.get(k)) for k in ("implied_volatility", "delta", "gamma", "theta", "vega")}


def _check_symbol(symbol: str) -> str:
    symbol = symbol.strip().upper()
    if not SYMBOL_RE.match(symbol):
        raise ValueError("Invalid symbol")
    return symbol


def expected_move(rows: list[dict], spot: float | None) -> dict | None:
    """Market-implied move by expiry ~= at-the-money straddle price (call mark + put mark)."""
    if not spot or not rows:
        return None
    atm = min(rows, key=lambda r: abs(r["strike"] - spot))
    call, put = atm.get("call", {}).get("mark"), atm.get("put", {}).get("mark")
    if call is None or put is None:
        return None
    move = call + put
    return {"strike": atm["strike"], "dollars": round(move, 2), "pct": round(move / spot, 4),
            "low": round(spot - move, 2), "high": round(spot + move, 2)}


client = Client()
