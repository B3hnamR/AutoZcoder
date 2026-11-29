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
