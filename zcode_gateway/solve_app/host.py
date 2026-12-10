"""Adapter between AutoZCoder's manual-solve service and the gateway resources it needs.

Runs INSIDE the solver child process (see zcode_gateway/manual_solve.py). It only
uses the standard library at import time and never imports zcode_gateway: the
child is launched with an external generator Python that may not have the
gateway's own dependencies.

Identity comes from the environment the manager sets (SOLVE_* variables, see
docs/manual-solve-mode-spec.md §5.4-5.5):

    SOLVE_DATA_DIR        runtime state folder (state.json, ledger, library ...)
    SOLVE_GENERATOR_DIR   the gateway's generator/ folder (captcha_solver, fingerprint)
    SOLVE_GATEWAY_URL     gateway origin, e.g. http://127.0.0.1:8790
    SOLVE_GATEWAY_TOKEN   AppState.internal_token (loopback service token)
    SOLVE_GATEWAY_CA      TLS certificate path, or "" for plain HTTP
    SOLVE_MAIL_CONFIG     the gateway's mail_config.json (read-only)
"""
from __future__ import annotations

import json
import os
import re
import ssl
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

DATA_DIR = Path(os.environ["SOLVE_DATA_DIR"])
GENERATOR_DIR = Path(os.environ["SOLVE_GENERATOR_DIR"])
GATEWAY_URL = os.environ["SOLVE_GATEWAY_URL"].rstrip("/")
GATEWAY_TOKEN = os.environ["SOLVE_GATEWAY_TOKEN"]
GATEWAY_CA = os.environ.get("SOLVE_GATEWAY_CA", "")

EXITS_PATH = DATA_DIR / "exits.json"
CONSENT_LOCK = DATA_DIR / "consent.lock"


# ---- gateway API ---------------------------------------------------------------------------------------
def _ssl_context():
    """Verify the gateway certificate when TLS is configured, else plain HTTP."""
    return ssl.create_default_context(cafile=GATEWAY_CA) if GATEWAY_CA else None


