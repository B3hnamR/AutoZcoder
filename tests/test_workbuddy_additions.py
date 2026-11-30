"""Tests for the WorkBuddy first-slice additions.

These are real behavioural tests, not placeholder counts.
"""

from __future__ import annotations

import importlib.util
import os
from pathlib import Path

import pytest

ROOT = Path(os.environ.get("AUTOZCODER_ROOT", Path(__file__).resolve().parent.parent))


def _load(name: str, relative: str):
    path = ROOT / relative
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


report = _load("wb_report", "scripts/report/generate_html.py")
installer = _load("wb_installer", "scripts/install/windows_install.py")


# ---- report redaction ---------------------------------------------------- #

def test_redact_jwt():
    token = "eyJhbGciOiJFUzI1NiJ9.eyJpZCI6ImFiYyJ9.ZZZZZZZZZZZZZZZZ"
    assert token not in report.redact("token " + token)
    assert "[REDACTED_JWT]" in report.redact("token " + token)


def test_redact_password():
    assert "[REDACTED]" in report.redact("Password: SuperSecret123")


def test_redact_captcha_param():
    assert "[REDACTED]" in report.redact("captcha_verify_param: abcDEF123")


def test_redact_query_key():
    assert "k=verysecret" not in report.redact("GET /inbox?k=verysecret&to=a@b.c")
    assert "[REDACTED]" in report.redact("GET /inbox?k=verysecret&to=a@b.c")


def test_redact_cf_token():
    assert "[REDACTED_CF_TOKEN]" in report.redact("cfat_1234567890abcdefgh")


def test_redact_bearer():
    assert "[REDACTED]" in report.redact("Authorization: Bearer abcdefgh12345678")


def test_redact_token_json():
    line = '{"token":"eyJhbGciOiJ9.abc.def"}'
    assert '"[REDACTED]"' in report.redact(line)


# ---- classification ------------------------------------------------------ #

def test_classify_qualified():
    assert report.classify("1 fully created (1 with Starter plan)") == "qualified"


def test_classify_rate_limited():
    assert report.classify("429 SIGNUP_RATE_LIMITED") == "rate_limited"


def test_classify_captcha_timeout():
    assert report.classify("Hybrid Solve attempt 1 [1/15]") == "captcha_timeout"


def test_classify_token_issued():
    assert report.classify("finish_signup: status=200") == "token_issued"


# ---- report generation --------------------------------------------------- #

def test_parse_worker_log(tmp_path):
    log = tmp_path / "auto-abc_200000.log"
    log.write_text(
        "Email: test@example.com\nPassword: hunter2\n"
        "finish_signup: status=200\nCaptcha solved!\n",
        encoding="utf-8",
    )
    result = report.parse_worker_log(log)
    assert result["email"] == "test@example.com"
    assert result["finish_status"] == "200"
    assert result["captcha_solved"] == 1
    assert "hunter2" not in str(result)


def test_build_html_escapes(tmp_path):
    page = report.build_html({"run_id": "<script>x</script>", "workers": [],
                              "counts": {}, "events": [], "config": {}})
    assert "&lt;script&gt;" in page
    assert "<script>x</script>" not in page


def test_generate_creates_safe_report(tmp_path):
    data = tmp_path / "generator-data"
    logs = data / "logs" / "workers"
    logs.mkdir(parents=True)
    (logs / "auto-run1_1.log").write_text(
        "Email: a@b.c\nPassword: secretpass\n"
        "eyJhbGciOiJ9.eyJpZCI6IjEifQ.signature\n"
        "1 fully created (1 with Starter plan)\n",
        encoding="utf-8",
    )
    path = report.generate(data, run_id="run1")
    page = path.read_text(encoding="utf-8")
    assert path.is_file()
    assert "secretpass" not in page
    assert "eyJhbGciOiJ9" not in page
    assert "[REDACTED]" in page


def test_load_progress_missing(tmp_path):
    assert report.load_progress(tmp_path) == {}


def test_load_progress_invalid(tmp_path):
    (tmp_path / "auto_generate_progress.json").write_text("not json", encoding="utf-8")
    assert report.load_progress(tmp_path) == {}


