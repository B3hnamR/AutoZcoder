"""Offline tests for the four-step email setup wizard backend."""
from __future__ import annotations

import subprocess
import threading
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from zcode_gateway.generator import DeployCancelled, GeneratorManager


def manager(tmp_path: Path) -> GeneratorManager:
    mgr = GeneratorManager.__new__(GeneratorManager)
    mgr.mail_cfg_path = tmp_path / "mail.json"
    mgr.mail_cfg = {
        "domains": [], "active": "", "inbox_url": "",
        "inbox_secret": "", "inbox_ok": False,
    }
    mgr.data_dir = tmp_path
    return mgr


def proc(stdout="", stderr="", code=0):
    return subprocess.CompletedProcess(["wrangler"], code, stdout, stderr)


@pytest.mark.parametrize("auth", [
    {"CLOUDFLARE_API_TOKEN": "environment-token"},
    {"CF_API_TOKEN": "environment-token"},
    {"CLOUDFLARE_API_KEY": "environment-key", "CLOUDFLARE_EMAIL": "owner@example.com"},
])
def test_account_selection_preserves_environment_auth(tmp_path, monkeypatch, auth):
    mgr = manager(tmp_path)
    for name in mgr._CF_ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    for name, value in auth.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "old-account")
    mgr.mail_cfg["cf_account_id"] = "selected-account"
    env = mgr._full_env()
    assert all(env[name] == value for name, value in auth.items())
    assert env["CLOUDFLARE_ACCOUNT_ID"] == "selected-account"


def test_saved_auth_removes_competing_environment_auth(tmp_path, monkeypatch):
    mgr = manager(tmp_path)
    for name in mgr._CF_ENV_VARS:
        monkeypatch.setenv(name, "inherited-value")
    mgr.mail_cfg.update(cf_global_key="saved-key", cf_email="owner@example.com")
    env = mgr._full_env()
    assert env["CLOUDFLARE_API_KEY"] == "saved-key"
    assert env["CLOUDFLARE_EMAIL"] == "owner@example.com"
    assert env["CLOUDFLARE_ACCOUNT_ID"] == "inherited-value"
    assert all(name not in env for name in ("CLOUDFLARE_API_TOKEN", "CF_API_TOKEN", "CF_API_KEY", "CF_EMAIL"))


def test_preflight_blocks_missing_domains(tmp_path):
    mgr = manager(tmp_path)
    mgr._cf_has_auth = lambda: False
    mgr._npx = lambda: ""
    result = mgr.preflight()
    checks = {item["name"]: item for item in result["checks"]}
    assert result["blocking"] is True
    assert checks["domains"]["status"] == "fail"


def test_preflight_warns_for_rejected_domain(tmp_path):
    mgr = manager(tmp_path)
    mgr.mail_cfg["domains"] = ["blocked.example"]
    (tmp_path / "blocked_domains.txt").write_text("blocked.example\n", encoding="utf-8")
    mgr._cf_has_auth = lambda: False
    mgr._npx = lambda: ""
    checks = {item["name"]: item for item in mgr.preflight()["checks"]}
    assert checks["domains"]["status"] == "warn"
    assert "blocked.example" in checks["domains"]["detail"]


def test_preflight_returns_cloudflare_account_choices(tmp_path):
    mgr = manager(tmp_path)
    mgr.mail_cfg["domains"] = ["mail.example.com"]
    mgr._cf_has_auth = lambda: True
    mgr._npx = lambda: "npx"
    mgr._cf_call = MagicMock(return_value={"result": [
        {"id": "a" * 32, "name": "Alpha"},
        {"id": "b" * 32, "name": "Beta"},
    ]})
    result = mgr.preflight()
    checks = {item["name"]: item for item in result["checks"]}
    assert checks["cloudflare"]["status"] == "warn"
    assert [account["name"] for account in result["accounts"]] == ["Alpha", "Beta"]


