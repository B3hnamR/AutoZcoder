"""Settings: dropdown choices come from the server, and enum values are validated."""
from pathlib import Path

import yaml
from fastapi.testclient import TestClient

from zcode_gateway.app import create_app
from zcode_gateway.api_dash import _EDITABLE
from zcode_gateway.config import load_config


def _client(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    conf = tmp_path / "prod.yml"
    conf.write_text("server:\n  port: 9997\n", encoding="utf-8")
    cfg = load_config(conf)
    cfg.update.enabled = False
    cfg.pool.balance_poll_seconds = 0
    cfg.accounts.source = "pool_file"
    cfg.accounts.pool_file = str(tmp_path / "empty.json")
    (tmp_path / "empty.json").write_text('{"accounts": []}', encoding="utf-8")
    cfg.store.sqlite_path = str(tmp_path / "g.db")
    cfg.logging.capture_dir = str(tmp_path / "logs")
    return cfg, conf, create_app(cfg)


def test_settings_endpoint_ships_the_dropdown_choices(tmp_path, monkeypatch):
    cfg, _, app = _client(tmp_path, monkeypatch)
    h = {"Authorization": f"Bearer {cfg.server.admin_key}"}
    with TestClient(app) as c:
        s = c.get("/admin/dash/settings", headers=h).json()
    choices = s["choices"]
    assert [o["value"] for o in choices["pool.strategy"]] == [
        "drain_first", "least_in_flight", "round_robin", "least_recently_used", "quota_aware"]
    for path, opts in choices.items():
        for o in opts:
            assert o["label"] and o["desc"], (path, o)         # every option is explained
    assert {"accounts.source", "logging.level", "models.default_effort", "server.host"} <= set(choices)
    assert "GLM-5.4" in s["models"] and "GLM-5.3-Flash" in s["models"]
    assert "enabled" in s["effective"]["update"]                 # update.* shows its real value


def test_doctor_reports_runtime_and_individual_packages(tmp_path, monkeypatch):
    from zcode_gateway.generator import EnvSetup, GEN_DEPS

    cfg, _, app = _client(tmp_path, monkeypatch)
    app.state.desktop_webview = {"status": "error", "message": "WebView2 could not initialize."}
    monkeypatch.setattr(EnvSetup, "_find_python", lambda self: "private/python.exe")
    monkeypatch.setattr(EnvSetup, "_missing_deps", lambda self, py: ["socks"])
    monkeypatch.setattr(EnvSetup, "_chromium_ok", lambda self, py: True)
    monkeypatch.setattr(EnvSetup, "_chromium_launches", lambda self, py: False)
    monkeypatch.setattr(EnvSetup, "start_install", lambda self: (_ for _ in ()).throw(AssertionError("read-only")))
    h = {"Authorization": f"Bearer {cfg.server.admin_key}"}
    with TestClient(app) as client:
        assert client.get("/admin/dash/doctor").status_code in (401, 403)
        response = client.get("/admin/dash/doctor", headers=h)
    assert response.status_code == 200, response.text
    report = response.json()
    assert report["repairable"]
    items = {item["label"]: item for section in report["sections"] for item in section["items"]}
    assert items["Microsoft Edge WebView2 Runtime"]["action"] == "webview"
    assert items["Playwright Chromium"]["status"] == "error"
    assert len(report["sections"][2]["items"]) == len(GEN_DEPS)
    assert items["PySocks"]["status"] == "missing"
    assert items["playwright"]["status"] == "ready"
    assert "private/python.exe" not in response.text


def test_activity_warns_only_when_pending_routes_block_signups(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from zcode_gateway import api_dash

    cfg, _, app = _client(tmp_path, monkeypatch)
    mail = {"routing_pending": ["pending.example"], "routing_in_use_done": True}
    state = SimpleNamespace(generator=SimpleNamespace(mail_config=lambda: mail))
    monkeypatch.setattr(api_dash, "get_state", lambda request: state)
    headers = {"Authorization": f"Bearer {cfg.server.admin_key}"}
    with TestClient(app) as client:
        assert "routing" not in client.get("/admin/dash/activity", headers=headers).json()["attention"]
        mail["routing_in_use_done"] = False
        assert "routing" in client.get("/admin/dash/activity", headers=headers).json()["attention"]


def test_saving_strategy_updates_live_accounts_pool_without_restart(tmp_path, monkeypatch):
    cfg, conf, app = _client(tmp_path, monkeypatch)
    h = {"Authorization": f"Bearer {cfg.server.admin_key}"}
    with TestClient(app) as c:
        # Spreading load is the default; switching it must still apply live.
        assert c.get("/admin/pool/state", headers=h).json()["strategy"] == "round_robin"
        result = c.put("/admin/dash/settings", headers=h, json={"values": {"pool.strategy": "drain_first"}})
        assert result.json() == {"changed": ["pool.strategy"], "restart_required": False}
        assert c.get("/admin/pool/state", headers=h).json()["strategy"] == "drain_first"
    assert yaml.safe_load(conf.read_text(encoding="utf-8"))["pool"]["strategy"] == "drain_first"


def test_enum_settings_reject_values_that_would_break_the_next_boot(tmp_path, monkeypatch):
    cfg, conf, app = _client(tmp_path, monkeypatch)
    h = {"Authorization": f"Bearer {cfg.server.admin_key}"}
    with TestClient(app) as c:
        put = lambda values: c.put("/admin/dash/settings", headers=h, json={"values": values})
        for bad in ({"pool.strategy": "fastest"}, {"accounts.source": "cloud"},
                    {"logging.level": "LOUD"}, {"models.default": "  "}):
            r = put(bad)
            assert r.status_code == 400, bad
        assert "must be one of" in put({"pool.strategy": "fastest"}).json()["detail"]

        assert put({"pool.strategy": "round_robin"}).status_code == 200
        assert put({"logging.level": "debug"}).status_code == 200      # normalised
        assert put({"server.host": "0.0.0.0"}).status_code == 400
        assert "host" not in yaml.safe_load(conf.read_text(encoding="utf-8"))["server"]
        monkeypatch.setenv("ZCODE_GATEWAY_SERVER__ADMIN_KEY", "fixture-public-admin")
        monkeypatch.setenv("ZCODE_GATEWAY_SERVER__CLIENT_KEYS", '[{"key":"fixture-public-client"}]')
        assert put({"server.host": "0.0.0.0"}).status_code == 200
        assert put({"server.host": "my-pc.lan"}).status_code == 200
    written = yaml.safe_load(conf.read_text(encoding="utf-8"))
    assert written["pool"]["strategy"] == "round_robin"
    assert written["logging"]["level"] == "DEBUG"
    assert written["server"]["host"] == "my-pc.lan"


def test_every_editable_setting_round_trips(tmp_path, monkeypatch):
    cfg, conf, app = _client(tmp_path, monkeypatch)
    values = {
        "server.host": "localhost", "server.port": 18788,
        "pool.strategy": "round_robin", "pool.min_balance_micro": 2,
        "pool.refresh_lead_seconds": 90, "pool.cooldown_seconds": 12,
        "pool.allow_token_refresh": False,
        "pool.max_in_flight_per_account": 2, "pool.acquire_wait_seconds": 1.5,
        "pool.balance_poll_seconds": 42, "pool.blocked_model_cooldown_seconds": 60,
        "upstream.timeout_connect": 3.5, "upstream.timeout_read": 90.5,
        "upstream.max_attempts": 2, "upstream.anthropic_cache_control": False,
        "upstream.overload_max_attempts": 5, "upstream.overload_base_delay_seconds": 0.5,
        "upstream.overload_max_delay_seconds": 12,
        "accounts.source": "pool_file", "accounts.dir": "./saved", "accounts.pool_file": "./saved.json",
        "logging.level": "WARNING", "logging.capture": True,
        "models.default": "GLM-5.4", "models.default_anthropic": "GLM-5.3-Flash",
        "models.auto_free_fallback.enabled": False, "models.default_effort": "max",
        "models.glm54_reasoning.enabled": True, "models.glm54_reasoning.max_effort": "high",
        "models.glm54_reasoning.thinking_history": "clear",
        "models.glm54_reasoning.discuss_before_diverging": True,
        "models.glm54_reasoning.execution_pacing": True,
        "models.pacing.enabled": False, "models.pacing.min_gap_ms": 75, "models.pacing.max_gap_ms": 175,
        "update.enabled": False, "update.interval_hours": 2.5,
        "desktop.close_to_tray": True, "desktop.minimize_to_tray": True,
    }
    assert values.keys() == _EDITABLE.keys()
    headers = {"Authorization": f"Bearer {cfg.server.admin_key}"}
    with TestClient(app) as client:
        result = client.put("/admin/dash/settings", headers=headers, json={"values": values})
        assert result.status_code == 200, result.json()
        # Tray behaviour is read live by the desktop shell; nothing to restart.
        assert result.json()["restart_required"]
        assert client.get("/admin/dash/settings", headers=headers).json()["values"] == values
        for invalid in ({"server.port": 1.5}, {"logging.capture": []}, {"accounts.dir": " "},
                        {"upstream.timeout_read": -1}, {"upstream.max_attempts": 0},
                        {"models.pacing.min_gap_ms": 200}, {"desktop.close_to_tray": "maybe"}):
            assert client.put("/admin/dash/settings", headers=headers,
                              json={"values": invalid}).status_code == 400
    effective = load_config(conf).model_dump()
    for path, value in values.items():
        actual = effective
        for part in path.split("."):
            actual = actual[part]
        if path.startswith("accounts.") and path != "accounts.source":
            actual = "./" + Path(actual).name
        assert actual == value, path
    # Tray behaviour is read live by the desktop shell: a tray-only save
    # needs no restart, and nothing else on disk is disturbed.
    with TestClient(app) as client:
        live_desktop = app.state.app_state.cfg.desktop
        only_tray = client.put("/admin/dash/settings", headers=headers,
                               json={"values": {"desktop.close_to_tray": False}})
        assert only_tray.status_code == 200, only_tray.json()
        assert only_tray.json()["restart_required"] is False
        assert app.state.app_state.cfg.desktop is live_desktop
        assert live_desktop.close_to_tray is False
        assert load_config(conf).desktop.close_to_tray is False


def test_glm54_reasoning_settings_apply_live_and_validate(tmp_path, monkeypatch):
    from zcode_gateway.config import Config
    from zcode_gateway.zcode_bootstrap import DISCUSS_BEFORE_DIVERGING, EXECUTION_PACING

    cfg, conf, app = _client(tmp_path, monkeypatch)
    headers = {"Authorization": f"Bearer {cfg.server.admin_key}"}
    values = {"models.glm54_reasoning.enabled": True,
              "models.glm54_reasoning.max_effort": "low",
              "models.glm54_reasoning.thinking_history": "clear",
              "models.glm54_reasoning.discuss_before_diverging": True,
              "models.glm54_reasoning.execution_pacing": True}
    with TestClient(app) as client:
        initial = client.get('/admin/dash/settings', headers=headers).json()
        assert initial['reasoning_guidance'] == DISCUSS_BEFORE_DIVERGING
        assert initial['execution_pacing_guidance'] == EXECUTION_PACING
        assert initial['effective']['models']['glm54_reasoning']['execution_pacing'] is False
        assert initial['effective']['models']['glm54_reasoning']['enabled'] is False
        result = client.put('/admin/dash/settings', headers=headers, json={'values': values})
        assert result.status_code == 200, result.text
        assert result.json()['restart_required'] is False
        live = app.state.app_state.cfg.models.glm54_reasoning
        assert live.enabled and live.max_effort == 'low' and live.thinking_history == 'clear'
        assert live.discuss_before_diverging
        assert live.execution_pacing
        for path, bad in [('max_effort', 'fast'), ('thinking_history', 'sometimes'), ('enabled', 'maybe')]:
            assert client.put('/admin/dash/settings', headers=headers,
                              json={'values': {'models.glm54_reasoning.' + path: bad}}).status_code == 400
    assert load_config(conf).models.glm54_reasoning == live
    for field, bad in [('max_effort', 'fast'), ('thinking_history', 'sometimes')]:
        try:
            Config.model_validate({'models': {'glm54_reasoning': {field: bad}}})
        except ValueError:
            pass
        else:
            raise AssertionError('invalid reasoning policy accepted')


def test_execution_pacing_saves_independently_and_turns_off_live(tmp_path, monkeypatch):
    cfg, conf, app = _client(tmp_path, monkeypatch)
    headers = {"Authorization": f"Bearer {cfg.server.admin_key}"}
    with TestClient(app) as client:
        for enabled in (True, False):
            result = client.put('/admin/dash/settings', headers=headers, json={'values': {
                'models.glm54_reasoning.execution_pacing': enabled}})
            assert result.status_code == 200, result.text
            assert result.json()['restart_required'] is False
            policy = app.state.app_state.cfg.models.glm54_reasoning
            assert policy.execution_pacing is enabled
            assert not policy.enabled and not policy.discuss_before_diverging
            assert load_config(conf).models.glm54_reasoning == policy