# ---- installer ----------------------------------------------------------- #

def _fake_exe(tmp_path) -> Path:
    exe = tmp_path / "source" / "ZcodeGateway.exe"
    exe.parent.mkdir(parents=True, exist_ok=True)
    exe.write_bytes(b"fake exe")
    return exe


def test_installer_dry_run(tmp_path):
    exe = _fake_exe(tmp_path)
    target = tmp_path / "install"
    result = installer.install(exe, target, dry_run=True)
    assert result["dry_run"] is True
    assert not target.exists()


def test_installer_copies_exe_and_launcher(tmp_path):
    exe = _fake_exe(tmp_path)
    target = tmp_path / "install"
    result = installer.install(exe, target)
    assert (target / "app" / "ZcodeGateway.exe").is_file()
    launcher = (target / "ZcodeGateway.cmd").read_text(encoding="ascii")
    assert "ZGW_DATA_DIR" in launcher
    assert result["copied_exe"] is True


def test_installer_migrates_data(tmp_path):
    exe = _fake_exe(tmp_path)
    (exe.parent / "config.yaml").write_text("server: {}", encoding="utf-8")
    (exe.parent / "accounts").mkdir()
    (exe.parent / "accounts" / "a.txt").write_text("x", encoding="utf-8")
    target = tmp_path / "install"
    result = installer.install(exe, target)
    assert "config.yaml" in result["migrated"]
    assert (target / "data" / "config.yaml").is_file()
    assert (target / "data" / "accounts" / "a.txt").is_file()


def test_installer_portable_launcher(tmp_path):
    exe = _fake_exe(tmp_path)
    target = tmp_path / "install"
    result = installer.install(exe, target, portable=True)
    launcher = (target / "ZcodeGateway.cmd").read_text(encoding="ascii")
    assert "ZGW_DATA_DIR" not in launcher
    assert result["data"].endswith("app")


def test_installer_does_not_overwrite_config(tmp_path):
    exe = _fake_exe(tmp_path)
    (exe.parent / "config.yaml").write_text("port: 1", encoding="utf-8")
    target = tmp_path / "install"
    installer.install(exe, target)
    (target / "data" / "config.yaml").write_text("port: 2", encoding="utf-8")
    installer.install(exe, target)
    assert (target / "data" / "config.yaml").read_text(encoding="utf-8") == "port: 2"


def test_installer_rejects_wrong_exe(tmp_path):
    wrong = tmp_path / "notepad.exe"
    wrong.write_bytes(b"x")
    with pytest.raises(ValueError):
        installer.install(wrong, tmp_path / "install")


# ---- paths override ------------------------------------------------------ #

def test_paths_data_dir_override(monkeypatch, tmp_path):
    from zcode_gateway import paths
    monkeypatch.setenv("ZGW_DATA_DIR", str(tmp_path / "custom-data"))
    assert paths.base_dir() == tmp_path / "custom-data"


def test_paths_installed_flag_uses_per_user_dir(monkeypatch, tmp_path):
    from zcode_gateway import paths
    app = tmp_path / "app"
    app.mkdir()
    (app / "installed.flag").write_text("", encoding="utf-8")
    monkeypatch.delenv("ZGW_DATA_DIR", raising=False)
    monkeypatch.setattr(paths, "app_dir", lambda: app)
    monkeypatch.setattr(paths, "_per_user_dir", lambda: tmp_path / "per-user")
    assert paths.base_dir() == tmp_path / "per-user"
    assert (tmp_path / "per-user").is_dir()


def test_paths_portable_without_flag(monkeypatch, tmp_path):
    from zcode_gateway import paths
    app = tmp_path / "app"
    app.mkdir()
    monkeypatch.delenv("ZGW_DATA_DIR", raising=False)
    monkeypatch.setattr(paths, "app_dir", lambda: app)
    monkeypatch.setattr(paths, "_per_user_dir", lambda: tmp_path / "per-user")
    assert paths.base_dir() == app


# ---- auto finish callback ------------------------------------------------ #

