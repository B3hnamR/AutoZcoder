"""Single-file desktop entry: start the gateway, open the dashboard in WebView2.

Replaces the Tkinter GUI. The gateway runs on a background thread; the window
is the served dashboard (/dash) in a native WebView2 shell via pywebview.
A single-instance mutex prevents a second exe from fighting over the port.
"""

from __future__ import annotations

import ctypes
import logging
import os
import ssl
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path
from urllib.parse import urlsplit

# Same name the Tkinter build used, so the old and new exe are mutually
# exclusive (they share the port). Session-local: no Local\ prefix needed.
MUTEX_NAME = "ZcodeGatewayByB3hnamR-SingleInstance"
DASH_PATH = "/dash"
DOCTOR_PATH = DASH_PATH + "#/doctor"
WEBVIEW2_START_TIMEOUT = 25.0
WEBVIEW2_DOWNLOAD = "https://developer.microsoft.com/microsoft-edge/webview2/"

_mutex_handle = None


def _exe_dir() -> Path:
    """Folder the tool lives in (the exe's folder when frozen)."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def _bootstrap_config() -> Path:
    """First-run config for a standalone, portable install.

    Thin wrapper over the canonical tkinter-free implementation in
    zcode_gateway.paths — kept so existing callers/imports still resolve.
    """
    from zcode_gateway.paths import bootstrap_config
    return bootstrap_config()


def _already_running() -> bool:
    """Session-local named mutex: True when another copy already holds it."""
    global _mutex_handle
    ERROR_ALREADY_EXISTS = 183
    _mutex_handle = ctypes.windll.kernel32.CreateMutexW(None, True, MUTEX_NAME)
    return ctypes.windll.kernel32.GetLastError() == ERROR_ALREADY_EXISTS


def _notify(message: str) -> None:
    """Minimal message box without pulling in a GUI toolkit."""
    try:
        ctypes.windll.user32.MessageBoxW(0, message, "Zcode Gateway", 0x40)
    except Exception:
        sys.stderr.write(message + "\n")


# origin of the running gateway (host:port from config); remembered so the
# window-close cleanup stops workers on CUSTOM-port installs too
_last_gateway_origin: str | None = None
_last_gateway_context: ssl.SSLContext | None = None
_server = None
_server_lock = threading.Lock()
_server_stop_requested = threading.Event()
_server_failed = threading.Event()
_server_error: BaseException | None = None


def _fix_streams() -> None:
    """A --windowed frozen exe has no console; sys.stdout/err may be None.
    pywebview and the app log through these — give them a real file."""
    log_dir = os.path.join(os.environ.get("LOCALAPPDATA", "."), "ZcodeGateway")
    os.makedirs(log_dir, exist_ok=True)
    path = os.path.join(log_dir, "zcode-gateway.log")
    for name in ("stdout", "stderr"):
        try:
            f = open(path, "a", encoding="utf-8", buffering=1)
            setattr(sys, name, f)
        except OSError:
            pass


def _gateway_context(ca_file: str) -> ssl.SSLContext:
    """Trust the listener certificate only in this GUI's HTTPS requests."""
    context = ssl.create_default_context()
    if ca_file:
        context.load_verify_locations(cafile=ca_file)
    return context


def _wait_for(url: str, timeout: float = 30.0, *,
              context: ssl.SSLContext | None = None) -> bool:
    """Poll the dashboard itself; /health may be local-only on a TLS SAN origin."""
    deadline = time.monotonic() + timeout
    nonce = os.environ.get("ZCODE_GATEWAY_UPDATE_NONCE", "")
    if nonce:
        url = url.rsplit("/", 1)[0] + "/health"
    while time.monotonic() < deadline:
        if _server_failed.is_set():
            return False
        try:
            # A different listener on the configured port is not our server.
            if _server is not None and _server.started:
                probe = urllib.request.Request(url, headers={"X-AutoZCoder-Update": nonce}) if nonce else url
                with urllib.request.urlopen(probe, timeout=2, context=context) as r:
                    if (r.status == 200 and not _server_failed.is_set()
                            and (not nonce or r.headers.get("X-AutoZCoder-Update") == nonce)):
                        return True
        except Exception:
            pass
        _server_failed.wait(0.4)
    return False


def _request_gateway_stop() -> None:
    with _server_lock:
        _server_stop_requested.set()
        if _server is not None:
            _server.should_exit = True


