"""Offline startup supervision and per-launch update health regressions."""

import hashlib
import logging
import os
import ssl
import subprocess
import sys
import threading
from contextlib import nullcontext
from types import SimpleNamespace
from pathlib import Path
from unittest.mock import Mock

import pytest

import gui_main as gui
from zcode_gateway import updater


@pytest.fixture(autouse=True)
def reset_supervisor(monkeypatch):
    monkeypatch.setattr(gui, "_server", None)
    monkeypatch.setattr(gui, "_server_error", None)
    monkeypatch.setattr(gui, "_server_failed", threading.Event())
    monkeypatch.delenv("ZCODE_GATEWAY_UPDATE_NONCE", raising=False)


@pytest.mark.parametrize("error", [SystemExit(1), ValueError("bad configuration")])
def test_worker_publishes_terminal_failure(monkeypatch, error):
    def fail(*_):
        raise error

    monkeypatch.setattr(gui, "_run_server", fail)
    gui._server_worker()
    assert gui._server_failed.is_set()
    assert gui._server_error is error
    network = Mock(side_effect=AssertionError("must not probe a failed server"))
    monkeypatch.setattr(gui.urllib.request, "urlopen", network)
    assert not gui._wait_for("http://127.0.0.1/dash")
    network.assert_not_called()


def test_clean_worker_exit_also_wakes_browser_supervisor(monkeypatch):
    monkeypatch.setattr(gui, "_run_server", lambda *_: None)
    gui._server_worker()
    assert gui._server_failed.is_set()
    assert isinstance(gui._server_error, RuntimeError)


@pytest.mark.parametrize("mode", ["bind_failure", "lifespan_return", "configuration_failure"])
def test_actual_server_startup_failure_is_terminal_without_retries(monkeypatch, mode):
    from zcode_gateway import app, config
    import uvicorn

    cfg = SimpleNamespace(server=SimpleNamespace(
        admin_key="dummy-key", host="127.0.0.1", port=9876, ssl_kwargs=lambda: {}))
    load = Mock(return_value=cfg)
    if mode == "configuration_failure":
        load.side_effect = ValueError("invalid config")
    monkeypatch.setattr(config, "load_config", load)
    monkeypatch.setattr(app, "create_app", lambda _: SimpleNamespace(state=SimpleNamespace()))
    monkeypatch.setattr(uvicorn, "Config", lambda *_, **__: object())
    run = Mock(side_effect=SystemExit(1) if mode == "bind_failure" else None)
    monkeypatch.setattr(uvicorn, "Server", lambda _: SimpleNamespace(started=False, run=run))
    sleep = Mock(side_effect=AssertionError("startup failure must not enter backoff"))
    monkeypatch.setattr(gui.time, "sleep", sleep)
    gui._server_worker()
    assert gui._server_failed.is_set()
    assert gui._server_error is not None
    load.assert_called_once()
    sleep.assert_not_called()


def test_readiness_never_accepts_unowned_listener(monkeypatch):
    monkeypatch.setattr(gui, "_server", SimpleNamespace(started=False))
    network = Mock(side_effect=AssertionError("must wait for own bound listener"))
    monkeypatch.setattr(gui.urllib.request, "urlopen", network)
    assert not gui._wait_for("http://127.0.0.1/dash", timeout=0.001)
    network.assert_not_called()


@pytest.mark.parametrize("received,ready", [("other-instance", False), ("a" * 32, True)])
def test_update_readiness_requires_exact_nonce(monkeypatch, received, ready):
    monkeypatch.setenv("ZCODE_GATEWAY_UPDATE_NONCE", "a" * 32)
    monkeypatch.setattr(gui, "_server", SimpleNamespace(started=True))
    response = Mock(status=200, headers={"X-AutoZCoder-Update": received})
    response.__enter__ = Mock(return_value=response)
    response.__exit__ = Mock(return_value=False)
    network = Mock(return_value=response)
    monkeypatch.setattr(gui.urllib.request, "urlopen", network)
    assert gui._wait_for("http://127.0.0.1:9876/dash", timeout=0.001) is ready
    request = network.call_args.args[0]
    assert request.full_url == "http://127.0.0.1:9876/health"
    assert request.get_header("X-autozcoder-update") == "a" * 32