def test_auto_finish_callback_once(tmp_path):
    from zcode_gateway.auto_generate import AutoGenerateController

    controller = AutoGenerateController(tmp_path, launch=lambda *a: None)
    seen = []
    controller.set_finish_callback(lambda status: seen.append(status))
    controller._run_id = "run-1"
    controller._notify_finish()
    controller._notify_finish()
    assert len(seen) == 1
    assert seen[0]["status"] == controller.status()["status"]


# ---- config doctor ------------------------------------------------------- #

def test_doctor_result_redacts(monkeypatch):
    from zcode_gateway import config_doctor as cd
    value = cd.result(False, "error", "cfat_abcdefgh12345678 password: hunter2")
    assert "cfat_" not in str(value)
    assert "hunter2" not in str(value)


def test_doctor_check_python_ok(monkeypatch):
    from zcode_gateway import config_doctor as cd
    monkeypatch.setattr(cd, "_run", lambda *a, **k: (0, "Python 3.13.0"))
    assert cd.check_python()["ok"] is True


def test_doctor_check_python_missing(monkeypatch):
    from zcode_gateway import config_doctor as cd
    monkeypatch.setattr(cd, "_run", lambda *a, **k: (127, "not found"))
    assert cd.check_python()["status"] == "missing"


def test_doctor_packages_missing(monkeypatch):
    from zcode_gateway import config_doctor as cd
    payload = '{"playwright": true, "ddddocr": false, "cv2": true, "httpx": true, "yaml": true}'
    monkeypatch.setattr(cd, "_run", lambda *a, **k: (0, payload))
    value = cd.check_packages()
    assert value["ok"] is False
    assert "ddddocr" in value["detail"]


def test_doctor_chromium_missing(monkeypatch):
    from zcode_gateway import config_doctor as cd
    monkeypatch.setattr(cd, "_run", lambda *a, **k: (1, "ModuleNotFoundError"))
    value = cd.check_chromium()
    assert value["fixable"] is True


def test_doctor_generator_dir(tmp_path):
    from zcode_gateway import config_doctor as cd
    assert cd.check_generator_dir("")["ok"] is False
    (tmp_path / "main.py").write_text("", encoding="utf-8")
    assert cd.check_generator_dir(str(tmp_path))["ok"] is True


def test_doctor_node_missing(monkeypatch):
    from zcode_gateway import config_doctor as cd
    monkeypatch.setattr(cd.shutil, "which", lambda name: None)
    assert cd.check_node()["status"] == "missing"


def test_doctor_wrangler_requires_token():
    from zcode_gateway import config_doctor as cd
    value = cd.check_wrangler(False, "")
    assert value["ok"] is False
    assert "token" in value["hint"]


def test_doctor_cloudflare_scopes(monkeypatch):
    from zcode_gateway import config_doctor as cd
    calls = []

    def fake(url, token=""):
        calls.append(token)
        if url.endswith("/accounts"):
            return 200, {"success": True, "result": [{"id": "a"}]}
        if "/zones" in url:
            return 200, {"success": True, "result": [{"id": "z"}]}
        return 200, {"success": True, "result": []}

    monkeypatch.setattr(cd, "_http_json", fake)
    value = cd.check_cloudflare({"cf_api_token": "cfat_abcdefgh12345678",
                                 "cf_account_id": "a", "domains": ["example.com"]})
    assert value["ok"] is True
    assert len(calls) >= 3
    assert "cfat_" not in str(value)


def test_doctor_cloudflare_missing_scope(monkeypatch):
    from zcode_gateway import config_doctor as cd
    monkeypatch.setattr(cd, "_http_json", lambda url, token="": (403, None))
    value = cd.check_cloudflare({"cf_api_token": "x"})
    assert value["ok"] is False
    assert "scope" in value["hint"]


def test_doctor_inbox_unauthorized(monkeypatch):
    from zcode_gateway import config_doctor as cd
    monkeypatch.setattr(cd, "_http_json", lambda url, token="": (401, None))
    value = cd.check_inbox({"inbox_url": "https://x.workers.dev/inbox", "inbox_secret": "s"})
    assert value["status"] == "error"
    assert "secret" in value["hint"].lower()


