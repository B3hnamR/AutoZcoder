"""The manual-solve service package: host adapter, puzzle library, process smoke test."""
import importlib
import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
SOLVE_APP = REPO / "zcode_gateway" / "solve_app"
GENERATOR = REPO / "generator"


@pytest.fixture
def host(tmp_path, monkeypatch):
    """Import the host adapter with the environment the solver child receives."""
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setenv("SOLVE_DATA_DIR", str(data))
    monkeypatch.setenv("SOLVE_GENERATOR_DIR", str(GENERATOR))
    monkeypatch.setenv("SOLVE_GATEWAY_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("SOLVE_GATEWAY_TOKEN", "internal-test")
    monkeypatch.delenv("SOLVE_GATEWAY_CA", raising=False)
    import zcode_gateway.solve_app.host as host_module
    return importlib.reload(host_module)


def test_solve_app_is_self_contained():
    """No developer-machine paths or live-stack ports baked into the service."""
    markers = ("/Volumes/", "/Users/")
    offenders = []
    for path in sorted(SOLVE_APP.glob("*.py")):
        text = path.read_text(encoding="utf-8")
        offenders += [f"{path.name}: {marker}" for marker in markers if marker in text]
    assert offenders == []


def test_host_reads_exits_json_shape(host):
    exits = [
        {"proxy": "socks5://127.0.0.1:47998", "kind": "socks", "key": "psi-US:47998",
         "tier": 0, "label": "Psiphon · US (US)"},
        {"proxy": "http://u:p@10.0.0.1:8080", "kind": "http", "key": "pool:10.0.0.1:8080",
         "tier": 2, "label": "proxy"},
    ]
    host.EXITS_PATH.write_text(json.dumps(exits), encoding="utf-8")
    assert host.read_exits() == exits
    # alias-aware ledger filter: a block on the bare port excludes the psiphon exit
    ledger = {"blocked": {"psi-port47998": {"until": time.time() + 600}}}
    usable, blocked = host.enumerate_exits(ledger, probe=False)
    assert [e["key"] for e in usable] == ["pool:10.0.0.1:8080"]
    assert "psi-port47998" in blocked
    host.EXITS_PATH.write_text("not json", encoding="utf-8")
    assert host.read_exits() == []


def test_host_mail_config_parser_uses_routed_domains(host):
    mail = {"domains": ["A.test", "b.test"], "active": "a.test",
            "routing_done": ["b.test"], "inbox_url": "http://inbox", "inbox_secret": "s"}
    assert host.parse_mail_config(mail) == (["b.test"], "http://inbox", "s")
    # no routing confirmation: fall back to the active domain
    assert host.parse_mail_config({"domains": ["a.test"], "active": "a.test"})[0] == ["a.test"]
    with pytest.raises(RuntimeError):
        host.parse_mail_config({"domains": [], "active": ""})


def test_puzzle_library_round_trip(tmp_path):
    from zcode_gateway.solve_app.puzzle_library import PuzzleLibrary
    bg, piece = b"background-bytes", b"piece-bytes"
    lib = PuzzleLibrary(str(tmp_path / "lib"))
    key = lib.key(bg, piece)
    lib.record_solved(bg, piece, 42.5, {"source": "test"})
    rec = lib.lookup(bg, piece)
    assert rec["key"] == key
    assert rec["solved"] is True
    assert rec["hole_center_pct"] == 42.5
    lib.record_failed(bg, piece, 10.0, "F015")
    assert 10.0 in lib.lookup(bg, piece)["failed_pcts"]
    assert lib.stats() == {"puzzles": 1, "solved": 1, "labeled": 0}


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _snapshot(root: Path) -> set:
    return {str(p.relative_to(root)) for p in root.rglob("*")} if root.exists() else set()


def test_service_smoke_health_state_shutdown(tmp_path):
    """Spawn the real service with no Chrome: health, token gate, state, shutdown."""
    data = tmp_path / "data"
    data.mkdir()
    (data / "exits.json").write_text("[]", encoding="utf-8")
    mail = tmp_path / "mail.json"
    mail.write_text(json.dumps({"domains": ["example.test"], "active": "example.test",
                                "routing_done": ["example.test"],
                                "inbox_url": "http://127.0.0.1:9/inbox",
                                "inbox_secret": "s"}), encoding="utf-8")
    port, token = _free_port(), "a" * 32
    runtime_before = _snapshot(REPO / ".local" / "runtime")
    fresh_before = _snapshot(REPO / ".local" / "runtime-fresh")
    env = dict(os.environ, SOLVE_PORT=str(port), SOLVE_DATA_DIR=str(data),
               SOLVE_GENERATOR_DIR=str(GENERATOR), SOLVE_MAIL_CONFIG=str(mail),
               SOLVE_CONTROL_TOKEN=token, SOLVE_GATEWAY_URL="http://127.0.0.1:9",
               SOLVE_GATEWAY_TOKEN="internal-test", SOLVE_POOL_CAP="1",
               SOLVE_CONSENT_AUTO="1", SOLVE_DRY_RUN="1", PYTHONUNBUFFERED="1",
               PYTHONDONTWRITEBYTECODE="1")
    proc = subprocess.Popen(
        [sys.executable, str(SOLVE_APP / "service.py"), "--port", str(port)],
        cwd=str(tmp_path), env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        def call(path, method="GET", body=None, use_token=True):
            headers = {"Content-Type": "application/json"}
            if use_token:
                headers["X-Solve-Token"] = token
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}{path}", method=method, headers=headers,
                data=json.dumps(body or {}).encode() if method == "POST" else None)
            try:
                with urllib.request.urlopen(req, timeout=3) as resp:
                    return resp.status, resp.read()
            except urllib.error.HTTPError as exc:
                return exc.code, exc.read()

        deadline = time.time() + 20
        while time.time() < deadline:
            try:
                status, body = call("/api/health")
                if status == 200:
                    break
            except OSError:
                pass
            time.sleep(0.25)
        else:
            proc.kill()
            output, _ = proc.communicate(timeout=10)
            pytest.fail(f"service did not become healthy:\n{(output or '')[-2000:]}")
        health = json.loads(body)
        assert health["app"] == "autozcoder-manual-solve"
        assert health["port"] == port
        assert call("/api/health", use_token=False)[0] == 401
        assert call("/")[1] == b"Manual solve service is running. Use the AutoZCoder dashboard."
        assert call("/api/state")[0] == 200
        assert call("/api/state", use_token=False)[0] == 401
        assert call("/api/shutdown", "POST", {})[1] == b'{"ok": true}'
        proc.wait(timeout=10)
        assert proc.returncode == 0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=10)
    assert _snapshot(REPO / ".local" / "runtime") == runtime_before
    assert _snapshot(REPO / ".local" / "runtime-fresh") == fresh_before
    assert (data / "state.json").is_file()
    assert (data / "service.log").is_file()


