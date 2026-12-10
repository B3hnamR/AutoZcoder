"""Dashboard-serving + the read/write admin surface the web UI needs.

Everything here is additive to the existing admin API. Settings writes go
through a whitelist of allowed keys — the config holds credentials and paths,
so free-form key editing is a footgun.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
import threading
import tempfile
import time
import math
from functools import wraps
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response
from starlette.background import BackgroundTask
import yaml

from .config import Config, MANUAL_SOLVE_IP_SOURCES, apply_config_env
from .deps import admin_key, get_state, internal_or_admin
from .logbuffer import LogBuffer
from .peer import peer_is_local

log = logging.getLogger("zcode_gateway.dash")

router = APIRouter(tags=["dashboard"])

def _dash_dir() -> Path:
    """Bundle-aware: PyInstaller unpacks data to sys._MEIPASS."""
    import sys
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
    return base / "zcode_gateway" / "dashboard"


DASH_DIR = _dash_dir()

# Settings the dashboard may edit (dotted config paths). Anything not listed
# is read-only from the UI — keeps credentials and upstream URLs out of it.
_EDITABLE = {
    "server.host": str, "server.port": int,
    "pool.strategy": str, "pool.min_balance_micro": int,
    "pool.refresh_lead_seconds": int, "pool.cooldown_seconds": int,
    "pool.allow_token_refresh": bool,
    "pool.max_in_flight_per_account": int, "pool.acquire_wait_seconds": float,
    "pool.balance_poll_seconds": int, "pool.blocked_model_cooldown_seconds": int,
    "upstream.timeout_connect": float, "upstream.timeout_read": float,
    "upstream.max_attempts": int, "upstream.anthropic_cache_control": bool,
    "upstream.overload_max_attempts": int,
    "upstream.overload_base_delay_seconds": float, "upstream.overload_max_delay_seconds": float,
    "accounts.source": str, "accounts.dir": str, "accounts.pool_file": str,
    "logging.level": str, "logging.capture": bool,
    "models.default": str, "models.default_anthropic": str,
    "models.auto_free_fallback.enabled": bool,
    "models.default_effort": str,
    "models.glm54_reasoning.enabled": bool,
    "models.glm54_reasoning.max_effort": str,
    "models.glm54_reasoning.thinking_history": str,
    "models.glm54_reasoning.discuss_before_diverging": bool,
    "models.glm54_reasoning.execution_pacing": bool,
    "models.pacing.enabled": bool,
    "models.pacing.min_gap_ms": int,
    "models.pacing.max_gap_ms": int,
    "update.enabled": bool, "update.interval_hours": float,
    "desktop.close_to_tray": bool, "desktop.minimize_to_tray": bool,
}


def _config_transaction(endpoint):
    @wraps(endpoint)
    async def serialized(request: Request, *args, **kwargs):
        state = get_state(request)
        lock = getattr(state, "_config_write_lock", None)
        if lock is None:
            lock = state._config_write_lock = asyncio.Lock()
        async with lock:
            return await endpoint(request, *args, **kwargs)
    return serialized


# Settings whose value is one of a fixed list: (value, label, description).
# The dashboard renders these as dropdowns, and PUT rejects anything else (a
# typo in config.yaml used to surface only at the next boot).
_CHOICES: dict[str, list[tuple[str, str, str]]] = {
    "server.host": [
        ("127.0.0.1", "This computer only", "Safest: only programs on this PC can reach the gateway"),
        ("localhost", "This computer only (by name)", "Same as above, using the name localhost"),
        ("0.0.0.0", "Everyone on my network", "Other devices can connect too; keep your client key secret"),
    ],
    "accounts.source": [
        ("accounts_dir", "Account folder", "One snapshot .txt per account in the accounts folder (recommended)"),
        ("providers_json", "Zcode desktop app", "Use the logins of the installed Zcode app"),
        ("pool_file", "Pool file", "Use a saved pool.json"),
    ],
    "pool.strategy": [
        ("drain_first", "Drain one account at a time",
         "Use the account closest to running out first: fewest accounts in play, least likely to be flagged"),
        ("least_in_flight", "Least busy account", "Send each request to the account running the fewest requests"),
        ("round_robin", "Take turns", "Rotate through the accounts in order"),
        ("least_recently_used", "Longest idle first", "Pick the account that has rested the longest"),
        ("quota_aware", "Most quota left", "Prefer the account with the most remaining quota for that model"),
    ],
    "models.default_effort": [
        ("low", "Low", "Fastest answers, least reasoning"),
        ("high", "High", "Balanced (recommended)"),
        ("max", "Max", "Deepest reasoning, slowest"),
    ],
    "models.glm54_reasoning.max_effort": [
        ("low", "Low", "Cap GLM-5.4 at low effort; thinking remains enabled"),
        ("high", "High", "Cap maximum effort at high; keep lower requests unchanged"),
        ("max", "Max", "Allow all three effort levels"),
    ],
    "models.glm54_reasoning.thinking_history": [
        ("follow_client", "Follow client/provider", "Keep the client's value or the provider default"),
        ("clear", "Clear previous thinking", "Set clear_thinking=true; may reduce reasoning continuity and cache reuse"),
        ("preserve", "Preserve previous thinking", "Set clear_thinking=false for reasoning continuity"),
    ],
    "logging.level": [
        ("DEBUG", "Debug", "Everything, very noisy"),
        ("INFO", "Info", "Normal activity (recommended)"),
        ("WARNING", "Warnings", "Only problems"),
        ("ERROR", "Errors", "Only failures"),
    ],
}


def _read_config_raw(path: Path) -> dict:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _atomic_write_yaml(path: Path, data: dict) -> None:
    """Write config.yaml atomically (tmp + os.replace): a crash or full disk
    mid-write must never truncate the live config."""
    fd, name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
    tmp = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            yaml.safe_dump(data, stream, sort_keys=False, allow_unicode=True)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _config_path(state) -> Path | None:
    """The exact config file the process loaded; None when not derivable."""
    file = getattr(state.cfg, "_config_file", None)
    if file:
        return Path(file)
    # manual Config objects without a recorded file: fall back to the
    # folder-based guess
    root = getattr(state.cfg, "_root", None)
    if root:
        return Path(root) / "config.yaml"
    p = Path("config.yaml")
    return p if p.is_file() else None


_LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1")


def _request_is_loopback(request: Request) -> bool:
    """True when the browser reached us under a loopback name.

    CORS does not protect /dash from DNS rebinding: an attacker hostname that
    resolves to 127.0.0.1 is same-origin in the browser, so the request's Host
    is the only tell. Never hand the admin key to a foreign Host.
    """
    return (request.url.hostname or "").strip().lower() in _LOOPBACK_HOSTS


def _peer_is_loopback(request: Request) -> bool:
    """The TCP peer must ALSO be loopback before the admin key is injected.

    Host-header checks alone are spoofable by a local forwarder that preserves
    the Host (e.g. `ssh -R 8788:127.0.0.1:8788`): the remote user's request
    arrives with Host: 127.0.0.1 from a non-loopback peer.
    """
    peer = request.client.host if request.client else ""
    return peer in _LOOPBACK_HOSTS


def _inject_admin_key(html: str, request: Request) -> str:
    """First-launch convenience: hand the page its own admin key so the login
    screen does not gate the local tool (single-user, single-machine — the
    Server tab displays the same key anyway). Both the bind address and the
    request's own Host must be loopback: a DNS-rebinding page is same-origin
    and would otherwise read the key straight out of this response.
    """
    try:
        cfg = get_state(request).cfg
        if ((cfg.server.host or "").strip() in _LOOPBACK_HOSTS
                and _request_is_loopback(request)
                and _peer_is_loopback(request)):
            marker = 'sessionStorage.getItem("gw-admin-key") || ""'
            injected = ('sessionStorage.getItem("gw-admin-key") || '
                        + json.dumps(cfg.server.admin_key))
            html = html.replace(marker, injected, 1)
    except Exception:
        pass
    return html


@router.get("/dash", response_class=HTMLResponse)
def dashboard(request: Request) -> HTMLResponse:
    index = DASH_DIR / "index.html"
    if not index.is_file():
        return HTMLResponse("dashboard not bundled", status_code=404)
    return HTMLResponse(_inject_admin_key(index.read_text(encoding="utf-8"), request))


@router.get("/dash/next", response_class=HTMLResponse)
def dashboard_next(request: Request) -> HTMLResponse:
    """Compatibility URL for the canonical index.html shell served at /dash.

    Its CSS/JS live under DASH_DIR/assets and are mounted as static files; only
    this shell goes through the admin-key injection.
    """
    index = DASH_DIR / "index.html"
    if not index.is_file():
        return HTMLResponse("dashboard not bundled", status_code=404)
    return HTMLResponse(_inject_admin_key(index.read_text(encoding="utf-8"), request))


def _model_ids(state) -> list[str]:
    """Model names a default can be set to (the real models first, aliases after)."""
    try:
        return [str(m["id"]) for m in state.registry.catalogue() if m.get("id")]
    except Exception:
        return []


@router.get("/admin/dash/capabilities")
async def dash_capabilities(request: Request, key: str = Depends(admin_key)) -> dict:
    """What this host can actually do, so the UI hides what would only fail.

    The dashboard must not guess from the browser's user agent: the browser can
    sit on Windows while the gateway runs on a headless Linux VPS.
    """
    frozen = bool(getattr(sys, "frozen", False))
    windows = os.name == "nt"
    linux = sys.platform.startswith("linux")
    has_display = bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))
    tray = bool(getattr(request.app.state, "desktop_tray", False))

    xvfb = None
    if linux:
        import shutil
        xvfb = bool(shutil.which("Xvfb"))

    # The desktop Zcode app only stores credentials here on a workstation; a
    # server install has no such file and the import button would always 404.
    try:
        from .paths import _zcode_providers
        zcode_app_present = _zcode_providers().is_file()
    except Exception:
        zcode_app_present = False

    from .manual_solve import find_chrome
    chrome = find_chrome()

    return {
        "os": "windows" if windows else ("linux" if linux else sys.platform),
        "frozen": frozen,
        "headless": linux and not has_display,
        "features": {
            # Swapping the running binary is implemented for the Windows exe
            # only; on Linux the installer/package replaces it.
            "self_update": windows and frozen,
            # Reads the desktop app's credential store.
            "import_from_app": zcode_app_present,
            # Killing the process from the UI makes sense for the windowed exe;
            # under systemd it would just look like a crash and get restarted.
            "shutdown": windows and frozen,
            # Keeping the app alive in the notification area needs the desktop
            # shell; Linux/server runs have no tray to retreat to.
            "tray": tray,
            # A visible browser needs a real display, or Xvfb to fake one.
            "visible_browser": windows or has_display,
            "manual_captcha": windows or has_display,
            "xvfb": bool(xvfb),
            # Card solving runs headless browsers on the gateway host; the
            # dashboard is the only UI, so no display is needed.
            "manual_solve": True,
            "manual_solve_chrome": bool(chrome),
        },
        "notes": {
            "self_update": "" if (windows and frozen) else
                ("Update by replacing the binary, or run `autozcoder update`."
                 if linux else "Self-update is only available in the packaged app."),
            "import_from_app": "" if zcode_app_present else
                "No Zcode desktop app credentials found on this machine.",
            "shutdown": "" if (windows and frozen) else
                ("Managed by systemd — use `systemctl stop zcodegateway`."
                 if linux else "Stop the gateway from the terminal that started it."),
            "tray": "" if tray else "The tray is only available in the desktop app window.",
            "visible_browser": "" if (windows or has_display) else
                ("This host has no display. Headless solving is used instead"
                 + (" (Xvfb is available for headed runs)." if xvfb else "; install Xvfb for headed runs.")),
            "manual_solve_chrome": "" if chrome else
                "Google Chrome is required for the manual solve browsers.",
        },
    }


@router.get("/admin/dash/settings")
async def dash_settings(request: Request, key: str = Depends(admin_key)) -> dict:
    """Current settings + the raw editable values, plus server-side keys."""
    from .zcode_bootstrap import DISCUSS_BEFORE_DIVERGING, EXECUTION_PACING

    state = get_state(request)
    cfg = state.cfg
    cfg_path = _config_path(state)
    raw = _read_config_raw(cfg_path) if cfg_path else {}

    def _flat(path: str, default: Any = None) -> Any:
        cur: Any = raw
        for part in path.split("."):
            if not isinstance(cur, dict):
                return default
            cur = cur.get(part)
        return default if cur is None else cur

    return {
        "config_path": str(cfg_path) if cfg_path else "",
        "values": {k: _flat(k) for k in sorted(_EDITABLE)},
        "effective": {
            "server": cfg.server.model_dump(exclude={"client_keys", "admin_key"}),
            "pool": cfg.pool.model_dump(),
            "upstream": cfg.upstream.model_dump(exclude={"fingerprint"}),
            "accounts": cfg.accounts.model_dump(),
            "logging": cfg.logging.model_dump(),
            "models": cfg.models.model_dump(),
            "update": cfg.update.model_dump(),
            "desktop": cfg.desktop.model_dump(),
        },
        "admin_key": cfg.server.admin_key,
        "client_keys": [k.model_dump() for k in cfg.server.client_keys],
        "accounts_source": cfg.accounts.source,
        "choices": {path: [{"value": v, "label": lab, "desc": desc} for v, lab, desc in opts]
                    for path, opts in _CHOICES.items()},
        "models": _model_ids(state),
        "reasoning_guidance": DISCUSS_BEFORE_DIVERGING,
        "execution_pacing_guidance": EXECUTION_PACING,
    }


@router.put("/admin/dash/settings")
@_config_transaction
async def dash_settings_put(request: Request, body: dict = Body(...),
                            key: str = Depends(admin_key)) -> dict:
    """Persist settings and apply the account selection strategy live."""
    state = get_state(request)
    cfg_path = _config_path(state)
    if cfg_path is None:
        raise HTTPException(status_code=400, detail="no writable config.yaml found")

    values = body.get("values")
    if not isinstance(values, dict):
        raise HTTPException(status_code=400, detail="body must be {\"values\": {...}}")

    unknown = sorted(set(values) - set(_EDITABLE))
    if unknown:
        raise HTTPException(status_code=400,
                            detail=f"not editable: {', '.join(unknown)}")

    raw = _read_config_raw(cfg_path)
    if not raw:
        # An empty parse means unreadable/corrupt/missing — writing `raw`
        # back would replace the user's whole config.yaml with only the
        # edited key (next boot: default admin key, "accounts disappear").
        # Refuse and tell the user to fix the file first.
        raise HTTPException(
            status_code=409,
            detail="config.yaml is missing or unparsable — fix or restore it "
                   "before saving settings (saving now would wipe every "
                   "other key)")
    changed: list[str] = []
    for dotted, val in values.items():
        cast = _EDITABLE[dotted]
        try:
            if cast is bool and isinstance(val, str):
                if val.lower() not in ("1", "true", "yes", "on", "0", "false", "no", "off"):
                    raise ValueError()
                val = val.lower() in ("1", "true", "yes", "on")
            elif cast is bool:
                if not isinstance(val, bool):
                    raise ValueError()
            elif cast is int and (isinstance(val, bool) or not isinstance(val, (int, str))):
                raise ValueError()
            elif val is None or isinstance(val, (list, dict, bool)):
                raise ValueError()
            else:
                val = cast(val)
        except (TypeError, ValueError):
            raise HTTPException(status_code=400,
                                detail=f"{dotted}: cannot cast {val!r}") from None
        # range validation: a 0 or negative written straight into config.yaml
        # can deadlock the pool or break startup (pydantic ge=1 catches it
        # only at next boot — fail here instead)
        if cast in (int, float) and (val < 0 or not math.isfinite(val)):
            raise HTTPException(status_code=400,
                                detail=f"{dotted}: must be >= 0")
        if dotted == "models.default_effort" and val not in ("low", "high", "max"):
            raise HTTPException(status_code=400,
                                detail="models.default_effort must be low, high, or max")
        allowed = _CHOICES.get(dotted)
        if allowed and dotted != "server.host":     # host may be any name/address
            probe = val.upper() if dotted == "logging.level" else val
            if probe not in [c[0] for c in allowed]:
                raise HTTPException(status_code=400,
                                    detail=f"{dotted} must be one of: "
                                           f"{', '.join(c[0] for c in allowed)}")
            val = probe
        if dotted in ("models.default", "models.default_anthropic", "server.host",
                      "accounts.dir", "accounts.pool_file") and not val.strip():
            raise HTTPException(status_code=400, detail=f"{dotted} cannot be empty")
        if dotted in ("pool.max_in_flight_per_account", "upstream.max_attempts") and val < 1:
            raise HTTPException(status_code=400,
                                detail=f"{dotted} must be >= 1")
        if dotted == "pool.balance_poll_seconds" and val < 10:
            raise HTTPException(status_code=400,
                                detail="pool.balance_poll_seconds must be >= 10 "
                                       "(matches the startup validation; a lower "
                                       "value would refuse to boot next restart)")
        if dotted == "server.port" and not (0 <= val <= 65535):
            raise HTTPException(status_code=400,
                                detail="server.port must be 0-65535")
        if dotted == "server.port" and val == 0:
            raise HTTPException(status_code=400,
                                detail="server.port 0 (random) is not supported by the dashboard")
        cur = raw
        parts = dotted.split(".")
        for part in parts[:-1]:
            # a scalar config.yaml parent (e.g. `port: 8788` then "port.x")
            # must not 500 the dashboard
            node = cur.get(part)
            if not isinstance(node, dict):
                node = {}
                cur[part] = node
            cur = node
        if cur.get(parts[-1]) != val:
            cur[parts[-1]] = val
            changed.append(dotted)

    # Use the same full schema as startup before committing any changed file.
    # Report field names/reasons only: ValidationError strings can echo secrets.
    try:
        Config.model_validate(raw)
        validated = Config.model_validate(apply_config_env(raw))
    except ValueError as exc:
        errors = exc.errors(include_input=False) if hasattr(exc, "errors") else []
        detail = "; ".join(".".join(map(str, error["loc"])) + ": " + error["msg"] for error in errors)
        raise HTTPException(400, "Configuration validation failed: " + (detail or "invalid setting")) from None
    if changed:
        pacing = validated.models.pacing
        if any(k.startswith("models.pacing.") for k in changed) and pacing.min_gap_ms > pacing.max_gap_ms:
            raise HTTPException(400, "Shortest pause must be at most the longest pause")
        try:
            validated.server.validate_bind_policy()
        except RuntimeError as exc:
            raise HTTPException(400, str(exc)) from exc
        await asyncio.to_thread(_atomic_write_yaml, cfg_path, raw)
    if "pool.strategy" in values:
        state.cfg.pool.strategy = validated.pool.strategy
    if "models.default_effort" in values:
        # Reasoning effort is read per request from the live config, so no restart.
        state.cfg.models.default_effort = validated.models.default_effort
    if any(k.startswith("models.glm54_reasoning.") for k in values):
        state.cfg.models.glm54_reasoning = validated.models.glm54_reasoning
    if "pool.allow_token_refresh" in values:
        state.cfg.pool.allow_token_refresh = validated.pool.allow_token_refresh
    # The Windows shell holds this instance, so update it in place.
    for name in ("close_to_tray", "minimize_to_tray"):
        if f"desktop.{name}" in values:
            setattr(state.cfg.desktop, name, getattr(validated.desktop, name))
    return {"changed": changed, "restart_required": any(
        k not in ("pool.strategy", "models.default_effort", "pool.allow_token_refresh")
        and not k.startswith(("desktop.", "models.glm54_reasoning.")) for k in changed)}


@router.post("/admin/dash/import")
async def dash_import(request: Request, key: str = Depends(admin_key)) -> dict:
    """Snapshot every logged-in Zcode account into the accounts folder."""
    state = get_state(request)
    try:
        # Helpers live in paths.py (tkinter-free) — importing them directly
        # works from source AND from a packaged exe (gui.py only exists in the
        # compiled PYZ there, so reading its source off disk always failed).
        from .paths import _zcode_providers
        from .zcode_accounts import import_credentials
    except Exception as exc:  # pragma: no cover - headless build
        raise HTTPException(status_code=500,
                            detail=f"import helper unavailable: {exc}") from exc

    def _import():
        return import_credentials(_zcode_providers(), out_dir)

    try:
        out_dir = Path(state.cfg.accounts.dir)
        # file scanning + snapshot writes; keep them off the event loop
        result = await asyncio.to_thread(_import)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        log.warning("zcode import failed: %s", exc)
        raise HTTPException(status_code=500,
                            detail=f"import failed ({exc.__class__.__name__})") from exc
    return result


# ---- login with Zcode (CLI OAuth broker) -------------------------------- #

def _device_login(request: Request):
    """The in-flight DeviceLogin for this app state, if any."""
    return getattr(get_state(request), "device_login", None)


@router.post("/admin/dash/auth/login/start")
async def login_start(request: Request, key: str = Depends(admin_key)) -> dict:
    """Begin a device-code login: returns the code + URL for the user."""
    state = get_state(request)
    if state.cfg.accounts.source != "accounts_dir":
        raise HTTPException(status_code=400,
                            detail="login writes account snapshots; set "
                                   "accounts.source=accounts_dir first")
    existing = _device_login(request)
    if existing and ((getattr(existing, "_task", None) and not existing._task.done())
                     or existing.state in ("awaiting_user", "registering")):
        return existing.status()          # one flow at a time; idempotent start
    from .device_auth import DeviceLogin

    async def _add_and_probe(account):
        """New account: join the pool, then settle balance/paid-lane/plan now —
        a login that replaced an exhausted account must not read 'available'."""
        await state.pool.upsert(account)
        await state.pool.enable(account.id)
        try:
            canonical = await state.pool.find(account.id)
            if canonical is not None:
                await state.tokens.check_account(canonical)
        except Exception:
            log.warning("post-login account check failed for %s", account.id)

    login = DeviceLogin(Path(state.cfg.accounts.dir),
                        on_account=_add_and_probe, base_url=state.cfg.upstream.base_url,
                        fingerprint=state.cfg.upstream.fingerprint)
    state.device_login = login
    task = asyncio.create_task(login.run(), name="device-login")
    login._task = task
    # wait (briefly) for the code so the UI can show it immediately
    try:
        await asyncio.wait_for(login._ready.wait(), timeout=20)
    except asyncio.TimeoutError:
        pass
    return login.status()


@router.get("/admin/dash/auth/login/status")
async def login_status(request: Request, key: str = Depends(admin_key)) -> dict:
    login = _device_login(request)
    if login is None:
        return {"state": "idle"}
    status = login.status()
    # a finished login has already been persisted + pooled inside run();
    # surface the resulting account id so the UI can refresh the table
    if login.state == "done" and login.snapshot_path is not None:
        status["snapshot"] = login.snapshot_path.name
    return status


@router.post("/admin/dash/auth/login/cancel")
async def login_cancel(request: Request, key: str = Depends(admin_key)) -> dict:
    login = _device_login(request)
    if login is None:
        return {"state": "idle"}
    login.cancel()
    task = getattr(login, "_task", None)
    if task is not None and not task.done():
        try:
            await asyncio.wait_for(task, timeout=2.0)
        except (asyncio.TimeoutError, asyncio.CancelledError, Exception):
            pass
    return login.status()


@router.get("/admin/dash/zcode-status")
async def dash_zcode_status(request: Request, key: str = Depends(admin_key)) -> dict:
    """Installed/running/logged-in status of the desktop Zcode app."""
    get_state(request)
    from .zcode_detect import detect_zcode
    # tasklist + registry reads can block for seconds; never on the event loop
    status = await asyncio.to_thread(detect_zcode)
    chip, kind = status.as_chip()
    return {
        "installed": status.installed,
        "running": status.running,
        "logged_in": status.logged_in,
        "install_path": status.install_path,
        "version": status.version,
        "email": status.email,
        "account_id": status.account_id,
        "expires_at_ms": status.expires_at_ms,
        "token_valid": status.token_valid,
        "detail": chip,
        "chip_kind": kind,
    }


def _shutdown_callback(request: Request):
    callback = getattr(getattr(getattr(request, "app", None), "state", None), "request_shutdown", None)
    if callback is None:
        raise HTTPException(409, "Stop the gateway using its process manager")
    return callback


@router.post("/admin/dash/shutdown")
async def dash_shutdown(request: Request, key: str = Depends(admin_key)):
    """Send the response before asking the server to shut down."""
    callback = _shutdown_callback(request)
    return JSONResponse({"stopping": True, "note": "the gateway is shutting down"},
                        background=BackgroundTask(callback))


def _update_identity(status):
    return status.get("latest"), status.get("download_url"), status.get("checksum_url")


def _update_phase(state, status):
    phase = getattr(state, "update_phase", "idle")
    if phase == "ready" and getattr(state, "staged_update", None) != _update_identity(status):
        return "idle"
    return phase


def _activity_finished(request: Request, kind: str, ok: bool) -> None:
    # Activity tracking is advisory: a missing app state must never turn a
    # finished download or deploy into a 500.
    shell = getattr(getattr(request, "app", None), "state", None)
    if shell is None:
        return
    outcomes = getattr(shell, "activity_outcomes", None)
    if outcomes is None:
        outcomes = shell.activity_outcomes = {}
    outcomes[kind] = (time.monotonic(), ok)


@router.get("/admin/dash/activity")
async def dashboard_activity(request: Request, key: str = Depends(admin_key)) -> dict:
    state = get_state(request)
    shell = request.app.state
    manager = getattr(state, "generator", None)
    setup = getattr(manager, "env_setup", None) or getattr(state, "_env_setup", None)
    setup_state = setup.state if setup else "idle"
    updater = getattr(state, "updater", None)
    phase = _update_phase(state, updater.status if updater else {})
    running = {"setup": setup_state == "installing", "inbox": bool(getattr(shell, "inbox_checks", 0)),
               "mail": bool(getattr(shell, "mail_deploys", 0)), "update": phase in ("downloading", "applying")}
    outcomes = getattr(shell, "activity_outcomes", {})
    activity = {kind: "running" for kind, active in running.items() if active}
    for kind, (when, ok) in outcomes.items():
        if kind not in activity and time.monotonic() - when < 120:
            activity[kind] = "done" if ok else "failed"
    if setup_state in ("done", "failed") and setup.finished_at and time.time() - setup.finished_at < 120:
        activity["setup"] = setup_state
    attention = []
    webview = getattr(shell, "desktop_webview", {})
    if webview.get("status") in ("missing", "error"):
        attention.append("webview")
    if setup_state == "failed":
        attention.append("setup")
    if manager is not None:
        mail = manager.mail_config()
        if mail.get("routing_pending") and not mail.get("routing_in_use_done"):
            attention.append("routing")
        if mail.get("inbox_url") and mail.get("inbox_secret_set") and not mail.get("inbox_ok"):
            attention.append("inbox")
    if phase == "ready":
        attention.append("update")
    return {"activity": activity, "attention": attention}


@router.get("/admin/dash/update/status")
async def update_status(request: Request, key: str = Depends(admin_key)) -> dict:
    """Cached update check result (never hits GitHub from this route)."""
    state = get_state(request)
    updater = getattr(state, "updater", None)
    if updater is None:
        return {"update_available": False, "checked_at": None}
    status = updater.status
    phase = _update_phase(state, status)
    return {**status, "updater_phase": phase, "downloaded": phase == "ready"}


@router.post("/admin/dash/update/check")
async def update_check(request: Request, key: str = Depends(admin_key)) -> dict:
    """Force a fresh check now (one GitHub round-trip)."""
    state = get_state(request)
    updater = getattr(state, "updater", None)
    if updater is None:
        raise HTTPException(status_code=503, detail="updater not running")
    status = await updater.check(force=True)
    phase = _update_phase(state, updater.status)
    return {**status, "updater_phase": phase, "downloaded": phase == "ready"}


@router.post("/admin/dash/update/download")
async def update_download(request: Request, key: str = Depends(admin_key)) -> dict:
    """Download the new exe next to the running one (exe builds only)."""
    state = get_state(request)
    _windows_update_only()
    _require_newer_update(state)
    updater = getattr(state, "updater", None)
    status = updater.status if updater else {}
    phase = _update_phase(state, status)
    if phase in ("downloading", "applying"):
        raise HTTPException(409, "An update operation is already in progress")
    if phase == "ready":
        from . import updater as updater_mod
        staged = updater_mod.exe_dir() / updater_mod.NEW_EXE_NAME
        if staged.is_file():
            return {"downloaded": str(staged), "size": staged.stat().st_size}
    identity = _update_identity(status)
    url = status.get("download_url")
    if not (status.get("update_available") and url):
        raise HTTPException(status_code=400, detail="no update available")
    from . import updater as updater_mod
    state.staged_update = None
    state.update_phase = "downloading"
    try:
        path = await updater_mod.download_update(url, status.get("checksum_url"))
    except asyncio.CancelledError:
        state.update_phase = "idle"
        raise
    except RuntimeError as exc:
        state.update_phase = "idle"
        _activity_finished(request, "update", False)
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        state.update_phase = "idle"
        _activity_finished(request, "update", False)
        raise HTTPException(status_code=502,
                            detail=f"download failed ({exc.__class__.__name__})") \
            from exc
    if identity != _update_identity(updater.status):
        state.update_phase = "idle"
        raise HTTPException(409, "A different release is available; download it before applying")
    state.staged_update = identity
    state.update_phase = "ready"
    _activity_finished(request, "update", True)
    return {"downloaded": str(path), "size": path.stat().st_size}


@router.post("/admin/dash/update/apply")
async def update_apply(request: Request, key: str = Depends(admin_key)) -> dict:
    """Swap in the downloaded exe and relaunch (exe builds only)."""
    state = get_state(request)
    _windows_update_only()
    _require_newer_update(state)
    phase = getattr(state, "update_phase", "idle")
    if phase in ("downloading", "applying"):
        raise HTTPException(409, "An update operation is already in progress")
    # Close admission before checking active work; a concurrent Start request
    # cannot slip in while the binary is being hashed/prepared off-thread.
    state.update_phase = "applying"
    try:
        await _check_update_idle(state)
    except Exception:
        state.update_phase = phase
        raise
    from . import updater as updater_mod
    status = state.updater.status
    if phase != "ready" or getattr(state, "staged_update", None) != _update_identity(status):
        state.update_phase = "idle"
        raise HTTPException(409, "Download the current release before applying")
    try:
        callback = _shutdown_callback(request)
    except HTTPException:
        state.update_phase = phase
        raise
    try:
        await asyncio.to_thread(updater_mod.apply_update, updater_mod.exe_dir() / updater_mod.NEW_EXE_NAME,
                                config_path=getattr(state.cfg, "_config_file", None))
    except RuntimeError as exc:
        state.staged_update = None
        state.update_phase = "idle"
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception:
        state.update_phase = "ready"
        raise HTTPException(500, "Could not prepare the updater; application was not stopped") from None
    return JSONResponse({"applying": True, "note": "the gateway will drain and restart"},
                        background=BackgroundTask(callback))


def _windows_update_only() -> None:
    if not getattr(sys, "frozen", False) or os.name != "nt":
        raise HTTPException(400, "In-app updates require the Windows exe. On Linux use sudo autozcoder update.")


def _require_newer_update(state) -> None:
    from . import __version__
    from .updater import is_newer
    checker = getattr(state, "updater", None)
    status = checker.status if checker else {}
    if not status.get("update_available") or not is_newer(status.get("latest", ""), __version__):
        raise HTTPException(409, "No newer release available; same-version updates and downgrades are blocked")


async def _check_update_idle(state) -> None:
    """Never silently discard generation or streaming work for an update."""
    if getattr(state, "active_inference", 0):
        raise HTTPException(409, "Requests are active; wait before applying an update")
    pool = await state.pool.snapshot()
    if any(account.get("in_flight", 0) for account in pool.get("detail", [])):
        raise HTTPException(409, "Requests are active; wait before applying an update")
    manager = getattr(state, "generator", None)
    if manager is None:
        return
    auto = getattr(manager, "auto_generate", None)
    if auto and auto.status().get("status") in ("preparing", "running", "paused", "stopping"):
        raise HTTPException(409, "Stop Auto Generate before applying an update")
    if getattr(manager, "_claim_all_running", False):
        raise HTTPException(409, "Stop the claim batch before applying an update")
    lock = getattr(manager, "_lock", None)
    if lock is not None:
        with lock:
            workers = list(manager.workers.values())
            claims = list(manager.claims.values())
    else:
        workers = list(manager.workers.values())
        claims = list(manager.claims.values())
    if any(not worker.done.is_set() for worker in workers) or any(job.alive() for job in claims) or manager.checker.alive():
        raise HTTPException(409, "Generator, claim or proxy-check jobs are active; stop them before applying an update")


@router.get("/admin/dash/logs")
async def dash_logs(request: Request, limit: int = 300, level: str = "",
                    q: str = "", key: str = Depends(admin_key)) -> dict:
    """Recent log lines from the in-process ring buffer.

    `q` (optional) case-insensitively filters logger+message — the live log
    viewer's search box."""
    state = get_state(request)
    buf: LogBuffer | None = getattr(state, "log_buffer", None)
    if buf is None:
        return {"records": [], "note": "log buffer not attached"}
    records = buf.tail(limit=max(1, min(limit, 1000)), level=level)
    if q:
        needle = q.lower()
        records = [r for r in records
                   if needle in r.get("message", "").lower()
                   or needle in r.get("logger", "").lower()]
    return {"records": records}