def test_doctor_pool_summary():
    from zcode_gateway import config_doctor as cd
    assert cd.check_pool_summary({"ready": 4, "accounts": 5})["ok"] is True
    assert cd.check_pool_summary({"ready": 0, "accounts": 1})["fixable"] is True


def test_doctor_ai_judge_custom():
    from zcode_gateway import config_doctor as cd
    assert cd.check_ai_judge({"url": "https://x/v1", "key_set": True}, None)["ok"] is True
    assert cd.check_ai_judge({"url": "https://x/v1"}, None)["ok"] is False


def test_doctor_run_doctor_uses_checks(monkeypatch):
    from types import SimpleNamespace
    from zcode_gateway import config_doctor as cd
    for name in ("check_python", "check_packages", "check_chromium", "check_generator_dir",
                 "check_node", "check_wrangler", "check_cloudflare", "check_inbox",
                 "check_domain_rotation", "check_pool_summary", "check_ai_judge"):
        monkeypatch.setattr(cd, name, lambda *a, **k: cd.result(True, "ok"))
    state = SimpleNamespace(cfg=SimpleNamespace(generator=SimpleNamespace(
        python_exe="", zcodeauto_dir="")), generator=None)
    report = cd.run_doctor(state, {}, {})
    assert report["overall"] == "ok"
    assert set(report["checks"]) == {"python", "packages", "chromium", "generator",
                                      "node", "wrangler", "cloudflare", "inbox",
                                      "mail_rotation", "pool", "ai_judge"}


def test_doctor_run_doctor_blocked(monkeypatch):
    from types import SimpleNamespace
    from zcode_gateway import config_doctor as cd
    for name in ("check_python", "check_packages", "check_chromium", "check_generator_dir",
                 "check_node", "check_wrangler", "check_cloudflare", "check_inbox",
                 "check_domain_rotation", "check_pool_summary", "check_ai_judge"):
        monkeypatch.setattr(cd, name, lambda *a, **k: cd.result(False, "missing"))
    state = SimpleNamespace(cfg=SimpleNamespace(generator=SimpleNamespace(
        python_exe="", zcodeauto_dir="")), generator=None)
    assert cd.run_doctor(state, {}, {})["overall"] == "blocked"


# ---- report inventory ---------------------------------------------------- #

def test_list_reports(tmp_path):
    from zcode_gateway.run_report import list_reports
    folder = tmp_path / "reports"
    folder.mkdir()
    (folder / "run_a.html").write_text("x", encoding="utf-8")
    rows = list_reports(tmp_path)
    assert len(rows) == 1
    assert rows[0]["name"] == "run_a.html"


# ---- safe mode ----------------------------------------------------------- #

def test_rate_limit_scan_and_guard(tmp_path):
    from zcode_gateway import rate_limit
    logs = tmp_path / "logs" / "workers"
    logs.mkdir(parents=True)
    log = logs / "auto-abc.log"
    log.write_text('finish_signup status=429 {"code":"SIGNUP_RATE_LIMITED",'
                   '"retry_after_seconds":3600,"scope":"signup:ip"}', encoding="utf-8")
    state = rate_limit.scan(tmp_path)
    assert state["active"] is True
    assert state["scope"] == "signup:ip"
    assert state["source"] == "auto-abc.log"
    try:
        rate_limit.guard(tmp_path)
    except RuntimeError as exc:
        assert "rate limit" in str(exc)
    else:
        raise AssertionError("guard should block while locked")


def test_rate_limit_expired_allows(tmp_path):
    from zcode_gateway import rate_limit
    (tmp_path / rate_limit.STATE_FILE).write_text(
        '{"unlock_at": 1, "scope": "signup:ip", "retry_after_seconds": 1}', encoding="utf-8")
    state = rate_limit.status(tmp_path)
    assert state["active"] is False
    rate_limit.guard(tmp_path)


def test_rate_limit_no_logs(tmp_path):
    from zcode_gateway import rate_limit
    assert rate_limit.scan(tmp_path)["active"] is False


def test_compliance_notice():
    from zcode_gateway.rate_limit import compliance_notice
    assert "terms" in compliance_notice()


