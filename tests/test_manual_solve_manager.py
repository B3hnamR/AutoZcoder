"""ManualSolveManager lifecycle: spawn, health, crash, orphan and shutdown handling."""
import json
import stat
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from zcode_gateway.config import ManualSolveConfig
from zcode_gateway.manual_solve import ManualSolveManager

REPO = Path(__file__).resolve().parent.parent
SOLVE_APP = REPO / "zcode_gateway" / "solve_app"
GENERATOR = REPO / "generator"


def _free_port() -> int:
    import socket
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class FakeProc:
    """The child process handle: a real pid, a pollable exit code, a recorded kill."""

    def __init__(self, pid):
        self.pid = pid
        self._code = None
        self.killed = False
        self.stdout = None

    def poll(self):
        return self._code

    def wait(self, timeout=None):
        deadline = None if timeout is None else time.time() + timeout
        while self._code is None:
            if deadline is not None and time.time() > deadline:
                raise subprocess.TimeoutExpired("fake-solver", timeout)
            time.sleep(0.02)
        return self._code

    def exit(self, code=0):
        self._code = code

    def kill(self):
        self.killed = True
        self._code = -9


class FakeChild:
    """An in-process solver HTTP server plus a real sleeper process pid."""

    def __init__(self, ignore_shutdown=False):
        self.ignore_shutdown = ignore_shutdown
        self.calls = []
        self.httpd = None
        self.proc = None
        self.sleeper = None
        self.pool_cap = None
        self.spawns = 0
        self.env = {}
        self.cwd = ""
        self.shutdown_seen = threading.Event()

    def spawn(self, argv, cwd, env, kwargs):
        self.spawns += 1
        self.argv, self.cwd, self.env, self.kwargs = argv, cwd, env, kwargs
        port = int(env["SOLVE_PORT"])
        self.httpd = ThreadingHTTPServer(("127.0.0.1", port), self._handler())
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.sleeper = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(120)"], start_new_session=True)
        self.proc = FakeProc(self.sleeper.pid)
        return self.proc

    def _handler(self):
        child = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _json(self, obj, code=200):
                body = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                child.calls.append(("GET", self.path, None))
                if self.path == "/api/health":
                    return self._json({"app": "autozcoder-manual-solve", "ok": True,
                                       "pid": child.proc.pid if child.proc else 0,
                                       "port": child.httpd.server_address[1], "started": 1.0})
                if self.path == "/api/state":
                    return self._json({"pool_cap": child.pool_cap, "sessions": []})
                return self._json({"error": "not found"}, 404)

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n) or b"{}")
                child.calls.append(("POST", self.path, body))
                if self.path == "/api/view":
                    return self._json({"ok": True, "paused": body.get("tab") != "solver"})
                if self.path == "/api/pool_cap":
                    child.pool_cap = body.get("cap")
                    return self._json({"ok": True, "cap": child.pool_cap})
                if self.path == "/api/shutdown":
                    child.shutdown_seen.set()
                    self._json({"ok": True})
                    if not child.ignore_shutdown:
                        threading.Thread(target=child._shutdown, daemon=True).start()
                    return
                return self._json({"ok": True})

        return Handler

    def _shutdown(self):
        try:
            self.httpd.shutdown()
            self.httpd.server_close()
        finally:
            if self.proc:
                self.proc.exit(0)
            if self.sleeper and self.sleeper.poll() is None:
                self.sleeper.kill()

    def crash(self, code=1):
        if self.sleeper and self.sleeper.poll() is None:
            self.sleeper.kill()
        if self.proc:
            self.proc.exit(code)

    def close(self):
        if self.httpd:
            try:
                self.httpd.shutdown()
                self.httpd.server_close()
            except Exception:
                pass
        if self.sleeper and self.sleeper.poll() is None:
            self.sleeper.kill()
            self.sleeper.wait(timeout=5)


@pytest.fixture
def make_child():
    made = []

    def factory(ignore_shutdown=False):
        child = FakeChild(ignore_shutdown=ignore_shutdown)
        made.append(child)
        return child

    yield factory
    for child in made:
        child.close()