def test_gui_failed_readiness_exits_without_browser_fallback(monkeypatch, tmp_path):
    from zcode_gateway import config

    monkeypatch.setattr(sys, "argv", ["gateway", "--config", str(tmp_path / "dummy.yaml")])
    monkeypatch.setattr(gui, "_fix_streams", lambda: None)
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(config, "load_config", lambda _: SimpleNamespace(
        desktop=None,
        server=SimpleNamespace(child_connection=lambda: ("http://127.0.0.1:9876", ""))))
    monkeypatch.setattr(gui, "_already_running", lambda: False)
    probe = Mock(side_effect=AssertionError("gateway must be ready before probing WebView2"))
    monkeypatch.setattr(gui, "_webview2_available", probe)
    monkeypatch.setattr(gui.threading, "Thread", lambda **_: SimpleNamespace(start=lambda: None))
    monkeypatch.setattr(gui, "_wait_for", lambda *_, **__: False)
    notify = Mock()
    browser = Mock()
    monkeypatch.setattr(gui, "_notify", notify)
    monkeypatch.setattr(gui.webbrowser, "open", browser)
    with pytest.raises(SystemExit) as exited:
        gui.main()
    assert exited.value.code == 1
    notify.assert_called_once()
    browser.assert_not_called()
    probe.assert_not_called()


@pytest.mark.parametrize("version,expected", [("131.0.1.0", True), ("", False), (None, False)])
def test_webview2_runtime_loader_discovery(monkeypatch, version, expected):
    class RuntimeNotFound(Exception):
        pass

    loader = Mock(return_value=version, side_effect=RuntimeNotFound if version is None else None)
    monkeypatch.setitem(sys.modules, "webview", SimpleNamespace(platforms=SimpleNamespace(edgechromium=object())))
    monkeypatch.setitem(sys.modules, "webview.platforms", sys.modules["webview"].platforms)
    monkeypatch.setitem(sys.modules, "Microsoft.Web.WebView2.Core", SimpleNamespace(
        CoreWebView2Environment=SimpleNamespace(GetAvailableBrowserVersionString=loader),
        WebView2RuntimeNotFoundException=RuntimeNotFound))
    assert gui._webview2_available() is expected
    loader.assert_called_once_with(None)
    loader.side_effect = RuntimeError("SDK loader broken")
    with pytest.raises(RuntimeError, match="SDK loader broken"):
        gui._webview2_available()


def test_webview_status_attaches_to_each_server_app(monkeypatch):
    from zcode_gateway import app, config
    import uvicorn

    startup = gui._DesktopStartup()
    created = []

    def create(_):
        state = SimpleNamespace()
        created.append(state)
        return SimpleNamespace(state=state)

    monkeypatch.setattr(app, "create_app", create)
    monkeypatch.setattr(config, "load_config", lambda _: SimpleNamespace(server=SimpleNamespace(
        admin_key="must-not-leak", host="localhost", port=9876, ssl_kwargs=lambda: {})))
    monkeypatch.setattr(uvicorn, "Config", Mock())
    monkeypatch.setattr(uvicorn, "Server", lambda _: SimpleNamespace(started=True, run=lambda: None))
    gui._run_server()
    gui._run_server(startup=startup)
    assert created[0].desktop_webview["status"] == "not_applicable"
    assert created[1].desktop_webview["status"] == "checking"
    startup.finish("error")
    gui._run_server(startup=startup)
    assert created[1].desktop_webview == created[2].desktop_webview == gui._webview_status("error")
    assert not created[2].desktop_tray


