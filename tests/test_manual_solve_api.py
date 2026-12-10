"""Manual solve gateway API: auth, config persistence, proxying and status shape."""
import json
from types import SimpleNamespace

import pytest
import yaml
from fastapi.testclient import TestClient

from zcode_gateway.app import create_app
from zcode_gateway.config import Config, ManualSolveConfig
from zcode_gateway.manual_solve import ManualSolveManager, SolverError

ADMIN = {"Authorization": "Bearer dummy-admin"}


class FakeSolver:
    def __init__(self, data_dir):
        self.data_dir = data_dir
        self.cfg = ManualSolveConfig()
        self.running = False
        self.shutdown_called = False
        self.start_status = {
            "state": "running", "detail": "", "pid": 1234, "port": 8791, "since": 1.0,
            "exit_code": None,
            "config": {"port": 0, "pool_cap": 0, "dry_run": False},
            "effective_pool_cap": 10,
            "recommendation": {"cap": 10, "total_gb": 16.0, "available_gb": 3.0,
                               "budget_gb": 7.5, "warning": ""},
            "chrome": {"ok": True, "path": "/chrome"}, "exits": 4, "log_tail": [],
        }
        self.stop_status = dict(self.start_status, state="stopped", pid=None, port=None)
        self.stop_error = None
        self.request_result = (200, "application/json", b'{"sessions": []}')

    def status(self):
        return dict(self.start_status if self.running else self.stop_status)

    def is_running(self):
        return self.running

    def start(self):
        self.running = self.start_status["state"] == "running"
        return dict(self.start_status)

    def stop(self):
        if self.stop_error:
            raise SolverError(self.stop_error)
        self.running = False
        return dict(self.stop_status)

    def request(self, method, path, body=None, timeout=30):
        if isinstance(self.request_result, Exception):
            raise self.request_result
        return self.request_result

    def set_pool_cap(self, cap):
        self.cfg.pool_cap = cap
        return max(1, min(16, cap)) if cap else 10

    def effective_pool_cap(self):
        return 10

    def shutdown(self):
        self.shutdown_called = True
        self.running = False

    @property
    def exits_path(self):
        return self.data_dir / "exits.json"


def make_client(tmp_path, monkeypatch, solver):
    cfg = Config(server={"host": "127.0.0.1", "admin_key": "dummy-admin", "port": 8790},
                 accounts={"source": "accounts_dir", "dir": str(tmp_path / "accounts")},
                 store={"sqlite_path": str(tmp_path / "gateway.db")},
                 update={"enabled": False})
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text("server:\n  admin_key: dummy-admin\n", encoding="utf-8")
    cfg._config_file = cfg_path
    app = create_app(cfg)

    def get_solver(state):
        state.manual_solve = solver
        return solver

    monkeypatch.setattr("zcode_gateway.api_dash._manual_solve", get_solver)
    monkeypatch.setattr("zcode_gateway.api_dash._generator", lambda request: object())
    monkeypatch.setattr("zcode_gateway.api_dash._solver_preflight", lambda *a, **k: None)
    return TestClient(app), cfg, cfg_path


@pytest.fixture
def solver(tmp_path):
    return FakeSolver(tmp_path)


@pytest.fixture
def client(tmp_path, monkeypatch, solver):
    with make_client(tmp_path, monkeypatch, solver)[0] as test_client:
        yield test_client


def test_solver_routes_require_admin_key(client):
    routes = [
        ("GET", "/admin/dash/solver/status", None),
        ("GET", "/admin/dash/solver/config", None),
        ("PUT", "/admin/dash/solver/config", {"pool_cap": 3}),
        ("POST", "/admin/dash/solver/start", None),
        ("POST", "/admin/dash/solver/stop", None),
        ("GET", "/admin/dash/solver/state", None),
        ("POST", "/admin/dash/solver/solve", {"sid": "s1", "pid": 1, "dx": 1.0}),
        ("POST", "/admin/dash/solver/skip", {"sid": "s1"}),
        ("POST", "/admin/dash/solver/abandon", {"sid": "s1"}),
        ("POST", "/admin/dash/solver/pool_cap", {"cap": 3}),
        ("GET", "/admin/dash/solver/img/s1/1/bg", None),
    ]
    for method, path, body in routes:
        resp = client.request(method, path, json=body)
        assert resp.status_code in (401, 403), (path, resp.status_code)


