"""Robinhood client tests against a fake HTTP session (no network)."""
import json
import re
import stat
import time
from pathlib import Path

import pytest

from app import robinhood

API = robinhood.API


class FakeResp:
    def __init__(self, status, data):
        self.status_code, self._data = status, data
        self.ok = status < 400

    def json(self):
        return self._data

    def raise_for_status(self):
        if not self.ok:
            raise RuntimeError(self.status_code)


class FakeHTTP:
    """Routes GETs by URL prefix; records every call so tests can check methods."""

    def __init__(self, routes, refresh_ok=False):
        self.routes, self.refresh_ok, self.calls, self.headers = routes, refresh_ok, [], {}

    def get(self, url, params=None, headers=None, timeout=None):
        self.calls.append(("GET", url, params))
        if headers["Authorization"] != "Bearer good":
            return FakeResp(401, {})
        for prefix, data in self.routes.items():
            if url.startswith(prefix):
                return FakeResp(200, data(params) if callable(data) else data)
        return FakeResp(404, {})

    def post(self, url, data=None, timeout=None):
        self.calls.append(("POST", url, data))
        if self.refresh_ok and data.get("grant_type") == "refresh_token":
            return FakeResp(200, {"access_token": "good", "refresh_token": "r2", "expires_in": 86400})
        return FakeResp(400, {})


def make_client(tmp_path, routes, token="good", expires_in=3600, **kw):
    path = tmp_path / "robinhood.json"
    path.write_text(json.dumps({"token_type": "Bearer", "access_token": token, "refresh_token": "r1",
                                "created_at": int(time.time()), "expires_at": int(time.time()) + expires_in}))
    return robinhood.Client(session_path=path, http=FakeHTTP(routes, **kw))


OPT_URL = f"{API}/options/instruments/abc/"


def routes():
    return {
        f"{API}/options/positions/": {"results": [{
            "option": OPT_URL, "quantity": "2.0000", "type": "short", "chain_symbol": "SPY",
            "average_price": "-150.0000", "trade_value_multiplier": "100.0000"}], "next": None},
        OPT_URL: {"type": "put", "strike_price": "590.0000", "expiration_date": "2099-01-15", "url": OPT_URL},
        f"{API}/marketdata/options/": {"results": [{
            "instrument": OPT_URL, "adjusted_mark_price": "1.0000", "implied_volatility": "0.21",
            "delta": "-0.30", "theta": "-0.05", "gamma": "0.01", "vega": "0.10"}]},
        f"{API}/positions/": {"results": [{"instrument": f"{API}/instruments/aapl/", "quantity": "3",
                                           "average_buy_price": "100"}], "next": None},
        f"{API}/instruments/aapl/": {"symbol": "AAPL", "simple_name": "Apple"},
        f"{API}/quotes/": {"results": [{"symbol": "AAPL", "last_trade_price": "110",
                                        "adjusted_previous_close": "100"}]},
    }


def test_option_positions_short_put_pl(tmp_path):
    c = make_client(tmp_path, routes())
    [p] = c.option_positions()
    # sold at 1.50, now 1.00, 2 contracts short -> +$100
    assert p["side"] == "short" and p["avg_price"] == 1.5 and p["mark"] == 1.0
    assert p["pl"] == pytest.approx(100.0) and p["delta"] == -0.30


def test_stock_positions(tmp_path):
    c = make_client(tmp_path, routes())
    [s] = c.stock_positions()
    assert s["symbol"] == "AAPL" and s["value"] == 330 and s["pl"] == 30
    assert s["chg_1d"] == pytest.approx(0.10)


def test_rejected_session_reports_not_connected(tmp_path):
    c = make_client(tmp_path, routes(), token="revoked")
    with pytest.raises(robinhood.NotConnected):
        c.stock_positions()
    assert c.status()["connected"] is False and c.status()["reason"] == "error"


