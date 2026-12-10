"""The finisher's account lifecycle: finish -> consent in ONE pass, backoff on
failure, and the server's own rate-limit numbers honoured.

The service module is imported with a throwaway data dir; the finisher's
collaborators (exit pick, finish POST, consent, pool reader) are faked at their
seams so no Chrome, gateway or network is needed.
"""
import importlib
import json
import threading
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
GENERATOR = REPO / "generator"
EXIT = {"proxy": "socks5://127.0.0.1:9", "kind": "socks", "key": "psi-US:9",
        "tier": 0, "label": "test exit"}
FINISH_KEY = "finish-key"


@pytest.fixture
def service(tmp_path, monkeypatch):
    data = tmp_path / "data"
    data.mkdir()
    mail = tmp_path / "mail.json"
    mail.write_text(json.dumps({"domains": ["example.test"], "active": "example.test",
                                "routing_done": ["example.test"],
                                "inbox_url": "http://127.0.0.1:9/inbox",
                                "inbox_secret": "s"}), encoding="utf-8")
    monkeypatch.setenv("SOLVE_DATA_DIR", str(data))
    monkeypatch.setenv("SOLVE_GENERATOR_DIR", str(GENERATOR))
    monkeypatch.setenv("SOLVE_MAIL_CONFIG", str(mail))
    monkeypatch.setenv("SOLVE_CONTROL_TOKEN", "t" * 32)
    monkeypatch.setenv("SOLVE_GATEWAY_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("SOLVE_GATEWAY_TOKEN", "internal-test")
    monkeypatch.delenv("SOLVE_GATEWAY_CA", raising=False)
    import zcode_gateway.solve_app.service as service_module
    mod = importlib.reload(service_module)
    monkeypatch.setattr(mod, "HERE", str(data))
    monkeypatch.setattr(mod, "LOG_PATH", str(data / "service.log"))
    monkeypatch.setattr(mod, "FINISH_Q_PATH", str(data / "finish_q.json"))
    monkeypatch.setattr(mod, "ACCOUNTS", str(data / "accounts.txt"))
    monkeypatch.setattr(mod, "RECOVERY", str(data / "recovery.txt"))
    monkeypatch.setattr(mod, "OWN_LEDGER", str(data / "exit-ledger.json"))
    monkeypatch.setattr(mod, "STATE_PATH", str(data / "state.json"))
    mod.Finisher._consent_inflight.clear()
    yield mod
    mod.Finisher._consent_inflight.clear()


def make_row(**kw):
    row = {"email": "user@example.test", "password": "pw-secret", "name": "User Name",
           "token": "verify-token", "not_before": 0.0, "attempts": 0,
           "queued_at": 0.0, "enqueued_at": 0.0, "state": "queued", "failed_exits": []}
    row.update(kw)
    return row


class FakeHost:
    """The gateway adapter as the finisher sees it: consent + the pool reader."""

    def __init__(self, consent_result=True):
        self.consent_calls = []
        self.consent_result = consent_result
        self.LAST_REFRESH_COOKIE = ""

    def consent(self, email, token, refresh_cookie="", **kw):
        self.consent_calls.append({"email": email, "token": token,
                                   "refresh_cookie": refresh_cookie})
        return self.consent_result if not callable(self.consent_result) \
            else self.consent_result(email, token)

    def api(self, path, **kw):
        raise OSError("offline in tests")


def make_app(service, rows, *, finish_result=(500, "boom", ""), consent_result=True,
             pool=None, host=None):
    app = service.App()
    app.finish_q = rows
    app.dry_run = False
    app.pick_finish_exit = lambda exclude=(): (EXIT, FINISH_KEY)
    app.do_finish = finish_result if callable(finish_result) else (lambda row, exit_: finish_result)
    pool = pool if pool is not None else set()
    app.in_pool = lambda email: email in pool
    fake_host = host or FakeHost(consent_result)
    app._rp_module = lambda: fake_host
    return app, fake_host


def wait_for(pred, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.01)
    return False


# ---- finish success -> consent in the same pass ------------------------------------------------
def test_finish_success_chains_consent_in_the_same_pass(service):
    row = make_row()
    pool = set()
    consented = threading.Event()

    def consent(email, token):
        consented.set()
        pool.add(email)          # the OAuth approval registered the account
        return True

    app, fake = make_app(
        service, [row],
        finish_result=(200, json.dumps({"user": {"token": "chat-token"}}), "grant-1"),
        consent_result=consent, pool=pool)
    states = []
    save = app.save_finish_q
    app.save_finish_q = lambda: (states.append(row.get("state")), save())[1]

    assert service.Finisher(app)._tick() is True
    assert consented.wait(5), "consent was never attempted in the same pass"
    assert wait_for(lambda: row not in app.finish_q), "row was not removed after landing in the pool"
    # the refresh grant from finish_signup rides to the consent step
    assert fake.consent_calls[0]["refresh_cookie"] == "grant-1"
    # meaningful UI states after the finish reply: consent_pending -> consenting -> (removed)
    assert "consent_pending" in states and "consenting" in states


def test_token_v2_reply_shape_is_accepted(service):
    row = make_row()
    app, _ = make_app(service, [row],
                      finish_result=(200, json.dumps({"code": 0, "data": {"user": {"id": 1}, "token": "v2-token"}}), ""),
                      pool={"user@example.test"})
    assert service.Finisher(app)._tick() is True
    assert row["chat_token"] == "v2-token"
    assert row not in app.finish_q          # already in the pool -> step 7 done


# ---- consent failure parks, never drops --------------------------------------------------------
def test_failed_consent_parks_row_with_backoff(service):
    row = make_row()
    app, _ = make_app(service, [row],
                      finish_result=(200, json.dumps({"user": {"token": "chat-token"}}), ""),
                      consent_result=False, pool=set())
    assert service.Finisher(app)._tick() is True
    assert wait_for(lambda: row.get("not_before", 0) > time.time()), "row was not parked"
    assert row in app.finish_q
    assert row["state"] == "finished_needs_consent"
    assert row["not_before"] - time.time() > 60


def test_consent_exception_still_parks_row(service):
    row = make_row()

    def boom(email, token):
        raise RuntimeError("consent exploded")

    app, _ = make_app(service, [row],
                      finish_result=(200, json.dumps({"user": {"token": "chat-token"}}), ""),
                      consent_result=boom, pool=set())
    assert service.Finisher(app)._tick() is True
    assert wait_for(lambda: row.get("not_before", 0) > time.time())
    assert row in app.finish_q
    assert row["state"] == "finished_needs_consent"


def test_rotated_refresh_grant_is_persisted(service):
    """The consent refresh rotates the grant; the row keeps the new value."""
    row = make_row()

    class RotatingHost(FakeHost):
        def consent(self, email, token, refresh_cookie="", **kw):
            out = super().consent(email, token, refresh_cookie, **kw)
            self.LAST_REFRESH_COOKIE = "grant-2"
            return out

    app, _ = make_app(service, [row],
                      finish_result=(200, json.dumps({"user": {"token": "chat-token"}}), "grant-1"),
                      host=RotatingHost(False), pool=set())
    assert service.Finisher(app)._tick() is True
    assert wait_for(lambda: row.get("refresh_cookie") == "grant-2")


# ---- 429: the server's own numbers ------------------------------------------------------------
def _rate_limited(retry_after=None, scope="signup:ip"):
    detail = {"code": "SIGNUP_RATE_LIMITED", "retriable": True, "message": "slow down"}
    if retry_after is not None:
        detail["retry_after_seconds"] = retry_after
    if scope is not None:
        detail["scope"] = scope
    return json.dumps({"detail": detail})


@pytest.mark.parametrize("retry_after,expected", [
    (1234, 1234),
    (90, 90),
    (10 * 86400, 6 * 3600),     # clamped to the 6 h ceiling
])
def test_429_retry_after_sets_not_before(service, retry_after, expected):
    row = make_row()
    app, _ = make_app(service, [row], finish_result=(429, _rate_limited(retry_after), ""))
    t0 = time.time()
    assert service.Finisher(app)._tick() is True
    assert row["state"] == "requeued_429"
    assert expected - 5 <= row["not_before"] - t0 <= expected + 5
    # the exit is blocked for the same window and the reason names the scope
    blocked = app.ledger["blocked"][FINISH_KEY]
    assert "signup:ip" in blocked["reason"]
    assert blocked["until"] >= t0 + expected - 5


def test_429_without_retry_after_falls_back_to_finish_gap(service):
    row = make_row()
    app, _ = make_app(service, [row], finish_result=(429, _rate_limited(None), ""))
    t0 = time.time()
    assert service.Finisher(app)._tick() is True
    assert row["state"] == "requeued_429"
    assert service.FINISH_GAP - 5 <= row["not_before"] - t0 <= service.FINISH_GAP + 5


def test_429_detail_nested_under_data(service):
    body = json.dumps({"data": {"detail": {"code": "SIGNUP_RATE_LIMITED",
                                          "retry_after_seconds": 77, "scope": "signup:ip"}}})
    assert service.rate_limit_detail(body) == (77, "signup:ip")
    assert service.signup_error_kind(429, body) == ("ip_limited", 77)


# ---- legacy retry ------------------------------------------------------------------------------
@pytest.mark.parametrize("status", [400, 404, 405, 422])
def test_finish_retries_legacy_once_on_unsupported_status(service, monkeypatch, status):
    app = service.App()
    calls = []

    def fake_post(proxy, kind, path, payload, headers=None, cookie_jar=None):
        calls.append({"path": path, "headers": dict(headers or {})})
        if path == "/api/v1/auths/verify_email":
            return 200, "{}"
        if "session_mode=token_v2" in path:
            return status, "unsupported"
        return 200, json.dumps({"user": {"token": "legacy-token"}})

    monkeypatch.setattr(service, "_post_through", fake_post)
    st, body, grant = app.do_finish(make_row(), EXIT)
    assert st == 200 and "legacy-token" in body
    finish_calls = [c for c in calls if "finish_signup" in c["path"]]
    assert [c["path"] for c in finish_calls] == [
        "/api/v1/auths/finish_signup?session_mode=token_v2",
        "/api/v1/auths/finish_signup"]
    assert finish_calls[0]["headers"].get("x-webui-csrf") == "1"
    # The page call inherits Origin/Referer from the browser; a bare POST is
    # refused with CSRF_ORIGIN_REJECTED without them.
    assert finish_calls[0]["headers"].get("origin") == "https://chat.z.ai"
    assert finish_calls[0]["headers"].get("referer") == "https://chat.z.ai/"


def test_finish_does_not_retry_legacy_on_5xx(service, monkeypatch):
    app = service.App()
    calls = []

    def fake_post(proxy, kind, path, payload, headers=None, cookie_jar=None):
        calls.append(path)
        if path == "/api/v1/auths/verify_email":
            return 200, "{}"
        return 500, "server error"

    monkeypatch.setattr(service, "_post_through", fake_post)
    st, _, _ = app.do_finish(make_row(), EXIT)
    assert st == 500
    assert [p for p in calls if "finish_signup" in p] == [
        "/api/v1/auths/finish_signup?session_mode=token_v2"]


def test_read_cookie_jar(service, tmp_path):
    jar = tmp_path / "cookies.jar"
    jar.write_text("# Netscape HTTP Cookie File\n"
                   "#HttpOnly_chat.z.ai\tTRUE\t/api/v1/auths\tTRUE\t0\t__Secure-owui_refresh\tgrant-1\n"
                   "chat.z.ai\tFALSE\t/\tFALSE\t0\tother\tx\n", encoding="utf-8")
    assert service.read_cookie_jar(str(jar), "__Secure-owui_refresh") == "grant-1"
    assert service.read_cookie_jar(str(jar), "missing") == ""
    assert service.read_cookie_jar(str(tmp_path / "nope"), "x") == ""


def test_consent_pending_row_is_not_finished_again(service):
    """A row whose consent is running must leave the drain free for a real finish."""
    consent_row = make_row(email="created@example.test", state="finished_needs_consent",
                           chat_token="chat-token")
    finish_row = make_row(email="new@example.test")
    finished = []
    release = threading.Event()

    def do_finish(row, exit_):
        finished.append(row["email"])
        return 500, "boom", ""

    def consent(email, token):
        release.wait(5)
        return False

    app, _ = make_app(service, [consent_row, finish_row], finish_result=do_finish, pool=set())
    app._rp_module = lambda: FakeHost(consent)
    service.Finisher(app)._tick()
    release.set()
    assert finished == ["new@example.test"]
    assert wait_for(lambda: consent_row.get("state") == "finished_needs_consent")


# ---- the row is never dropped ------------------------------------------------------------------
@pytest.mark.parametrize("finish_result", [
    (500, "server error", ""),
    (0, "", ""),                        # the exit dropped the real POST
    (429, _rate_limited(60), ""),
    (200, "not json", ""),               # 200 but no session token
])
def test_row_is_never_dropped_on_errors(service, finish_result):
    row = make_row()
    app, _ = make_app(service, [row], finish_result=finish_result)
    service.Finisher(app)._tick()
    assert row in app.finish_q
    assert row["not_before"] > time.time()