def test_status_shape_includes_config_recommendation_and_state(client):
    data = client.get("/admin/dash/solver/status", headers=ADMIN).json()
    assert {"state", "detail", "pid", "port", "since", "exit_code", "config",
            "effective_pool_cap", "recommendation", "chrome", "exits", "log_tail"} <= set(data)
    assert data["state"] == "stopped"
    assert data["recommendation"]["cap"] == 10


def test_config_put_validates_port_and_pool_cap(client):
    assert client.put("/admin/dash/solver/config", headers=ADMIN, json={"port": -1}).status_code == 400
    assert client.put("/admin/dash/solver/config", headers=ADMIN, json={"pool_cap": 17}).status_code == 400
    assert client.put("/admin/dash/solver/config", headers=ADMIN, json={"port": 65536}).status_code == 400
    assert client.put("/admin/dash/solver/config", headers=ADMIN, json={"nope": 1}).status_code == 400
    assert client.put("/admin/dash/solver/config", headers=ADMIN, json={"pool_cap": 16}).status_code == 200
    assert client.put("/admin/dash/solver/config", headers=ADMIN, json={"port": 65535}).status_code == 200
    assert client.put("/admin/dash/solver/config", headers=ADMIN,
                      json={"port": 0, "pool_cap": 0}).status_code == 200


def test_config_put_persists_to_config_yaml_and_updates_memory(tmp_path, monkeypatch, solver):
    test_client, cfg, cfg_path = make_client(tmp_path, monkeypatch, solver)
    with test_client:
        resp = test_client.put("/admin/dash/solver/config", headers=ADMIN,
                               json={"port": 8791, "pool_cap": 5})
        assert resp.status_code == 200
        saved = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))["manual_solve"]
        assert saved == {"port": 8791, "pool_cap": 5, "dry_run": False}
        assert cfg.manual_solve.port == 8791
        assert cfg.manual_solve.pool_cap == 5


def test_config_put_refuses_unparsable_config(tmp_path, monkeypatch, solver):
    test_client, _cfg, cfg_path = make_client(tmp_path, monkeypatch, solver)
    with test_client:
        cfg_path.write_text("::: [unclosed", encoding="utf-8")
        resp = test_client.put("/admin/dash/solver/config", headers=ADMIN, json={"pool_cap": 2})
        assert resp.status_code == 409
        assert cfg_path.read_text(encoding="utf-8") == "::: [unclosed"


def test_config_put_persists_ip_sources_and_get_returns_them(tmp_path, monkeypatch, solver):
    test_client, cfg, cfg_path = make_client(tmp_path, monkeypatch, solver)
    with test_client:
        resp = test_client.put("/admin/dash/solver/config", headers=ADMIN,
                               json={"ip_sources": ["pool", "psiphon"]})
        assert resp.status_code == 200
        assert resp.json()["ip_sources"] == ["pool", "psiphon"]
        saved = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))["manual_solve"]
        assert saved["ip_sources"] == ["pool", "psiphon"]
        assert cfg.manual_solve.ip_sources == ["pool", "psiphon"]
        assert test_client.get("/admin/dash/solver/config", headers=ADMIN).json()["ip_sources"] \
            == ["pool", "psiphon"]


def test_config_put_rejects_unknown_or_duplicate_ip_sources(client):
    resp = client.put("/admin/dash/solver/config", headers=ADMIN,
                      json={"ip_sources": ["direct"]})
    assert resp.status_code == 409
    assert "direct" in resp.json()["detail"]
    assert client.put("/admin/dash/solver/config", headers=ADMIN,
                      json={"ip_sources": ["pool", "pool"]}).status_code == 409
    assert client.put("/admin/dash/solver/config", headers=ADMIN,
                      json={"ip_sources": "pool"}).status_code == 400


def test_manual_solve_config_validates_ip_sources():
    from pydantic import ValidationError
    assert ManualSolveConfig().ip_sources == []
    assert ManualSolveConfig(ip_sources=["pool", "pin"]).ip_sources == ["pool", "pin"]
    with pytest.raises(ValidationError):
        ManualSolveConfig(ip_sources=["direct"])
    with pytest.raises(ValidationError):
        ManualSolveConfig(ip_sources=["pool", "pool"])


