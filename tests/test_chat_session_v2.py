"""chat.z.ai moved to token_v2 web sessions (2026-12-07).

The legacy signup JWT is answered with 200 {"error":"unauthorized"} at
/api/oauth/authorize, so the whole signup->claim chain must either mint a
token_v2 session (finish_signup?session_mode=token_v2) or upgrade a legacy
token through the stored `__Secure-owui_refresh` cookie before consenting.
"""
from __future__ import annotations

import base64
import json
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
GEN = REPO / "generator"


def _import(name):
    if str(GEN) not in sys.path:
        sys.path.insert(0, str(GEN))
    return __import__(name)


def _jwt(claims: dict, alg: str = "ES256") -> str:
    def enc(obj):
        return base64.urlsafe_b64encode(json.dumps(obj).encode()).decode().rstrip("=")
    return f"{enc({'alg': alg, 'typ': 'JWT'})}.{enc(claims)}.sig"


LEGACY = _jwt({"id": "u1", "email": "a@b.c", "region": "global", "cli": "web"})
V2 = _jwt({"id": "u1", "email": "a@b.c", "region": "global", "cli": "web",
           "aud": "web", "exp": 9999999999, "jti": "j1"}, alg="ES256")


class _Resp:
    def __init__(self, data=None, status=200, text="", headers=None):
        self._data = data or {}
        self.status_code = status
        self.text = text
        self.headers = headers or {}

    def json(self):
        return self._data


def test_is_legacy_chat_token():
    pc = _import("plan_check")
    assert pc.is_legacy_chat_token(LEGACY) is True
    assert pc.is_legacy_chat_token(V2) is False
    assert pc.is_legacy_chat_token("") is True


def test_refresh_chat_session_returns_rotated_cookie(monkeypatch):
    pc = _import("plan_check")
    import requests

    def fake_post(url, **kw):
        assert url == pc.CHAT_REFRESH
        assert kw["headers"]["cookie"] == "__Secure-owui_refresh=r1"
        assert kw["headers"]["x-webui-csrf"] == "1"
        return _Resp({"code": 200, "data": {"token": V2}},
                     headers={"set-cookie":
                              "__Secure-owui_refresh=r2; Path=/api/v1/auths; Secure"})

    monkeypatch.setattr(requests, "post", fake_post)
    token, cookie = pc.refresh_chat_session(LEGACY, "r1", log=lambda *a: None)
    assert token == V2 and cookie == "r2"


def test_refresh_chat_session_needs_a_cookie():
    pc = _import("plan_check")
    assert pc.refresh_chat_session(LEGACY, "") == (None, "")


def test_get_zcode_jwt_refreshes_a_legacy_token_then_authorizes(monkeypatch):
    pc = _import("plan_check")
    import requests

    calls = {"authorize": 0, "refresh": 0}

    def fake_post(url, **kw):
        if "cli/init" in url:
            return _Resp({"code": 0, "data": {
                "flow_id": "f1", "poll_token": "p1",
                "authorize_url": "https://chat.z.ai/api/oauth/authorize?state=S1"
                                 "&redirect_uri=https%3A%2F%2Fzcode.z.ai%2Fcb"}})
        if pc.CHAT_REFRESH in url:
            calls["refresh"] += 1
            assert kw["headers"]["authorization"] == "Bearer " + LEGACY
            return _Resp({"code": 200, "data": {"token": V2}})
        if pc.AUTHORIZE in url:
            calls["authorize"] += 1
            if calls["authorize"] == 1:
                assert kw["data"]["redirect_uri"] == "https://zcode.z.ai/cb"
                return _Resp({"error": "unauthorized"})
            assert kw["headers"]["authorization"] == "Bearer " + V2
            return _Resp({"redirect_url": "https://zcode.z.ai/cb?code=code-abc&state=S1"})
        raise AssertionError(url)

    def fake_get(url, **kw):
        return _Resp({"code": 0, "data": {"status": "ready", "token": "ZJWT"}})

    monkeypatch.setattr(requests, "post", fake_post)
    monkeypatch.setattr(requests, "get", fake_get)
    logs: list[str] = []
    assert pc.get_zcode_jwt(LEGACY, log=logs.append, refresh_cookie="r1") == "ZJWT"
    assert calls == {"authorize": 2, "refresh": 1}
    assert any("session refreshed" in m for m in logs)


def test_get_zcode_jwt_reports_the_refusal_without_a_cookie(monkeypatch):
    pc = _import("plan_check")
    import requests

    def fake_post(url, **kw):
        if "cli/init" in url:
            return _Resp({"code": 0, "data": {"flow_id": "f1",
                                              "authorize_url": "https://x/?state=S1"}})
        return _Resp({"error": "unauthorized", "message": "User not logged in"},
                     text='{"error":"unauthorized","message":"User not logged in"}')

    monkeypatch.setattr(requests, "post", fake_post)
    logs: list[str] = []
    assert pc.get_zcode_jwt(LEGACY, log=logs.append) is None
    assert any("authorize failed" in m and "User not logged in" in m for m in logs)


def test_device_login_refreshes_before_giving_up(monkeypatch):
    ic = _import("invite_claim")
    import requests

    state = {"authorize": 0}

    def fake_post(url, **kw):
        if "cli/init" in url:
            return _Resp({"data": {"flow_id": "f1",
                                   "authorize_url": "https://x/?state=S1&client_id=c"}})
        if "auths/refresh" in url:
            return _Resp({"code": 200, "data": {"token": V2}})
        state["authorize"] += 1
        if state["authorize"] == 1:
            return _Resp({"error": "unauthorized"})
        return _Resp({"redirect_url": "https://x/?code=code-abc123"})

    def fake_get(url, **kw):
        return _Resp({"data": {"status": "ready", "token": "ZJWT"}})

    monkeypatch.setattr(requests, "post", fake_post)
    monkeypatch.setattr(requests, "get", fake_get)
    monkeypatch.setattr(ic, "report_login_device", lambda *a, **k: True)
    monkeypatch.setattr(ic, "zai_login", lambda *a, **k: True)
    zjwt, ok = ic.device_login("chat-token", log=lambda *a: None, refresh_cookie="r1")
    assert zjwt == "ZJWT"


def test_finish_signup_token_reads_both_protocol_shapes():
    main = _import("main")
    assert main.finish_signup_token({"data": {"token": V2}}) == V2
    assert main.finish_signup_token({"user": {"token": LEGACY}}) == LEGACY
    assert main.finish_signup_token({"data": {"token": V2}, "user": {"token": LEGACY}}) == V2
    assert main.finish_signup_token({}) == ""


def test_refresh_grant_stays_out_of_public_account_data(tmp_path):
    from zcode_gateway.accounts_dir import load_from_accounts_dir, parse_snapshot
    from zcode_gateway.accounts_dir_bridge import mint_and_register

    grant = "fixture-refresh-grant"
    account = mint_and_register(tmp_path, "a@b.c", _jwt({"user_id": "u1"}),
                                refresh_cookie=grant)
    assert parse_snapshot(tmp_path / account.notes["file"])["refresh_cookie"] == grant
    loaded, = load_from_accounts_dir(tmp_path)
    for item in (account, loaded):
        assert "refresh_cookie" not in item.to_public()["notes"]
