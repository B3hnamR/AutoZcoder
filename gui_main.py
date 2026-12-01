"""Single-file desktop entry: start the gateway, open the dashboard in WebView2.

Replaces the Tkinter GUI. The gateway runs on a background thread; the window
is the served dashboard (/dash) in a native WebView2 shell via pywebview.
A single-instance mutex prevents a second exe from fighting over the port.
"""

from __future__ import annotations

import ctypes
import os
import secrets
import ssl
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path

# Same name the Tkinter build used, so the old and new exe are mutually
# exclusive (they share the port). Session-local: no Local\ prefix needed.
MUTEX_NAME = "ZcodeGatewayByB3hnamR-SingleInstance"
DASH_PATH = "/dash"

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


def _run_server(desktop=None) -> None:
    global _server
    import uvicorn
    from zcode_gateway.app import create_app
    from zcode_gateway.config import load_config

    # watchdog: if the gateway thread dies, rebuild and restart it (max 5
    # attempts / 10 minutes) instead of leaving a dead UI behind
    import datetime as _dt
    attempts = 0
    first_start = time.time()
    while True:
        try:
            _server = None
            cfg = load_config(os.environ.get("ZCODE_GATEWAY_CONFIG") or None)
            if desktop is not None:
                cfg.desktop = desktop
            global _shutdown_admin_key
            _shutdown_admin_key = cfg.server.admin_key
            app = create_app(cfg)
            if desktop is not None:
                app.state.desktop_tray = True
            config = uvicorn.Config(
                app, host=cfg.server.host, port=cfg.server.port,
                log_level="info", access_log=False, log_config=None,
                timeout_graceful_shutdown=30, **cfg.server.ssl_kwargs())
            server = uvicorn.Server(config)
            exit_requested = threading.Event()

            def request_shutdown():
                exit_requested.set()
                server.should_exit = True

            app.state.request_shutdown = request_shutdown
            _server = server
            server.run()
            if exit_requested.is_set():
                os._exit(0)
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
            if _server is None or not _server.started:
                raise
        attempts += 1
        now = time.time()
        print(f"[watchdog] gateway crashed ({_dt.datetime.now():%H:%M:%S}) "
              f"attempt {attempts}", file=sys.stderr, flush=True)
        if attempts >= 5 or now - first_start > 600:
            print("[watchdog] giving up", file=sys.stderr, flush=True)
            raise RuntimeError("Gateway restart limit reached")
        time.sleep(min(2 ** attempts, 15))


def _server_worker(desktop=None) -> None:
    global _server_error
    try:
        _run_server(desktop)
        _server_error = RuntimeError("Gateway stopped")
    except BaseException as exc:
        _server_error = exc
    finally:
        _server_failed.set()


def _webview2_available() -> bool:
    """True when the WebView2 runtime this exe needs is installed.

    Checks the registry keys the WebView2 Evergreen runtime writes, plus
    the folder-based install. pywebview's edgechromium GUI hard-crashes on
    machines without it (clean Windows, Server, LTSC) — we detect it up
    front and offer the browser dashboard instead of a crash.
    """
    try:
        import winreg
    except ImportError:
        return True          # not Windows: let webview decide
    probes = (
        (winreg.HKEY_LOCAL_MACHINE,
         r"Software\WOW6432Node\Microsoft\EdgeUpdate\Clients" + "\\" +
         "{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"),
        (winreg.HKEY_LOCAL_MACHINE,
         r"Software\Microsoft\EdgeUpdate\Clients" + "\\" +
         "{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"),
        (winreg.HKEY_CURRENT_USER,
         r"Software\Microsoft\EdgeUpdate\Clients" + "\\" +
         "{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"),
    )
    for hive, path in probes:
        try:
            with winreg.OpenKey(hive, path) as k:
                winreg.QueryValueEx(k, "pv")
                return True
        except OSError:
            continue
    # folder-based per-app install next to the exe
    try:
        if any((Path(os.environ.get("PROGRAMFILES(X86)", "")) / "Microsoft" / "EdgeWebView" / "Application").glob("*")):
            return True
    except Exception:
        pass
    return False