def test_preflight_reports_rejected_credential(tmp_path):
    mgr = manager(tmp_path)
    mgr.mail_cfg["domains"] = ["mail.example.com"]
    mgr._cf_has_auth = lambda: True
    mgr._npx = lambda: "npx"
    mgr._cf_call = MagicMock(side_effect=RuntimeError("invalid token"))
    checks = {item["name"]: item for item in mgr.preflight()["checks"]}
    assert checks["cloudflare"]["status"] == "fail"
    assert "invalid token" in checks["cloudflare"]["detail"]


def test_progress_returns_only_lines_after_sequence(tmp_path):
    mgr = manager(tmp_path)
    mgr._deploy_log("first")
    sequence = mgr.deploy_progress()["seq"]
    mgr._deploy_log("second")
    progress = mgr.deploy_progress(after=sequence)
    assert [line["text"] for line in progress["lines"]] == ["second"]


def test_progress_records_stage_status(tmp_path):
    mgr = manager(tmp_path)
    mgr._deploy_step("node", "running")
    mgr._deploy_step("node", "ok", "Node.js ready")
    stage = mgr.deploy_progress()["steps"]["node"]
    assert stage == {"status": "ok", "detail": "Node.js ready"}


def test_cancel_sets_running_deploy_event(tmp_path):
    mgr = manager(tmp_path)
    cancel = threading.Event()
    with mgr._deploy_state_lock():
        state = mgr._deploy_state()
        state["running"] = True
        state["cancel"] = cancel
    result = mgr.cancel_deploy()
    assert result["ok"] is True
    assert cancel.is_set()


def test_cancel_when_idle_is_not_an_error_response_exception(tmp_path):
    result = manager(tmp_path).cancel_deploy()
    assert result["ok"] is False
    assert "no email setup" in result["error"]


def test_deploy_cancelled_result_keeps_completed_work(tmp_path, monkeypatch):
    mgr = manager(tmp_path)
    monkeypatch.setattr(mgr, "set_cf_credentials", lambda *args: "")
    monkeypatch.setattr(
        mgr, "_deploy_worker_locked",
        lambda progress=None: (_ for _ in ()).throw(DeployCancelled("stopped")),
    )
    result = mgr.deploy_worker()
    assert result["ok"] is False
    assert result["cancelled"] is True
    assert mgr.deploy_progress()["running"] is False


def test_all_cloudflare_mx_records_pass(tmp_path):
    mgr = manager(tmp_path)
    mgr._cf_call = MagicMock(return_value={"result": [
        {"type": "MX", "content": "route1.mx.cloudflare.net"},
        {"type": "MX", "content": "route2.mx.cloudflare.net"},
        {"type": "MX", "content": "route3.mx.cloudflare.net"},
    ]})
    assert mgr._cf_mx_status("zone", "example.com")["ok"] is True


def test_missing_cloudflare_mx_records_explains_delivery_failure(tmp_path):
    mgr = manager(tmp_path)
    mgr._cf_call = MagicMock(return_value={"result": []})
    result = mgr._cf_mx_status("zone", "example.com")
    assert result["ok"] is False
    assert "Turn on Email Routing" in result["error"]


def test_foreign_mx_record_is_reported(tmp_path):
    mgr = manager(tmp_path)
    mgr._cf_call = MagicMock(return_value={"result": [
        {"type": "MX", "content": "route1.mx.cloudflare.net"},
        {"type": "MX", "content": "route2.mx.cloudflare.net"},
        {"type": "MX", "content": "route3.mx.cloudflare.net"},
        {"type": "MX", "content": "aspmx.l.google.com"},
    ]})
    result = mgr._cf_mx_status("zone", "example.com")
    assert result["ok"] is False
    assert "aspmx.l.google.com" in result["error"]


def test_delivery_requires_cloudflare_credentials(tmp_path):
    mgr = manager(tmp_path)
    mgr._cf_has_auth = lambda: False
    result = mgr.domain_delivery_status("example.com")
    assert result["ok"] is False
    assert "token" in result["error"].lower()