@router.get("/admin/dash/analytics")
async def dash_analytics(request: Request, hours: int = 24,
                         key: str = Depends(admin_key)) -> dict:
    """Pro analytics: hourly series, latency percentiles, error breakdown,
    per-key usage, account burn-down. All from the existing sqlite ledger."""
    state = get_state(request)
    hours = max(1, min(hours, 168))
    window = hours * 3600
    series = await asyncio.to_thread(state.store.hourly_series, hours)
    lat = await asyncio.to_thread(state.store.latency_percentiles, window)
    errors = await asyncio.to_thread(state.store.error_breakdown, window)
    keys = await asyncio.to_thread(state.store.by_client_key, window)
    summary = await asyncio.to_thread(state.store.summary, window)
    # account burn-down: usage per account in-window joined with pool state
    snapshot = await state.pool.snapshot()
    by_acct = {a["id"]: a for a in (snapshot.get("detail") or [])}
    for k in keys:
        pass  # keys are client keys, not accounts — kept separate on purpose
    burn = []
    for row in summary.get("by_account", []):
        aid = row.get("account_id") or "?"
        pub = by_acct.get(aid) or {}
        burn.append({
            "account_id": aid,
            "email": pub.get("email", ""),
            "state": pub.get("state", ""),
            "requests": row.get("requests", 0),
            "tokens": row.get("tokens", 0),
            "expires_in_s": pub.get("expires_in_s"),
        })
    return {"hours": hours, "series": series, "latency": lat,
            "errors": errors, "by_key": keys, "summary": summary,
            "accounts": burn}