# ---- domain rotation ----------------------------------------------------- #

def test_doctor_domain_rotation_off():
    from zcode_gateway.config_doctor import check_domain_rotation
    value = check_domain_rotation({"domains": ["a.test", "b.test"], "rotate": False})
    assert value["ok"] is False
    assert value["fixable"] is True
    assert "Rotate" in value["hint"]


def test_doctor_domain_rotation_on():
    from zcode_gateway.config_doctor import check_domain_rotation
    value = check_domain_rotation({"domains": ["a.test", "b.test"], "rotate": True})
    assert value["ok"] is True
    assert "a.test" in value["detail"]


def test_doctor_domain_rotation_single_domain():
    from zcode_gateway.config_doctor import check_domain_rotation
    assert check_domain_rotation({"domains": ["a.test"]})["ok"] is True


# ---- NO_PROXY normalisation (httpx crash fix) ---------------------------- #

def test_no_proxy_brackets_stripped(monkeypatch):
    from zcode_gateway.process_env import normalize_no_proxy
    monkeypatch.setenv("NO_PROXY", "localhost,.localhost,127.0.0.1,[::1],[2001:db8::1]:8080")
    normalize_no_proxy()
    assert os.environ["NO_PROXY"] == "localhost,.localhost,127.0.0.1,::1,2001:db8::1:8080"
    assert "[" not in os.environ["NO_PROXY"]


def test_no_proxy_lowercase_variant(monkeypatch):
    from zcode_gateway.process_env import normalize_no_proxy
    monkeypatch.setenv("no_proxy", "[::1]")
    normalize_no_proxy()
    assert os.environ["no_proxy"] == "::1"


def test_no_proxy_untouched_without_ipv6(monkeypatch):
    from zcode_gateway.process_env import normalize_no_proxy
    monkeypatch.setenv("NO_PROXY", "localhost,127.0.0.1")
    normalize_no_proxy()
    assert os.environ["NO_PROXY"] == "localhost,127.0.0.1"


def test_no_proxy_missing_is_safe(monkeypatch):
    from zcode_gateway.process_env import normalize_no_proxy
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)
    normalize_no_proxy()


def test_no_proxy_result_builds_httpx_client(monkeypatch):
    httpx = pytest.importorskip("httpx")
    from zcode_gateway.process_env import normalize_no_proxy
    monkeypatch.setenv("NO_PROXY", "localhost,[::1]")
    normalize_no_proxy()
    client = httpx.Client(timeout=1)
    client.close()


# ---- windowless child processes ----------------------------------------- #

def test_doctor_run_hides_child_console(monkeypatch):
    if os.name != "nt":
        pytest.skip("Windows console flags")
    from zcode_gateway import config_doctor as cd

    seen = {}

    class Proc:
        returncode = 0
        stdout = "Python 3.13.0"
        stderr = ""

    def fake_run(argv, **kwargs):
        seen.update(kwargs)
        return Proc()

    monkeypatch.setattr(cd.subprocess, "run", fake_run)
    assert cd._run(["python", "--version"]) == (0, "Python 3.13.0")
    assert seen["creationflags"] & cd.subprocess.CREATE_NO_WINDOW
    assert seen["startupinfo"].dwFlags & cd.subprocess.STARTF_USESHOWWINDOW


def test_captcha_sidecar_hides_child_console(monkeypatch):
    if os.name != "nt":
        pytest.skip("Windows console flags")
    from zcode_gateway import captcha_tickets as ct

    seen = {}

    class Proc:
        returncode = 0
        stdout = "t" * 30 + " sgp\n"
        stderr = ""

    def fake_run(argv, **kwargs):
        seen.update(kwargs)
        return Proc()

    monkeypatch.setenv("ZAI_CAPTCHA_CMD", "dummy-mint")
    monkeypatch.setattr(ct.subprocess, "run", fake_run)
    ticket = ct.sidecar_mint(timeout=5)
    assert ticket is not None and ticket.region == "sgp"
    assert seen["creationflags"] & ct.subprocess.CREATE_NO_WINDOW
    assert seen["startupinfo"].dwFlags & ct.subprocess.STARTF_USESHOWWINDOW


