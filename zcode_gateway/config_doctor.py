"""Config Doctor: one-call, secret-safe health checks for the whole install.

The dashboard used to make people guess why generation failed. This module
answers the question directly: is Python there, are the packages installed,
can Cloudflare be reached, is the inbox alive, is there a usable account?
No check ever returns a token, password, JWT or query secret.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from .run_report import redact

TIMEOUT = 8
# What the bundled generator actually imports (generator/requirements.txt).
# yaml/httpx belong to the gateway itself and are already inside the exe; a
# system Python without them used to make the whole Doctor look blocked.
REQUIRED_PACKAGES = ("playwright", "ddddocr", "cv2", "PIL", "numpy",
                     "requests", "urllib3", "certifi", "socks")


def result(ok, status, detail="", hint="", fixable=False) -> dict:
    """Uniform check result. `detail` must already be redacted by the caller."""
    return {
        "ok": bool(ok),
        "status": status,
        "detail": redact(str(detail or "")),
        "hint": redact(str(hint or "")),
        "fixable": bool(fixable),
    }


def _hidden() -> dict:
    """The app ships windowed: a bare spawn would flash a console window."""
    if os.name != "nt":
        return {}
    si = subprocess.STARTUPINFO()
    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    si.wShowWindow = subprocess.SW_HIDE
    return {"creationflags": subprocess.CREATE_NO_WINDOW, "startupinfo": si}


def _run(argv, timeout=TIMEOUT) -> tuple[int, str]:
    try:
        proc = subprocess.run(argv, capture_output=True, text=True,
                              timeout=timeout, check=False, **_hidden())
        return proc.returncode, (proc.stdout or "") + (proc.stderr or "")
    except FileNotFoundError:
        return 127, "not found"
    except subprocess.TimeoutExpired:
        return 124, "timed out"
    except OSError as exc:
        return 1, exc.__class__.__name__


def _http_json(url: str, token: str = "") -> tuple[int, dict | None]:
    headers = {"Accept": "application/json", "User-Agent": "zcode-doctor/1"}
    if token:
        headers["Authorization"] = "Bearer " + token
    try:
        with urlopen(Request(url, headers=headers), timeout=TIMEOUT) as response:
            return response.status, json.loads(response.read().decode("utf-8", "replace"))
    except HTTPError as exc:
        return exc.code, None
    except (URLError, ValueError, TimeoutError):
        return 0, None


def _generator_python(python_exe: str = "") -> str:
    """The interpreter the generator will really use (venv, explicit, PATH).

    Checking a bare `python` on PATH was wrong on packaged installs: the app
    runs workers with resolve_python(), which prefers its private genenv.
    """
    try:
        from .generator import resolve_python
        return resolve_python(python_exe)
    except Exception:
        return python_exe.strip() or shutil.which("python") or sys.executable


def check_python(python_exe: str = "") -> dict:
    exe = _generator_python(python_exe)
    code, output = _run([exe, "--version"])
    version = " ".join(output.split())[:80]
    if code == 0 and version.lower().startswith("python"):
        return result(True, "ok", version,
                      "Python 3.10+ recommended" if "Python 3." not in version else "")
    return result(False, "missing" if code == 127 else "error", version,
                  "Install Python 3.10+ or set generator.python_exe")


def check_packages(python_exe: str = "") -> dict:
    exe = _generator_python(python_exe)
    script = ("import importlib.util,json;print(json.dumps({m:bool(importlib.util.find_spec(m)) "
              "for m in %s}))" % json.dumps(list(REQUIRED_PACKAGES)))
    code, output = _run([exe, "-c", script], timeout=15)
    if code != 0:
        return result(False, "error", output, "Python could not run the import probe")
    try:
        found = json.loads(output.strip().splitlines()[-1])
    except ValueError:
        return result(False, "error", output, "Unexpected import probe output")
    missing = [name for name, present in found.items() if not present]
    if missing:
        return result(False, "missing", "missing: " + ", ".join(missing),
                      "pip install -r generator/requirements.txt", fixable=True)
    return result(True, "ok", "all required packages importable")


def check_chromium(python_exe: str = "") -> dict:
    exe = _generator_python(python_exe)
    script = ("from playwright.sync_api import sync_playwright\n"
              "with sync_playwright() as p: print(p.chromium.executable_path)")
    code, output = _run([exe, "-c", script], timeout=15)
    if code != 0:
        return result(False, "missing", output,
                      "Run: python -m playwright install chromium", fixable=True)
    path = Path(output.strip().splitlines()[-1])
    if path.is_file():
        return result(True, "ok", str(path))
    return result(False, "missing", str(path),
                  "Run: python -m playwright install chromium", fixable=True)


def check_generator_dir(path: str = "") -> dict:
    if not path:
        return result(False, "missing", "not configured",
                      "Open Generator > Locate generator", fixable=True)
    root = Path(path).expanduser()
    if not root.is_dir() or not (root / "main.py").is_file():
        return result(False, "error", str(root),
                      "Pick the folder containing main.py", fixable=True)
    return result(True, "ok", str(root))


def check_node(node_exe: str = "") -> dict:
    exe = node_exe.strip() or shutil.which("node") or ""
    if not exe:
        return result(False, "missing", "node not on PATH",
                      "Node.js is only needed to deploy the mail worker")
    code, output = _run([exe, "--version"])
    if code == 0:
        return result(True, "ok", output.strip()[:60])
    return result(False, "error", output)


def check_wrangler(token_set: bool = False, worker_dir: str = "") -> dict:
    if not token_set:
        return result(False, "missing", "no Cloudflare API token saved",
                      "Email setup > paste token > Save token only")
    if worker_dir and not Path(worker_dir).is_dir():
        return result(False, "missing", "mail-worker files not exported",
                      "Click Export worker files in Email setup")
    npx = shutil.which("npx")
    return result(bool(npx), "ok" if npx else "missing",
                  "npx available" if npx else "npx not on PATH",
                  "" if npx else "Install Node.js")


def check_cloudflare(mail_cfg: dict) -> dict:
    cfg = mail_cfg or {}
    token = str(cfg.get("cf_api_token") or "").strip()
    if not token:
        return result(False, "missing", "no token saved",
                      "Email setup > Save token only")
    account = str(cfg.get("cf_account_id") or "").strip()
    domain = str(cfg.get("domains") or [""])[0] if isinstance(cfg.get("domains"), list) else ""
    base = "https://api.cloudflare.com/client/v4"
    probes = {
        "accounts": base + "/accounts",
        "zones": base + "/zones?per_page=1",
    }
    if account:
        probes["workers"] = base + "/accounts/" + account + "/workers/scripts"
    counts = {}
    failures = []
    zone_id = ""
    for name, url in probes.items():
        code, body = _http_json(url, token)
        if code == 200 and body and body.get("success"):
            rows = body.get("result") or []
            counts[name] = len(rows) if isinstance(rows, list) else 1
            if name == "zones" and isinstance(rows, list) and rows:
                zone_id = str(rows[0].get("id") or "")
        else:
            failures.append(name + "=" + (str(code) or "unreachable"))
    if domain and not zone_id:
        code, body = _http_json(base + "/zones?name=" + domain, token)
        if code == 200 and body and isinstance(body.get("result"), list) and body["result"]:
            zone_id = str(body["result"][0].get("id") or "")
    routing = ""
    if zone_id and "zones" not in failures:
        code, body = _http_json(base + "/zones/" + zone_id + "/email/routing", token)
        if code == 200 and body and isinstance(body.get("result"), dict):
            routing = "enabled" if body["result"].get("enabled") else "disabled"
    detail = "probes: " + ", ".join("%s=%s" % (k, v) for k, v in counts.items())
    if routing:
        detail += "; routing " + routing
    if failures:
        return result(False, "error", detail + "; failed " + ", ".join(failures),
                      "The token is missing a scope — see Email setup > How to create a Cloudflare token")
    return result(True, "ok", detail)


def check_inbox(mail_cfg: dict) -> dict:
    cfg = mail_cfg or {}
    url = str(cfg.get("inbox_url") or "").strip()
    secret = str(cfg.get("inbox_secret") or "").strip()
    if not url or not secret:
        return result(False, "missing", "inbox URL or secret not saved",
                      "Email setup > Advanced / manual recovery")
    if "?" in url:
        url = url.split("?", 1)[0]
    full = url + "?" + urlencode({"k": secret})
    code, body = _http_json(full)
    if code == 200:
        return result(True, "ok", "inbox reachable (" +
                      ("array" if isinstance(body, list) else "json") + ")")
    if code == 401:
        return result(False, "error", "401 from worker",
                      "The saved secret does not match INBOX_SECRET")
    return result(False, "error", "HTTP " + str(code),
                  "Check the worker URL ends in /inbox")


def check_domain_rotation(mail_cfg: dict) -> dict:
    cfg = mail_cfg or {}
    domains = [str(d).strip().lower() for d in (cfg.get("domains") or []) if str(d).strip()]
    if len(domains) < 2:
        return result(True, "ok", "one domain configured")
    if cfg.get("rotate") is True:
        return result(True, "ok", "using " + ", ".join(domains))
    return result(False, "warn", "only the active domain receives signups",
                  "Email setup > turn on 'Rotate signups across all routed domains'",
                  fixable=True)


def check_pool_summary(pool_snapshot: dict | None) -> dict:
    snap = pool_snapshot or {}
    ready = int(snap.get("ready") or 0)
    total = int(snap.get("accounts") or 0)
    if ready > 0:
        return result(True, "ok", "%d/%d accounts ready" % (ready, total))
    return result(False, "missing", "%d/%d accounts ready" % (ready, total),
                  "Add an account or run the generator once", fixable=True)


def check_ai_judge(custom: dict | None, pool_snapshot: dict | None) -> dict:
    custom = custom or {}
    url = str(custom.get("url") or "").strip()
    key_set = bool(custom.get("key_set"))
    if url and key_set:
        return result(True, "ok", "custom vision endpoint configured")
    if url and not key_set:
        return result(False, "error", "endpoint set but key missing",
                      "Fill the AI judge API key")
    ready = int((pool_snapshot or {}).get("ready") or 0)
    if ready:
        return result(True, "ok", "using this gateway's pool (%d ready)" % ready)
    return result(False, "missing", "no judge endpoint and no ready account",
                  "Add one account first, or configure a custom vision endpoint")


def run_doctor(state, pool_snapshot: dict | None = None,
               mail_cfg: dict | None = None, custom_judge: dict | None = None) -> dict:
    """Run every check. Safe to call from a worker thread."""
    cfg = getattr(state, "cfg", None)
    gen = getattr(cfg, "generator", None)
    mgr = getattr(state, "generator", None)
    # The manager has already resolved the interpreter workers will spawn with;
    # checking a different `python` on PATH was the source of false "missing
    # package" reports on packaged installs.
    python_exe = str(getattr(mgr, "python_exe", "") or getattr(gen, "python_exe", "") or "")
    # Prefer the directory the manager actually resolved (the PyInstaller
    # _MEIPASS path changes on every launch, so the saved value goes stale).
    configured_dir = str(getattr(mgr, "gen_dir", "") or getattr(gen, "zcodeauto_dir", "") or "")
    if mail_cfg is None:
        mail_cfg = mgr.mail_config() if mgr and hasattr(mgr, "mail_config") else {}
    data_dir = ""
    if mgr:
        data_dir = str(getattr(mgr, "data_dir", "") or "")
    checks = {
        "python": check_python(python_exe),
        "packages": check_packages(python_exe),
        "chromium": check_chromium(python_exe),
        "generator": check_generator_dir(configured_dir),
        "node": check_node(),
        "wrangler": check_wrangler(bool((mail_cfg or {}).get("cf_api_token")),
                                   str(data_dir)),
        "cloudflare": check_cloudflare(mail_cfg),
        "inbox": check_inbox(mail_cfg),
        "mail_rotation": check_domain_rotation(mail_cfg),
        "pool": check_pool_summary(pool_snapshot),
        "ai_judge": check_ai_judge(custom_judge, pool_snapshot),
    }
    failed = [name for name, value in checks.items() if not value["ok"]]
    blocking = {"python", "packages", "generator", "pool"}
    overall = "ok" if not failed else ("blocked" if blocking & set(failed) else "attention")
    return {
        "generated_at": time.time(),
        "overall": overall,
        "failed": failed,
        "checks": checks,
    }
