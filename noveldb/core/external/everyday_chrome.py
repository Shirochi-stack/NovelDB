"""Run the existing external scraper in new tabs of Chrome's user-approved session."""
import json
import math
import os
import re
import secrets
import sys
import threading
import time
from pathlib import Path

from external_scraper import ExternalScraper
from noveldb.core import browser_install
from noveldb.core.external import cdp_browser as cdp
from noveldb.core.external.extension_reader import ExtensionReaderWindow, _extension_files, _same_page

SETUP = ("Open chrome://inspect/#remote-debugging in your everyday Chrome, enable remote debugging, "
         "then retry Download and allow Chrome's connection prompt.")


def chrome_endpoint():
    # Chrome publishes this endpoint only while remote debugging is enabled.
    if sys.platform == "win32":
        root = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local")) / "Google/Chrome/User Data"
    elif sys.platform == "darwin":
        root = Path.home() / "Library/Application Support/Google/Chrome"
    else:
        root = Path(os.environ.get("CHROME_CONFIG_HOME") or os.environ.get("XDG_CONFIG_HOME")
                    or Path.home() / ".config") / "google-chrome"
    try:
        port, path = (root / "DevToolsActivePort").read_text(encoding="ascii").strip().splitlines()
        if port.isdecimal() and 0 < int(port) < 65536 and re.fullmatch(r"/devtools/browser(?:/[\w-]*)?", path):
            return f"ws://127.0.0.1:{port}{path}"
    except (OSError, ValueError):
        pass
    raise RuntimeError(SETUP)


class ChromeTabs(cdp.BrowserContext):
    """Only tabs created by this job. Leave authentication and all other tabs in Chrome."""

    def new_page(self):
        if self._closed:
            raise cdp.Error("Chrome disconnected.")
        target = self._call("Target.createTarget", {"url": "about:blank"})["targetId"]
        try:
            session = self._call("Target.attachToTarget", {"targetId": target, "flatten": True})["sessionId"]
            page = cdp.Page(self, target, session, "about:blank")
            self._browser._targets[target] = page
            self._browser._sessions[session] = page
            page._setup()
            page._ready.set()
            self._pages.append(page)
            return page
        except Exception:
            self._call("Target.closeTarget", {"targetId": target})
            raise

    def close(self, **kwargs):
        for page in self.pages:
            page.close()
        self._gone()

    def cookies(self, urls=None):
        return []

    def storage_state(self, **kwargs):
        return {"cookies": [], "origins": []}

    def add_cookies(self, cookies):
        pass

    def clear_cookies(self, **kwargs):
        pass


class ReaderTab:
    """Supply the normal BKR installed-browser reader with a tab in the same session."""
    def __init__(self, context):
        self.page = context.new_page()

    def close(self):
        self.page.close()


class EverydayScraper(ExternalScraper):
    _bkr_reader_message = "[BKR] Reading episodes in everyday Chrome with the bundled reader."

    def _new_bkr_extension_window(self):
        return ChromeEpisode(self)

    def log(self, msg):
        if "Use Enter Browser" in msg:
            msg = msg.split("Use Enter Browser", 1)[0] + "Check sign-in in your everyday Chrome and retry."
        super().log(msg)

    def use_profile(self, number, url=None):
        pass

    def prepare_download_browser(self):
        pass

    @staticmethod
    def _get_user_data_dir():
        raise RuntimeError("Everyday Chrome is selected. This source requires an app profile.")

    def _backup_storage_state(self):
        pass

    def start(self, status=None):
        report = status or self.log
        if self._context is not None:
            if self._browser.is_connected():
                report("Connected to everyday Chrome")
                if self._page is None or self._page.is_closed():
                    self._page = self._context.new_page()
                return
            self.cleanup()
        try:
            endpoint = chrome_endpoint()
        except RuntimeError:
            if self._stop_requested:
                raise RuntimeError("Stopped")
            if browser_install.open_chrome_setup():
                self.log("Opening Chrome setup. Check “Allow remote debugging for this browser instance”.")
            else:
                self.log(f"Could not open Chrome. Open {browser_install.CHROME_SETUP_URL} in everyday Chrome.")
            self.log("Download resumes automatically after approval.")
            deadline = time.monotonic() + 120
            last = None
            while not self._stop_requested:
                try:
                    endpoint = chrome_endpoint()
                    break
                except RuntimeError:
                    remaining = math.ceil(deadline - time.monotonic())
                    if remaining <= 0:
                        raise
                    if remaining != last:
                        report(f"Waiting for Chrome setup ({remaining}s) — enable remote debugging")
                        last = remaining
                    time.sleep(0.2)
            else:
                raise RuntimeError("Stopped")
        report("Waiting for Chrome approval — click Allow in Chrome")
        self.log("Connecting to everyday Chrome. Allow the connection in Chrome when prompted.")
        self._playwright = cdp.sync_playwright().start()
        try:
            self._browser = cdp.Browser(self._playwright, endpoint, None, {"own_tabs_only": True})
            self._context = ChromeTabs(self._browser, None, {})
            self._browser._contexts[None] = self._context
            self._page = self._context.new_page()
        except Exception:
            self.cleanup()
            raise RuntimeError("Chrome did not accept the connection. " + SETUP) from None
        report("Connected to everyday Chrome")
        self.log("Connected to everyday Chrome. Using the standard downloader.")

    def _start_rbooks_browser(self, start_url, site="Rbooks"):
        self.start()
        return True

    def _start_npia_browser(self, start_url):
        self.start()
        return True

    def _start_mpia_browser(self, start_url):
        self.start()
        return True

    def _start_ntk_browser(self, start_url):
        self.start()
        return True

    def _restore_session_cookies(self, domain):
        return 0

    def _open_system_chrome(self, *args, **kwargs):
        raise RuntimeError("Everyday Chrome is selected. No app profile will be opened.")

    def _new_bkr_window(self):
        return ReaderTab(self._context)

    def finish_job(self):
        self.close_bkr_reader()
        if self._context:
            for page in self._context.pages:
                page.close()
            self._context._pages.clear()
            self._browser._targets.clear()
            self._browser._sessions.clear()
        self._page = self._book_data = self._book_url = None
        self._worker_pages = []
        self._bkr_extension_disabled = False

    def cleanup(self):
        self.close_bkr_reader()
        try:
            if self._context:
                self._context.close()
        finally:
            if self._playwright:
                self._playwright.stop()  # no owned process, so this only disconnects
            self._context = self._page = self._browser = self._playwright = None