def test_solver_exits_filter_sources_and_dedupe(tmp_path):
    from zcode_gateway.api_dash import _solver_exits
    pool_file = tmp_path / "proxies.txt"
    pool_file.write_text(
        "socks5://127.0.0.1:1080\n"
        "http://user:pass@10.0.0.1:8080\n"
        "http://pin.example:3128\n"
        "socks5://127.0.0.1:1080\n", encoding="utf-8")
    manager = SimpleNamespace(pool_file=pool_file, pin_proxy="http://pin.example:3128",
                              psiphon=None, surfshark=None)
    assert [entry["proxy"] for entry in _solver_exits(manager)] == [
        "http://pin.example:3128", "socks5://127.0.0.1:1080", "http://user:pass@10.0.0.1:8080"]
    assert [entry["proxy"] for entry in _solver_exits(manager, ["pool"])] == [
        "socks5://127.0.0.1:1080", "http://user:pass@10.0.0.1:8080",
        "http://pin.example:3128"]
    assert [entry["proxy"] for entry in _solver_exits(manager, ["pin"])] == [
        "http://pin.example:3128"]
    assert _solver_exits(manager, ["psiphon"]) == []


def test_status_exposes_saved_sources_and_live_counts(tmp_path, monkeypatch, solver):
    test_client, cfg, _path = make_client(tmp_path, monkeypatch, solver)
    pool_file = tmp_path / "proxies.txt"
    pool_file.write_text("socks5://127.0.0.1:1080\nhttp://10.0.0.1:8080\n", encoding="utf-8")
    manager = SimpleNamespace(pool_file=pool_file, pin_proxy="http://pin.example:3128",
                              psiphon=None, surfshark=None)
    monkeypatch.setattr("zcode_gateway.api_dash._generator", lambda request: manager)
    cfg.manual_solve.ip_sources = ["pool"]
    with test_client:
        data = test_client.get("/admin/dash/solver/status", headers=ADMIN).json()
    assert data["ip_sources"] == ["pool"]
    options = {option["value"]: option for option in data["ip_source_options"]}
    assert options["pool"] == {"value": "pool", "label": "Proxy pool", "count": 2,
                               "available": True}
    assert options["pin"]["count"] == 1 and options["pin"]["available"] is True
    assert options["psiphon"] == {"value": "psiphon", "label": "Psiphon",
                                  "count": 0, "available": False}


def test_preflight_names_the_selected_sources_when_no_exit(tmp_path, monkeypatch):
    from fastapi import HTTPException
    from zcode_gateway import api_dash
    manager = SimpleNamespace(pool_file=tmp_path / "proxies.txt", pin_proxy="",
                              psiphon=None, surfshark=None, mail_cfg={},
                              _mail_ready=lambda cfg: True)
    state = SimpleNamespace(cfg=SimpleNamespace(
        manual_solve=ManualSolveConfig(ip_sources=["psiphon"])))
    solver = SimpleNamespace(python_exe="python", exits_path=tmp_path / "exits.json")
    monkeypatch.setattr(api_dash, "_solver_python_ready", lambda exe: True)
    monkeypatch.setattr("zcode_gateway.manual_solve.find_chrome", lambda: "/chrome")
    with pytest.raises(HTTPException) as info:
        api_dash._solver_preflight(state, manager, solver)
    assert info.value.status_code == 409
    assert "No exits available from the selected IP sources: Psiphon." in info.value.detail


def test_preflight_writes_only_the_selected_exits(tmp_path, monkeypatch):
    from zcode_gateway import api_dash
    pool_file = tmp_path / "proxies.txt"
    pool_file.write_text("socks5://127.0.0.1:1080\nhttp://10.0.0.1:8080\n", encoding="utf-8")
    manager = SimpleNamespace(pool_file=pool_file, pin_proxy="http://pin.example:3128",
                              psiphon=None, surfshark=None, mail_cfg={},
                              _mail_ready=lambda cfg: True)
    state = SimpleNamespace(cfg=SimpleNamespace(
        manual_solve=ManualSolveConfig(ip_sources=["pin"])))
    solver = SimpleNamespace(python_exe="python", exits_path=tmp_path / "exits.json")
    monkeypatch.setattr(api_dash, "_solver_python_ready", lambda exe: True)
    monkeypatch.setattr("zcode_gateway.manual_solve.find_chrome", lambda: "/chrome")
    api_dash._solver_preflight(state, manager, solver)
    assert [entry["proxy"] for entry in json.loads(solver.exits_path.read_text())] == [
        "http://pin.example:3128"]