@pytest.mark.parametrize("mode,expected", [
    ("missing", "missing"), ("probe_error", "error"), ("start_error", "error"),
    ("early_return", "error"), ("early_init_error", "error"), ("init_error", "error"),
    ("timeout", "error"), ("ready", "ready"),
])
def test_windows_startup_outcome_controls_recovery_and_shutdown(monkeypatch, tmp_path, mode, expected):
    from zcode_gateway import config

    # Exercise pywebview's real before_show dispatch contract without opening UI.
    class EventHook:
        def __iadd__(self, callback):
            self.fire = callback
            return self

    origin = "https://gateway.test:9443"
    context = object()
    desktop = object()
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(sys, "argv", ["gateway", "--config", str(tmp_path / "dummy.yaml")])
    monkeypatch.setattr(gui, "_fix_streams", lambda: None)
    monkeypatch.setattr(gui, "_already_running", lambda: False)
    monkeypatch.setattr(config, "load_config", lambda _: SimpleNamespace(
        desktop=desktop, server=SimpleNamespace(child_connection=lambda: (origin, "local-ca.pem"))))
    monkeypatch.setattr(gui, "_gateway_context", lambda _: context)
    wait_for = Mock(return_value=True)
    monkeypatch.setattr(gui, "_wait_for", wait_for)
    gateway = SimpleNamespace(should_exit=False)
    state = SimpleNamespace()
    workers = []
    recovered = threading.Event()
    real_thread = threading.Thread

    def thread(*, target, name, args=(), daemon):
        if name == "gateway":
            assert args[0] is desktop
            startup = args[1]
            startup.bind(state)
            assert state.desktop_webview["status"] == "checking"
            return SimpleNamespace(start=lambda: setattr(gui, "_server", gateway))
        worker = real_thread(target=target, name=name, daemon=daemon)
        workers.append(worker)
        return worker

    def server_stops():
        if mode != "ready":
            assert recovered.wait(3)
            assert not gateway.should_exit
        else:
            assert gateway.should_exit

    monkeypatch.setattr(gui.threading, "Thread", thread)
    monkeypatch.setattr(gui._server_failed, "wait", server_stops)
    monkeypatch.setattr(gui, "WEBVIEW2_START_TIMEOUT", 0.05 if mode == "timeout" else 3)
    exit_process = Mock()
    monkeypatch.setattr(gui.os, "_exit", exit_process)
    probe = Mock(return_value=mode != "missing", side_effect=RuntimeError("private SDK path") if mode == "probe_error" else None)
    monkeypatch.setattr(gui, "_webview2_available", probe)

    before_show = EventHook()
    window = SimpleNamespace(uid="master", events=SimpleNamespace(before_show=before_show))
    control = SimpleNamespace(CoreWebView2InitializationCompleted=EventHook(), CoreWebView2=None)
    form = SimpleNamespace(webview=control, Opacity=1, Close=Mock())
    timer = SimpleNamespace(Tick=EventHook(), Start=Mock(), Stop=Mock(), Dispose=Mock())
    winforms = SimpleNamespace(renderer="edgechromium", BrowserView=SimpleNamespace(instances={"master": form}),
                               WinForms=SimpleNamespace(Timer=lambda: timer))
    tray = Mock()
    monkeypatch.setattr(gui, "_TrayIcon", lambda *_: tray)

    def start(*, gui):
        assert gui == "edgechromium"
        if mode == "early_return":
            return
        if mode == "start_error":
            raise OSError("0x80070002: private SDK path")
        if mode == "early_init_error":
            logging.getLogger("pywebview").error(
                "WebView2 initialization failed with exception:\n 0x80070002: private SDK path")
            assert recovered.wait(1), "constructor-time failures must not wait for the startup deadline"
        before_show.fire()
        assert form.Opacity == 0
        assert state.desktop_webview["status"] == ("error" if mode == "early_init_error" else "checking")
        if mode == "timeout":
            assert recovered.wait(3), "recovery must not wait for the UI loop to return"
        control.CoreWebView2InitializationCompleted.fire(None, SimpleNamespace(
            IsSuccess=mode != "init_error", InitializationException="0x80070002: private SDK path"))
        timer.Tick.fire()

    create_window = Mock(return_value=window)
    platforms = SimpleNamespace(winforms=winforms)
    monkeypatch.setitem(sys.modules, "webview", SimpleNamespace(create_window=create_window, start=start, platforms=platforms))
    monkeypatch.setitem(sys.modules, "webview.platforms", platforms)
    open_browser = Mock(return_value=True)
    monkeypatch.setattr(gui.webbrowser, "open", open_browser)

    def decline(_handle, message, *_):
        assert state.desktop_webview["status"] == expected
        assert origin + "/dash#/doctor" in message
        assert "private SDK path" not in message
        recovered.set()
        return 7

    monkeypatch.setattr(gui.ctypes, "windll", SimpleNamespace(user32=SimpleNamespace(MessageBoxW=decline)), raising=False)
    gui.main()
    for worker in workers:
        worker.join(3)
        assert not worker.is_alive()
    wait_for.assert_called_once_with(origin + "/dash", context=context)
    assert set(state.desktop_webview) == {"status", "message"}
    assert state.desktop_webview["status"] == expected
    assert "private SDK path" not in state.desktop_webview["message"]
    assert state.desktop_tray is (mode == "ready")
    if mode == "ready":
        assert form.Opacity == 1
        form.Close.assert_not_called()
        tray.install.assert_called_once()
        open_browser.assert_not_called()
        exit_process.assert_called_once_with(0)
    else:
        tray.install.assert_not_called()
        open_browser.assert_called_once_with(origin + "/dash#/doctor")
        exit_process.assert_called_once_with(1)
    if mode in {"early_init_error", "init_error", "timeout"}:
        assert form.Opacity == 0
        form.Close.assert_called_once()
    if mode == "timeout":
        assert "timed out" in state.desktop_webview["message"]
    if mode in {"missing", "probe_error"}:
        create_window.assert_not_called()
    else:
        assert create_window.call_args.args[1] == origin + "/dash"