@router.get("/admin/dash/analytics/overview")
async def analytics_overview(request: Request, range: str = "24h",
                             key: str = Depends(admin_key)) -> dict:
    state = get_state(request)
    if range not in ("1h", "6h", "24h", "7d", "30d", "all"):
        raise HTTPException(status_code=400, detail="Unsupported analytics range")
    result = await asyncio.to_thread(state.store.analytics_overview, range)
    pool = await state.pool.snapshot()
    accounts = {a["id"]: a for a in pool.get("detail", [])}
    for row in result["by_account"]:
        current = accounts.get(row["account_id"], {})
        row.update(email=current.get("email", ""), state=current.get("state", ""),
                   expires_in_s=current.get("expires_in_s"))
    return result


# --------------------------------------------------------------------------- #
# notifications
# --------------------------------------------------------------------------- #

@router.get("/admin/dash/notifications")
async def dash_notifications(request: Request, since: int = 0,
                             key: str = Depends(admin_key)) -> dict:
    """Events for the bell + panel. `since` enables incremental polling."""
    state = get_state(request)
    return {"events": state.notifications.list(since_id=since),
            "state": state.notifications.unread_state()}


@router.post("/admin/dash/notifications/emit")
async def dash_notifications_emit(request: Request, body: dict = Body(...),
                                  key: str = Depends(internal_or_admin)) -> dict:
    """Emit an event from spawned generator workers (they carry the per-run
    internal token, not the admin key). Loopback-only by token semantics."""
    category = str(body.get("category") or "generator")[:40]
    message = str(body.get("message") or "")[:300]
    level = str(body.get("level") or "info")
    get_state(request).notifications.emit(category, message, level=level)
    return {"ok": True}


@router.post("/admin/dash/notifications/clear")
async def dash_notifications_clear(request: Request,
                                   key: str = Depends(admin_key)) -> dict:
    get_state(request).notifications.clear()
    return {"ok": True}


@router.get("/admin/dash/server")
async def dash_server(request: Request, key: str = Depends(admin_key)) -> dict:
    """Server + config info the dashboard header and Settings tab need."""
    state = get_state(request)
    cfg = state.cfg
    cfg_path = _config_path(state)
    return {
        "host": cfg.server.host, "port": cfg.server.port,
        "config_path": str(cfg_path) if cfg_path else "",
        "accounts_dir": cfg.accounts.dir,
        "accounts_source": cfg.accounts.source,
        "strategy": cfg.pool.strategy,
        "version": __import__("zcode_gateway").__version__,
        "endpoints": {
            "openai": "/v1/chat/completions",
            "anthropic": "/v1/messages",
            "models": "/v1/models",
        },
        "admin_key": cfg.server.admin_key,
        "client_keys": [k.model_dump() for k in cfg.server.client_keys],
        "cwd": os.getcwd(),
        "started_hint": "the gateway process; restart applies settings edits",
    }


# ---- account generator (ZCODEAUTO integration) ----------------------------- #

def _referral_needs_finish(zjwt: str) -> bool:
    """True when the invite chain is at 2/3 — bound + login done, message still
    blocked by risk control (405/3012). Those accounts can be completed later."""
    try:
        from .generator import resolve_zcodeauto_dir
        gen_dir, _checked = resolve_zcodeauto_dir("")
        if gen_dir is None:
            return False
        sys.path.insert(0, str(gen_dir))
        from invite_claim import referral_summary
        s = referral_summary(zjwt, log=lambda *a: None) or {}
        t = s.get("tasks") or {}
        return bool(t.get("referral_bind_code")) and not t.get("send_message")
    except Exception:
        return False


def _start_referral_finisher(mgr, interval_sec: int = 600) -> None:
    """Background loop: retry the pending send_message task until the 100M
    referral reward issues. Mirrors the relay's stance that 3012 is transient."""
    if getattr(mgr, "_finisher_started", False):
        return
    mgr._finisher_started = True
    stop = threading.Event()

    def _loop():
        while not stop.wait(interval_sec):
            try:
                pending = mgr.pending_referrals()
                if not pending:
                    continue
                sys.path.insert(0, str(mgr.gen_dir))
                from invite_claim import send_one_message, referral_summary
                for email, zjwt in list(pending.items()):
                    try:
                        s = referral_summary(zjwt, log=lambda *a: None) or {}
                        tasks = s.get("tasks") or {}
                        if tasks.get("send_message") or s.get("issued"):
                            mgr.remove_pending_referral(email)
                            log.info("generator: 100M referral already complete for %s", email)
                            continue
                        if tasks.get("referral_bind_code"):
                            if send_one_message(zjwt, log=lambda *a: None):
                                mgr.remove_pending_referral(email)
                                log.info("generator: 100M referral FINISHED for %s "
                                         "(message sent, reward issued)", email)
                            else:
                                log.debug("generator: referral message still blocked for %s", email)
                    except Exception:
                        log.debug("generator: referral retry failed for %s", email, exc_info=True)
            except Exception:
                log.exception("generator: referral finisher loop error")

    threading.Thread(target=_loop, name="referral-finisher", daemon=True).start()


def _find_zcodeauto(state) -> tuple[Path | None, list[Path]]:
    """Resolve the generator folder (the one holding main.py)."""
    from .generator import resolve_zcodeauto_dir
    root, checked = resolve_zcodeauto_dir(state.cfg.generator.zcodeauto_dir)
    return root, checked


@router.get("/admin/dash/generator/locate")
async def generator_locate_get(request: Request, key: str = Depends(admin_key)) -> dict:
    """Is the generator reachable, and where did we look? Drives the setup card."""
    state = get_state(request)
    root, checked = _find_zcodeauto(state)
    return {
        "found": root is not None,
        "path": str(root) if root else "",
        "root": str(root.parent) if root else "",
        "configured": state.cfg.generator.zcodeauto_dir or "",
        "enabled": bool(state.cfg.generator.enabled),
        "candidates": [str(c) for c in checked[:40]],
        "running": getattr(state, "generator", None) is not None,
    }


@router.post("/admin/dash/generator/locate")
@_config_transaction
async def generator_locate_set(request: Request, body: dict = Body(default={}),
                               key: str = Depends(admin_key)) -> dict:
    """Point the gateway at the generator (or auto-detect) and apply it live —
    no config.yaml editing, no restart."""
    state = get_state(request)
    from .generator import resolve_zcodeauto_dir, _gen_dir_under
    explicit = str(body.get("path") or "").strip()

    if explicit:
        # accept the generator folder itself, or a root that contains it
        gen = _gen_dir_under(Path(explicit))
        if gen is None:
            raise HTTPException(
                status_code=400,
                detail=f"no main.py under '{explicit}' — pick the generator "
                       f"folder (the one containing main.py + config.py)")
        root, checked = gen, [Path(explicit)]
    else:
        root, checked = _find_zcodeauto(state)
        if root is None:
            raise HTTPException(
                status_code=404,
                detail="generator not found automatically — enter its folder "
                       "path (the one containing main.py)")

    # persist + apply in memory (atomic write: tmp + replace, same shape as
    # the settings PUT — a crash mid-write used to truncate config.yaml)
    cfg_path = _config_path(state)
    if cfg_path is not None:
        raw = _read_config_raw(cfg_path)
        if not raw:
            raise HTTPException(status_code=409,
                                detail="config.yaml is missing or unparsable; restore it before locating the generator")
        gen = raw.setdefault("generator", {})
        if not isinstance(gen, dict):
            raise HTTPException(status_code=409, detail="config.yaml generator section must be an object")
        gen["zcodeauto_dir"] = str(root)
        gen["enabled"] = True
        await asyncio.to_thread(_atomic_write_yaml, cfg_path, raw)
    state.cfg.generator.zcodeauto_dir = str(root)
    state.cfg.generator.enabled = True
    # rebuild the manager so the change takes effect immediately
    old = getattr(state, "generator", None)
    if old is not None:
        def _teardown_old() -> None:
            scheduler = getattr(state, "claim_scheduler", None)
            if scheduler is not None:
                scheduler.stop()
            old.shutdown()
        try:
            await asyncio.to_thread(_teardown_old)
        except Exception:
            log.warning("generator: could not fully stop the previous manager",
                        exc_info=True)
        state.claim_scheduler = None
    state.generator = None
    if state.cfg.claims.daily_enabled:
        _start_daily_scheduler(state)
    return {"ok": True, "path": str(root), "found": True, "applied": "live"}