def test_exit_fault_classifies_browser_network_errors(tmp_path, monkeypatch):
    from pathlib import Path
    # the service module reads its identity from the environment at import
    monkeypatch.setenv("SOLVE_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("SOLVE_GENERATOR_DIR", str(Path(__file__).resolve().parent.parent / "generator"))
    monkeypatch.setenv("SOLVE_GATEWAY_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("SOLVE_GATEWAY_TOKEN", "x")
    monkeypatch.setenv("SOLVE_CONTROL_TOKEN", "x")
    monkeypatch.setenv("SOLVE_MAIL_CONFIG", str(tmp_path / "mail.json"))
    (tmp_path / "mail.json").write_text("{}")
    from zcode_gateway.solve_app import service
    cert = ("Error: Page.goto: net::ERR_CERT_AUTHORITY_INVALID at https://chat.z.ai/auth")
    assert "TLS" in service.exit_fault(cert)
    assert service.exit_fault("net::ERR_TUNNEL_CONNECTION_FAILED")
    assert service.exit_fault("net::ERR_PROXY_CONNECTION_FAILED")
    # a page problem is not an exit problem: never retire the exit for it
    assert service.exit_fault("TimeoutError: Locator.click: Timeout 45000ms exceeded") is None
    assert service.exit_fault("") is None


def test_a_new_puzzle_starts_a_fresh_timeline(tmp_path, monkeypatch):
    """After a re-publish the timeline shows only the new card, not the old one's cycles."""
    import io
    import threading
    from pathlib import Path
    from types import SimpleNamespace
    from PIL import Image
    monkeypatch.setenv("SOLVE_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("SOLVE_GENERATOR_DIR", str(Path(__file__).resolve().parent.parent / "generator"))
    monkeypatch.setenv("SOLVE_GATEWAY_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("SOLVE_GATEWAY_TOKEN", "x")
    monkeypatch.setenv("SOLVE_CONTROL_TOKEN", "x")
    (tmp_path / "mail.json").write_text("{}")
    monkeypatch.setenv("SOLVE_MAIL_CONFIG", str(tmp_path / "mail.json"))
    from zcode_gateway.solve_app import service

    buf = io.BytesIO()
    Image.new("RGBA", (28, 300), (0, 0, 0, 0)).save(buf, "PNG")
    png = buf.getvalue()
    data = {"bg_bytes": png, "shadow_bytes": png}
    geo = {"bgw": 300, "bgh": 300, "pw": 17, "ph": 300, "left": 0, "top": 0}

    stub = SimpleNamespace(
        pid=None, card=None, state="SPAWNING", error=None,
        state_history=[{"state": "SPAWNING", "ts": 0}],
        card_lock=threading.RLock(), images={}, images_lock=threading.RLock(),
        _lib=SimpleNamespace(key=lambda a, b: "k" * 16), _signature=lambda: None,
        app=SimpleNamespace(push_history=lambda row: None), sid="s1", born=0.0,
        mode="signup", activated=False, ipv4=None, wrong_drags=0, env_fails=0,
        signup_posted=False, identity={"email": "e@example.test", "name": "E"},
        exit={"label": "x", "key": "k"})
    stub._set = lambda state, error=None: service.Puppet._set(stub, state, error)

    service.Puppet._publish(stub, data, geo)          # first card keeps the arrival story
    first = [s["state"] for s in service.Puppet.public(stub, now=1.0)["states"]]
    assert first[0] == "SPAWNING" and "LIVE" in first

    service.Puppet._set(stub, "DRAGGING")
    service.Puppet._publish(stub, data, geo)          # second card: a brand-new timeline
    second = [s["state"] for s in service.Puppet.public(stub, now=1.0)["states"]]
    assert second == ["LIVE"], second