def _run_server(desktop=None, startup=None) -> None:
    global _server
    import uvicorn
    from zcode_gateway.app import create_app
    from zcode_gateway.config import load_config

    # watchdog: if the gateway thread dies, rebuild and restart it (max 5
    # attempts / 10 minutes) instead of leaving a dead UI behind
    import datetime as _dt
    attempts = 0
    first_start = time.time()
    while not _server_stop_requested.is_set():
        try:
            cfg = load_config(os.environ.get("ZCODE_GATEWAY_CONFIG") or None)
            if desktop is not None:
                cfg.desktop = desktop
            global _shutdown_admin_key
            _shutdown_admin_key = cfg.server.admin_key
            app = create_app(cfg)
            if startup is None:
                app.state.desktop_webview = _webview_status("not_applicable")
            else:
                startup.bind(app.state)
            config = uvicorn.Config(
                app, host=cfg.server.host, port=cfg.server.port,
                log_level="info", access_log=False, log_config=None,
                timeout_graceful_shutdown=30, **cfg.server.ssl_kwargs())
            server = uvicorn.Server(config)
            exit_requested = threading.Event()

            def request_shutdown():
                exit_requested.set()
                _request_gateway_stop()

            app.state.request_shutdown = request_shutdown
            with _server_lock:
                if _server_stop_requested.is_set():
                    return
                _server = server
            server.run()
            if exit_requested.is_set():
                os._exit(0)
            if _server_stop_requested.is_set():
                return
            if not server.started:
                raise RuntimeError("Gateway exited before opening its listener")
            return  # clean shutdown
        except SystemExit as exc:
            # uvicorn's startup failure (port already in use is the common
            # one) raises SystemExit, which `except Exception` never caught —
            # the thread died silently and the UI opened a dead URL. Treat it
            # like any other crash so the watchdog retries / reports.
            print(f"[watchdog] uvicorn exited with {exc!r} "
                  f"(port in use?)", file=sys.stderr, flush=True)
            raise SystemExit(1) from exc
        except Exception:
            if _server_stop_requested.is_set():
                return
            if not server or not server.started:
                raise
        with _server_lock:
            _server = None
        attempts += 1
        now = time.time()
        print(f"[watchdog] gateway crashed ({_dt.datetime.now():%H:%M:%S}) "
              f"attempt {attempts}", file=sys.stderr, flush=True)
        if attempts >= 5 or now - first_start > 600:
            print("[watchdog] giving up", file=sys.stderr, flush=True)
            raise RuntimeError("Gateway restart limit reached")
        if _server_stop_requested.wait(min(2 ** attempts, 15)):
            return


def _server_worker(desktop=None, startup=None) -> None:
    global _server_error
    try:
        _run_server(desktop, startup)
        _server_error = RuntimeError("Gateway stopped")
    except BaseException as exc:
        _server_error = exc
    finally:
        _server_failed.set()


def _webview_status(status: str, message: str | None = None) -> dict[str, str]:
    public_messages = {
        "checking": "Checking Microsoft Edge WebView2 startup and dashboard navigation.",
        "ready": "The dashboard loaded successfully in Microsoft Edge WebView2.",
        "missing": "No compatible Microsoft Edge WebView2 runtime was found. Install the Evergreen Runtime.",
        "error": "Microsoft Edge WebView2 could not start. Repair or reinstall the Evergreen Runtime and check the gateway log.",
        "not_applicable": "Windows desktop WebView2 is not used in this launch.",
    }
    return {"status": status, "message": message or public_messages[status]}


class _DesktopStartup:
    """Publish one terminal outcome, even if a native callback arrives late."""

    def __init__(self):
        self.result = _webview_status("checking")
        self.done = threading.Event()
        self._lock = threading.Lock()
        self._app_state = None
        self._tray_available = False

    def bind(self, app_state):
        with self._lock:
            self._app_state = app_state
            app_state.desktop_webview = self.result
            app_state.desktop_tray = self._tray_available

    def finish(self, status: str, message: str | None = None) -> None:
        with self._lock:
            if self.done.is_set():
                return
            self.result = _webview_status(status, message)
            if status != "ready":
                self._tray_available = False
            if self._app_state is not None:
                self._app_state.desktop_webview = self.result
                self._app_state.desktop_tray = self._tray_available
            self.done.set()

    def tray_installed(self) -> None:
        # The tray is installed only after a ready outcome is published, so
        # `done` is always set here; only a non-ready outcome rules it out.
        with self._lock:
            if self.result["status"] != "ready":
                return
            self._tray_available = True
            if self._app_state is not None:
                self._app_state.desktop_tray = True