@pytest.mark.parametrize("winget_available", [True, False])
def test_recovery_install_option_keeps_doctor_open(monkeypatch, winget_available):
    monkeypatch.setattr(gui.ctypes, "windll", SimpleNamespace(
        user32=SimpleNamespace(MessageBoxW=lambda *_: 6)), raising=False)
    popen = Mock(side_effect=None if winget_available else FileNotFoundError)
    monkeypatch.setattr(subprocess, "Popen", popen)
    monkeypatch.setattr(gui, "_notify", Mock())
    browser = Mock(return_value=True)
    monkeypatch.setattr(gui.webbrowser, "open", browser)
    gui._recover_webview2("http://127.0.0.1:9876", gui._webview_status("missing"))
    assert popen.call_args.args[0][:4] == ["winget", "install", "--id", "Microsoft.EdgeWebView2Runtime"]
    assert [call.args[0] for call in browser.call_args_list] == [
        "http://127.0.0.1:9876/dash#/doctor", *([] if winget_available else [gui.WEBVIEW2_DOWNLOAD])]


def test_headless_startup_exception_is_nonzero(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "argv", ["gateway", "--headless", "--config", str(tmp_path / "dummy.yaml")])
    monkeypatch.setattr(gui, "_fix_streams", lambda: None)
    monkeypatch.setattr(gui, "_run_server", Mock(side_effect=ValueError("invalid")))
    with pytest.raises(SystemExit) as exited:
        gui.main()
    assert exited.value.code == 1


@pytest.mark.parametrize("cli", [False, True])
def test_launcher_uses_env_config_before_bootstrap(monkeypatch, tmp_path, cli):
    import os

    env_path = tmp_path / "env.yaml"
    cli_path = tmp_path / "cli.yaml"
    monkeypatch.setenv("ZCODE_GATEWAY_CONFIG", str(env_path))
    monkeypatch.setattr(sys, "argv", ["gateway", "--headless", *(["--config", str(cli_path)] if cli else [])])
    monkeypatch.setattr(gui, "_fix_streams", lambda: None)
    monkeypatch.setattr(gui, "_bootstrap_config", Mock(side_effect=AssertionError("unexpected bootstrap")))
    monkeypatch.setattr(gui, "_run_server", lambda: None)
    gui.main()
    assert os.environ["ZCODE_GATEWAY_CONFIG"] == str(cli_path if cli else env_path)