def test_refresh_token_renews_expiring_session(tmp_path):
    c = make_client(tmp_path, routes(), token="old", expires_in=60, refresh_ok=True)
    assert c.stock_positions()[0]["symbol"] == "AAPL"
    saved = json.loads(c.path.read_text())
    assert saved["access_token"] == "good" and saved["refresh_token"] == "r2"
    assert stat.S_IMODE(c.path.stat().st_mode) == 0o600


def test_not_logged_in(tmp_path):
    c = robinhood.Client(session_path=tmp_path / "missing.json", http=FakeHTTP({}))
    assert c.status() == {"connected": False, "reason": "not_logged_in"}
    with pytest.raises(robinhood.NotConnected):
        c.option_positions()


def test_chain_limits_strikes_and_expected_move(tmp_path):
    strikes = [580, 585, 590, 595, 600]
    insts = [{"url": f"{API}/options/instruments/{t}{k}/", "strike_price": str(k), "type": t}
             for k in strikes for t in ("call", "put")]

    def md(params):
        urls = params["instruments"].split(",")
        return {"results": [{"instrument": u, "adjusted_mark_price": "3.0"} for u in urls]}

    r = {f"{API}/instruments/": {"results": [{"tradable_chain_id": "chain1"}]},
         f"{API}/options/chains/chain1/": {"expiration_dates": ["2099-01-15"]},
         f"{API}/options/instruments/": {"results": insts, "next": None},
         f"{API}/marketdata/options/": md,
         f"{API}/quotes/": {"results": [{"symbol": "SPY", "last_trade_price": "591"}]}}
    c = make_client(tmp_path, r)
    chain = c.chain("spy", "2099-01-15", strikes_each_side=2)  # min width is 2 each side
    assert [row["strike"] for row in chain["rows"]] == [580, 585, 590, 595, 600]
    chain = c.chain("SPY", "2099-01-15", strikes_each_side=2)
    assert chain["expected_move"]["strike"] == 590 and chain["expected_move"]["dollars"] == 6.0
    with pytest.raises(ValueError):
        c.chain("SPY", "2000-01-01")
    with pytest.raises(ValueError):
        c.chain("bad sym!", "2099-01-15")


def test_client_only_gets_except_token_refresh(tmp_path):
    c = make_client(tmp_path, routes(), expires_in=60)  # forces a (failing) refresh attempt
    c.stock_positions()
    c.option_positions()
    posts = [call for call in c.http.calls if call[0] == "POST"]
    assert posts and all(url == f"{API}/oauth2/token/" and data["grant_type"] == "refresh_token"
                         for _, url, data in posts)


def test_no_trading_or_transfer_code_anywhere():
    """Guard rail: the app must never contain order placement or money movement."""
    banned = re.compile(r"order_(?:buy|sell|option|crypto|stock|trailing|stop|limit|market)|\.order\(|"
                        r"/orders/|cancel_|withdraw|deposit|ach_relationships|banktransfers"
                        r"|(?:http|session|requests|rh)\.(?:post|put|patch|delete)\(|request_post|request_delete", re.I)
    app_dir = Path(__file__).resolve().parent.parent / "app"
    allowed = {("robinhood.py", 'r = self.http.post(f"{API}/oauth2/token/", data=payload, timeout=15)'),
               ("rh_login.py", "res = SESSION.post(url, data=payload, headers=headers or None, timeout=20)"),
               # Reading order HISTORY with GET (the client has no way to send anything else here)
               ("robinhood.py", 'raw = self._get_all(f"{API}/options/orders/", params)')}
    hits = []
    for f in app_dir.glob("*.py"):
        if f.name == "main.py":  # FastAPI route decorators (@app.post/put/delete) are our own API
            continue
        for line in f.read_text().splitlines():
            if banned.search(line) and (f.name, line.strip()) not in allowed:
                hits.append(f"{f.name}: {line.strip()}")
    assert not hits, hits


def test_rh_login_session_file_is_private(tmp_path, monkeypatch):
    from app import config, rh_login
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    rh_login.write_session({"access_token": "x", "expires_at": time.time() + 100})
    p = rh_login.session_file()
    assert stat.S_IMODE(p.stat().st_mode) == 0o600
    assert stat.S_IMODE(p.parent.stat().st_mode) == 0o700
    assert rh_login.status() == 0
    assert rh_login.logout() == 0 and not p.exists()