# ---- doctor secret handling ----------------------------------------------- #

def test_doctor_uses_live_mail_secrets_internally():
    from types import SimpleNamespace
    from zcode_gateway.api_dash import _doctor_mail_cfg

    mgr = SimpleNamespace(mail_cfg={"cf_api_token": "cfat_secret123",
                                    "inbox_secret": "supersecret"})
    live = _doctor_mail_cfg(mgr)
    assert live["cf_api_token"] == "cfat_secret123"
    assert live["inbox_secret"] == "supersecret"
    assert _doctor_mail_cfg(None) == {}


def test_doctor_output_never_contains_live_secrets(monkeypatch):
    from zcode_gateway import config_doctor as cd

    live = {"cf_api_token": "cfat_secret123", "inbox_secret": "supersecret",
            "inbox_url": "https://worker.example/inbox", "domains": ["example.com"],
            "cf_account_id": "a" * 32}

    monkeypatch.setattr(cd, "_http_json", lambda url, token="": (200, {
        "success": True,
        "result": [{"id": "z"}] if url.endswith("/zones?per_page=1") else [],
    }))
    checks = {
        "cloudflare": cd.check_cloudflare(live),
        "inbox": cd.check_inbox(live),
    }
    blob = str(checks)
    assert "cfat_secret123" not in blob
    assert "supersecret" not in blob


# ---- safe-mode HTTP contract --------------------------------------------- #

def test_guard_rate_limit_returns_409(tmp_path):
    import json, time
    from fastapi import HTTPException
    from zcode_gateway.api_dash import _guard_rate_limit
    (tmp_path / "rate_limit.json").write_text(json.dumps({
        "unlock_at": time.time() + 3600,
        "retry_after_seconds": 3600,
        "scope": "signup:ip",
    }), encoding="utf-8")
    try:
        _guard_rate_limit(tmp_path)
    except HTTPException as exc:
        assert exc.status_code == 409
        assert "rate limit" in exc.detail.lower()
    else:
        raise AssertionError("Safe Mode should block start/resume with 409")


def test_rate_limit_status_has_human_countdown(tmp_path):
    import json, time
    from zcode_gateway import rate_limit
    (tmp_path / "rate_limit.json").write_text(json.dumps({
        "unlock_at": time.time() + 3700,
        "retry_after_seconds": 3700,
        "scope": "signup:ip",
    }), encoding="utf-8")
    state = rate_limit.status(tmp_path)
    assert state["active"] is True
    assert "1h" in state["seconds_left_human"]
    assert state["unlock_at_iso"]


def test_doctor_checks_generator_packages_not_gateway_yaml():
    from zcode_gateway import config_doctor as cd
    assert "yaml" not in cd.REQUIRED_PACKAGES
    assert "ddddocr" in cd.REQUIRED_PACKAGES
    assert "playwright" in cd.REQUIRED_PACKAGES


# ---- manual Safe Mode switch --------------------------------------------- #

def test_safe_mode_can_be_disabled(tmp_path):
    import json, time
    from zcode_gateway import rate_limit
    (tmp_path / "rate_limit.json").write_text(json.dumps({
        "unlock_at": time.time() + 3600, "retry_after_seconds": 3600,
        "scope": "signup:ip",
    }), encoding="utf-8")
    assert rate_limit.status(tmp_path)["active"] is True
    assert rate_limit.enabled(tmp_path) is True
    rate_limit.set_enabled(tmp_path, False)
    assert rate_limit.enabled(tmp_path) is False
    rate_limit.guard(tmp_path)  # must not raise when manually disabled
    state = rate_limit.status(tmp_path)
    assert state["enabled"] is False
    rate_limit.set_enabled(tmp_path, True)
    assert rate_limit.enabled(tmp_path) is True


def test_report_link_store_is_short_lived():
    from zcode_gateway import api_dash
    token = api_dash._new_report_link("run_test.html")
    assert token
    entry = api_dash._REPORT_LINKS[token]
    assert entry[0] == "run_test.html"
    assert entry[1] > 0