def test_startup_probe_manifest_has_no_config_secrets(monkeypatch):
    from zcode_gateway import config

    monkeypatch.setattr(config, "load_config", lambda _: SimpleNamespace(server=SimpleNamespace(
        admin_key="must-not-leak", child_connection=lambda: ("http://127.0.0.1:9876", ""))))
    first = updater._startup_probe_spec(None)
    second = updater._startup_probe_spec(None)
    assert first["health_url"] == "http://127.0.0.1:9876/health"
    assert first["certificate_sha256"] == ""
    assert len(bytes.fromhex(first["startup_nonce"])) == 16
    assert first["startup_nonce"] != second["startup_nonce"]
    assert "must-not-leak" not in str(first)


def test_powershell_health_protocol_is_fail_closed():
    script = updater._SWAPPER_PS
    assert "Wait-StartupHealth" in script
    assert "response.Headers[\"X-AutoZCoder-Update\"]" in script
    assert "StringComparison.Ordinal" in script
    assert "request.Proxy = null" in script
    assert "request.AllowAutoRedirect = false" in script
    assert "request.ServerCertificateValidationCallback" in script
    assert "ServicePointManager.ServerCertificateValidationCallback" not in script
    assert "Replacement did not acknowledge healthy startup" in script
    assert "Start-Application $true" in script
    assert "Startup liveness is not a health check" not in script


def test_https_probe_pins_exact_certificate(monkeypatch, tmp_path):
    from zcode_gateway import config

    der = b"dummy DER certificate bytes: conversion only, never loaded as a certificate"
    path = tmp_path / "fixture.pem"
    path.write_text(ssl.DER_cert_to_PEM_cert(der) + ssl.DER_cert_to_PEM_cert(b"issuer"), encoding="ascii")
    monkeypatch.setattr(config, "load_config", lambda _: SimpleNamespace(server=SimpleNamespace(
        child_connection=lambda: ("https://localhost:9876", str(path)))))
    spec = updater._startup_probe_spec(None)
    assert spec["certificate_sha256"] == hashlib.sha256(der).hexdigest()


@pytest.mark.skipif(os.name != "nt", reason="Windows PowerShell helper")
@pytest.mark.parametrize("header,success", [("a" * 32, True), ("other-instance", False), (None, False)])
def test_real_powershell_health_matches_only_replacement_nonce(tmp_path, header, success):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            assert self.path == "/health"
            self.send_response(200)
            if header:
                self.send_header("X-AutoZCoder-Update", header)
            self.end_headers()

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    function = updater._SWAPPER_PS.split("function Wait-StartupHealth {", 1)[1].split("\ntry {\n    # Keep Process", 1)[0]
    script = tmp_path / "health.ps1"
    script.write_text(
        "$ErrorActionPreference='Stop'\nfunction Wait-StartupHealth {" + function
        + "\n$m=@{startup_seconds=1;startup_nonce='" + "a" * 32
        + "';certificate_sha256='';health_url='http://127.0.0.1:"
        + str(server.server_port) + "/health'}\n"
        + "$newProcess=[Diagnostics.Process]::GetCurrentProcess()\n"
        + "try { Wait-StartupHealth; exit 0 } catch { Write-Error $_; exit 1 }",
        encoding="utf-8-sig")
    powershell = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    try:
        result = subprocess.run([str(powershell), "-NoProfile", "-NonInteractive", "-File", str(script)],
                                capture_output=True, timeout=15)
        assert result.returncode == (0 if success else 1), result.stderr.decode(errors="replace")
    finally:
        server.shutdown()
        server.server_close()
        worker.join(2)