def test_start_and_stop_conflicts_return_409(client, solver):
    solver.start_status = dict(solver.start_status, state="failed", detail="port 8791 is in use")
    resp = client.post("/admin/dash/solver/start", headers=ADMIN)
    assert resp.status_code == 409
    assert "in use" in resp.json()["detail"]

    solver.stop_error = "the solver is stopping; try again"
    assert client.post("/admin/dash/solver/stop", headers=ADMIN).status_code == 409

    solver.running = True
    assert client.put("/admin/dash/solver/config", headers=ADMIN,
                      json={"port": 9999}).status_code == 409


def test_start_preflight_failure_is_409(tmp_path, monkeypatch, solver):
    from fastapi import HTTPException

    def refuse(*_a, **_k):
        raise HTTPException(409, "Install Google Chrome, then retry")

    test_client, _cfg, _path = make_client(tmp_path, monkeypatch, solver)
    monkeypatch.setattr("zcode_gateway.api_dash._solver_preflight", refuse)
    with test_client:
        resp = test_client.post("/admin/dash/solver/start", headers=ADMIN)
        assert resp.status_code == 409
        assert "Google Chrome" in resp.json()["detail"]


def test_image_proxy_forwards_png_and_404(client, solver):
    png = b"\x89PNG\r\n\x1a\nfake"
    solver.request_result = (200, "image/png", png)
    resp = client.get("/admin/dash/solver/img/s1/2/bg", headers=ADMIN)
    assert resp.status_code == 200
    assert resp.content == png
    assert resp.headers["content-type"].startswith("image/png")
    assert resp.headers["cache-control"] == "private, max-age=31536000, immutable"

    solver.request_result = (404, "application/json", b'{"error": "no such image"}')
    assert client.get("/admin/dash/solver/img/s1/2/bg", headers=ADMIN).status_code == 404
    assert client.get("/admin/dash/solver/img/s1/2/nope", headers=ADMIN).status_code == 400


def test_state_proxy_returns_503_with_manager_detail_when_down(client, solver):
    solver.request_result = SolverError("the manual solve service is not running")
    resp = client.get("/admin/dash/solver/state", headers=ADMIN)
    assert resp.status_code == 503
    assert "not running" in resp.json()["detail"]


def test_state_and_solve_proxy_solver_payloads(client, solver):
    solver.request_result = (200, "application/json", b'{"sessions": [1]}')
    resp = client.get("/admin/dash/solver/state", headers=ADMIN)
    assert resp.status_code == 200 and resp.json() == {"sessions": [1]}

    solver.request_result = (409, "application/json",
                             b'{"error": "stale pid", "current_pid": 3}')
    resp = client.post("/admin/dash/solver/solve", headers=ADMIN,
                       json={"sid": "s1", "pid": 2, "dx": 12.5})
    assert resp.status_code == 409
    assert resp.json() == {"error": "stale pid", "current_pid": 3}


def test_control_token_is_never_in_any_response(tmp_path, monkeypatch):
    token = "f" * 32
    data = tmp_path / "manual-solve"
    data.mkdir()
    (data / "solver.json").write_text(json.dumps(
        {"pid": 999999, "port": 1, "token": token, "started": 1.0}))
    manager = ManualSolveManager(ManualSolveConfig(), data, spawn=lambda *a, **k: None)
    test_client, _cfg, _path = make_client(tmp_path, monkeypatch, manager)
    with test_client:
        for path in ("/admin/dash/solver/status", "/admin/dash/solver/config",
                     "/admin/dash/solver/state", "/admin/dash/capabilities"):
            resp = test_client.get(path, headers=ADMIN)
            assert token not in resp.text, path


def test_capabilities_report_manual_solve(client):
    features = client.get("/admin/dash/capabilities", headers=ADMIN).json()["features"]
    assert features["manual_solve"] is True
    assert "manual_solve_chrome" in features


def test_gateway_shutdown_stops_the_solver(tmp_path, monkeypatch, solver):
    test_client, _cfg, _path = make_client(tmp_path, monkeypatch, solver)
    with test_client:
        assert test_client.get("/admin/dash/solver/status", headers=ADMIN).status_code == 200
        assert solver.shutdown_called is False
    assert solver.shutdown_called is True