def api(path, method="GET", body=None, timeout=60):
    """JSON call to the gateway's admin API.

    The child authenticates with the gateway's per-run internal token (accepted
    by admin_key only from loopback), never the admin key.
    """
    data = json.dumps(body or {}).encode() if method == "POST" else None
    req = urllib.request.Request(
        GATEWAY_URL + path, method=method, data=data,
        headers={"Authorization": "Bearer " + GATEWAY_TOKEN,
                 "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout, context=_ssl_context()) as resp:
        return json.load(resp)


# ---- consent -------------------------------------------------------------------------------------------
def _lock_consent():
    CONSENT_LOCK.parent.mkdir(parents=True, exist_ok=True)
    fh = open(CONSENT_LOCK, "w")
    try:
        import fcntl
        fcntl.flock(fh, fcntl.LOCK_EX)
    except ImportError:               # Windows
        import msvcrt
        fh.write("0")
        fh.flush()
        fh.seek(0)
        msvcrt.locking(fh.fileno(), msvcrt.LK_LOCK, 1)
    return fh


def _unlock_consent(fh):
    try:
        import fcntl
        fcntl.flock(fh, fcntl.LOCK_UN)
    except ImportError:
        import msvcrt
        fh.seek(0)
        msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
    fh.close()


def consent(email, tok, flags=("chat", "zcode"), wait_idle_s=600, refresh_cookie=""):
    """ZCode OAuth consent seeded from the chat token; True when the page completed.

    `refresh_cookie` is the `__Secure-owui_refresh` grant finish_signup minted:
    when the authorize refuses a legacy session, the grant is traded for a
    token_v2 session and the approval is retried once.

    The gateway runs ONE OAuth login flow at a time, so consents serialize on
    <DATA_DIR>/consent.lock and wait for the gateway's login status to leave
    in_progress.
    """
    fh = _lock_consent()
    try:
        t0 = time.time()
        cancelled = False
        while time.time() - t0 < wait_idle_s:
            try:
                st = api("/admin/dash/auth/login/status")
                if st.get("state") != "in_progress":
                    break
            except Exception:
                break
            # a stale pending flow left by a killed process never completes on
            # its own for minutes: cancel it once after a grace period
            if not cancelled and time.time() - t0 > 45:
                try:
                    api("/admin/dash/auth/login/cancel", "POST")
                    cancelled = True
                except Exception:
                    pass
            time.sleep(10)
        return _consent_unlocked(email, tok, flags, refresh_cookie=refresh_cookie)
    finally:
        _unlock_consent(fh)


AUTHORIZE = "https://chat.z.ai/api/oauth/authorize"
CHAT_REFRESH = "https://chat.z.ai/api/v1/auths/refresh"
# The grant rotates on every refresh; the caller persists the latest value.
LAST_REFRESH_COOKIE = ""
CONSENT_POLL_S = 2          # seconds between login/status polls
CONSENT_POLL_TRIES = 30     # ~60 s for the gateway to register the account
CONSENT_LOG_LIMIT = 180


def _log(msg):
    """One line to the solver log. Never pass a token or a cookie here."""
    print("consent: " + str(msg), flush=True)


def _scrub(text, *secrets_):
    """Loggable excerpt with every secret removed."""
    text = str(text or "")
    for secret in secrets_:
        if secret:
            text = text.replace(str(secret), "***")
    return text[:CONSENT_LOG_LIMIT]


def _http(method, url, headers=None, data=None, timeout=30, with_headers=False):
    """Plain HTTP call -> (status, body bytes) or (status, body, headers).

    HTTP error statuses are returned, not raised; transport errors propagate
    to the caller. The solver has no requests/httpx, only urllib.
    """
    req = urllib.request.Request(url, data=data, method=method,
                                 headers=dict(headers or {}))
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read()
            return (int(resp.status), body, resp.headers) if with_headers else (int(resp.status), body)
    except urllib.error.HTTPError as exc:
        body = exc.read() or b""
        return (int(exc.code), body, exc.headers or {}) if with_headers else (int(exc.code), body)


def _authorize_form(verification_url):
    """The authorize POST fields, parsed from the gateway's verification URL.

    The URL is authoritative: a rotated client_id or redirect_uri hardcoded in
    the body fails the whole login silently.
    """
    q = urllib.parse.parse_qs(urllib.parse.urlsplit(verification_url or "").query)
    return {
        "client_id": (q.get("client_id") or [""])[0],
        "redirect_uri": (q.get("redirect_uri") or [""])[0],
        "state": (q.get("state") or [""])[0],
        "response_type": (q.get("response_type") or ["code"])[0],
    }


def _approve(form, tok):
    """POST the consent as the account's chat session; return the code or None.

    chat.z.ai may reject a legacy signup token here (its web sessions moved to
    the signed token_v2 scheme). The caller can upgrade the session with the
    `__Secure-owui_refresh` grant and retry this approval.
    """
    data = urllib.parse.urlencode(dict(form, action="approve")).encode()
    headers = {
        "authorization": "Bearer " + tok,
        "content-type": "application/x-www-form-urlencoded",
        "x-region": "overseas",
        "origin": "https://chat.z.ai",
        "x-webui-csrf": "1",
        "user-agent": "Mozilla/5.0",
    }
    status, body = _http("POST", AUTHORIZE, headers=headers, data=data, timeout=30)
    text = body.decode("utf-8", "replace")
    redirect_url = ""
    try:
        redirect_url = str(json.loads(text).get("redirect_url") or "")
    except Exception:
        pass
    m = re.search(r"code=(code-[0-9a-fA-F]+)", redirect_url)
    if not m:
        _log(f"authorize refused status={status} body={_scrub(text, tok)}")
        return None
    return m.group(1)


def _refresh_session(tok, refresh_cookie):
    """Trade the `__Secure-owui_refresh` grant for a fresh token_v2 session.

    chat.z.ai moved web sessions to the signed token_v2 scheme; a legacy
    signup token is refused at authorize. finish_signup mints the grant and
    /auths/refresh rotates it, so the rotated value is published as
    LAST_REFRESH_COOKIE for the caller to persist. Returns the new token or ''.
    """
    global LAST_REFRESH_COOKIE
    if not refresh_cookie:
        return ""
    headers = {
        "authorization": "Bearer " + str(tok or ""),
        "cookie": "__Secure-owui_refresh=" + refresh_cookie,
        "x-webui-csrf": "1",
        "content-type": "application/json",
        "origin": "https://chat.z.ai",
        "user-agent": "Mozilla/5.0",
    }
    try:
        status, body, resp_headers = _http("POST", CHAT_REFRESH, headers=headers,
                                           data=b"{}", timeout=30, with_headers=True)
        if status != 200:
            _log(f"session refresh status={status}")
            return ""
        data = json.loads(body.decode("utf-8", "replace")).get("data") or {}
        fresh = data.get("token")
        if not isinstance(fresh, str) or not fresh:
            return ""
        rotated = refresh_cookie
        if hasattr(resp_headers, "get_all"):
            raw_headers = resp_headers.get_all("Set-Cookie") or []
        else:
            raw_headers = [resp_headers.get("Set-Cookie") or resp_headers.get("set-cookie") or ""]
        for header in raw_headers:
            hit = next((p.strip() for p in str(header or "").split(",")
                        if p.strip().startswith("__Secure-owui_refresh=")), None)
            if hit:
                rotated = hit.split(";", 1)[0].split("=", 1)[1]
                break
        LAST_REFRESH_COOKIE = rotated
        return fresh
    except Exception as exc:
        _log(f"session refresh error ({type(exc).__name__})")
        return ""


def _callback(redirect_uri, code, state):
    """GET the OAuth callback so the CLI poll sees the flow as ready.

    A 5xx is retried: it used to be ignored, leaving the poll waiting on a flow
    that could never complete.
    """
    url = redirect_uri + ("&" if "?" in redirect_uri else "?") + \
        urllib.parse.urlencode({"code": code, "state": state})
    for attempt in range(3):
        try:
            status, _ = _http("GET", url, headers={"user-agent": "Mozilla/5.0"}, timeout=30)
            if status < 500:
                return True
        except Exception as exc:
            _log(f"callback error ({type(exc).__name__})")
        if attempt < 2:
            _log("callback not accepted - retrying")
            time.sleep(2)
    return False


def _wait_done(tries=None):
    """Poll the gateway until the flow registers its account. True only on done."""
    for _ in range(CONSENT_POLL_TRIES if tries is None else tries):
        try:
            state = str((api("/admin/dash/auth/login/status") or {}).get("state") or "")
        except Exception:
            state = ""
        if state == "done":
            return True
        if state in ("cancelled", "expired", "error", "idle"):
            _log(f"flow ended state={state}")
            return False
        time.sleep(CONSENT_POLL_S)
    _log("flow did not complete before the timeout")
    return False


def _consent_unlocked(email, tok, flags=("chat", "zcode"), refresh_cookie=""):
    """Approve the gateway's device flow over plain HTTP; True when registered.

    The flow:
      1. cancel an awaiting_user flow (it belongs to another account)
      2. login/start, read its verification_url
      3. parse client_id/redirect_uri/state/response_type from that URL
      4. POST chat.z.ai/api/oauth/authorize with the chat Bearer token
         (a legacy token refused here is upgraded through the refresh grant)
      5. GET redirect_uri?code&state so the CLI poll sees the flow as ready
      6. poll login/status until the account is registered (state done)

    `flags` is kept for callers: the HTTP flow needs no chat/zcode page warm-up.
    """
    try:
        # A pending flow belongs to whichever account started it; approving it
        # with another account's token fails. Always cancel first so
        # login/start mints a flow this account's session can approve.
        try:
            if api("/admin/dash/auth/login/status").get("state") == "awaiting_user":
                api("/admin/dash/auth/login/cancel", "POST")
                time.sleep(2)
        except Exception:
            pass

        form = {}
        for _ in range(3):
            url = api("/admin/dash/auth/login/start", "POST").get("verification_url") or ""
            form = _authorize_form(url)
            st = api("/admin/dash/auth/login/status")
            if (st.get("state") == "awaiting_user" and form["state"]
                    and form["state"] in (st.get("verification_url") or "")):
                break
            time.sleep(2)
        if not (form.get("client_id") and form.get("redirect_uri") and form.get("state")):
            _log("verification_url has no client_id/redirect_uri/state")
            return False

        code = _approve(form, tok)
        if not code and refresh_cookie:
            fresh = _refresh_session(tok, refresh_cookie)
            if fresh:
                _log("session refreshed to token_v2")
                code = _approve(form, fresh)
        if not code:
            return False
        cb_ok = _callback(form["redirect_uri"], code, form["state"])
        if not cb_ok:
            _log("callback not accepted")
        return _wait_done(CONSENT_POLL_TRIES if cb_ok else 5)
    except Exception as exc:
        _log(f"error ({type(exc).__name__}: {_scrub(exc, tok)})")
        return False


# ---- exits ---------------------------------------------------------------------------------------------
def read_exits():
    """The exit snapshot the gateway wrote before this start (list of dicts)."""
    try:
        data = json.loads(EXITS_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(data, list):
        return []
    return [e for e in data if isinstance(e, dict) and e.get("proxy")]


def _is_blocked(exit_, blocked):
    """An exit is blocked if ANY name it is known by is blocked."""
    proxy = str(exit_.get("proxy") or "")
    key = str(exit_.get("key") or "")
    port = proxy.rsplit(":", 1)[-1]
    tail = proxy.split("//", 1)[-1]
    names = {key, f"psi-port{port}", f"xs:{proxy}", f"xs:http://{tail}", f"xs:socks5://{tail}"}
    return any(n in blocked for n in names if n)


_PROBE_CACHE = {}   # proxy -> (ok, ts)


def _probe(exit_, ttl=120):
    proxy = exit_["proxy"]
    now = time.time()
    hit = _PROBE_CACHE.get(proxy)
    if hit and now - hit[1] < ttl:
        return hit[0]
    ok = bool(public_ipv4(proxy, exit_.get("kind") or "socks"))
    _PROBE_CACHE[proxy] = (ok, now)
    return ok


def enumerate_exits(ledger, probe=True):
    """Usable exits from exits.json, minus ledger-blocked keys; optionally probed."""
    now = time.time()
    blocked = {k for k, b in ((ledger or {}).get("blocked") or {}).items()
               if float((b or {}).get("until") or 0) > now}
    exits = [e for e in read_exits() if not _is_blocked(e, blocked)]
    if probe and exits:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=24) as pool:
            alive = list(pool.map(_probe, exits))
        exits = [e for e, ok in zip(exits, alive) if ok]
    return exits, blocked


def public_ipv4(proxy_url, kind):
    """The exit's public IPv4 through curl."""
    try:
        flag = "--socks5-hostname" if kind == "socks" else "-x"
        target = f'127.0.0.1:{proxy_url.rsplit(":", 1)[-1]}' if kind == "socks" else proxy_url
        r = subprocess.run(["curl", "-s", "-m", "10", flag, target, "https://api.ipify.org"],
                           capture_output=True, text=True)
        ip = r.stdout.strip()
        return ip if re.fullmatch(r"\d{1,3}(\.\d{1,3}){3}", ip) else None
    except Exception:
        return None


# ---- mail ----------------------------------------------------------------------------------------------
def parse_mail_config(mc):
    """(routed domains, inbox_url, inbox_secret) from the gateway's mail_config.json.

    Every routing-confirmed domain is used (the gateway's rotate list),
    falling back to the active domain.
    """
    mc = mc if isinstance(mc, dict) else {}
    inbox_url, inbox_secret = mc.get("inbox_url") or "", mc.get("inbox_secret") or ""
    active = str(mc.get("active") or "")
    done = {str(d).strip().lower() for d in (mc.get("routing_done") or [])}
    doms = [str(d).strip().lower() for d in (mc.get("domains") or [])]
    routed = [d for d in doms if d in done] or [d for d in doms if d == active] or ([active] if active else [])
    if not routed:
        raise RuntimeError("no mail domain configured (mail_config.json has no domains)")
    return routed, inbox_url, inbox_secret


def mail_config():
    with open(os.environ["SOLVE_MAIL_CONFIG"], encoding="utf-8") as f:
        return parse_mail_config(json.load(f))
