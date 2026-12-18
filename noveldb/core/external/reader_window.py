"""A private Chrome window for BKR chapters, owned by one download."""

import ctypes
from pathlib import Path
import subprocess
import sys
import tempfile
import time


class ReaderWindow:
    def __init__(self, scraper):
        self.scraper = scraper
        self.process = self.browser = self.page = None
        self.profile = tempfile.TemporaryDirectory(prefix="nd-bkr-", ignore_cleanup_errors=True)
        try:
            self._start()
        except Exception:
            self.close()
            raise

    def _start(self):
        executable = self.scraper._find_chrome_executable()
        if not executable:
            raise RuntimeError("Install Chrome to complete reader verification.")
        startup = None
        left = -5000
        if sys.platform == "win32":
            startup = subprocess.STARTUPINFO()
            startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            startup.wShowWindow = 0
            left += ctypes.windll.user32.GetSystemMetrics(76)
        self.process = subprocess.Popen([
            executable, "--user-data-dir=" + self.profile.name, "--remote-debugging-port=0",
            "--no-first-run", "--no-default-browser-check", "--disable-background-mode",
            f"--window-position={left},50", "about:blank",
        ], startupinfo=startup, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        port_file = Path(self.profile.name, "DevToolsActivePort")
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline and self.process.poll() is None:
            if self.scraper._stop_requested:
                raise RuntimeError("Download stopped.")
            if port_file.exists():
                lines = port_file.read_text(encoding="ascii").splitlines()
                if lines and lines[0].isdigit():
                    break
            time.sleep(.1)
        else:
            raise RuntimeError("Chrome did not start.")
        self.browser = self.scraper._playwright.chromium.connect_over_cdp(
            "http://127.0.0.1:" + lines[0], timeout=15000)
        self.page = self.browser.contexts[0].pages[0]
        self.set_visible(False)

    def _window_handle(self):
        from ctypes import wintypes

        user = ctypes.windll.user32
        windows = []

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def collect(hwnd, _):
            pid = wintypes.DWORD()
            user.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if pid.value == self.process.pid:
                name = ctypes.create_unicode_buffer(128)
                user.GetClassNameW(hwnd, name, len(name))
                rect = wintypes.RECT()
                if name.value == "Chrome_WidgetWin_1" and user.GetWindowRect(hwnd, ctypes.byref(rect)):
                    area = (rect.right - rect.left) * (rect.bottom - rect.top)
                    if area > 0:
                        windows.append((area, hwnd))
            return True

        user.EnumWindows(collect, 0)
        if not windows:
            raise RuntimeError("The reader window was closed.")
        return wintypes.HWND(max(windows)[1])

    def set_visible(self, visible):
        if self.page.is_closed():
            return
        if sys.platform == "win32":
            user = ctypes.windll.user32
            hwnd = self._window_handle()
            if visible:
                user.MoveWindow(hwnd, *self.scraper._centered_chrome_window_geometry(), True)
                self.scraper._force_foreground_window(hwnd)
                if not user.IsWindowVisible(hwnd):
                    raise RuntimeError("Could not show Chrome.")
            else:
                user.ShowWindow(hwnd, 0)
        else:
            session = self.page.context.new_cdp_session(self.page)
            try:
                window = session.send("Browser.getWindowForTarget")["windowId"]
                bounds = {"windowState": "normal" if visible else "minimized"}
                session.send("Browser.setWindowBounds", {"windowId": window, "bounds": bounds})
                if visible:
                    bounds = dict(zip(("left", "top", "width", "height"),
                                      self.scraper._centered_chrome_window_geometry()))
                    session.send("Browser.setWindowBounds", {"windowId": window, "bounds": bounds})
            finally:
                session.detach()
        if visible:
            self.page.bring_to_front()

    def close(self):
        if self.browser and self.browser.is_connected():
            try:
                self.browser.new_browser_cdp_session().send("Browser.close")
            except Exception:
                pass  # Chrome can disconnect before acknowledging the close.
        if self.process:
            try:
                self.process.wait(timeout=4)
            except subprocess.TimeoutExpired:
                self.process.terminate()
                self.process.wait(timeout=4)
        self.profile.cleanup()
