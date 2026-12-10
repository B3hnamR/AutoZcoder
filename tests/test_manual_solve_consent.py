"""host.consent(): OAuth approval over plain HTTP, no browser and no network.

The gateway API and the chat.z.ai/zcode.z.ai HTTP layer are both faked: these
tests exercise the flow logic (authorize form, code extraction, callback retry,
status polling), never a live service.
"""
import importlib
import json
import time
import types
import urllib.parse

import pytest

TOKEN = "chat-token-123"
CALLBACK = "https://zcode.z.ai/api/v1/oauth/cli/callback/zai"
VURL = ("https://chat.z.ai/auth/oauth/authorize?response_type=code"
        "&client_id=client_TEST&redirect_uri=" + urllib.parse.quote(CALLBACK, safe="")
        + "&state=state-1")


@pytest.fixture
def host(tmp_path, monkeypatch):
    """Import the host adapter with the environment the solver child receives."""
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setenv("SOLVE_DATA_DIR", str(data))
    monkeypatch.setenv("SOLVE_GENERATOR_DIR", str(tmp_path / "generator"))
    monkeypatch.setenv("SOLVE_GATEWAY_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("SOLVE_GATEWAY_TOKEN", "internal-test")
    monkeypatch.delenv("SOLVE_GATEWAY_CA", raising=False)
    import zcode_gateway.solve_app.host as host_module
    mod = importlib.reload(host_module)
    # only host's view of time changes: sleeps are instant, the clock is real
    monkeypatch.setattr(mod, "time", types.SimpleNamespace(sleep=lambda _s: None, time=time.time))
    return mod


class FakeGateway:
    """login/start|status|cancel with a queue of status answers."""

    def __init__(self, states, default="done"):
        self.states = list(states)
        self.default = default
        self.starts = 0

    def api(self, path, method="GET", body=None, timeout=60):
        if path.endswith("/login/status"):
            state = self.states.pop(0) if self.states else self.default
            out = {"state": state}
            if state == "awaiting_user":
                out["verification_url"] = VURL
            return out
        if path.endswith("/login/start"):
            self.starts += 1
            return {"state": "awaiting_user", "verification_url": VURL}
        if path.endswith("/login/cancel"):
            return {"state": "cancelled"}
        raise AssertionError(f"unexpected gateway path {path}")


class FakeHttp:
    """The chat.z.ai authorize POST and the zcode.z.ai callback GET."""

    def __init__(self, authorize=(200, {"redirect_url": CALLBACK + "?code=code-abc123&state=state-1"}),
                 callbacks=((200, b"ok"),)):
        self.authorize = authorize
        self.callbacks = list(callbacks)
        self.calls = []

    def __call__(self, method, url, headers=None, data=None, timeout=30):
        self.calls.append({"method": method, "url": url,
                           "headers": dict(headers or {}), "data": data})
        if method == "POST":
            status, payload = self.authorize
            body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
            return status, body
        status, body = self.callbacks.pop(0) if len(self.callbacks) > 1 else self.callbacks[0]
        return status, body


def _install(host, monkeypatch, gateway, http):
    monkeypatch.setattr(host, "api", gateway.api)
    monkeypatch.setattr(host, "_http", http)
    return gateway, http


def test_consent_success_over_http(host, monkeypatch):
    gateway, http = _install(host, monkeypatch, FakeGateway(
        ["idle", "idle", "awaiting_user", "registering", "done"]), FakeHttp())
    assert host.consent("user@example.com", TOKEN) is True
    assert gateway.starts == 1

    post = next(c for c in http.calls if c["method"] == "POST")
    assert post["url"] == "https://chat.z.ai/api/oauth/authorize"
    headers = {k.lower(): v for k, v in post["headers"].items()}
    assert headers["authorization"] == "Bearer " + TOKEN
    assert headers["content-type"] == "application/x-www-form-urlencoded"
    assert headers["x-region"] == "overseas"
    assert headers["origin"] == "https://chat.z.ai"
    assert headers["x-webui-csrf"] == "1"
    assert headers["user-agent"] == "Mozilla/5.0"
    form = urllib.parse.parse_qs(post["data"].decode())
    assert form == {"client_id": ["client_TEST"], "redirect_uri": [CALLBACK],
                    "state": ["state-1"], "response_type": ["code"],
                    "action": ["approve"]}

    get = next(c for c in http.calls if c["method"] == "GET")
    assert get["url"] == CALLBACK + "?code=code-abc123&state=state-1"


def test_authorize_refusal_returns_false_without_raising(host, monkeypatch, capsys):
    _, http = _install(host, monkeypatch, FakeGateway(["idle", "awaiting_user"]),
                       FakeHttp(authorize=(401, {"error": "unauthorized", "echo": TOKEN})))
    assert host._consent_unlocked("user@example.com", TOKEN) is False
    out = capsys.readouterr().out
    assert "authorize refused status=401" in out
    assert "***" in out and TOKEN not in out
    assert not [c for c in http.calls if c["method"] == "GET"]


def test_callback_5xx_is_retried_then_ok(host, monkeypatch):
    _, http = _install(host, monkeypatch,
                       FakeGateway(["idle", "awaiting_user", "registering", "done"]),
                       FakeHttp(callbacks=[(503, b"bad gateway"), (503, b"bad gateway"), (200, b"ok")]))
    assert host._consent_unlocked("user@example.com", TOKEN) is True
    gets = [c for c in http.calls if c["method"] == "GET"]
    assert len(gets) == 3


def test_status_never_completing_returns_false(host, monkeypatch):
    monkeypatch.setattr(host, "CONSENT_POLL_TRIES", 3)
    _install(host, monkeypatch, FakeGateway(["idle", "awaiting_user"], default="awaiting_user"),
             FakeHttp())
    assert host._consent_unlocked("user@example.com", TOKEN) is False


def test_token_never_appears_in_logs(host, monkeypatch, capsys):
    _, http = _install(host, monkeypatch, FakeGateway(["idle", "awaiting_user", "done"]), FakeHttp())
    assert host._consent_unlocked("user@example.com", TOKEN) is True
    out = capsys.readouterr().out
    assert TOKEN not in out
    # the token was used on the wire, just never logged
    assert any(c["headers"].get("authorization") == "Bearer " + TOKEN for c in http.calls)


class FakeUpgradeHttp:
    """authorize refuses the legacy token; /auths/refresh trades the grant."""

    def __init__(self):
        self.calls = []

    def __call__(self, method, url, headers=None, data=None, timeout=30, with_headers=False):
        self.calls.append({"method": method, "url": url,
                           "headers": dict(headers or {}), "data": data})
        if url == REFRESH:
            body = json.dumps({"data": {"token": "fresh-token"}}).encode()
            hdrs = {"set-cookie": "__Secure-owui_refresh=grant-2; Path=/api/v1/auths; Secure"}
            return (200, body, hdrs) if with_headers else (200, body)
        if method == "POST":
            auth = (headers or {}).get("authorization") or ""
            if auth == "Bearer " + TOKEN:
                return 401, json.dumps({"error": "unauthorized"}).encode()
            return 200, json.dumps({"redirect_url":
                                   CALLBACK + "?code=code-abc123&state=state-1"}).encode()
        return 200, b"ok"


REFRESH = "https://chat.z.ai/api/v1/auths/refresh"


def test_legacy_session_is_refreshed_then_consent_retried(host, monkeypatch):
    _, http = _install(host, monkeypatch,
                       FakeGateway(["idle", "awaiting_user", "registering", "done"]),
                       FakeUpgradeHttp())
    assert host._consent_unlocked("user@example.com", TOKEN, refresh_cookie="grant-1") is True
    posts = [c for c in http.calls if c["method"] == "POST"]
    assert [c["url"] for c in posts] == [host.AUTHORIZE, REFRESH, host.AUTHORIZE]
    assert posts[1]["headers"]["cookie"] == "__Secure-owui_refresh=grant-1"
    assert posts[2]["headers"]["authorization"] == "Bearer fresh-token"
    assert host.LAST_REFRESH_COOKIE == "grant-2"