def _qualifying_start_balance(raw: dict, now: float) -> bool:
    """Require spendable quota belonging to an active current Start Plan."""
    from .quota import parse_balance
    def accepted(plan_id):
        return str(plan_id or "").startswith("zcode-v3-start-plan-") and plan_id not in (
            "zcode-v3-start-plan-1024", "zcode-v3-start-plan-500m")
    current = [plan for plan in raw.get("plans", []) if isinstance(plan, dict)
               and accepted(plan.get("plan_id")) and plan.get("status") == "active"]
    for plan in current:
        scoped = {"plans": [plan], "balances": [bucket for bucket in raw.get("balances", [])
                  if isinstance(bucket, dict) and bucket.get("user_plan_id") == plan.get("user_plan_id")
                  and plan.get("user_plan_id")]}
        # A qualification needs a real current balance, not a fallback grant.
        scoped["plans"] = [{**plan, "entitlements": []}]
        plans, quotas = parse_balance(scoped, now)
        if not plans:
            continue
        parsed = plans[0]
        if (parsed.get("starts_at") or 0) > now or (parsed.get("ends_at") and parsed["ends_at"] <= now):
            continue
        if any(float(bucket.get("remaining") or 0) > 0 and (bucket.get("starts_at") or 0) <= now
               and (not bucket.get("resets_at") or bucket["resets_at"] > now)
               for bucket in quotas.values()):
            return True
    return False


def _active_start_plan(raw: dict, now: float):
    """The active, in-window Start Plan row, if one exists."""
    for plan in raw.get("plans", []):
        if not isinstance(plan, dict) or plan.get("status") != "active":
            continue
        pid = str(plan.get("plan_id") or "")
        if not pid.startswith("zcode-v3-start-plan-") or pid in (
                "zcode-v3-start-plan-1024", "zcode-v3-start-plan-500m"):
            continue
        if (plan.get("starts_at") or 0) > now:
            continue
        if plan.get("ends_at") and plan["ends_at"] <= now:
            continue
        return plan
    return None


def _qualifies_start(raw: dict, now: float) -> bool:
    """Qualification gate: a spendable bucket, or a live Start Plan whose grant
    has not been written as a bucket yet. An account that just found the plan
    already active never gets a new grant and its bucket can lag the plan by a
    few seconds. Manual registration has always accepted the plan alone; Auto
    Generate must too, or a healthy account is filed as `no_plan`.

    A bucket that exists but is drained (remaining 0) is NOT qualified — that is
    an exhausted plan, not a lagging grant.
    """
    if _qualifying_start_balance(raw, now):
        return True
    plan = _active_start_plan(raw, now)
    if not plan:
        return False
    owner = plan.get("user_plan_id")
    return not any(isinstance(bucket, dict) and owner
                   and bucket.get("user_plan_id") == owner for bucket in raw.get("balances", []))


def _auto_plan_gate(plan_info, hinted: bool):
    """Validate a plan read for an auto attempt.

    Returns ``(plans, chosen_plan, error)``. An empty plan list with no error
    means the caller should leave the account for the catch-up scan. A worker
    that already verified a Start Plan keeps that evidence when this re-read
    comes back empty or failed.
    """
    plan_info = plan_info if isinstance(plan_info, dict) else {}
    plans = list(plan_info.get("plans") or [])
    if not plans:
        if not hinted:
            return [], "", None
        plans = ["zcode-v3-start-plan-0817"]
    elif not hinted:
        from plan_check import is_start_plan
        if plan_info.get("code") != 0 or not any(is_start_plan(p) for p in plans):
            return plans, "", {"qualified": False, "category": "no_plan",
                               "error": "No active Starter/Start Plan verified"}
    chosen = next((p for p in plans if str(p).startswith("zcode-v3-start-plan-")
                   and p != "zcode-v3-start-plan-1024"), plans[0] if plans else "")
    return plans, chosen, None


def _generator(request: Request):
    return _generator_for_state(get_state(request))


def _start_daily_scheduler(state) -> None:
    try:
        _generator_for_state(state)
    except HTTPException as exc:
        log.warning("daily scheduler unavailable: %s", exc.detail)
    except Exception:
        log.exception("daily scheduler could not start")


def _generator_data_dir(gen_dir: Path) -> Path:
    from .paths import app_dir, base_dir
    checkout = app_dir()
    if getattr(sys, "frozen", False):
        return (base_dir() if sys.platform == "win32" else checkout) / "generator-data"
    if (checkout / ".git").is_dir() and gen_dir.resolve() == (checkout / "generator").resolve():
        return base_dir() / "generator-data"
    return gen_dir / "output"


def _start_saved_vpns(state) -> None:
    try:
        gen_dir, _ = _find_zcodeauto(state)
        if gen_dir is None:
            return
        path = _generator_data_dir(gen_dir) / "vpn.json"
        if not path.is_file():
            return
        config = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(config, dict):
            return
        for kind in ("psiphon", "surfshark"):
            options = config.get(kind)
            if isinstance(options, dict) and options.get("enabled", True) and options.get("autoStart"):
                _generator_for_state(state)
                break
    except Exception:
        log.exception("generator: saved exit networks could not start")


def _generator_for_state(state):
    """Initialize the manager on first use or at boot for a daily schedule."""
    if getattr(state, "update_phase", "idle") == "applying":
        raise HTTPException(409, "Gateway is preparing an update; no new generator work can start")
    mgr = getattr(state, "generator", None)
    if mgr is None:
        try:
            child_origin, child_ca = state.cfg.server.child_connection()
        except (ValueError, OSError) as exc:
            raise HTTPException(status_code=409, detail=f"invalid generator callback configuration: {exc}") from exc
        gen_dir, checked = _find_zcodeauto(state)
        if gen_dir is None:
            hint = "; ".join(str(c) for c in checked[:5])
            raise HTTPException(
                status_code=404,
                detail="generator not found — open the Generator tab and click "
                       f"'Locate generator'. Looked in: {hint}"
                       + (" …" if len(checked) > 5 else ""))
        main_loop = asyncio.get_running_loop()

        async def _settle_new_account(account_id: str) -> None:
            """A generator account just joined the pool: pull its plan and quota
            now, instead of showing an empty row until the next balance poll."""
            try:
                pooled = await state.pool.find(account_id)
                if pooled is not None:
                    await state.tokens.check_account(pooled)
            except Exception:
                log.warning("generator: quota refresh failed for new account %s",
                            account_id, exc_info=True)

        def _register_account_impl(info: dict):
            """Worker finished with a new account: mint its zcodeJWT via the
            ZCODEAUTO device flow, write an accounts_dir snapshot and upsert
            into the pool — the same path a manual import takes.

            Runs in the worker's pump thread; pool mutations are scheduled onto
            the gateway's main event loop."""
            email = info.get("email") or ""
            chat_token = info.get("chat_token") or ""
            auto = bool(info.get("auto_generate"))
            # The worker's own plan check saw a live Start Plan; its balance read
            # can still fail transiently right after the grant, so a re-read here
            # must not override that evidence with empty data.
            hinted = auto and bool(info.get("starter") or info.get("start_plan"))
            cancelled = info.get("cancelled", lambda: False)
            def cancelled_result():
                return {"qualified": False, "category": "stopped", "error": "Registration cancelled"}
            if auto and cancelled():
                return cancelled_result()
            if not chat_token or not chat_token.startswith("eyJ"):
                return
            try:
                sys.path.insert(0, str(gen_dir))
                from plan_check import get_zcode_jwt, get_plan
                from .accounts_dir_bridge import mint_and_register
                # Both steps hit the same flaky edge as the worker (a bare 502
                # with an empty body). A single failure used to drop the
                # account silently: no snapshot, no registered marker. Retry,
                # and on a plan that hasn't propagated yet leave it UNMARKED so
                # the start-up catch-up scan can pick it up later.
                import time as _time
                zjwt = None
                for attempt in range(1, 4):
                    if auto and cancelled():
                        return cancelled_result()
                    try:
                        zjwt = get_zcode_jwt(chat_token, log=lambda *a: None,
                                             refresh_cookie=info.get("refresh_cookie") or "")
                    except Exception as exc:
                        # transient network failure: cost ONE attempt, not all
                        # three (an escaping exception used to jump straight
                        # to the outer handler and drop the account).
                        log.warning("generator: zcodeJWT mint error for %s "
                                    "(attempt %d/3): %s", email, attempt,
                                    type(exc).__name__)
                        zjwt = None
                    if zjwt:
                        break
                    log.warning("generator: no zcodeJWT for %s (attempt %d/3)",
                                email, attempt)
                    if attempt < 3:
                        _time.sleep(3)
                if not zjwt:
                    log.warning("generator: %s left unregistered — retried, will "
                                "be picked up by the catch-up scan", email)
                    return
                plans = []
                plan_info = None
                for attempt in range(1, 4):
                    if auto and cancelled():
                        return cancelled_result()
                    try:
                        plan_info = get_plan(zjwt) or {}
                    except Exception as exc:
                        log.warning("generator: plan read error for %s "
                                    "(attempt %d/3): %s", email, attempt,
                                    type(exc).__name__)
                        plan_info = {}
                    plans = plan_info.get("plans") or []
                    if plans:
                        break
                    if attempt < 3:
                        _time.sleep(3)
                if auto:
                    plans, chosen_plan, plan_error = _auto_plan_gate(plan_info, hinted)
                    if plan_error:
                        return plan_error
                    if not plans:
                        log.info("generator: %s has no plan after retries — leaving "
                                 "it for the catch-up scan", email)
                        return
                    if not plan_info.get("plans"):
                        log.info("generator: %s plan read empty; trusting the worker's "
                                 "verified Start Plan", email)
                        plan_info = {}
                    # The run must count a NEW provider identity, not a duplicate
                    # token for an account already loaded before registration.
                    from .zcode_detect import jwt_claims
                    identity = jwt_claims(zjwt)
                    ident = identity.get("user_id") or identity.get("sub")
                    if not ident:
                        return {"qualified": False, "category": "registration_error", "error": "Account identity missing"}
                    prior = asyncio.run_coroutine_threadsafe(state.pool.find(ident), main_loop).result(timeout=20)
                    if prior:
                        return {"qualified": False, "category": "duplicate", "account_id": ident}
                else:
                    chosen_plan = next((p for p in plans
                                        if str(p).startswith("zcode-v3-start-plan-")
                                        and p != "zcode-v3-start-plan-1024"),
                                       plans[0] if plans else "")
                if auto and cancelled():
                    return cancelled_result()
                if auto:
                    if not hinted:
                        if not _qualifies_start(plan_info.get("raw") or {}, time.time()):
                            return {"qualified": False, "category": "no_plan", "error": "No active Start Plan or spendable balance"}
                    run_id, attempt_id = info.get("auto_run_id"), info.get("auto_attempt_id")
                    if not run_id or not attempt_id:
                        return {"qualified": False, "category": "registration_error", "error": "Registration receipt identity missing"}
                account = mint_and_register(
                    state.cfg.accounts.dir, email, zjwt,
                    state.cfg.upstream.fingerprint.device_mid,
                    plan=chosen_plan, password=info.get("password"),
                    refresh_cookie=info.get("refresh_cookie") or "")
                if account:
                    log.info("generator: %s joined the pool (plan=%s)", email, chosen_plan)
                    fut = asyncio.run_coroutine_threadsafe(
                        state.pool.upsert(account), main_loop)
                    fut.result(timeout=30)
                    if auto:
                        checked = asyncio.run_coroutine_threadsafe(_verify_auto_account(account.id, plan_info.get("raw"), hinted), main_loop).result(timeout=20)
                        if not checked:
                            return {"qualified": False, "category": "registration_error",
                                    "error": "Saved account needs a fresh successful plan/quota check"}
                        if cancelled():
                            return {"qualified": False, "category": "stopped", "error": "Account saved during stop; excluded from run goal"}
                        mgr.mark_registered(email)
                        from .accounts_dir import save_account_snapshot
                        # Publish the qualification receipt only after a valid
                        # Start-plan-owned balance and canonical pool insertion.
                        save_account_snapshot(Path(state.cfg.accounts.dir), {
                            "account_id": account.id, "auto_run_id": run_id,
                            "auto_attempt_id": attempt_id, "auto_qualified": "true",
                        })
                        mgr.record_auto_registration(run_id, attempt_id, account.id)
                    # quota/plan refresh is network-bound and best-effort: fire and
                    # forget, so a slow upstream can never fail the registration
                    if not auto:
                        asyncio.run_coroutine_threadsafe(
                            _settle_new_account(account.id), main_loop)
                        try:
                            mgr.mark_registered(email)
                        except Exception:
                            log.warning("could not save registration ledger", exc_info=True)
                    # 2/3 referral (bind ok, message blocked by risk control):
                    # remember it so the background finisher can complete it
                    if not auto and chosen_plan != "zcode-v3-start-plan-referral":
                        try:
                            if _referral_needs_finish(zjwt):
                                mgr.add_pending_referral(email, zjwt)
                                log.info("generator: %s queued for 100M referral "
                                         "finish (message task pending)", email)
                        except Exception:
                            log.exception("generator: referral queue check failed")
                    if auto:
                        return {"qualified": True, "category": "qualified", "account_id": account.id}
            except Exception:
                log.exception("generator: pool registration failed for %s", email)
                if auto:
                    return {"qualified": False, "category": "registration_error", "error": "Provider verification or account registration failed"}

        def register_account(info: dict):
            if not info.get("auto_generate"):
                return _register_account_impl(info)
            sys.path.insert(0, str(gen_dir))
            from plan_check import request_route
            with request_route(info.get("registration_proxy") or None):
                return _register_account_impl(info)

        async def _verify_auto_account(account_id: str, raw: dict, hint: bool = False) -> bool:
            account = await state.pool.find(account_id)
            if account is None:
                return False
            now = time.time()
            if not isinstance(raw, dict) or not raw.get("plans"):
                account.plan_checked_at = now
                account.has_plan = bool(hint)
                return bool(hint)
            from .quota import parse_balance
            plans, quotas = parse_balance(raw, now)
            account.notes.update(plans=plans, quotas=quotas)
            account.notes.pop("quota_check_error", None)
            account.balance_checked_at = account.plan_checked_at = now
            account.has_plan = account.plan_active(now)
            return _qualifies_start(raw, now) or hint

        from .generator import GeneratorManager, claim_result_landed
        gc = state.cfg.generator
        data_dir = _generator_data_dir(gen_dir)
        mgr = GeneratorManager(gen_dir, on_account=register_account,
                               python_exe=getattr(gc, "python_exe", ""),
                               data_dir=data_dir,
                               captcha_tickets=getattr(gc, "captcha_tickets", 0),
                               captcha_ticket_ttl=getattr(
                                   gc, "captcha_ticket_ttl_seconds", 75))
        from .claim_schedule import ClaimScheduler
        cc = getattr(state.cfg, "claims", None)
        claim_mode = ("proxy" if str(getattr(cc, "daily_mode", "direct")).lower() == "proxy"
                      else "direct")
        scheduler = ClaimScheduler(
            run=lambda: mgr.start_claim_all(mode=claim_mode),
            enabled=bool(getattr(cc, "daily_enabled", False)),
            daily_time=getattr(cc, "daily_time", "19:02"),
            utc_offset_hours=float(getattr(cc, "daily_utc_offset_hours", 8.0)),
            state_path=data_dir / "claim_schedule.json")
        mgr.claim_scheduler = scheduler
        existing_setup = getattr(state, "_env_setup", None)
        if existing_setup is not None:
            mgr.env_setup = existing_setup
            existing_setup.on_python = mgr._adopt_python
            if existing_setup.python_exe:
                mgr._adopt_python(existing_setup.python_exe)

        def _claim_settle(job) -> None:
            """A claim job just finished: if it claimed, revive + re-settle
            the account so a DEAD entry returns to rotation with the new
            plan instead of waiting for a manual enable."""
            if not claim_result_landed(getattr(job, "result", None)):
                return
            email = (getattr(job, "email", "") or "").strip().lower()
            if not email:
                return
            try:
                fut = asyncio.run_coroutine_threadsafe(_revive_by_email(email),
                                                       main_loop)
                found = fut.result(timeout=60)
                if not found:
                    for info in mgr.pending_accounts():
                        if str(info.get("email", "")).strip().lower() == email:
                            with mgr._registration_lock:
                                register_account(info)
                            break
            except Exception:
                log.exception("claim settle failed for %s", email)

        async def _revive_by_email(email: str) -> bool:
            for acc in await state.pool.all():
                if (acc.email or "").strip().lower() != email:
                    continue
                # fresh quota is live: clear hard state and re-settle reality
                acc.state = type(acc.state).READY if hasattr(acc, "state") else acc.state
                acc.paid_exhausted = False
                acc.cooldown_until = 0.0
                acc.error_count = 0
                acc.last_error = ""
                try:
                    await state.tokens.check_account(acc)
                except Exception:
                    pass
                try:
                    await state.tokens.fetch_plan(acc)
                except Exception:
                    pass
                log.info("claim settle: %s revived after successful claim", email)
                return True
            return False

        mgr._claim_settle = _claim_settle
        mgr._revive_by_email = _revive_by_email
        mgr.internal_token = state.internal_token
        # AI-captcha fallback: children hit the gateway's own /v1 endpoint
        # AND the pool-health guard counts the gateway's real account dir
        mgr._gateway_port = state.cfg.server.port
        mgr.gateway_origin, mgr.gateway_ca_file = child_origin, child_ca
        mgr.accounts_dir = str(Path(state.cfg.accounts.dir))
        ck = (state.cfg.server.client_keys or [None])[0]
        mgr._client_key_for_children = ck.key if ck else state.cfg.server.admin_key
        def auto_ai_ready():
            async def inspect():
                return any(a.state.value == "ready" and a.model_eligible("GLM-5.3-Flash")
                           for a in await state.pool.all())
            return asyncio.run_coroutine_threadsafe(inspect(), main_loop).result(timeout=20)
        mgr.auto_ai_ready = auto_ai_ready
        # defaults come from config.yaml; '' invite_code would mean "off", but
        # the shipped default is the project's referral code. claim500 wins
        # over claim when both would be on (the dashboard offers one dropdown).
        # The claim type seeds from config on the FIRST run only: afterwards
        # the dashboard's saved choice wins (re-seeding every start reverted
        # it, and set_options() below then persisted the reverted value).
        if not mgr._has_saved_options:
            legacy500 = bool(getattr(gc, "claim500", False))
            legacy100 = bool(gc.claim) and not legacy500
            mgr.claim = legacy100
            mgr.claim500 = legacy500
            mgr.claim_start = gc.claim_start and not (legacy100 or legacy500)
        mgr._invite_code = gc.invite_code
        if gc.captcha in ("auto", "manual", "ai", "classic") and not mgr._has_saved_options:
            # First run only (no generator_options.json yet): seed from
            # config.yaml. On later runs the dashboard's SAVED choice wins —
            # overriding every start reset the user's "ai" back to config's
            # "manual" while captcha_strategy stayed "ai" (inconsistent pair).
            mgr.captcha = gc.captcha
        if not mgr._has_saved_options:
            mgr.headless = bool(gc.headless) and mgr.captcha != "manual"
            mgr.set_options(ip_source="direct",
                            proxy_types=GeneratorManager.normalize_proxy_types(
                                gc.proxy_types, legacy_socks_only=gc.socks_only))
        state.generator = mgr
        # Reconcile receipts after an interrupted registration-before-progress
        # write. Never count arbitrary snapshots without a qualification mark.
        try:
            from .accounts_dir import parse_snapshot
            receipts = {}
            for path in Path(state.cfg.accounts.dir).glob("*.txt"):
                fields = parse_snapshot(path)
                if fields.get("auto_qualified") == "true" and fields.get("auto_run_id") == mgr.auto_generate.status().get("id"):
                    if fields.get("auto_attempt_id") and fields.get("account_id"):
                        receipts[fields["auto_attempt_id"]] = fields["account_id"]
            mgr.auto_generate.reconcile_registrations(receipts)
        except (OSError, ValueError):
            log.exception("Auto Generate receipt recovery failed")

        # catch-up: signups that never reached the pool (gateway was closed, or
        # a registration step errored) are registered now instead of being lost
        try:
            pending = mgr.pending_accounts()
            if pending:
                log.info("generator: registering %d account(s) found on disk",
                         len(pending))
                for info in pending:
                    threading.Thread(target=register_account, args=(info,),
                                     daemon=True).start()
        except Exception:
            log.exception("generator: catch-up scan failed")

        _start_referral_finisher(mgr)
        state.claim_scheduler = scheduler
        scheduler.start()
        # Connect the bundled exit networks the user asked to start with the
        # gateway. It runs once per manager, and never blocks this call.
        try:
            mgr.autostart_vpns()
        except Exception:
            log.exception("generator: exit networks could not start")
    return mgr