def test_delivery_passes_active_zone_catchall_and_mx(tmp_path):
    mgr = manager(tmp_path)
    mgr._cf_has_auth = lambda: True
    mgr._cf_zone_for = lambda domain: ("zone", "example.com", "active")
    worker = mgr._worker_name()

    def cf_call(method, path, **kwargs):
        if "catch_all" in path:
            return {"result": {"enabled": True, "actions": [
                {"type": "worker", "value": [worker]},
            ]}}
        return {"result": [
            {"type": "MX", "content": "route1.mx.cloudflare.net"},
            {"type": "MX", "content": "route2.mx.cloudflare.net"},
            {"type": "MX", "content": "route3.mx.cloudflare.net"},
        ]}

    mgr._cf_call = cf_call
    result = mgr.domain_delivery_status("example.com")
    assert result["ok"] is True
    assert result["catch_all_ok"] is True
    assert result["mx"]["ok"] is True


def test_delivery_rejects_pending_zone(tmp_path):
    mgr = manager(tmp_path)
    mgr._cf_has_auth = lambda: True
    mgr._cf_zone_for = lambda domain: ("zone", "example.com", "pending")
    result = mgr.domain_delivery_status("example.com")
    assert result["ok"] is False
    assert "nameserver" in result["error"].lower()


def test_delivery_does_not_confirm_failed_dns_lookup(tmp_path):
    mgr = manager(tmp_path)
    mgr._cf_has_auth = lambda: True
    mgr._cf_zone_for = lambda domain: ("zone", "example.com", "active")
    worker = mgr._worker_name()

    def cf_call(method, path, **kwargs):
        if "catch_all" in path:
            return {"result": {"enabled": True, "actions": [{"type": "worker", "value": [worker]}]}}
        raise RuntimeError("DNS read permission denied")

    mgr._cf_call = cf_call
    result = mgr.domain_delivery_status("example.com")
    assert result["ok"] is False
    assert result["catch_all_ok"] is True and result["mx"]["ok"] is None
    assert result["error"] == "DNS read permission denied"


def test_routing_cancellation_stops_before_next_domain(tmp_path):
    mgr = manager(tmp_path)
    mgr.mail_cfg["domains"] = ["first.example", "second.example"]
    cancel = threading.Event()
    mgr._deploy_state()["cancel"] = cancel
    routed = []

    def route(domain):
        routed.append(domain)
        cancel.set()
        return {"ok": True, "domain": domain}

    mgr.auto_route_domain = route
    with pytest.raises(DeployCancelled):
        mgr.auto_route_all()
    assert routed == ["first.example"]


def test_cancelled_deploy_does_not_make_cloudflare_request(tmp_path, monkeypatch):
    import httpx

    mgr = manager(tmp_path)
    cancel = threading.Event()
    cancel.set()
    mgr._deploy_state()["cancel"] = cancel
    monkeypatch.setattr(httpx, "request", MagicMock(side_effect=AssertionError("must not contact Cloudflare")))
    with pytest.raises(DeployCancelled):
        mgr._cf_call("PUT", "/zones/zone/email/routing/rules/catch_all", {})


def test_account_options_parse_multiple_whoami_rows(tmp_path):
    mgr = manager(tmp_path)
    mgr._cf_has_auth = lambda: False
    output = (
        "Account Alpha | " + "a" * 32 + "\n"
        "Account Beta | " + "b" * 32 + "\n"
    )
    result = mgr._cf_account_options(output)
    assert {item["id"] for item in result} == {"a" * 32, "b" * 32}


def test_live_runner_cancel_kills_process_tree(monkeypatch):
    from zcode_gateway import generator

    cancel = threading.Event()
    cancel.set()
    process = MagicMock()
    process.stdout = []
    process.poll.return_value = None
    monkeypatch.setattr(subprocess, "Popen", lambda *args, **kwargs: process)
    killed = []
    monkeypatch.setattr(generator, "_kill_process_tree", lambda proc: killed.append(proc))

    try:
        generator._run_capture(["tool"], ".", 30, cancel=cancel)
    except DeployCancelled:
        pass
    else:
        raise AssertionError("DeployCancelled was not raised")
    assert killed == [process]