# ---- login handshake (no network) -------------------------------------------------

class Script:
    """Fake Robinhood login endpoint that replays scripted responses."""

    def __init__(self, *responses):
        self.responses, self.calls = list(responses), []

    def __call__(self, url, payload, headers=None):
        self.calls.append((url, dict(payload), dict(headers or {})))
        return self.responses.pop(0)


def run_handshake(script, answers=(), verified=None):
    from app import rh_login
    answers = list(answers)
    verify = (lambda dev, wf: verified.append(wf)) if verified is not None else (lambda dev, wf: None)
    return rh_login.handshake("user", "pw", 24, script, lambda prompt: answers.pop(0), verify,
                              "dev-1", log=lambda *a: None)


def test_login_device_approval_then_token():
    verified = []
    s = Script((403, {"verification_workflow": {"id": "wf1", "workflow_status": "internal_pending"}}),
               (200, {"access_token": "tok", "refresh_token": "r", "expires_in": 86400}))
    assert run_handshake(s, verified=verified)["access_token"] == "tok"
    assert verified == ["wf1"] and len(s.calls) == 2


def test_login_authenticator_code():
    s = Script((400, {"mfa_required": True, "mfa_type": "app"}),
               (400, {"detail": "Please enter a valid code."}),
               (200, {"access_token": "tok"}))
    assert run_handshake(s, answers=["111111", "222222"])["access_token"] == "tok"
    assert s.calls[1][1]["mfa_code"] == "111111" and s.calls[2][1]["mfa_code"] == "222222"


def test_login_old_style_challenge_sets_header():
    s = Script((400, {"challenge": {"id": "ch1", "type": "sms"}}),
               (200, {"status": "validated"}),
               (200, {"access_token": "tok"}))
    assert run_handshake(s, answers=["123456"])["access_token"] == "tok"
    assert s.calls[1][0].endswith("/challenge/ch1/respond/") and s.calls[1][1] == {"response": "123456"}
    assert s.calls[2][2]["X-ROBINHOOD-CHALLENGE-RESPONSE-ID"] == "ch1"


def test_login_bad_credentials_shows_message_without_crashing():
    from app import rh_login
    s = Script((400, {"detail": "Unable to log in with provided credentials."}))
    with pytest.raises(rh_login.LoginError) as e:
        run_handshake(s)
    assert "Unable to log in with provided credentials." in str(e.value)


def test_login_unexpected_response_lists_field_names_only():
    from app import rh_login
    s = Script((200, {"some_new_step": {"secret": "zzz"}, "token_hint": "abc"}))
    with pytest.raises(rh_login.LoginError) as e:
        run_handshake(s)
    assert "some_new_step" in str(e.value) and "zzz" not in str(e.value) and "abc" not in str(e.value)


def test_login_rate_limited():
    from app import rh_login
    with pytest.raises(rh_login.LoginError, match="too many"):
        run_handshake(Script((429, {"detail": "Request was throttled."})))


def test_partially_filled_cancelled_orders_are_kept(tmp_path):
    r = routes()
    r[f"{API}/options/orders/"] = {"results": [
        {"id": "a", "state": "cancelled", "chain_symbol": "SPY", "processed_quantity": "2", "quantity": "5",
         "price": "1.00", "updated_at": "2026-11-20T15:00:00Z",
         "legs": [{"option": OPT_URL, "side": "sell", "position_effect": "open",
                   "executions": [{"price": "1.00", "quantity": "2", "timestamp": "2026-11-20T15:00:00Z"}]}]},
        {"id": "b", "state": "cancelled", "chain_symbol": "SPY", "processed_quantity": "0", "quantity": "1",
         "legs": [{"option": OPT_URL, "side": "buy", "position_effect": "open", "executions": []}]}], "next": None}
    c = make_client(tmp_path, r)
    fills = c.option_order_history()
    assert [(f["order_id"], f["qty"]) for f in fills] == [("a", 2.0)]
