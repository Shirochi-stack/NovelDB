"""Open a local setup guide. On Windows navigate only its own Chrome address bar."""
import logging
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time


def launch(chrome, url):
    # Chrome filters chrome://inspect on the command line. A file URL also gives
    # the user working instructions if accessibility support is unavailable.
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf8", prefix="noveldb-setup-",
                                     suffix=".html", delete=False) as f:
        guide = Path(f.name)
        title = f"NovelDB Chrome setup ({guide.stem})"
        f.write(f"""<!doctype html><meta charset="utf-8"><title>{title}</title>
<style>body{{font:18px/1.6 system-ui;max-width:680px;margin:10vh auto;padding:20px;color:#192538}}
code,button{{font-size:16px;padding:10px;background:#eef3fb;border:0;border-radius:6px}}
button{{background:#204ba0;color:white;cursor:pointer}}</style>
<h1>Connect Chrome to NovelDB</h1>
<p>If this page stays open, copy this address, paste it in Chrome’s address bar and press Enter.</p>
<code>{url}</code> <button onclick="navigator.clipboard.writeText('{url}').then(() => this.textContent='Copied')">Copy address</button>
<p>Check <b>Allow remote debugging for this browser instance</b>. Choose <b>Allow</b>
when Chrome asks about the connection you requested from NovelDB.</p>
<p>Leave NovelDB running. A waiting download resumes automatically.</p>""")
    try:
        subprocess.Popen([chrome, "--new-window", guide.as_uri()])
    except OSError:
        guide.unlink(missing_ok=True)
        raise
    threading.Thread(target=_finish, args=(chrome, guide, title, url),
                     name="chrome-setup", daemon=True).start()


def _finish(chrome, guide, title, url):
    try:
        if sys.platform == "win32":
            _navigate_windows(chrome, guide, title, url)
    except Exception:
        logging.getLogger(__name__).debug("Chrome setup guide left open", exc_info=True)
    finally:
        # Give a slow browser time to load the instructions even on other platforms.
        time.sleep(60)
        guide.unlink(missing_ok=True)


def _navigate_windows(chrome, guide, title, url):
    import ctypes
    from ctypes import wintypes
    import comtypes
    from comtypes.client import CreateObject, GetModule
    import psutil

    user = ctypes.WinDLL("user32", use_last_error=True)
    user.GetForegroundWindow.restype = wintypes.HWND
    user.PostMessageW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
    comtypes.CoInitialize()
    try:
        u = GetModule("UIAutomationCore.dll")
        automation = CreateObject(u.CUIAutomation, interface=u.IUIAutomation)
        condition = automation.CreateOrCondition(
            automation.CreatePropertyCondition(u.UIA_ControlTypePropertyId, u.UIA_EditControlTypeId),
            automation.CreatePropertyCondition(u.UIA_ControlTypePropertyId, u.UIA_ComboBoxControlTypeId),
        )
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline:
            time.sleep(0.2)
            hwnd = user.GetForegroundWindow()
            if not hwnd:
                continue
            window = automation.ElementFromHandle(hwnd)
            if not (window.CurrentName or "").startswith(title):
                continue
            if not os.path.samefile(psutil.Process(window.CurrentProcessId).exe(), chrome):
                return
            edits = window.FindAll(u.TreeScope_Descendants, condition)
            for i in range(edits.Length):
                edit = edits.GetElement(i)
                pattern = edit.GetCurrentPattern(u.UIA_ValuePatternId)
                if not pattern:
                    continue
                value = pattern.QueryInterface(u.IUIAutomationValuePattern)
                if (value.CurrentValue or "").endswith(guide.name):
                    _navigate_bar(user, hwnd, window, title, edit, value, guide.name, url)
                    return
    finally:
        comtypes.CoUninitialize()


def _navigate_bar(user, hwnd, window, title, edit, value, filename, url):
    def active():
        return user.GetForegroundWindow() == hwnd and window.CurrentName.startswith(title)

    if not active():
        return
    edit.SetFocus()
    if not active() or not edit.CurrentHasKeyboardFocus or not value.CurrentValue.endswith(filename):
        return
    value.SetValue(url)
    if not active() or not edit.CurrentHasKeyboardFocus or value.CurrentValue != url:
        return
    # Submit only the address, directly to the verified window. Never send global keys.
    user.PostMessageW(hwnd, 0x100, 13, 0x001C0001)
    user.PostMessageW(hwnd, 0x101, 13, 0xC01C0001)