# ---- email system (user-owned domains + worker inbox) ---------------------- #

@router.get("/admin/dash/generator/mail")
async def generator_mail_get(request: Request, key: str = Depends(admin_key)) -> dict:
    return _generator(request).mail_config()


@router.post("/admin/dash/generator/mail")
async def generator_mail_set(request: Request, body: dict = Body(...),
                             key: str = Depends(admin_key)) -> dict:
    try:
        return _generator(request).set_mail_config(**body)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/admin/dash/generator/mail/export-worker")
async def generator_mail_export_worker(request: Request, key: str = Depends(admin_key)) -> dict:
    """Write the bundled Cloudflare worker source beside the exe (./mail-worker)."""
    return _generator(request).export_worker()


@router.post("/admin/dash/generator/mail/routing")
async def generator_mail_routing(request: Request, body: dict = Body(...),
                                 key: str = Depends(admin_key)) -> dict:
    """Confirm (or clear) that Cloudflare email routing is set up for a domain.

    Email routing can't be verified through wrangler, so this is an explicit
    user confirmation — the inbox test only proves the worker is reachable.
    Body: {"domain": "example.com", "done": true} or {"all": true}."""
    mgr = _generator(request)

    def apply() -> dict:
        if body.get("all"):
            for d in (mgr.mail_cfg.get("domains") or []):
                mgr.set_routing_done(d, bool(body.get("done", True)))
        else:
            mgr.set_routing_done(str(body.get("domain") or ""), bool(body.get("done", True)))
        return mgr.mail_config()

    # disk write + a lock that a deploy can hold: never on the event loop
    try:
        return await asyncio.to_thread(apply)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/admin/dash/generator/mail/routing-auto")
async def generator_mail_routing_auto(request: Request, body: dict = Body(default={}),
                                      key: str = Depends(admin_key)) -> dict:
    """Set up Cloudflare Email Routing (enable + catch-all → worker) through the
    API token. Replacing a rule requires one domain, replace_existing: true and
    the confirmation_fingerprint returned with needs_confirmation. Keep these
    structured results in the response so the UI can request explicit approval."""
    mgr = _generator(request)
    only = str((body or {}).get("domain") or "") if isinstance(body, dict) else ""
    replace_existing = (body or {}).get("replace_existing") is True
    fingerprint = str((body or {}).get("confirmation_fingerprint") or "")
    if replace_existing and (not only.strip() or not fingerprint):
        results = [{"ok": False, "domain": only,
                    "error": "replacement requires one domain and its current confirmation fingerprint"}]
    elif replace_existing or fingerprint:
        results = await asyncio.to_thread(
            mgr.auto_route_all, None, only, replace_existing=replace_existing,
            confirmation_fingerprint=fingerprint)
    else:
        results = await asyncio.to_thread(mgr.auto_route_all, None, only)
    return {"ok": all(r.get("ok") for r in results),
            "results": results, "config": mgr.mail_config()}


@router.post("/admin/dash/generator/mail/cf-credentials")
async def generator_mail_cf_credentials(request: Request, body: dict = Body(default={}),
                                        key: str = Depends(admin_key)) -> dict:
    """Save / replace / remove the Cloudflare API token without redeploying.
    Body: {"cf_token": "...", "cf_account_id": "..."} or {"clear": true}."""
    mgr = _generator(request)
    body = body if isinstance(body, dict) else {}
    res = await asyncio.to_thread(
        mgr.save_cf_credentials, str(body.get("cf_token") or ""),
        str(body.get("cf_account_id") or ""), bool(body.get("clear")),
        str(body.get("cf_global_key") or ""), str(body.get("cf_email") or ""))
    res["config"] = mgr.mail_config()
    return res


@router.get("/admin/dash/generator/mail/deploy-status")
async def generator_mail_deploy_status(request: Request, key: str = Depends(admin_key)) -> dict:
    """Pre-deploy checklist state: files exported? wrangler authed? url set?"""
    mgr = _generator(request)
    try:
        return await asyncio.to_thread(mgr.worker_deploy_status)
    except Exception as exc:
        return {"exported": False, "error": f"{type(exc).__name__}: {exc}"}


@router.get("/admin/dash/generator/mail/preflight")
async def generator_mail_preflight(request: Request, key: str = Depends(admin_key)) -> dict:
    """Fast read-only verdict on whether setup can succeed, so a missing domain
    or an expired token is caught in seconds instead of two minutes into a run."""
    mgr = _generator(request)
    try:
        return await asyncio.to_thread(mgr.preflight)
    except Exception as exc:
        return {"ok": False, "checks": [],
                "error": f"Could not check the setup ({type(exc).__name__})."}


@router.get("/admin/dash/generator/mail/deploy-progress")
async def generator_mail_deploy_progress(request: Request, after: int = 0,
                                         key: str = Depends(admin_key)) -> dict:
    """Lines and per-stage status for a running setup. Polled by the wizard, so
    it stays cheap: in-memory only, no subprocess and no Cloudflare call."""
    return _generator(request).deploy_progress(after)


@router.post("/admin/dash/generator/mail/deploy-cancel")
async def generator_mail_deploy_cancel(request: Request, key: str = Depends(admin_key)) -> dict:
    """Stop a running setup instead of waiting out a ten-minute login timeout."""
    return _generator(request).cancel_deploy()


@router.get("/admin/dash/generator/mail/delivery")
async def generator_mail_delivery(request: Request, domain: str = "",
                                  key: str = Depends(admin_key)) -> dict:
    """Prove mail can actually arrive for one domain: zone active, catch-all on
    the worker, and the Cloudflare MX records really in DNS. A correct catch-all
    with foreign MX records looks fine but silently drops every signup email."""
    mgr = _generator(request)
    try:
        return await asyncio.to_thread(mgr.domain_delivery_status, domain)
    except Exception as exc:
        return {"domain": domain, "ok": False,
                "error": f"Could not check mail delivery ({type(exc).__name__})."}


@router.post("/admin/dash/generator/mail/deploy")
async def generator_mail_deploy(request: Request, body: dict = Body(default={}),
                                key: str = Depends(admin_key)) -> dict:
    """One-click worker deploy: login (browser only if needed) → KV → deploy
    → secret → URL + smoke test. Long-running: wrangler up to a few minutes,
    so it runs off the event loop."""
    mgr = _generator(request)
    log_lines: list[str] = []

    def progress(msg: str) -> None:
        log_lines.append(msg)

    shell = request.app.state
    shell.mail_deploys = getattr(shell, "mail_deploys", 0) + 1
    try:
        body = body if isinstance(body, dict) else {}
        result = await asyncio.to_thread(
            mgr.deploy_worker, progress,
            str(body.get("cf_token") or ""), str(body.get("cf_account_id") or ""),
            str(body.get("cf_global_key") or ""), str(body.get("cf_email") or ""))
    except Exception as exc:
        result = {"ok": False, "error": f"Email setup failed ({type(exc).__name__}). Retry it."}
    finally:
        shell.mail_deploys -= 1
    # A refused start (another run already going) is not an attempt: recording
    # it would clear the activity flag the running setup still owns.
    if not result.get("busy"):
        _activity_finished(request, "mail", bool(result.get("ok")))
    result["steps"] = log_lines
    return result