def make_manager(tmp_path, spawn, *, port=0, pool_cap=0, dry_run=True) -> ManualSolveManager:
    mail = tmp_path / "mail.json"
    if not mail.exists():
        mail.write_text(json.dumps({"domains": ["example.test"], "active": "example.test",
                                    "routing_done": ["example.test"],
                                    "inbox_url": "http://127.0.0.1:9", "inbox_secret": "s"}))
    manager = ManualSolveManager(
        ManualSolveConfig(port=port, pool_cap=pool_cap, dry_run=dry_run),
        tmp_path / "manual-solve", gateway_port=8790, python_exe=sys.executable,
        generator_dir=str(GENERATOR), mail_config=str(mail),
        gateway_url="http://127.0.0.1:8790", gateway_token="internal-test",
        service_dir=SOLVE_APP, spawn=spawn)
    manager.health_timeout_s = 5.0
    return manager


def test_start_spawns_health_checks_and_enables_the_pool(tmp_path, make_child):
    child = make_child()
    manager = make_manager(tmp_path, child.spawn)
    status = manager.start()
    assert status["state"] == "running"
    assert status["pid"] == child.proc.pid
    assert status["port"] == int(child.env["SOLVE_PORT"])
    assert int(child.env["SOLVE_PORT"]) >= 8811
    assert int(child.env["SOLVE_PORT"]) != 8790
    calls = [(method, path) for method, path, _body in child.calls]
    assert ("POST", "/api/view") in calls
    assert ("POST", "/api/pool_cap") in calls
    assert next(b for m, p, b in child.calls if p == "/api/view") == {"tab": "solver"}
    assert next(b for m, p, b in child.calls if p == "/api/pool_cap") == {
        "cap": manager.effective_pool_cap()}
    # child contract
    assert child.env["SOLVE_CONSENT_AUTO"] == "1"
    assert child.env["SOLVE_GATEWAY_TOKEN"] == "internal-test"
    assert len(child.env["SOLVE_CONTROL_TOKEN"]) == 32
    assert child.env["SOLVE_DATA_DIR"] == str(tmp_path / "manual-solve")
    assert child.cwd == str(tmp_path / "manual-solve")
    code, _ctype, raw = manager.request("GET", "/api/state")
    assert code == 200 and json.loads(raw)["sessions"] == []


def test_second_start_returns_the_running_status_without_spawning_twice(tmp_path, make_child):
    child = make_child()
    manager = make_manager(tmp_path, child.spawn)
    first = manager.start()
    second = manager.start()
    assert child.spawns == 1
    assert second["state"] == "running"
    assert second["pid"] == first["pid"]


def test_stop_requests_shutdown_then_kills_after_grace(tmp_path, make_child):
    child = make_child(ignore_shutdown=True)
    manager = make_manager(tmp_path, child.spawn)
    manager.start()
    manager.stop_grace_s = 0.2
    status = manager.stop()
    assert child.shutdown_seen.is_set()
    assert child.proc.killed
    assert status["state"] == "stopped"
    assert not manager.record_path.exists()


def test_crash_is_reported_with_exit_code_and_not_restarted(tmp_path, make_child):
    child = make_child()
    manager = make_manager(tmp_path, child.spawn)
    manager.start()
    child.crash(3)
    deadline = time.time() + 5
    status = manager.status()
    while status["state"] != "crashed" and time.time() < deadline:
        time.sleep(0.05)
        status = manager.status()
    assert status["state"] == "crashed"
    assert status["exit_code"] == 3
    assert child.spawns == 1        # never auto-restarted


def test_orphan_from_pidfile_is_reaped(tmp_path, make_child):
    orphan = make_child()
    orphan.spawn(["x"], str(tmp_path), {"SOLVE_PORT": str(_free_port())}, {})
    record = {"pid": orphan.proc.pid, "port": orphan.httpd.server_address[1],
              "token": "orphan-token", "started": 1.0}
    data = tmp_path / "manual-solve"
    data.mkdir()
    (data / "solver.json").write_text(json.dumps(record))
    child = make_child()
    manager = make_manager(tmp_path, child.spawn)
    status = manager.start()
    assert orphan.shutdown_seen.is_set()
    assert status["state"] == "running"
    assert json.loads(manager.record_path.read_text())["pid"] == child.proc.pid


