"""z.ai refuses whole email domains (EMAIL_DOMAIN_BLOCKED): remember it, skip
it, warn, and stop instead of burning an email + captcha per attempt."""

import sys
from pathlib import Path

import pytest

GEN = Path(__file__).resolve().parent.parent / "generator"
if str(GEN) not in sys.path:
    sys.path.insert(0, str(GEN))

from zcode_gateway.generator import GeneratorManager  # noqa: E402


def _worker():
    # generator/main.py imports Playwright at module level. ci.yml installs
    # neither, so an unguarded import here stops collection for the whole
    # suite; only the three worker tests below need it.
    pytest.importorskip("playwright.sync_api")
    import main as gen_main  # noqa: E402
    return gen_main


# --------------------------------------------------------------------------- #
# Worker side: record + classify
# --------------------------------------------------------------------------- #

def test_worker_records_a_blocked_domain_once(tmp_path, monkeypatch):
    gen_main = _worker()
    monkeypatch.setenv("ZAI_OUTPUT_DIR", str(tmp_path))
    gen_main._remember_blocked_domain("Example.COM")
    gen_main._remember_blocked_domain("example.com")
    gen_main._remember_blocked_domain("other.test")
    lines = (tmp_path / "blocked_domains.txt").read_text(encoding="utf-8").splitlines()
    assert [line.split("\t")[0] for line in lines] == ["example.com", "other.test"]


def test_worker_block_is_a_published_category():
    gen_main = _worker()
    result = gen_main._auto_result("email_domain_blocked", "a@blocked.test")
    assert result["category"] == "email_domain_blocked"
    assert "EMAIL_DOMAIN_BLOCKED" in result["message"] or "refuses" in result["message"]
    assert result["email"] == "a@blocked.test"


def test_worker_block_without_output_dir_is_safe(monkeypatch):
    gen_main = _worker()
    monkeypatch.delenv("ZAI_OUTPUT_DIR", raising=False)
    gen_main._remember_blocked_domain("example.com")   # must not raise


# --------------------------------------------------------------------------- #
# Gateway side: read, skip, clear
# --------------------------------------------------------------------------- #

def _manager(tmp_path):
    manager = GeneratorManager(tmp_path, data_dir=tmp_path / "data")
    manager.mail_cfg = {
        "domains": ["one.test", "two.test"], "active": "one.test",
        "inbox_url": "https://worker.invalid/inbox", "inbox_secret": "dummy",
        "inbox_ok": True, "rotate": True,
        "routing_done": ["one.test", "two.test"],
    }
    return manager


def test_blocked_domains_read_and_clear(tmp_path):
    manager = _manager(tmp_path)
    try:
        path = manager.data_dir / "blocked_domains.txt"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("one.test\t2026-11-30T00:00:00Z\n", encoding="utf-8")
        assert manager.blocked_domains() == ["one.test"]
        assert manager._mail_domains_usable(manager.mail_cfg) == ["two.test"]
        assert manager.clear_blocked_domains() == []
        assert manager.blocked_domains() == []
    finally:
        manager.shutdown()


def test_worker_env_skips_a_blocked_domain(tmp_path):
    manager = _manager(tmp_path)
    try:
        (manager.data_dir / "blocked_domains.txt").write_text(
            "one.test\t2026-11-30T00:00:00Z\n", encoding="utf-8")
        env = manager._worker_env("w1")
        assert env["ZAI_MAIL_DOMAINS"] == "two.test"
        assert env["ZAI_MAIL_DOMAIN"] == "two.test"
    finally:
        manager.shutdown()


def test_preflight_refuses_when_every_domain_is_blocked(tmp_path, monkeypatch):
    manager = _manager(tmp_path)
    try:
        manager.env_setup.check = lambda: {"all_ok": True}
        manager._verify_inbox = lambda *a, **kw: {"ok": True}
        manager.auto_ai_ready = lambda: True
        manager.mail_cfg["rotate"] = False
        (manager.data_dir / "blocked_domains.txt").write_text(
            "one.test\t2026-11-30T00:00:00Z\n", encoding="utf-8")
        monkeypatch.setattr("zcode_gateway.generator.sys.platform", "win32")
        with pytest.raises(ValueError, match="EMAIL_DOMAIN_BLOCKED"):
            manager._auto_preflight({**manager.auto_generate.config(),
                                     "ip_source": "direct", "captcha": "auto"})
    finally:
        manager.shutdown()


def test_preflight_passes_with_one_usable_domain(tmp_path, monkeypatch):
    manager = _manager(tmp_path)
    try:
        manager.env_setup.check = lambda: {"all_ok": True}
        manager._verify_inbox = lambda *a, **kw: {"ok": True}
        manager.auto_ai_ready = lambda: True
        (manager.data_dir / "blocked_domains.txt").write_text(
            "one.test\t2026-11-30T00:00:00Z\n", encoding="utf-8")
        monkeypatch.setattr("zcode_gateway.generator.sys.platform", "win32")
        manager._auto_preflight({**manager.auto_generate.config(),
                                 "ip_source": "direct", "captcha": "auto"})
        assert manager._auto_runtime_snapshot.mail_cfg["active"] == "one.test"
    finally:
        manager.shutdown()


def test_manual_start_guard_mentions_the_domain(tmp_path):
    manager = _manager(tmp_path)
    try:
        manager.mail_cfg["rotate"] = False
        (manager.data_dir / "blocked_domains.txt").write_text(
            "one.test\t2026-11-30T00:00:00Z\n", encoding="utf-8")
        result = manager.start_workers_checked(1, emit=lambda *_: None)
        assert "EMAIL_DOMAIN_BLOCKED" in result["error"]
    finally:
        manager.shutdown()


@pytest.mark.asyncio
async def test_auto_public_carries_blocked_domains(tmp_path):
    from zcode_gateway import api_dash
    from types import SimpleNamespace
    manager = _manager(tmp_path)
    try:
        (manager.data_dir / "blocked_domains.txt").write_text(
            "one.test\t2026-11-30T00:00:00Z\n", encoding="utf-8")
        body = api_dash._auto_public(
            SimpleNamespace(status=lambda: {}, config=lambda: {}), manager)
        assert body["blocked_domains"] == ["one.test"]
    finally:
        manager.shutdown()


def test_blocked_category_pauses_the_run():
    from zcode_gateway.auto_generate import _CATEGORIES, _PAUSE_CATEGORIES, _REASONS
    assert "email_domain_blocked" in _CATEGORIES
    assert "email_domain_blocked" in _PAUSE_CATEGORIES
    assert "email_domain_blocked" in _REASONS