def _offer_webview2_or_browser(url: str) -> bool:
    """WebView2 missing: offer to install it; otherwise use the browser.

    Returns True when the caller should keep going (browser mode)."""
    rc = ctypes.windll.user32.MessageBoxW(
        0,
        "This window needs the Microsoft WebView2 runtime, which is not installed.\n\n"
        "Yes — download & install WebView2 now (recommended, ~2 MB, one time).\n"
        "No  — open the dashboard in your web browser instead.",
        "Zcode Gateway — WebView2 missing", 0x24)      # MB_ICONWARNING|YESNO
    if rc == 6:                                        # IDYES
        import subprocess
        try:
            # winget is present on Win11 / updated Win10; falls back to
            # direct download when missing
            subprocess.Popen(
                ["winget", "install", "--id", "Microsoft.EdgeWebView2Runtime",
                 "--silent", "--accept-package-agreements",
                 "--accept-source-agreements"],
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            _notify("WebView2 install started.\n\n"
                    "Once it finishes, run Zcode Gateway again for the "
                    "native window.\nFalling back to your browser now.")
        except FileNotFoundError:
            webbrowser.open("https://developer.microsoft.com/microsoft-edge/webview2/")
            _notify("Download 'Evergreen Bootstrapper' from the page that just "
                    "opened, run it, then start Zcode Gateway again.\n"
                    "Falling back to your browser now.")
    webbrowser.open(url)
    return True


def main() -> None:
    global _server, _server_error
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

    native_window = _webview2_available()
    desktop = cfg.desktop if sys.platform == "win32" and native_window else None
    threading.Thread(target=_server_worker, args=(desktop,), daemon=True, name="gateway").start()
    browser_fallback = False
    if not _wait_for(url, context=context):
        if _server is not None:
            _server.should_exit = True
        _notify("Zcode Gateway could not start. Check the gateway log for details.")
        raise SystemExit(1) from _server_error
    elif not native_window:
        # native window impossible on this machine: install prompt + browser
        browser_fallback = _offer_webview2_or_browser(url)

    if browser_fallback:
        # The gateway runs in a DAEMON thread — returning from main() kills
        # it and the browser would load a dead URL. Park the main thread
        # until the process is killed or the user closes the terminal.
        webbrowser.open(url)
        _notify("The dashboard is running in your browser.\n\n"
                "Keep this process (this window / terminal) open — closing "
                "it stops the gateway.")
        _server_failed.wait()
        raise SystemExit(1) from _server_error

    import webview
    window = webview.create_window(
        "Zcode Gateway", url,
        width=1280, height=800, min_size=(980, 620),
        background_color="#0f1115", text_select=True)
    if desktop is not None:
        tray = _TrayIcon(window, desktop)
        window.events.before_show += tray.install
    webview.start(gui="edgechromium")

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

    def __init__(self, window, desktop):
        self._window = window
        self._desktop = desktop
        self._quitting = False
        self._restoring = False
        self._notify = None

    def install(self) -> None:
        # before_show runs inline on the WinForms thread after the form exists.
        from webview.platforms.winforms import BrowserView
        from System.Drawing import Icon, SystemIcons
        from System.Windows.Forms import (CloseReason, ContextMenuStrip, FormWindowState,
                                          MouseButtons, NotifyIcon)

        self._form = BrowserView.instances[self._window.uid]
        self._user_close = CloseReason.UserClosing
        self._minimized = FormWindowState.Minimized
        self._normal = FormWindowState.Normal
        path = Path(getattr(sys, "_MEIPASS", _exe_dir())) / "assets" / "zcode.ico"
        self._icon = Icon(str(path)) if path.is_file() else None
        self._menu = ContextMenuStrip()
        open_item = self._menu.Items.Add("Open AutoZCoder")
        quit_item = self._menu.Items.Add("Quit")
        open_item.Click += lambda *_: self.show()
        quit_item.Click += lambda *_: self.quit()
        self._notify = NotifyIcon()
        self._notify.Icon = self._icon if self._icon is not None else SystemIcons.Application
        self._notify.Text = "AutoZCoder"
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
        # hardcoded 8788 — custom-port installs used to leak browsers on exit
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