def test_status_reports_a_live_foreign_solver_as_orphan(tmp_path, make_child):
    orphan = make_child()
    orphan.spawn(["x"], str(tmp_path), {"SOLVE_PORT": str(_free_port())}, {})
    data = tmp_path / "manual-solve"
    data.mkdir()
    record = {"pid": orphan.proc.pid, "port": orphan.httpd.server_address[1],
              "token": "orphan-token", "started": 1.0}
    (data / "solver.json").write_text(json.dumps(record))
    manager = make_manager(tmp_path, lambda *a, **k: None)
    status = manager.status()
    assert status["state"] == "orphan"
    assert status["pid"] == orphan.proc.pid
    assert status["port"] == orphan.httpd.server_address[1]
    manager.stop_grace_s = 0.2
    assert manager.stop()["state"] == "stopped"
    assert not manager.record_path.exists()


def test_fixed_port_is_used_verbatim(tmp_path, make_child):
    child = make_child()
    port = _free_port()
    manager = make_manager(tmp_path, child.spawn, port=port)
    manager.start()
    assert int(child.env["SOLVE_PORT"]) == port


def test_stale_pidfile_is_removed(tmp_path, make_child):
    data = tmp_path / "manual-solve"
    data.mkdir()
    (data / "solver.json").write_text(json.dumps(
        {"pid": 999999, "port": 1, "token": "x" * 32, "started": 1.0}))
    child = make_child()
    manager = make_manager(tmp_path, child.spawn)
    status = manager.start()
    assert status["state"] == "running"
    assert child.spawns == 1
    assert json.loads(manager.record_path.read_text())["pid"] == child.proc.pid


def test_port_occupied_by_foreign_process_is_a_clear_error(tmp_path, make_child):
    import socket
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        port = sock.getsockname()[1]
        child = make_child()
        manager = make_manager(tmp_path, child.spawn, port=port)
        status = manager.start()
        assert status["state"] == "failed"
        assert f"port {port} is in use" in status["detail"]
        assert child.spawns == 0


def test_gateway_shutdown_stops_the_child(tmp_path, make_child):
    child = make_child()
    manager = make_manager(tmp_path, child.spawn)
    manager.start()
    manager.shutdown()
    assert child.shutdown_seen.is_set()
    assert not manager.record_path.exists()


def test_pool_cap_is_clamped_and_persisted_live(tmp_path, make_child):
    child = make_child()
    manager = make_manager(tmp_path, child.spawn)
    manager.start()
    assert manager.set_pool_cap(99) == 16
    assert manager.cfg.pool_cap == 16
    assert child.pool_cap == 16
    effective = manager.set_pool_cap(-5)
    assert manager.cfg.pool_cap == 0
    assert 1 <= effective <= 16
    assert child.pool_cap == effective


def test_solver_json_is_written_0600_and_removed_on_stop(tmp_path, make_child):
    child = make_child()
    manager = make_manager(tmp_path, child.spawn)
    manager.start()
    assert stat.S_IMODE(manager.record_path.stat().st_mode) == 0o600
    record = json.loads(manager.record_path.read_text())
    assert set(record) == {"pid", "port", "token", "started"}
    manager.stop()
    assert not manager.record_path.exists()


def test_service_log_is_rotated_when_large(tmp_path, make_child):
    child = make_child()
    manager = make_manager(tmp_path, child.spawn)
    manager.log_path.write_bytes(b"x" * (5 * 1024 * 1024 + 1))
    manager.start()
    assert (tmp_path / "manual-solve" / "service.log.1").exists()


def test_unresponsive_solver_is_reported_in_status(tmp_path, make_child):
    child = make_child()
    manager = make_manager(tmp_path, child.spawn)
    manager.start()
    child.httpd.shutdown()
    child.httpd.server_close()
    child.httpd = None
    status = manager.status()
    assert status["state"] == "running"
    assert "unresponsive" in status["detail"]