@router.get("/admin/dash/generator/mail/test")
async def generator_mail_test(request: Request, key: str = Depends(admin_key)) -> dict:
    """Round-trip check: is the worker inbox reachable with the stored secret?"""
    mgr = _generator(request)
    shell = request.app.state
    shell.inbox_checks = getattr(shell, "inbox_checks", 0) + 1
    try:
        result = await asyncio.to_thread(mgr.test_inbox)
    except Exception as exc:
        result = {"ok": False, "error": f"inbox verification failed ({type(exc).__name__}); retry after deployment"}
    finally:
        shell.inbox_checks -= 1
    _activity_finished(request, "inbox", bool(result.get("ok")))
    return result


@router.post("/admin/dash/generator/blocked-domains/clear")
async def blocked_domains_clear(request: Request, key: str = Depends(admin_key)) -> dict:
    """Forget the domains z.ai refused, after routing a replacement or on lift."""
    manager = _generator(request)
    manager.clear_blocked_domains()
    return {"blocked_domains": manager.blocked_domains()}


@router.get("/admin/dash/generator/status")
async def generator_status(request: Request, key: str = Depends(admin_key)) -> dict:
    try:
        # status() counts pool countries from the cache files; that is
        # blocking disk work and must not run on the event loop
        return await asyncio.to_thread(_generator(request).status)
    except HTTPException:
        raise


@router.post("/admin/dash/generator/options")
async def generator_options(request: Request, body: dict = Body(...),
                            key: str = Depends(admin_key)) -> dict:
    # "After signup" is the dashboard's single claim switch. An explicit OFF
    # must also stop the legacy pipelines: a persisted claim=true otherwise
    # kept running the 100M invite pass (and opening its browser) even though
    # the switch read Off.
    if "claim_start" in body:
        value = body["claim_start"]
        if not (value if isinstance(value, bool)
                else str(value).strip().lower() in ("true", "1", "yes", "on")):
            body["claim"] = False
            body["claim500"] = False
    _generator(request).set_options(**body)
    return {"ok": True}


# ---- bundled exit networks (IP source: Psiphon / Surfshark) ---------------- #

# Each region is a local SOCKS port the generator sends signups through. The
# dashboard uses these to choose regions, connect, see the exit address, and
# get a new address. Both clients are bundled, so a running session may drive
# them; the admin key still gates every call.

def _vpn_pool(request: Request, kind: str):
    mgr = _generator(request)
    if kind == "psiphon":
        return mgr.psiphon
    if kind == "surfshark":
        return mgr.surfshark
    raise HTTPException(404, "unknown exit network")


async def _vpn_action(fn, *args) -> dict:
    try:
        return await asyncio.to_thread(fn, *args)
    except (RuntimeError, ValueError) as exc:
        raise HTTPException(400, str(exc)) from None


@router.get("/admin/dash/generator/vpn/status")
async def generator_vpn_status(request: Request, key: str = Depends(admin_key)) -> dict:
    return _generator(request).vpn_status()


@router.post("/admin/dash/generator/vpn/surfshark/keys")
async def generator_surfshark_keys(request: Request, body: dict = Body(...),
                                   key: str = Depends(admin_key)) -> dict:
    pool = _vpn_pool(request, "surfshark")
    return await _vpn_action(pool.set_keys, str(body.get("privateKey") or ""),
                             str(body.get("publicKey") or ""))


@router.post("/admin/dash/generator/vpn/surfshark/keys/remove")
async def generator_surfshark_keys_remove(request: Request,
                                          key: str = Depends(admin_key)) -> dict:
    return await _vpn_action(_vpn_pool(request, "surfshark").clear_keys)


@router.post("/admin/dash/generator/vpn/{kind}/connect")
async def generator_vpn_connect(request: Request, kind: str,
                                key: str = Depends(admin_key)) -> dict:
    return await _vpn_action(_vpn_pool(request, kind).connect)


@router.post("/admin/dash/generator/vpn/{kind}/disconnect")
async def generator_vpn_disconnect(request: Request, kind: str,
                                   key: str = Depends(admin_key)) -> dict:
    return await _vpn_action(_vpn_pool(request, kind).disconnect)


@router.post("/admin/dash/generator/vpn/{kind}/update")
async def generator_vpn_update(request: Request, kind: str,
                               key: str = Depends(admin_key)) -> dict:
    return await _vpn_action(_vpn_pool(request, kind).update)


@router.post("/admin/dash/generator/vpn/{kind}/renew")
async def generator_vpn_renew(request: Request, kind: str, body: dict = Body(...),
                              key: str = Depends(admin_key)) -> dict:
    region = str(body.get("region") or "").strip()
    if not region:
        raise HTTPException(400, "region is required")
    return await _vpn_action(_vpn_pool(request, kind).renew, region)


@router.post("/admin/dash/generator/vpn/{kind}/settings")
async def generator_vpn_settings(request: Request, kind: str, body: dict = Body(...),
                                 key: str = Depends(admin_key)) -> dict:
    return await _vpn_action(_vpn_pool(request, kind).set_settings, body)


@router.post("/admin/dash/generator/start")
async def generator_start(request: Request, body: dict = Body(default={}),
                          key: str = Depends(admin_key)) -> dict:
    # unvalidated ints 500 on "abc" and a huge number spawned that many workers
    try:
        count = int(body.get("count", 1)) if isinstance(body, dict) else 1
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="count must be an integer") from None
    count = max(1, min(count, 10))
    mgr = _generator(request)

    def _emit(line: str) -> None:
        # install progress lands in the dashboard's log view
        log.info("playwright-setup: %s", line)

    return await asyncio.to_thread(mgr.start_workers_checked, count, _emit)


@router.get("/admin/dash/generator/auto")
async def auto_generate_status(request: Request, key: str = Depends(admin_key)) -> dict:
    manager = _generator(request)
    return _auto_public(manager.auto_generate, manager)


def _auto_public(controller, manager=None) -> dict:
    status = controller.status()
    cooldowns = [value for value in status.get("cooldowns", []) if value > 0]
    body = {"config": controller.config(), "status": {
        **status, "state": status.get("status", "idle"),
        "launched": status.get("attempts", 0), "completed": status.get("completed_attempts", 0),
        "cooling": len(cooldowns), "remaining_cooldown_seconds": min(cooldowns) if cooldowns else 0,
    }}
    if manager is not None:
        body.update(ip_exits=manager.ip_exit_choices(), pin_set=bool(manager.pin_proxy),
                    # the number Manual signup shows, not a 0/1 "is there any"
                    pool_available=manager._pool_usable_count(),
                    # domains z.ai refused; generation skips them until cleared
                    blocked_domains=manager.blocked_domains(),
                    workers=manager.auto_worker_public(status.get("id", "")))
    return body


@router.put("/admin/dash/generator/auto")
async def auto_generate_save(request: Request, body: dict = Body(...), key: str = Depends(admin_key)) -> dict:
    manager = _generator(request)
    controller = manager.auto_generate
    try:
        await asyncio.to_thread(controller.save_config, body)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    except OSError:
        raise HTTPException(500, "Could not save Auto Generate configuration") from None
    return _auto_public(controller, manager)


@router.post("/admin/dash/generator/auto/{action}")
async def auto_generate_action(request: Request, action: str, key: str = Depends(admin_key)) -> dict:
    if action not in ("start", "pause", "resume", "stop"):
        raise HTTPException(404, "Unknown Auto Generate action")
    manager = _generator(request)
    controller = manager.auto_generate
    try:
        await asyncio.to_thread(getattr(controller, action))
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(409, str(exc)) from None
    except OSError:
        raise HTTPException(500, "Auto Generate state could not be saved") from None
    return _auto_public(controller, manager)


# ---- manual solve (dashboard card solver) --------------------------------------------------------------

def _solver_data_dir(state) -> Path:
    """<accounts.dir parent>/manual-solve: the card solver's runtime state."""
    return Path(state.cfg.accounts.dir).resolve().parent / "manual-solve"


def _manual_solve(state):
    """The manual-solve manager for this process, created lazily."""
    from .manual_solve import ManualSolveManager
    solver = getattr(state, "manual_solve", None)
    if solver is not None:
        return solver
    generator = getattr(state, "generator", None)
    if generator is not None:
        python_exe = generator.python_exe
        gen_dir = Path(generator.gen_dir)
        mail_config = str(generator.mail_cfg_path)
    else:
        from .generator import resolve_python
        gen_dir, _checked = _find_zcodeauto(state)
        python_exe = resolve_python(state.cfg.generator.python_exe)
        mail_config = str(_generator_data_dir(gen_dir) / "mail_config.json") if gen_dir else ""
    try:
        gateway_url, gateway_ca = state.cfg.server.child_connection()
    except (ValueError, OSError) as exc:
        raise HTTPException(409, f"invalid solver callback configuration: {exc}") from exc
    solver = ManualSolveManager(
        state.cfg.manual_solve, _solver_data_dir(state),
        gateway_port=state.cfg.server.port, python_exe=python_exe,
        generator_dir=str(gen_dir) if gen_dir else "", mail_config=mail_config,
        gateway_url=gateway_url, gateway_token=state.internal_token,
        gateway_ca=gateway_ca)
    state.manual_solve = solver
    return solver


def _solver_python_ready(python_exe: str) -> bool:
    """The solver needs PIL and Playwright from the generator environment."""
    if not python_exe:
        return False
    import subprocess
    from .generator import _child_kwargs
    from .process_env import external_process_env
    try:
        return subprocess.run(
            [python_exe, "-c", "import PIL, playwright"],
            capture_output=True, timeout=20, env=external_process_env(),
            **_child_kwargs()).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


SOLVER_SOURCE_LABELS = {"pool": "Proxy pool", "pin": "Pinned proxy",
                        "psiphon": "Psiphon", "surfshark": "Surfshark"}
_SOLVER_SOURCE_ORDER = ("psiphon", "surfshark", "pin", "pool")


def _solver_source_exits(manager) -> dict[str, list[dict]]:
    """Exit entries per IP source; the selector chips show these counts."""
    from .psiphon import REGION_NAMES
    sources: dict[str, list[dict]] = {source: [] for source in MANUAL_SOLVE_IP_SOURCES}
    for source, tier in (("psiphon", 0), ("surfshark", 1)):
        pool = getattr(manager, source, None)
        if pool is None:
            continue
        try:
            ready = pool.ready()
        except Exception:
            ready = []
        for inst in ready:
            if source == "psiphon":
                label = f"Psiphon · {REGION_NAMES.get(inst.region, inst.region)} ({inst.region})"
            else:
                label = f"Surfshark · {pool.pick_label(inst)}"
            sources[source].append({"proxy": f"socks5://127.0.0.1:{int(inst.port)}", "kind": "socks",
                                    "key": f"{source}:{inst.region}:{int(inst.port)}",
                                    "tier": tier, "label": label})
    pin = str(getattr(manager, "pin_proxy", "") or "").strip()
    if pin and "://" in pin:
        kind = "socks" if pin.split("://", 1)[0].lower().startswith("socks") else "http"
        host = pin.rsplit("@", 1)[-1]
        sources["pin"].append({"proxy": pin, "kind": kind, "key": f"pin:{host}", "tier": 2,
                               "label": f"Pinned proxy:{host[:24]}"})
    pool_file = getattr(manager, "pool_file", None)
    try:
        lines = Path(pool_file).read_text(encoding="utf-8", errors="ignore").splitlines() if pool_file else []
    except OSError:
        lines = []
    for line in lines:
        proxy = line.strip()
        if not proxy or proxy.startswith("#") or "://" not in proxy:
            continue
        kind = "socks" if proxy.split("://", 1)[0].lower().startswith("socks") else "http"
        host = proxy.rsplit("@", 1)[-1]
        sources["pool"].append({"proxy": proxy, "kind": kind, "key": f"pool:{host}", "tier": 2,
                                "label": f"proxy:{host[:24]}"})
    return sources


def _solver_exits(manager, sources=None) -> list[dict]:
    """Exit snapshot for the solver, limited to the selected IP sources.

    Connected VPN exits come first, then the pinned proxy, then the proxy
    pool; identical proxy URLs are handed over once.
    """
    selected = set(MANUAL_SOLVE_IP_SOURCES if sources is None else sources)
    by_source = _solver_source_exits(manager)
    exits: list[dict] = []
    seen: set[str] = set()
    for source in _SOLVER_SOURCE_ORDER:
        if source not in selected:
            continue
        for entry in by_source[source]:
            if entry["proxy"] in seen:
                continue
            seen.add(entry["proxy"])
            exits.append(entry)
    return exits


def _solver_ip_status(state, manager) -> dict:
    """Saved source selection plus live per-source counts for the chips."""
    selected = list(getattr(state.cfg.manual_solve, "ip_sources", []) or [])
    counts = {source: len({entry["proxy"] for entry in entries})
              for source, entries in _solver_source_exits(manager).items()}
    return {
        "ip_sources": selected,
        "ip_source_options": [
            {"value": source, "label": SOLVER_SOURCE_LABELS[source],
             "count": counts.get(source, 0), "available": counts.get(source, 0) > 0}
            for source in MANUAL_SOLVE_IP_SOURCES
        ],
    }


def _solver_preflight(state, manager, solver) -> None:
    """First failure wins. Writes the exit snapshot the solver reads at start.

    RAM is advisory only: the recommendation warns, it never blocks.
    """
    from .manual_solve import find_chrome, write_exits
    if not solver.python_exe:
        raise HTTPException(409, "Generator Python is not set up; open Environment setup")
    if not _solver_python_ready(solver.python_exe):
        raise HTTPException(
            409, "The generator environment is missing PIL or Playwright; open Environment setup")
    if not find_chrome():
        raise HTTPException(409, "Install Google Chrome, then retry")
    if not manager._mail_ready(dict(manager.mail_cfg)):
        raise HTTPException(409, manager._MAIL_SETUP_REQUIRED)
    selected = list(getattr(state.cfg.manual_solve, "ip_sources", []) or [])
    exits = _solver_exits(manager, selected or None)
    if not exits:
        names = ", ".join(SOLVER_SOURCE_LABELS[source]
                          for source in (selected or MANUAL_SOLVE_IP_SOURCES))
        raise HTTPException(
            409, f"No exits available from the selected IP sources: {names}. "
                 "Connect one or add proxies.")
    write_exits(solver.exits_path, exits)


