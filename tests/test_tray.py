"""Exercise the native tray handlers with a real Windows Forms window."""
import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.skipif(sys.platform != "win32" or importlib.util.find_spec("clr") is None
                    or importlib.util.find_spec("webview") is None,
                    reason="requires the Windows desktop dependencies")
def test_native_tray_hides_restores_and_quits():
    subprocess.run([sys.executable, "-c", """
from types import SimpleNamespace
from unittest.mock import patch
from webview.platforms.winforms import BrowserView
from System.Windows.Forms import Form, FormWindowState
from gui_main import _TrayIcon
from zcode_gateway.config import DesktopConfig

form = Form()
BrowserView.instances['tray-test'] = form
desktop = DesktopConfig()
url = 'https://gateway.test:9443/dash'
tray = _TrayIcon(SimpleNamespace(uid='tray-test'), desktop, url)
tray.install()
try:
    assert [item.Text for item in tray._menu.Items] == ['Open AutoZCoder', 'Open in browser', 'Quit']
    form.Show()
    form.WindowState = FormWindowState.Minimized
    assert form.Visible and not tray._notify.Visible
    form.WindowState = FormWindowState.Normal
    desktop.minimize_to_tray = True
    form.WindowState = FormWindowState.Minimized
    assert not form.Visible and tray._notify.Visible
    assert tray._hide_notice_attempted
    with patch('gui_main.webbrowser.open', return_value=True) as browser:
        tray._menu.Items[1].PerformClick()
        browser.assert_called_once_with(url)
    tray._menu.Items[0].PerformClick()
    assert form.Visible and form.WindowState == FormWindowState.Normal
    assert not tray._notify.Visible
    desktop.close_to_tray = True
    form.Close()
    assert not form.IsDisposed and not form.Visible and tray._notify.Visible
    tray._menu.Items[2].PerformClick()
    assert form.IsDisposed
finally:
    form.Dispose()
"""], cwd=Path(__file__).resolve().parents[1], check=True, timeout=20)