class ChromeEpisode(ExtensionReaderWindow):
    """The bundled BKR reader in a job-owned tab instead of a private process.

    Run the unmodified content script in a Chrome isolated world. Its messages
    go through the same task checks and result handling as the extension.
    """
    def __init__(self, scraper):
        self.scraper = scraper
        self.connection = scraper._browser._conn
        self.lock = threading.RLock()
        self.task = self.target = None
        self.last_error = ""
        self.fresh = True  # Never replace the user's session on a retry.
        self.script = (_extension_files() / "content.js").read_text(encoding="utf-8")

    def close(self, *, cancelled=False):
        if self.target:
            target, self.target = self.target, None
            try:
                self.connection.call("Target.closeTarget", {"targetId": target}, timeout=2)
            except cdp.Error:
                pass

    def restart(self):
        self.close()
        self.last_error = ""

    def reset_fresh(self):
        # Retry in a new tab without clearing cookies or changing profiles.
        self.restart()

    def read(self, url):
        self.restart()
        if not self.scraper._is_bkr(url) or self.scraper._stop_requested:
            return None
        self.task = dict(id=secrets.token_hex(8), url=url, seen=threading.Event(), event=threading.Event(),
                         result=None, error="")
        try:
            self.target = self.connection.call("Target.createTarget", {"url": url, "background": True})["targetId"]
            session = self.connection.call("Target.attachToTarget",
                                           {"targetId": self.target, "flatten": True})["sessionId"]
            self._run_script(session, url)
            if self.scraper._stop_requested:
                self.last_error = "Download stopped."
                return None
            return self._result(self.task)
        finally:
            self.close()

    def _run_script(self, session, url):
        def call(method, **params):
            return self.connection.call(method, params, session, timeout=5)

        # Cross the isolated-world boundary only with reader messages, never
        # expose a binding to the website or inject anything in existing tabs.
        init = """(() => {
            const pending = [], replies = new Map();
            let seq = 0;
            globalThis.readerPoll = responses => {
                for (const [id, value] of responses) {
                    replies.get(id)?.(value);
                    replies.delete(id);
                }
                return pending.splice(0);
            };
            const chrome = {runtime:{sendMessage(data) {
                return new Promise(resolve => {
                    replies.set(++seq, resolve);
                    pending.push([seq, data]);
                });
            }}};
            %s
        })()""" % self.script
        deadline = time.monotonic() + 105
        loader, world, replies = None, None, []
        while not self.scraper._stop_requested and time.monotonic() < deadline:
            frame = call("Page.getFrameTree")["frameTree"]["frame"]
            source = frame.get("url", "")
            if _same_page(source, url):
                try:
                    if loader != frame.get("loaderId") or world is None:
                        world = call("Page.createIsolatedWorld", frameId=frame["id"],
                                     worldName="NovelDB Reader")["executionContextId"]
                        ready = call("Runtime.evaluate", contextId=world, expression="document.readyState === 'complete' && !!document.body")
                        if not ready["result"].get("value"):
                            time.sleep(0.15)
                            continue
                        result = call("Runtime.evaluate", contextId=world, expression=init)
                        if result.get("exceptionDetails"):
                            raise cdp.Error("Could not start the BKR reader.")
                        loader, replies = frame.get("loaderId"), []
                    response = call("Runtime.evaluate", contextId=world, returnByValue=True,
                                    expression="readerPoll(" + json.dumps(replies) + ")")
                except cdp.Error as error:
                    if "context" not in str(error).lower():
                        raise
                    world = None
                    continue
                replies = []
                for seq, message in response["result"].get("value", []):
                    replies.append([seq, self._request(dict(message, source=source))])
                if self.task["event"].is_set():
                    return
            time.sleep(0.15)
        self.task["error"] = "timeout"