@router.get("/admin/dash/solver/status")
async def solver_status(request: Request, key: str = Depends(admin_key)) -> dict:
    state = get_state(request)
    solver = _manual_solve(state)
    status = await asyncio.to_thread(solver.status)
    try:
        manager = _generator(request)
    except HTTPException:
        manager = None
    status.update(await asyncio.to_thread(_solver_ip_status, state, manager))
    return status


@router.get("/admin/dash/solver/config")
async def solver_config(request: Request, key: str = Depends(admin_key)) -> dict:
    state = get_state(request)
    solver = _manual_solve(state)
    status = await asyncio.to_thread(solver.status)
    return {"port": status["config"]["port"], "pool_cap": status["config"]["pool_cap"],
            "effective_pool_cap": status["effective_pool_cap"],
            "ip_sources": list(getattr(state.cfg.manual_solve, "ip_sources", []) or [])}


def _write_manual_solve_config(state, cfg_path: Path, **fields) -> None:
    """Persist manual_solve.* into config.yaml after full-schema validation."""
    raw = _read_config_raw(cfg_path)
    if not raw:
        raise HTTPException(
            409, "config.yaml is missing or unparsable — fix or restore it before saving")
    node = raw.get("manual_solve")
    if not isinstance(node, dict):
        node = raw["manual_solve"] = {}
    node.update(fields)
    try:
        Config.model_validate(raw)
    except ValueError as exc:
        errors = exc.errors(include_input=False) if hasattr(exc, "errors") else []
        detail = "; ".join(".".join(map(str, error["loc"])) + ": " + error["msg"]
                           for error in errors)
        raise HTTPException(400, "Configuration validation failed: " + (detail or "invalid value")) from None
    _atomic_write_yaml(cfg_path, raw)


@router.put("/admin/dash/solver/config")
@_config_transaction
async def solver_config_put(request: Request, body: dict = Body(...),
                            key: str = Depends(admin_key)) -> dict:
    state = get_state(request)
    solver = _manual_solve(state)
    cfg_path = _config_path(state)
    if cfg_path is None:
        raise HTTPException(400, "no writable config.yaml found")
    unknown = sorted(set(body) - {"port", "pool_cap", "dry_run", "ip_sources"})
    if unknown:
        raise HTTPException(400, f"not editable: {', '.join(unknown)}")
    current = state.cfg.manual_solve
    port = body.get("port", current.port)
    cap = body.get("pool_cap", current.pool_cap)
    dry = body.get("dry_run", current.dry_run)
    ip_sources = body.get("ip_sources", list(current.ip_sources or []))
    if isinstance(port, bool) or not isinstance(port, int) or not 0 <= port <= 65535:
        raise HTTPException(400, "port must be an integer 0-65535")
    if isinstance(cap, bool) or not isinstance(cap, int) or not 0 <= cap <= 16:
        raise HTTPException(400, "pool_cap must be an integer 0-16")
    if not isinstance(dry, bool):
        raise HTTPException(400, "dry_run must be a boolean")
    if not isinstance(ip_sources, list) or any(not isinstance(source, str) for source in ip_sources):
        raise HTTPException(400, "ip_sources must be a list of source names")
    unknown_sources = sorted(set(ip_sources) - set(MANUAL_SOLVE_IP_SOURCES))
    if unknown_sources:
        raise HTTPException(409, "unknown IP sources: " + ", ".join(unknown_sources))
    if len(set(ip_sources)) != len(ip_sources):
        raise HTTPException(409, "ip_sources contains duplicates")
    if solver.is_running() and port != current.port:
        raise HTTPException(409, "stop Manual solve before changing its port")
    fields = {"port": port, "pool_cap": cap, "dry_run": dry}
    if "ip_sources" in body:
        fields["ip_sources"] = ip_sources
    await asyncio.to_thread(_write_manual_solve_config, state, cfg_path, **fields)
    current.port, current.pool_cap, current.dry_run = port, cap, dry
    current.ip_sources = ip_sources
    effective = await asyncio.to_thread(solver.set_pool_cap, cap) if solver.is_running() \
        else solver.effective_pool_cap()
    return {"port": port, "pool_cap": cap, "effective_pool_cap": effective,
            "ip_sources": ip_sources}


@router.post("/admin/dash/solver/pool_cap")
@_config_transaction
async def solver_pool_cap(request: Request, body: dict = Body(...),
                          key: str = Depends(admin_key)) -> dict:
    state = get_state(request)
    solver = _manual_solve(state)
    cfg_path = _config_path(state)
    if cfg_path is None:
        raise HTTPException(400, "no writable config.yaml found")
    raw_cap = body.get("cap")
    if isinstance(raw_cap, bool) or not isinstance(raw_cap, int):
        raise HTTPException(400, "cap must be an integer 0-16")
    cap = max(1, min(16, raw_cap))
    await asyncio.to_thread(_write_manual_solve_config, state, cfg_path, pool_cap=cap)
    state.cfg.manual_solve.pool_cap = cap
    effective = await asyncio.to_thread(solver.set_pool_cap, cap)
    return {"ok": True, "cap": cap, "effective_pool_cap": effective}


@router.post("/admin/dash/solver/start")
async def solver_start(request: Request, key: str = Depends(admin_key)) -> dict:
    state = get_state(request)
    manager = _generator(request)
    solver = _manual_solve(state)
    await asyncio.to_thread(_solver_preflight, state, manager, solver)
    status = await asyncio.to_thread(solver.start)
    if status.get("state") == "failed":
        raise HTTPException(409, status.get("detail") or "Manual solve could not start")
    return status


@router.post("/admin/dash/solver/stop")
async def solver_stop(request: Request, key: str = Depends(admin_key)) -> dict:
    from .manual_solve import SolverError
    solver = _manual_solve(get_state(request))
    try:
        return await asyncio.to_thread(solver.stop)
    except SolverError as exc:
        raise HTTPException(409, str(exc)) from None


async def _solver_call(request: Request, method: str, path: str, body=None, timeout: int = 30):
    """(status, content-type, raw body) from the running solver, or 503."""
    from .manual_solve import SolverError
    solver = _manual_solve(get_state(request))
    try:
        return await asyncio.to_thread(solver.request, method, path, body, timeout)
    except SolverError as exc:
        raise HTTPException(503, str(exc)) from None


@router.get("/admin/dash/solver/state")
async def solver_state(request: Request, key: str = Depends(admin_key)) -> JSONResponse:
    code, _ctype, raw = await _solver_call(request, "GET", "/api/state")
    if code != 200:
        raise HTTPException(503, f"the solver answered {code}")
    try:
        return JSONResponse(json.loads(raw))
    except ValueError:
        raise HTTPException(502, "the solver returned an invalid state document") from None


async def _solver_action(request: Request, path: str, body: dict, timeout: int = 30) -> JSONResponse:
    code, _ctype, raw = await _solver_call(request, "POST", path, body, timeout)
    try:
        payload = json.loads(raw)
    except ValueError:
        payload = {"detail": raw.decode("utf-8", "replace")[:400]}
    return JSONResponse(payload, status_code=code)


@router.post("/admin/dash/solver/solve")
async def solver_solve(request: Request, body: dict = Body(...),
                       key: str = Depends(admin_key)) -> JSONResponse:
    return await _solver_action(request, "/api/solve", body, timeout=60)


@router.post("/admin/dash/solver/skip")
async def solver_skip(request: Request, body: dict = Body(...),
                      key: str = Depends(admin_key)) -> JSONResponse:
    return await _solver_action(request, "/api/skip", body)


@router.post("/admin/dash/solver/abandon")
async def solver_abandon(request: Request, body: dict = Body(...),
                         key: str = Depends(admin_key)) -> JSONResponse:
    return await _solver_action(request, "/api/abandon", body)


@router.get("/admin/dash/solver/img/{sid}/{pid}/{which}")
async def solver_image(request: Request, sid: str, pid: str, which: str,
                       key: str = Depends(admin_key)) -> Response:
    from urllib.parse import quote
    if which not in ("bg", "piece"):
        raise HTTPException(400, "which must be bg or piece")
    path = f"/img/{quote(sid, safe='')}/{quote(pid, safe='')}/{which}.png"
    code, _ctype, raw = await _solver_call(request, "GET", path)
    if code == 404:
        raise HTTPException(404, "no such image")
    if code != 200:
        raise HTTPException(502, f"the solver answered {code}")
    return Response(content=raw, media_type="image/png",
                    headers={"Cache-Control": "private, max-age=31536000, immutable"})


def _env_setup_shared(request: Request):
    """EnvSetup without requiring the generator checkout: the setup modal's
    whole job is to INSTALL python/deps/chromium, so it must work before the
    generator folder has even been located. Shares the instance with the
    GeneratorManager when one exists so install state is not duplicated."""
    state = get_state(request)
    mgr = getattr(state, "generator", None)
    if mgr is not None and getattr(mgr, "env_setup", None) is not None:
        return mgr.env_setup
    cached = getattr(state, "_env_setup", None)
    if cached is None:
        from .generator import EnvSetup
        cached = EnvSetup(getattr(state.cfg.generator, "python_exe", "") or "")
        def adopt_python(py):
            state.cfg.generator.python_exe = py
            manager = getattr(state, "generator", None)
            if manager is not None:
                manager._adopt_python(py)
        cached.on_python = adopt_python
        state._env_setup = cached
    return cached


@router.get("/admin/dash/setup/check")
async def setup_check(request: Request, key: str = Depends(admin_key)) -> dict:
    """Full environment check for the setup modal (python/deps/chromium)."""
    return await asyncio.to_thread(_env_setup_shared(request).check)


@router.get("/admin/dash/doctor")
async def doctor_check(request: Request, key: str = Depends(admin_key)) -> dict:
    """Readiness by feature. Never installs tools or contacts third parties."""
    import shutil
    from . import __version__
    from .generator import _private_node_bin

    def report():
        def item(label, status, detail, action=None):
            return dict(label=label, status=status, detail=detail, action=action)

        def found(label, ok, present, absent, action=None):
            return item(label, "ready" if ok else "missing", present if ok else absent,
                        None if ok else action)

        env = _env_setup_shared(request)
        installing = env.status()["state"] == "installing"
        check = None if installing else env.check(doctor=True)
        webview = getattr(request.app.state, "desktop_webview", {}) or {}
        native = webview.get("status", "not_applicable")
        desktop = item("Microsoft Edge WebView2 Runtime", native,
                       webview.get("message", "Not needed when using a browser or running as a server."),
                       "webview" if native in ("missing", "error") else None)
        steps = {step["id"]: step for step in check["steps"]} if check else {}
        python = steps.get("python", {})
        chromium = steps.get("chromium", {})
        generator = [
            item(python.get("label", "Python"), "checking" if installing else "ready" if python.get("ok") else "missing",
                 "Compatible interpreter detected." if python.get("ok") else
                 "The installer is checking Python." if installing else "No compatible interpreter could be run."),
            item("Playwright Chromium", chromium.get("status", "checking"),
                 chromium.get("detail", "Waiting for the installer to finish.")),
        ]
        manager = getattr(get_state(request), "generator", None)
        node_path = os.pathsep.join((str(_private_node_bin()), os.environ.get("PATH", "")))
        node = all(shutil.which(tool, path=node_path) for tool in ("node", "npm", "npx"))
        if node:
            import subprocess
            from .generator import external_process_env, _child_kwargs
            try:
                result = subprocess.run([shutil.which("node", path=node_path), "--version"],
                                        capture_output=True, text=True, timeout=5,
                                        env=external_process_env(), **_child_kwargs())
                import re
                match = re.fullmatch(r"v(\d+)\.\d+\.\d+", result.stdout.strip())
                node = result.returncode == 0 and bool(match and int(match[1]) >= 22)
            except (OSError, subprocess.SubprocessError):
                node = False
        optional = [
            found("Node.js 22+, npm and npx", node, "Available for email deployment.",
                  "Email setup can install these when deploying the Cloudflare Worker.", "mail"),
        ]
        optional.append(found("Native captcha helper", bool(manager and manager._mint_available()),
                              "Helper executable found.",
                              "Only needed for the native solver. Use an official packaged build or choose another solver.",
                              "generator"))
        if manager is not None:
            optional.extend(found(label, bool(pool.find_client()), "Client binary found.",
                                  "Not required for direct or proxy connections.", action)
                            for label, pool, action in (("Psiphon", manager.psiphon, "psiphon"),
                                                        ("Surfshark wireproxy", manager.surfshark, "surfshark")))
        if sys.platform.startswith("linux"):
            optional.append(found("Xvfb and xauth", bool(shutil.which("Xvfb") and shutil.which("xauth")),
                                  "Available for virtual display mode.",
                                  "Only needed for virtual display mode. Use the Linux server installer or your OS package manager."))
        recent = [kind for kind, (when, ok) in dict(getattr(request.app.state, "activity_outcomes", {})).items()
                  if not ok and time.monotonic() - when <= 3600]
        if env.state == "failed":
            recent.append("setup")
        if native in ("missing", "error"):
            recent.append("webview")
        return {"version": __version__, "startup": native, "recent_errors": recent,
                "repairable": check is not None and not check["all_ok"],
                "sections": [
                    {"title": "App runtime", "description": "The gateway and the Windows desktop window.",
                     "items": [item("Gateway", "ready", "The local gateway responded to this check."), desktop]},
                    {"title": "Generator runtime", "description": "Required for browser-based generator features.",
                     "items": generator},
                    {"title": "Python packages", "description": "Each package is checked in the generator's own Python environment.",
                     "items": [item(package["label"], package["status"],
                                    {"ready": "Import succeeded.", "missing": "Missing or could not be imported.",
                                     "unchecked": "Install a compatible Python first."}[package["status"]])
                               for package in check["packages"]] if check else []},
                    {"title": "Feature-specific tools", "description": "Only needed if you use the matching feature.",
                     "items": optional},
                ]}

    return await asyncio.to_thread(report)