def _webview2_available() -> bool:
    """Ask the same loader as the real control, not registry or directory hints."""
    # Importing the backend registers its SDK assembly and native loader paths.
    from webview.platforms import edgechromium  # noqa: F401
    from Microsoft.Web.WebView2.Core import CoreWebView2Environment, WebView2RuntimeNotFoundException

    try:
        return bool(CoreWebView2Environment.GetAvailableBrowserVersionString(None))
    except WebView2RuntimeNotFoundException as exc:
        print(f"[webview2] runtime discovery: {exc!r}", file=sys.stderr, flush=True)
        return False


def _open_browser(url: str) -> bool:
    try:
        return bool(webbrowser.open(url))
    except Exception as exc:
        print(f"[webview2] browser launch: {exc!r}", file=sys.stderr, flush=True)
        return False


def _recover_webview2(origin: str, result: dict[str, str]) -> None:
    url = origin + DOCTOR_PATH
    opened = _open_browser(url)
    missing = result["status"] == "missing"
    action = "install WebView2" if missing else "open Microsoft's WebView2 download page"
    browser_step = "Doctor was opened in your browser." if opened else "Open Doctor manually in your browser."
    message = (f"{result['message']}\n\n{browser_step}\n{url}\n\n"
               "The gateway is still running. After installing or repairing WebView2, "
               "quit the running gateway and start it again to retry the native window.\n\n"
               f"Yes: {action}. No: continue in the browser.")
    try:
        # Warning, Yes/No, default to No. Recovery is already available either way.
        rc = ctypes.windll.user32.MessageBoxW(0, message, "Zcode Gateway: WebView2 recovery", 0x124)
    except Exception:
        _notify(message)
        return
    if rc != 6:
        return
    if missing:
        import subprocess
        try:
            subprocess.Popen(
                ["winget", "install", "--id", "Microsoft.EdgeWebView2Runtime",
                 "--silent", "--accept-package-agreements", "--accept-source-agreements"],
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except OSError:
            pass
        else:
            _notify("The WebView2 installer was started. When it finishes, quit and restart Zcode Gateway.")
            return
    _open_browser(WEBVIEW2_DOWNLOAD)
    _notify(f"Get the Evergreen Bootstrapper from:\n{WEBVIEW2_DOWNLOAD}\n\n"
            "Install or repair the runtime, then quit and restart Zcode Gateway.")


def _observe_webview2(window, desktop, startup: _DesktopStartup, dashboard_url: str) -> None:
    """Runs inline on the WinForms STA, before the form starts pumping events."""
    from webview.platforms import winforms

    form = winforms.BrowserView.instances[window.uid]
    form.Opacity = 0

    # Close on the owning thread, without waiting for it from the recovery
    # watchdog. Don't install close-to-tray while the form may still fail.
    timer = winforms.WinForms.Timer()

    def apply_outcome(*_):
        if not startup.done.is_set():
            return
        timer.Stop()
        timer.Dispose()
        if startup.result["status"] != "ready":
            form.Close()
            return
        form.Opacity = 1
        if desktop is not None:
            try:
                _TrayIcon(window, desktop, dashboard_url).install()
                startup.tray_installed()
            except Exception as exc:
                print(f"[tray] {exc!r}", file=sys.stderr, flush=True)

    timer.Interval = 100
    timer.Tick += apply_outcome
    timer.Start()

    if winforms.renderer != "edgechromium":
        raise RuntimeError("pywebview did not select the WebView2 renderer")

    def initialized(_, args):
        if args.IsSuccess:
            startup.finish("ready")
        else:
            print(f"[webview2] initialization: {args.InitializationException!s}", file=sys.stderr, flush=True)
            startup.finish("error")

    # WinForms creates the control before before_show. If initialization
    # already succeeded, CoreWebView2 is non-null; otherwise watch the result.
    form.webview.CoreWebView2InitializationCompleted += initialized
    if form.webview.CoreWebView2 is not None:
        startup.finish("ready")


def _start_windows_window(url: str, origin: str, desktop, startup: _DesktopStartup) -> None:
    def supervise():
        if not startup.done.wait(WEBVIEW2_START_TIMEOUT):
            startup.finish("error", "Microsoft Edge WebView2 startup timed out. Repair or reinstall the Evergreen Runtime.")
        if startup.result["status"] != "ready" and not _server_failed.is_set():
            _recover_webview2(origin, startup.result)

    threading.Thread(target=supervise, name="webview2-startup", daemon=True).start()
    try:
        if not _webview2_available():
            startup.finish("missing")
            return
        if startup.done.is_set():
            return

        import webview
        window = webview.create_window(
            "Zcode Gateway", url, width=1280, height=800, min_size=(980, 620),
            background_color="#0f1115", text_select=True)

        def before_show():
            try:
                _observe_webview2(window, desktop, startup, url)
            except Exception as exc:
                print(f"[webview2] control setup: {exc!r}", file=sys.stderr, flush=True)
                startup.finish("error")

        window.events.before_show += before_show

        # An immediately failed EnsureCoreWebView2Async can finish during the
        # control constructor, before before_show can attach our event handler.
        # pywebview 6.x reports that failure only through its backend logger.
        class EarlyInitializationFailure(logging.Handler):
            def emit(self, record):
                if record.getMessage().startswith("WebView2 initialization failed with exception:"):
                    startup.finish("error")

        logger = logging.getLogger("pywebview")
        failure_handler = EarlyInitializationFailure(logging.ERROR)
        logger.addHandler(failure_handler)
        try:
            webview.start(gui="edgechromium")
        finally:
            logger.removeHandler(failure_handler)
    except (Exception, SystemExit) as exc:
        print(f"[webview2] native startup: {exc!r}", file=sys.stderr, flush=True)
    startup.finish("error")  # No-op after a successful initialization/normal close.


def main() -> None:
    global _server, _server_error
    from zcode_gateway.process_env import normalize_no_proxy
    normalize_no_proxy()
    _server = None
    _server_error = None
    _server_failed.clear()
    _fix_streams()
    import argparse
    parser = argparse.ArgumentParser(description='Zcode Gateway desktop or headless server')
    parser.add_argument('--headless', action='store_true')
    parser.add_argument('--config')
    args = parser.parse_args()
    configured = args.config or os.environ.get('ZCODE_GATEWAY_CONFIG')
    if configured:
        cfg_path = Path(configured).resolve()
        os.environ['ZCODE_GATEWAY_CONFIG'] = str(cfg_path)
    else:
        cfg_path = _bootstrap_config()
    if args.headless:
        try:
            _run_server()
        except BaseException as exc:
            raise SystemExit(1) from exc
        return
    from zcode_gateway.config import load_config
    cfg = load_config(cfg_path)
    origin, ca_file = cfg.server.child_connection()
    context = _gateway_context(ca_file) if origin.startswith("https://") else None
    url = origin + DASH_PATH
    global _last_gateway_origin, _last_gateway_context
    _last_gateway_origin = origin
    _last_gateway_context = context
    if _already_running():
        if os.environ.get("ZCODE_GATEWAY_UPDATE_NONCE"):
            raise SystemExit(1)
        # another instance holds the mutex. If it's THIS build the dashboard is
        # already live — open it in the browser. If it's the old Tkinter build
        # (no /dash route) that returns 404, so surface a clear message instead.
        try:
            with urllib.request.urlopen(url, timeout=3, context=context) as r:
                if r.status == 200:
                    webbrowser.open(url)
                    return
        except Exception:
            pass
        _notify("Zcode Gateway is already running.\n\n"
                "The running copy is an older build without the web dashboard.\n"
                "Close it first, then start this one.")
        return

    startup = _DesktopStartup() if sys.platform == "win32" else None
    desktop = cfg.desktop if startup is not None else None
    threading.Thread(target=_server_worker, args=(desktop, startup), daemon=True, name="gateway").start()
    if not _wait_for(url, context=context):
        if _server is not None:
            _server.should_exit = True
        _notify("Zcode Gateway could not start. Check the gateway log for details.")
        raise SystemExit(1) from _server_error

    if startup is not None:
        _start_windows_window(url, origin, desktop, startup)
        if startup.result["status"] != "ready":
            # The recovery browser still needs the daemon gateway thread.
            _server_failed.wait()
            os._exit(1)
            return
    else:
        import webview
        webview.create_window(
            "Zcode Gateway", url, width=1280, height=800, min_size=(980, 620),
            background_color="#0f1115", text_select=True)
        webview.start()

    # The window closed. edgechromium/pythonnet leave non-daemon threads that
    # keep the interpreter — and with it the port and the single-instance
    # mutex — alive forever, so the next launch hits the "already running"
    # alert. Hard-exit after the window actually closes (not when it hides).
    # Let the server finish the application lifespan before exiting.
    if _server is not None:
        _server.should_exit = True
        _server_failed.wait()
    else:
        _shutdown_generator()
    os._exit(0)


class _TrayIcon:
    """Keep the gateway running while its WinForms window is hidden."""

    def __init__(self, window, desktop, dashboard_url: str):
        self._window = window
        self._desktop = desktop
        self._dashboard_url = dashboard_url
        self._hide_notice_attempted = False
        self._quitting = False
        self._restoring = False
        self._notify = None

    def install(self) -> None:
        # before_show runs inline on the WinForms thread after the form exists.
        from webview.platforms.winforms import BrowserView
        from System.Drawing import Icon, SystemIcons
        from System.Windows.Forms import (CloseReason, ContextMenuStrip, FormWindowState,
                                          MouseButtons, NotifyIcon, ToolTipIcon)

        self._form = BrowserView.instances[self._window.uid]
        self._user_close = CloseReason.UserClosing
        self._minimized = FormWindowState.Minimized
        self._normal = FormWindowState.Normal
        path = Path(getattr(sys, "_MEIPASS", _exe_dir())) / "assets" / "zcode.ico"
        self._icon = Icon(str(path)) if path.is_file() else None
        self._menu = ContextMenuStrip()
        open_item = self._menu.Items.Add("Open AutoZCoder")
        browser_item = self._menu.Items.Add("Open in browser")
        quit_item = self._menu.Items.Add("Quit")
        open_item.Click += lambda *_: self.show()
        browser_item.Click += lambda *_: _open_browser(self._dashboard_url)
        quit_item.Click += lambda *_: self.quit()
        self._notify = NotifyIcon()
        self._notify.Icon = self._icon if self._icon is not None else SystemIcons.Application
        self._notify.Text = "AutoZCoder"
        self._notify.BalloonTipTitle = "AutoZCoder is still running"
        self._notify.BalloonTipText = "Find it near the clock or under the hidden icons arrow."
        self._notify.BalloonTipIcon = ToolTipIcon.Info
        self._notify.ContextMenuStrip = self._menu
        self._notify.MouseClick += lambda _, args: self.show() if args.Button == MouseButtons.Left else None
        self._form.FormClosing += self._on_closing
        self._form.Resize += self._on_resize
        self._form.Disposed += self._dispose

    def _dispose(self, *_):
        self._notify.Dispose()
        self._menu.Dispose()
        if self._icon is not None:
            self._icon.Dispose()

    def show(self) -> None:
        self._restoring = True
        try:
            self._form.Show()
            if self._form.WindowState == self._minimized:
                self._form.WindowState = self._normal
            self._form.Activate()
            self._notify.Visible = False
        finally:
            self._restoring = False

    def _hide(self) -> bool:
        try:
            self._notify.Visible = True
        except Exception as exc:
            print(f"[tray] {exc!r}", file=sys.stderr, flush=True)
            return False
        self._form.Hide()
        if not self._hide_notice_attempted:
            self._hide_notice_attempted = True
            try:
                self._notify.ShowBalloonTip(5000)
            except Exception as exc:
                print(f"[tray] hide notice: {exc!r}", file=sys.stderr, flush=True)
        return True

    def _on_closing(self, _, args) -> None:
        if (not args.Cancel and args.CloseReason == self._user_close
                and not self._quitting and self._desktop.close_to_tray):
            args.Cancel = self._hide()

    def _on_resize(self, *_):
        if (not self._quitting and not self._restoring and self._desktop.minimize_to_tray
                and self._form.Visible and self._form.WindowState == self._minimized):
            self._hide()

    def quit(self) -> None:
        self._quitting = True
        self._form.Close()


def _shutdown_generator() -> None:
    """Best-effort: stop generator workers (kills their Chromium children)
    before the hard exit. Runs from the MAIN thread after the window closed —
    use the HTTP surface, not the gateway's event loop."""
    try:
        # same origin the window was served from (config host:port), not a
        # a hardcoded default port - custom-port installs used to leak browsers on exit
        base = _last_gateway_origin or "http://127.0.0.1:8788"
        import urllib.request as _ur
        key = globals().get("_shutdown_admin_key", "")
        if not key:
            return
        req = _ur.Request(base + "/admin/dash/generator/shutdown",
                          data=b"{}", method="POST",
                          headers={"Authorization": "Bearer " + key,
                                   "Content-Type": "application/json"})
        with _ur.urlopen(req, timeout=90, context=_last_gateway_context) as _:
            pass
    except Exception:
        pass


if __name__ == "__main__":
    try:
        main()
    except Exception:
        import traceback
        sys.stderr.write(traceback.format_exc()[-1200:] + "\n")
        raise SystemExit(1)