@router.post("/admin/dash/setup/install")
async def setup_install(request: Request, key: str = Depends(admin_key)) -> dict:
    """Kick off (or retry) the background environment installer."""
    es = _env_setup_shared(request)
    started = es.start_install()
    return {"started": started, "status": es.status()}


@router.get("/admin/dash/setup/status")
async def setup_status(request: Request, key: str = Depends(admin_key)) -> dict:
    """Polled by the setup modal while installing: log lines + state."""
    return _env_setup_shared(request).status()


@router.post("/admin/dash/generator/stop")
async def generator_stop(request: Request, body: dict = Body(...),
                         key: str = Depends(admin_key)) -> dict:
    name = body.get("name", "")
    return {"stopped": await asyncio.to_thread(_generator(request).stop_worker, name)}


@router.post("/admin/dash/generator/stopall")
async def generator_stopall(request: Request, key: str = Depends(admin_key)) -> dict:
    await asyncio.to_thread(_generator(request).stop_all)
    return {"ok": True}


@router.post("/admin/dash/generator/shutdown")
async def generator_shutdown(request: Request, key: str = Depends(admin_key)) -> dict:
    """Close owned jobs, checker and display without creating a manager."""
    manager = getattr(get_state(request), "generator", None)
    if manager is not None:
        await asyncio.to_thread(manager.shutdown)
    return {"ok": True}


@router.post("/admin/dash/generator/workers/details/{action}")
async def generator_worker_details(request: Request, action: str,
                                   body: dict = Body(...), key: str = Depends(admin_key)):
    if action not in ("log", "open-log", "password"):
        raise HTTPException(404, "Unknown worker action")
    if action != "log" and not peer_is_local(request):
        raise HTTPException(403, "This action is available on the gateway computer only")
    manager = _generator(request)
    name = body.get("name")
    worker = manager.workers.get(name) if isinstance(name, str) else None
    if worker is None or worker.created != body.get("created"):
        raise HTTPException(404, "Worker is no longer available")
    if worker.state != "exited" or not worker.done.is_set():
        raise HTTPException(409, "Wait for the worker to finish")
    headers = {"Cache-Control": "no-store"}
    if action == "password":
        if not worker.signup_password:
            raise HTTPException(404, "No signup password was saved for this worker")
        return JSONResponse({"password": worker.signup_password}, headers=headers)

    log_file = worker.env.get("ZAI_LOG_FILE")
    if not log_file:
        raise HTTPException(404, "Worker log file is unavailable")
    path = Path(log_file).resolve()
    log_dir = (manager.data_dir / "logs" / "workers").resolve()
    if path.parent != log_dir or path.suffix.lower() != ".log" or not path.is_file():
        raise HTTPException(404, "Worker log file is unavailable")
    try:
        if action == "open-log":
            if sys.platform != "win32":
                raise HTTPException(400, "Opening the file directly requires Windows. Use Copy log instead.")
            opener = getattr(os, "startfile")
            await asyncio.to_thread(opener, str(path))
            return JSONResponse({"opened": True}, headers=headers)
        text = await asyncio.to_thread(path.read_text, encoding="utf-8", errors="replace")
    except OSError:
        raise HTTPException(409, "Could not access the worker log file") from None
    return JSONResponse({"log": text}, headers=headers)


@router.post("/admin/dash/generator/workers/remove")
async def generator_worker_remove(request: Request, body: dict = Body(...),
                                  key: str = Depends(admin_key)) -> dict:
    name = str(body.get("name") or "")
    ok = await asyncio.to_thread(_generator(request).remove_worker, name)
    if not ok:
        raise HTTPException(status_code=404, detail="no such worker")
    return {"removed": name}


@router.post("/admin/dash/generator/workers/clear")
async def generator_workers_clear(request: Request, key: str = Depends(admin_key)) -> dict:
    n = _generator(request).remove_finished_workers()
    return {"cleared": n}


@router.post("/admin/dash/generator/send_claim_message")
async def generator_send_claim_message(request: Request, body: dict = Body(...),
                                       key: str = Depends(internal_or_admin)) -> dict:
    zjwt = str(body.get("zjwt") or "").strip()
    if not zjwt:
        raise HTTPException(status_code=400, detail="missing zjwt")
    state = get_state(request)
    from .upstream import build_headers
    from .zcode_protocol import build_body
    headers = build_headers(zjwt, state.cfg.upstream.fingerprint, include_device_mid=False)
    upstream_body = build_body({
        "model": "GLM-5.3-Flash",
        "max_tokens": 10,
        "messages": [{"role": "user", "content": "hi"}],
        "stream": True,
    })
    resp = await state.service.client.send(headers, upstream_body, stream=True)
    raw = await resp.aread()
    await resp.aclose()
    ok = resp.status_code == 200 and b"message_start" in raw
    return {"status": resp.status_code, "ok": ok, "snippet": raw[:120].decode("utf-8", "replace")}


# ---- proxy checker (scrape / verify / recheck) ----------------------------- #

@router.get("/admin/dash/generator/proxies")
async def generator_proxies(request: Request, key: str = Depends(admin_key)) -> dict:
    return await asyncio.to_thread(_generator(request).checker.status)


@router.post("/admin/dash/generator/proxies/run")
async def generator_proxies_run(request: Request, body: dict = Body(default={}),
                                key: str = Depends(admin_key)) -> dict:
    checker = _generator(request).checker
    action = body.get("action", "verify")

    def _num(name, cast=float):
        v = body.get(name)
        if v is None or v == "":
            return None
        try:
            return cast(v)
        except (TypeError, ValueError):
            return None

    def _flag(name):
        v = body.get(name)
        return None if v is None else bool(v)

    return await asyncio.to_thread(
        checker.run,
        action,
        timeout=_num("timeout", int),
        concurrency=_num("concurrency", int),
        max_latency=_num("max_latency"),
        preset=(body.get("preset") or None),
        prefilter=_flag("prefilter"),
        retry_failed=_flag("retry_failed"),
        dead_cache_hours=_num("dead_cache_hours"),
        probe_timeout=_num("probe_timeout"),
        probe_concurrency=_num("probe_concurrency", int),
    )


@router.post("/admin/dash/generator/proxies/stop")
async def generator_proxies_stop(request: Request, key: str = Depends(admin_key)) -> dict:
    await asyncio.to_thread(_generator(request).checker.stop)
    return {"ok": True}


@router.post("/admin/dash/generator/proxies/import")
async def generator_proxies_import(request: Request, body: dict = Body(...),
                                   key: str = Depends(admin_key)) -> dict:
    """Add pasted/uploaded proxies to the pool (usable immediately)."""
    text = body.get("text", "")
    if not isinstance(text, str):
        raise HTTPException(status_code=400, detail="text must be a string")
    n = _generator(request).checker.import_proxies(
        text, into_good=bool(body.get("into_good", True)),
        default_proto=str(body.get("default_proto") or "http"))
    return {"imported": n}


@router.get("/admin/dash/generator/proxies/sources")
async def generator_proxies_sources(request: Request, key: str = Depends(admin_key)) -> dict:
    return {"text": _generator(request).checker.sources_text()}


@router.post("/admin/dash/generator/proxies/sources")
async def generator_proxies_sources_set(request: Request, body: dict = Body(...),
                                        key: str = Depends(admin_key)) -> dict:
    text = body.get("text", "")
    if not isinstance(text, str):
        raise HTTPException(status_code=400, detail="text must be a string")
    n = _generator(request).checker.set_sources(text)
    return {"saved": True, "sources": n}


@router.get("/admin/dash/generator/proxies/yield")
async def generator_proxies_yield(request: Request, key: str = Depends(admin_key)) -> dict:
    """Per-source yield: which lists actually produce working proxies."""
    return {"sources": _generator(request).checker.sources_yield()}


@router.post("/admin/dash/generator/proxies/maintain")
async def generator_proxies_maintain(request: Request, body: dict = Body(...),
                                     key: str = Depends(admin_key)) -> dict:
    """Pool housekeeping: prune | clear-bad | clear-used | clear-dead."""
    action = str(body.get("action") or "").strip()
    if action not in ("prune", "clear-bad", "clear-used", "clear-dead"):
        raise HTTPException(status_code=400, detail="unknown maintenance action")
    return await asyncio.to_thread(_generator(request).checker.run, action)


@router.post("/admin/dash/generator/proxies/countries")
async def generator_proxies_countries(request: Request, key: str = Depends(admin_key)) -> dict:
    """Look up the country of every pool proxy that has none (online, nothing is
    downloaded). Runs in the proxy checker so its log and progress show up."""
    return await asyncio.to_thread(_generator(request).checker.run, "countries")


# ---- Edge Relays (Cloudflare, Vercel, Deno, Netlify) ------------------------ #

def vpn_relay_exits(state) -> list[dict]:
    """Connected bundled exits, usable as relays through their socks port."""
    mgr = getattr(state, "generator", None)
    if mgr is None:
        return []
    from .generator import REGION_NAMES
    rows = []
    for kind, pool in (("psiphon", getattr(mgr, "psiphon", None)),
                       ("surfshark", getattr(mgr, "surfshark", None))):
        if pool is None:
            continue
        for inst in pool.ready():
            if kind == "psiphon":
                label = f"Psiphon \u00b7 {REGION_NAMES.get(inst.region, inst.region)} ({inst.region})"
            else:
                label = f"Surfshark \u00b7 {pool.pick_label(inst)}"
            rows.append({"key": f"{kind}:{inst.region}", "label": label,
                         "url": f"socks5://127.0.0.1:{inst.port}"})
    return rows


def _relay_mgr(request: Request):
    state = get_state(request)
    mgr = getattr(state, "relay_manager", None)
    resolver = lambda: vpn_relay_exits(state)
    if mgr is None:
        from .relay_manager import RelayManager
        data_dir = (Path(state.cfg.accounts.dir).resolve().parent / "generator-data") if state.cfg.accounts.dir else Path("./generator-data")
        mgr = RelayManager(data_dir=data_dir)
        state.relay_manager = mgr
        if getattr(state, "client", None) and not getattr(state.client, "relay_manager", None):
            state.client.relay_manager = mgr
    mgr.set_vpn_resolver(resolver)
    return mgr


@router.get("/admin/dash/relays")
async def get_relays(request: Request, key: str = Depends(admin_key)) -> dict:
    mgr = _relay_mgr(request)
    return mgr.get_settings()


@router.post("/admin/dash/relays/deploy")
async def deploy_relay_endpoint(request: Request, body: dict = Body(...),
                                key: str = Depends(admin_key)) -> dict:
    mgr = _relay_mgr(request)
    relay_type = str(body.get("type") or "").strip().lower()
    try:
        return await asyncio.to_thread(mgr.deploy_and_add, relay_type, body)
    except Exception as e:
        from .neterr import friendly
        # the readable sentence goes to the dashboard; the raw cause to the log
        log.warning("relay deploy (%s) failed: %s: %s [%s]", relay_type, type(e).__name__, e,
                    getattr(e, "detail", ""))
        raise HTTPException(status_code=400, detail=friendly(e))


@router.post("/admin/dash/relays/add")
async def add_relay_endpoint(request: Request, body: dict = Body(...),
                             key: str = Depends(admin_key)) -> dict:
    mgr = _relay_mgr(request)
    name = str(body.get("name") or "").strip()
    url = str(body.get("url") or "").strip()
    type_name = str(body.get("type") or "custom").strip()
    if not url:
        raise HTTPException(status_code=400, detail="Relay URL is required")
    try:
        # add_relay validates the URL and writes relays.json — off the loop
        # a relay added by hand keeps the secret the user typed; with none we
        # send no header (never invent a secret the relay does not know)
        secret = str(body.get("secret") or "").strip()
        entry = await asyncio.to_thread(mgr.add_relay, name, url, type_name, secret)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    return {"ok": True, "relay": entry}


@router.post("/admin/dash/relays/test")
async def test_relay_endpoint(request: Request, body: dict = Body(...),
                              key: str = Depends(admin_key)) -> dict:
    mgr = _relay_mgr(request)
    relay_id = str(body.get("id") or "").strip()
    url = str(body.get("url") or "").strip()
    if relay_id:
        res = await asyncio.to_thread(mgr.test_relay_by_id, relay_id)
    elif url:
        from .relay_deploy import ping_relay
        # hardened relays require the secret; a bare pre-add test of a URL
        # carrying its secret in the body must send it or always see 403
        secret = str(body.get("secret") or "").strip()
        res = await asyncio.to_thread(ping_relay, url, 12.0, secret)
    else:
        raise HTTPException(status_code=400, detail="Relay ID or URL is required")
    return res


@router.post("/admin/dash/relays/settings")
async def save_relay_settings(request: Request, body: dict = Body(...),
                              key: str = Depends(admin_key)) -> dict:
    mgr = _relay_mgr(request)
    models = body.get("models")
    enabled = body.get("enabled")
    active_id = body.get("active_id")
    strategy = body.get("strategy")
    vpn_ids = body.get("vpn_ids")
    try:
        # update_options ends in a relays.json write — off the loop
        st = await asyncio.to_thread(
            mgr.update_options, models=models, enabled=enabled,
            active_id=active_id, strategy=strategy, vpn_ids=vpn_ids)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    return {"ok": True, "settings": st}


@router.post("/admin/dash/relays/delete")
async def delete_relays_endpoint(request: Request, body: dict = Body(...),
                                 key: str = Depends(admin_key)) -> dict:
    """Bulk delete: {"ids": [...]} removes those relays, {"all": true} every one."""
    mgr = _relay_mgr(request)
    ids = body.get("ids")
    if body.get("all") is not True and not (isinstance(ids, list) and ids):
        raise HTTPException(status_code=400, detail="send {\"ids\": [...]} or {\"all\": true}")
    removed = await asyncio.to_thread(
        mgr.delete_relays, ids if isinstance(ids, list) else None,
        all_relays=body.get("all") is True)
    return {"ok": True, "deleted": removed}


@router.delete("/admin/dash/relays/{relay_id}")
async def delete_relay_endpoint(request: Request, relay_id: str,
                                key: str = Depends(admin_key)) -> dict:
    mgr = _relay_mgr(request)
    ok = await asyncio.to_thread(mgr.delete_relay, relay_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Relay not found")
    return {"ok": True, "deleted": relay_id}
