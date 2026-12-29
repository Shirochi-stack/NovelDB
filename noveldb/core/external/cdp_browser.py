"""A Playwright-shaped browser driver for the Chrome, Edge, Brave or Chromium on this computer.

TurboLite builds have neither Playwright nor QtWebEngine, so a source that needs a browser had
nothing to run on. Every Chromium-family browser speaks the Chrome DevTools Protocol, so this
module starts one (hidden, with a profile of its own) and drives it over that protocol with the
same calls the scraper makes on Playwright: contexts, pages, goto, evaluate, bindings, init
scripts, cookies, locators, mouse and keyboard, console and network-response events, CDP sessions
and an API request context.

The browser is the custom program set in Settings, else installed Chrome, Edge, Brave or Chromium,
else a portable Chromium (Chrome for Testing) the app downloads once into its data folder, so the
user never installs anything (`browser_install.system_browser` / `install_portable`).

Threads: a reader thread receives the protocol's messages. As in Playwright, page events (console
messages, responses, bindings the page calls, close) run on the scraper's thread while it waits in
one of these calls. Not available: rerouting requests (`route`) and frames inside a page.
"""

from __future__ import annotations

import atexit
import fnmatch
import itertools
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
from urllib.parse import urlsplit

from noveldb.core.external.browser_errors import Error, TimeoutError

DEFAULT_TIMEOUT_MS = 30_000
_ids = itertools.count(1)
_say = None  # the scraper's log, for the one-time portable download


def available() -> bool:
    """A Chromium-family browser is installed, or a portable one can be downloaded."""
    return True


def sync_playwright(log=None) -> "Playwright":
    global _say
    if log is not None:
        _say = log
    return Playwright()


def default_log(log):
    """The log for messages outside a call (the first scraper's: the downloader's)."""
    global _say
    if _say is None:
        _say = log


def _log(text):
    if _say is not None:
        try:
            _say(text)
        except Exception:
            pass


# -- shared pieces from the QtWebEngine driver (no Qt imported) ---------------------------------

def _shared():
    from noveldb.qt import webengine_browser as shared

    return shared


# -- the protocol connection --------------------------------------------------------------------

class _Connection:
    """One websocket to the browser; sessions (pages) are multiplexed on it (flatten mode)."""

    def __init__(self, ws_url, on_event):
        import websocket

        self._ws = websocket.create_connection(ws_url, suppress_origin=True, enable_multithread=True,
                                               timeout=30)
        self._ws.settimeout(None)
        self._on_event = on_event
        self._pending = {}
        self._lock = threading.Lock()
        self._seq = itertools.count(1)
        self.closed = False
        self._reader = threading.Thread(target=self._read, name="noveldb-cdp", daemon=True)
        self._reader.start()

    def _read(self):
        while True:
            try:
                raw = self._ws.recv()
            except Exception:
                break
            if not raw:
                continue
            try:
                message = json.loads(raw)
            except ValueError:
                continue
            if "id" in message:
                with self._lock:
                    box = self._pending.pop(message["id"], None)
                if box is not None:
                    box["message"] = message
                    box["done"].set()
                continue
            try:
                self._on_event(message)
            except Exception:
                pass
        self.closed = True
        with self._lock:
            pending, self._pending = self._pending, {}
        for box in pending.values():
            box["message"] = {"error": {"message": "Target page, context or browser has been closed"}}
            box["done"].set()
        try:
            self._on_event({"method": "__closed__"})
        except Exception:
            pass

    def post(self, method, params=None, session=None):
        """Send without waiting (safe from the reader thread)."""
        return self._send(method, params, session)[0]

    def _send(self, method, params=None, session=None):
        if self.closed:
            raise Error("Target page, context or browser has been closed")
        call_id = next(self._seq)
        box = {"done": threading.Event()}
        with self._lock:
            self._pending[call_id] = box
        message = {"id": call_id, "method": method, "params": params or {}}
        if session:
            message["sessionId"] = session
        try:
            self._ws.send(json.dumps(message))
        except Exception as exc:
            with self._lock:
                self._pending.pop(call_id, None)
            raise Error(f"Target page, context or browser has been closed ({exc})") from exc
        return call_id, box

    def call(self, method, params=None, session=None, wait=None, timeout=60.0):
        """Send and wait for the result; `wait(done, seconds)` runs page events meanwhile."""
        _call_id, box = self._send(method, params, session)
        if wait is not None:
            wait(box["done"].is_set, timeout)
        elif not box["done"].wait(timeout):
            raise TimeoutError(f"Timeout {int(timeout * 1000)}ms exceeded: {method}")
        message = box.get("message") or {}
        if "error" in message:
            text = message["error"].get("message") or "Protocol error"
            if "Cannot find context" in text or "context with specified id" in text or \
                    "Inspected target navigated or closed" in text:
                text = "Execution context was destroyed, most likely because of a navigation"
            raise Error(f"{method}: {text}")
        return message.get("result") or {}

    def close(self):
        self.closed = True
        try:
            self._ws.close()
        except Exception:
            pass


# -- starting a browser -------------------------------------------------------------------------

_processes = []


@atexit.register
def _kill_all():
    for process in list(_processes):
        try:
            if process.poll() is None:
                process.kill()
        except Exception:
            pass


def _executable(options) -> tuple:
    """(kind, path) of the browser to start, downloading the portable one if nothing is installed."""
    from noveldb.core import browser_install

    path = options.get("executable_path")
    if path and os.path.isfile(str(path)):
        return "custom", str(path)
    kind, path = browser_install.system_browser()
    if path:
        return kind, path
    return "portable", browser_install.install_portable(_log)


def _start_process(executable, user_data_dir, headless, args, ignore_https_errors=False, locale=None):
    os.makedirs(user_data_dir, exist_ok=True)
    port_file = os.path.join(user_data_dir, "DevToolsActivePort")
    try:
        os.remove(port_file)
    except OSError:
        pass
    command = [executable, f"--user-data-dir={user_data_dir}", "--remote-debugging-port=0",
               "--no-first-run", "--no-default-browser-check", "--disable-default-apps",
               "--disable-popup-blocking", "--disable-background-timer-throttling",
               "--disable-renderer-backgrounding", "--disable-backgrounding-occluded-windows",
               "--disable-features=Translate,MediaRouter,OptimizationHints",
               "--disable-search-engine-choice-screen", "--metrics-recording-only"]
    if sys.platform == "darwin":
        command.append("--use-mock-keychain")  # no Keychain prompt for a fresh profile
    elif sys.platform.startswith("linux"):
        command.append("--password-store=basic")  # no keyring prompt
    if headless:
        command += ["--headless=new", "--hide-scrollbars", "--mute-audio"]
    if ignore_https_errors:
        command.append("--ignore-certificate-errors")
    if locale:
        command.append(f"--lang={locale}")
    extra = [str(a) for a in (args or []) if not str(a).startswith(("--headless", "--remote-debugging",
                                                                    "--user-data-dir"))]
    if not any(a.startswith("--window-size") for a in extra):
        command.append("--window-size=1280,900")
    command += extra
    command.append("about:blank")
    kwargs = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    if sys.platform == "win32":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    else:
        kwargs["start_new_session"] = True
    try:
        process = subprocess.Popen(command, **kwargs)
    except OSError as exc:
        raise Error(f"The browser could not start ({executable}): {exc}") from exc
    _processes.append(process)
    end = time.monotonic() + 45
    while time.monotonic() < end:
        if process.poll() is not None:
            raise Error(f"The browser closed while starting (code {process.returncode}): {executable}")
        try:
            with open(port_file, encoding="utf-8") as handle:
                lines = handle.read().split()
            if len(lines) >= 2:
                return process, f"ws://127.0.0.1:{lines[0]}{lines[1]}"
        except OSError:
            pass
        time.sleep(0.05)
    process.kill()
    raise TimeoutError(f"The browser did not open its debugging port in time: {executable}")


def _ws_from_endpoint(endpoint):
    if endpoint.startswith(("ws://", "wss://")):
        return endpoint
    import requests

    base = endpoint.rstrip("/")
    if not base.startswith(("http://", "https://")):
        base = "http://" + base
    data = requests.get(base + "/json/version", timeout=10).json()
    return data["webSocketDebuggerUrl"]


# -- Playwright objects ------------------------------------------------------------------------

class Playwright:
    """`sync_playwright()`: start/stop and `chromium`."""

    def __init__(self):
        self.chromium = BrowserType(self)
        self._browsers = []
        self._jobs = queue.SimpleQueue()
        self._thread = None

    def start(self):
        self._thread = threading.current_thread()
        return self

    def stop(self):
        for browser in list(self._browsers):
            try:
                browser.close()
            except Exception:
                pass

    def __enter__(self):
        return self.start()

    def __exit__(self, *exc):
        self.stop()

    # Page events are queued here and run on the scraper's thread while it waits.
    def _post(self, job):
        self._jobs.put(job)

    def _pump(self, seconds: float) -> None:
        end = time.monotonic() + max(0.0, seconds)
        while True:
            self._run_jobs()
            left = end - time.monotonic()
            if left <= 0:
                return
            try:
                job = self._jobs.get(timeout=min(left, 0.02))
            except queue.Empty:
                continue
            self._run(job)

    def _run_jobs(self):
        while True:
            try:
                job = self._jobs.get_nowait()
            except queue.Empty:
                return
            self._run(job)

    @staticmethod
    def _run(job):
        try:
            job()
        except Exception:
            pass

    def _wait(self, done, timeout_ms, what="") -> None:
        end = None if not timeout_ms else time.monotonic() + timeout_ms / 1000
        while not done():
            if end is not None and time.monotonic() > end:
                raise TimeoutError(f"Timeout {int(timeout_ms)}ms exceeded{': ' + what if what else ''}.")
            self._pump(0.005)

    def _waiter(self, done, seconds):
        self._wait(done, seconds * 1000 if seconds else None, "waiting for the browser")


class BrowserType:
    name = "chromium"

    def __init__(self, playwright):
        self._playwright = playwright

    def launch_persistent_context(self, user_data_dir, **options):
        kind, executable = _executable(options)
        folder = str(user_data_dir).rstrip("\\/") + f"-{kind.lower()}" if user_data_dir else ""
        if not folder:
            import tempfile

            folder = tempfile.mkdtemp(prefix="noveldb-browser-")
        browser = Browser._launch(self._playwright, executable, folder, options)
        context = browser._default_context(options)
        browser._persistent = context
        return context

    def launch(self, **options):
        import tempfile

        _kind, executable = _executable(options)
        folder = tempfile.mkdtemp(prefix="noveldb-browser-")
        browser = Browser._launch(self._playwright, executable, folder, options)
        browser._temp_dir = folder
        return browser

    def connect_over_cdp(self, endpoint_url, timeout=None, **_kwargs):
        browser = Browser(self._playwright, _ws_from_endpoint(str(endpoint_url)), None, {})
        browser._default_context({})
        return browser


class Browser:
    def __init__(self, playwright, ws_url, process, options):
        self._playwright = playwright
        self._process = process
        self._options = options
        self._contexts = {}  # browserContextId (None: the default one) -> BrowserContext
        self._targets = {}  # targetId -> Page
        self._sessions = {}  # sessionId -> Page
        self._persistent = None
        self._temp_dir = None
        self._closed = False
        self._conn = _Connection(ws_url, self._event)
        playwright._browsers.append(self)
        version = self._call("Browser.getVersion")
        self.version = re.sub(r"^.*?/", "", version.get("product") or "")
        self._user_agent = version.get("userAgent") or ""
        if options.get("own_tabs_only"):
            return  # A borrowed browser must never auto-attach to existing tabs.
        self._call("Target.setDiscoverTargets", {"discover": True})
        self._call("Target.setAutoAttach", {"autoAttach": True, "waitForDebuggerOnStart": True,
                                            "flatten": True})

    @classmethod
    def _launch(cls, playwright, executable, folder, options):
        process, ws_url = _start_process(executable, folder, options.get("headless", True) is not False,
                                         options.get("args"), bool(options.get("ignore_https_errors")),
                                         options.get("locale"))
        return cls(playwright, ws_url, process, options)

    def _call(self, method, params=None, session=None, timeout=60.0):
        # The scraper's thread runs page events while it waits (a binding the page awaits needs
        # that); the driver's own threads only wait.
        internal = threading.current_thread().name.startswith("noveldb-cdp")
        waiter = None if internal else self._playwright._waiter
        return self._conn.call(method, params, session, waiter, timeout)

    def _default_context(self, options):
        context = BrowserContext(self, None, options)
        self._contexts[None] = context
        # Pages already open (the first tab) are attached on their own; wait for them briefly.
        end = time.monotonic() + 3
        while time.monotonic() < end and not context.pages:
            targets = self._call("Target.getTargets").get("targetInfos") or []
            if not any(t.get("type") == "page" for t in targets):
                break
            self._playwright._pump(0.05)
        return context

    @property
    def contexts(self):
        return [c for c in self._contexts.values() if not c._closed]

    def new_context(self, **options):
        created = self._call("Target.createBrowserContext", {"disposeOnDetach": True})
        context = BrowserContext(self, created["browserContextId"], {**self._options, **options})
        self._contexts[created["browserContextId"]] = context
        return context

    def new_page(self, **options):
        context = self.new_context(**options)
        page = context.new_page()
        page._owned_context = context
        return page

    def is_connected(self):
        return not self._conn.closed

    def close(self, **_kwargs):
        if self._closed:
            return
        self._closed = True
        if self._process is not None:
            try:
                self._conn.call("Browser.close", timeout=5)
            except Exception:
                pass
            try:
                self._process.wait(timeout=8)
            except Exception:
                try:
                    self._process.kill()
                except Exception:
                    pass
        self._conn.close()
        self._closed_everything()
        if self._temp_dir:
            shutil.rmtree(self._temp_dir, ignore_errors=True)
        if self in self._playwright._browsers:
            self._playwright._browsers.remove(self)

    def _closed_everything(self):
        for page in list(self._targets.values()):
            page._gone()
        for context in list(self._contexts.values()):
            context._gone()

    # -- protocol events (reader thread) ----------------------------------------------------------
    def _event(self, message):
        method = message.get("method")
        params = message.get("params") or {}
        session = message.get("sessionId")
        if method == "__closed__":
            self._closed = True
            self._closed_everything()
            return
        if method == "Target.attachedToTarget":
            if self._options.get("own_tabs_only"):
                return  # The caller attaches each newly created target explicitly.
            threading.Thread(target=self._attached, args=(params, session), name="noveldb-cdp-attach",
                             daemon=True).start()
            return
        if method in ("Target.detachedFromTarget", "Target.targetDestroyed"):
            page = self._sessions.get(params.get("sessionId")) if method == "Target.detachedFromTarget" \
                else self._targets.get(params.get("targetId"))
            if page is not None:
                page._gone()
            return
        if method == "Target.targetInfoChanged":
            info = params.get("targetInfo") or {}
            page = self._targets.get(info.get("targetId"))
            if page is not None and info.get("url"):
                page._url = info["url"]
            return
        if session:
            page = self._sessions.get(session)
            if page is not None:
                page._event(method, params)

    def _attached(self, params, parent_session):
        info = params.get("targetInfo") or {}
        session = params.get("sessionId")
        if info.get("type") != "page":
            try:
                self._conn.post("Runtime.runIfWaitingForDebugger", None, session)
                if not parent_session:
                    self._conn.post("Target.detachFromTarget", {"sessionId": session})
            except Exception:
                pass
            return
        context = self._contexts.get(info.get("browserContextId")) or self._contexts.get(None)
        if context is None:
            # The default context is made right after the connection: give it a moment.
            for _ in range(100):
                context = self._contexts.get(info.get("browserContextId")) or self._contexts.get(None)
                if context is not None:
                    break
                time.sleep(0.02)
        if context is None or context._closed:
            try:
                self._conn.post("Runtime.runIfWaitingForDebugger", None, session)
            except Exception:
                pass
            return
        page = Page(context, info["targetId"], session, info.get("url") or "")
        self._targets[info["targetId"]] = page
        self._sessions[session] = page
        try:
            page._setup()
        except Exception:
            pass
        finally:
            try:
                self._conn.post("Runtime.runIfWaitingForDebugger", None, session)
            except Exception:
                pass
        page._ready.set()
        context._pages.append(page)
        opener = self._targets.get(info.get("openerId"))
        if opener is not None:
            opener._emit("popup", page)
        context._emit("page", page)


class BrowserContext:
    """A profile: the browser's own (persistent) or one made with `new_context`."""

    def __init__(self, browser, context_id, options):
        self._browser = browser
        self._playwright = browser._playwright
        self._id = context_id
        self._options = options
        self._pages = []
        self._scripts = []
        self._bindings = {}
        self._listeners = {}
        self._headers = {str(k): str(v) for k, v in (options.get("extra_http_headers") or {}).items()}
        self._closed = False
        self._timeout = DEFAULT_TIMEOUT_MS
        agent = options.get("user_agent") or ""
        if not agent:
            agent = browser._user_agent.replace("HeadlessChrome/", "Chrome/")
        self.user_agent = agent
        self._override_agent = agent != browser._user_agent
        self.ignore_https_errors = bool(options.get("ignore_https_errors"))
        self._viewport = options.get("viewport")
        self.request = _shared().APIRequestContext(self)

    def _call(self, method, params=None, session=None, timeout=60.0):
        return self._browser._call(method, params, session, timeout)

    def _extra_headers(self):
        return dict(self._headers)

    @property
    def pages(self):
        return [page for page in self._pages if not page._closed]

    @property
    def browser(self):
        return self._browser

    def new_page(self):
        if self._closed:
            raise Error("Target page, context or browser has been closed")
        params = {"url": "about:blank"}
        if self._id:
            params["browserContextId"] = self._id
        target = self._call("Target.createTarget", params)["targetId"]
        self._playwright._wait(lambda: target in self._browser._targets and
                               self._browser._targets[target]._ready.is_set(), 30_000, "opening a page")
        return self._browser._targets[target]

    def new_cdp_session(self, page):
        return CDPSession(page)

    def set_default_timeout(self, timeout):
        self._timeout = timeout

    set_default_navigation_timeout = set_default_timeout

    def set_extra_http_headers(self, headers):
        self._headers.update({str(k): str(v) for k, v in dict(headers).items()})
        for page in self.pages:
            page._apply_headers()

    def add_init_script(self, script=None, path=None):
        source = _shared()._script_text(script, path)
        self._scripts.append(source)
        for page in self.pages:
            page._add_script(source)

    def expose_binding(self, name, callback, handle=None):
        self._bindings[name] = (callback, True)
        for page in self.pages:
            page._install_binding(name)

    def expose_function(self, name, callback):
        self._bindings[name] = (callback, False)
        for page in self.pages:
            page._install_binding(name)

    # cookies
    def _context_params(self):
        return {"browserContextId": self._id} if self._id else {}

    def cookies(self, urls=None):
        found = self._call("Storage.getCookies", self._context_params()).get("cookies") or []
        cookies = []
        for c in found:
            cookies.append({"name": c.get("name", ""), "value": c.get("value", ""),
                            "domain": c.get("domain", ""), "path": c.get("path") or "/",
                            "expires": -1.0 if c.get("session") else float(c.get("expires") or -1),
                            "httpOnly": bool(c.get("httpOnly")), "secure": bool(c.get("secure")),
                            "sameSite": c.get("sameSite") or "Lax"})
        if urls:
            urls = [urls] if isinstance(urls, str) else list(urls)
            matches = _shared()._cookie_matches
            cookies = [c for c in cookies if any(matches(c, url) for url in urls)]
        return cookies

    def add_cookies(self, cookies):
        sent = []
        for item in cookies:
            if not item.get("name"):
                continue
            cookie = {"name": str(item["name"]), "value": str(item.get("value") or "")}
            if item.get("url"):
                cookie["url"] = item["url"]
            if item.get("domain"):
                cookie["domain"] = item["domain"]
            if item.get("domain") or not item.get("url"):
                cookie["path"] = item.get("path") or "/"
            expires = item.get("expires")
            if expires not in (None, -1) and float(expires) > 0:
                cookie["expires"] = float(expires)
            cookie["secure"] = bool(item.get("secure"))
            cookie["httpOnly"] = bool(item.get("httpOnly"))
            if item.get("sameSite") in ("Strict", "Lax", "None"):
                cookie["sameSite"] = item["sameSite"]
            sent.append(cookie)
        if sent:
            self._call("Storage.setCookies", {"cookies": sent, **self._context_params()})

    def clear_cookies(self, **_filters):
        self._call("Storage.clearCookies", self._context_params())

    def storage_state(self, path=None, **_kwargs):
        origins = []
        for page in self.pages:
            try:
                entry = page.evaluate(
                    "() => ({origin: location.origin, localStorage: Object.keys(localStorage)"
                    ".map((name) => ({name, value: localStorage.getItem(name)}))})")
            except Exception:
                continue
            if entry and entry.get("origin", "null") != "null" and \
                    all(o["origin"] != entry["origin"] for o in origins):
                origins.append(entry)
        state = {"cookies": self.cookies(), "origins": origins}
        if path:
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(state, handle)
        return state

    # events
    def on(self, event, callback):
        self._listeners.setdefault(event, []).append(callback)

    def once(self, event, callback):
        def wrapper(*args):
            self.remove_listener(event, wrapper)
            callback(*args)

        self.on(event, wrapper)

    def remove_listener(self, event, callback):
        try:
            self._listeners.get(event, []).remove(callback)
        except ValueError:
            pass

    def _emit(self, event, *args):
        for callback in list(self._listeners.get(event, [])):
            self._playwright._post(lambda callback=callback: callback(*args))

    def wait_for_event(self, event, predicate=None, timeout=None):
        limit = self._timeout if timeout is None else timeout
        if event == "close":
            self._playwright._wait(lambda: self._closed, limit, 'waiting for event "close"')
            return self
        if event == "page":
            known = set(id(p) for p in self._pages)
            self._playwright._wait(lambda: any(id(p) not in known and (predicate is None or predicate(p))
                                               for p in self._pages), limit, 'waiting for event "page"')
            return [p for p in self._pages if id(p) not in known][-1]
        raise TimeoutError(f"Timeout {limit}ms exceeded while waiting for event \"{event}\".")

    def expect_page(self, predicate=None, timeout=None):
        return _Expect(lambda: self.wait_for_event("page", predicate, timeout))

    def route(self, *args, **kwargs):
        raise Error("Rerouting requests needs the Full app's browser.")

    def unroute(self, *args, **kwargs):
        pass

    def grant_permissions(self, *args, **kwargs):
        pass

    def close(self, **_kwargs):
        if self._closed:
            return
        if self._browser._persistent is self or self._id is None:
            self._browser.close()
            return
        for page in list(self._pages):
            page.close()
        try:
            self._call("Target.disposeBrowserContext", {"browserContextId": self._id}, timeout=10)
        except Exception:
            pass
        self._gone()

    def _gone(self):
        if self._closed:
            return
        self._closed = True
        for page in list(self._pages):
            page._gone()
        self._emit("close", self)


class ConsoleMessage:
    def __init__(self, kind, text, location):
        self.type = {"warning": "warning", "error": "error", "assert": "error"}.get(kind, kind or "log")
        self.text = text
        self.location = location
        self.args = []

    def __repr__(self):
        return f"<ConsoleMessage {self.type}: {self.text[:80]!r}>"


def _console_text(arg) -> str:
    if "value" in arg:
        value = arg["value"]
        return value if isinstance(value, str) else json.dumps(value)
    if "unserializableValue" in arg:
        return str(arg["unserializableValue"])
    if arg.get("type") == "undefined":
        return "undefined"
    if arg.get("type") == "object" and not arg.get("subtype") and arg.get("className") == "Object":
        return "{}"
    return str(arg.get("description") or arg.get("type") or "")


class Request:
    def __init__(self, url, method, resource_type, headers, post_data=None):
        self.url = url
        self.method = method
        self.resource_type = resource_type
        self.headers = headers
        self.post_data = post_data

    def all_headers(self):
        return dict(self.headers)


class Response:
    """A network response (`page.on('response')`, `expect_response`, a navigation's result)."""

    def __init__(self, page, request_id, data, resource_type="", request=None):
        self._page = page
        self._request_id = request_id
        self.url = data.get("url", "")
        self.status = int(data.get("status") or 0)
        self.status_text = data.get("statusText") or ""
        self.headers = {str(k).lower(): str(v) for k, v in (data.get("headers") or {}).items()}
        self.ok = 200 <= self.status < 300 or self.status == 0
        self.request = request or Request(self.url, "GET", resource_type.lower(), {})
        self.frame = page.main_frame if page else None
        self._body = None

    def all_headers(self):
        return dict(self.headers)

    def header_value(self, name):
        return self.headers.get(name.lower())

    def finished(self):
        return None

    def body(self):
        if self._body is not None:
            return self._body
        page = self._page
        page._playwright._wait(lambda: self._request_id in page._finished or page._closed, 30_000,
                               f"waiting for the body of {self.url}")
        result = page._call("Network.getResponseBody", {"requestId": self._request_id})
        data = result.get("body") or ""
        if result.get("base64Encoded"):
            import base64

            self._body = base64.b64decode(data)
        else:
            self._body = data.encode("utf-8")
        return self._body

    def text(self):
        body = self.body()
        match = re.search(r"charset=([\w-]+)", self.headers.get("content-type", ""), re.I)
        try:
            return body.decode(match.group(1) if match else "utf-8", errors="replace")
        except LookupError:
            return body.decode("utf-8", errors="replace")

    def json(self):
        return json.loads(self.text())


class _Expect:
    """`with page.expect_response(...) as info:` ... `info.value`."""

    def __init__(self, wait):
        self._wait = wait
        self._value = None
        self._done = False

    def __enter__(self):
        return self

    def __exit__(self, kind, *_rest):
        if kind is None:
            self._value = self._wait()
            self._done = True
        return False

    @property
    def value(self):
        if not self._done:
            self._value = self._wait()
            self._done = True
        return self._value


def _url_matches(pattern, url) -> bool:
    if pattern is None:
        return True
    if callable(pattern):
        return bool(pattern(url))
    if hasattr(pattern, "search"):
        return bool(pattern.search(url))
    pattern = str(pattern)
    if "*" in pattern:
        return fnmatch.fnmatchcase(url, pattern.replace("**", "*"))
    return url == pattern


# In every document before its own scripts: bindings reach Python through the protocol's binding
# (`__ndbBind`), and results come back through `__ndbSettle`.
HELPER = r"""
(() => {
  if (window.__ndbInvoke || typeof window.__ndbBind !== 'function') return;
  const send = window.__ndbBind;
  const calls = {};
  let seq = 0;
  const hide = (name, value) => Object.defineProperty(window, name, {value, configurable: true});
  hide('__ndbInvoke', (name, args) => new Promise((resolve, reject) => {
    const id = ++seq;
    calls[id] = {resolve, reject};
    send(JSON.stringify({id, name, args}));
  }));
  hide('__ndbSettle', (id, ok, text) => {
    const call = calls[id];
    if (!call) return;
    delete calls[id];
    if (ok) call.resolve(text === null ? undefined : JSON.parse(text));
    else call.reject(new Error(text));
  });
})();
"""


class Page:
    """A tab, driven through its protocol session."""

    def __init__(self, context, target_id, session, url):
        self.context = context
        self._browser = context._browser
        self._playwright = context._playwright
        self._target = target_id
        self._session = session
        self._url = url or "about:blank"
        self._closed = False
        self._listeners = {}
        self._bindings = {}
        self._timeout = None
        self._ready = threading.Event()
        self._frame_id = target_id
        self._loader = None
        self._navigating = False
        self._lifecycle = {}  # loaderId -> set of lifecycle event names
        self._documents = {}  # loaderId -> Response of the document
        self._requests = {}  # requestId -> Request
        self._finished = set()
        self._contexts = set()
        self._owned_context = None
        self._cdp_listeners = {}
        self.mouse = Mouse(self)
        self.keyboard = Keyboard(self)
        self.main_frame = _shared().Frame(self)

    # -- protocol ---------------------------------------------------------------------------------
    def _call(self, method, params=None, timeout=60.0):
        if self._closed:
            raise Error("Target page, context or browser has been closed")
        return self._browser._call(method, params, self._session, timeout)

    def _post(self, method, params=None):
        try:
            self._browser._conn.post(method, params, self._session)
        except Exception:
            pass

    def _setup(self):
        """Runs on the attach thread, before the page's first script (it waits for the debugger)."""
        conn = self._browser._conn

        def call(method, params=None):
            return conn.call(method, params, self._session, None, 30)

        call("Page.enable")
        call("Page.setLifecycleEventsEnabled", {"enabled": True})
        tree = call("Page.getFrameTree").get("frameTree", {}).get("frame", {})
        self._frame_id = tree.get("id") or self._target
        self._loader = tree.get("loaderId")
        self._url = tree.get("url") or self._url
        call("Runtime.enable")
        call("Network.enable", {"maxPostDataSize": 65536})
        call("Runtime.addBinding", {"name": "__ndbBind"})
        call("Page.addScriptToEvaluateOnNewDocument", {"source": HELPER, "runImmediately": True})
        if self.context._override_agent:
            call("Network.setUserAgentOverride", {"userAgent": self.context.user_agent})
        if self.context._headers:
            call("Network.setExtraHTTPHeaders", {"headers": self.context._headers})
        if self.context._viewport:
            size = self.context._viewport
            call("Emulation.setDeviceMetricsOverride", {"width": int(size["width"]), "height": int(size["height"]),
                                                       "deviceScaleFactor": 0, "mobile": False})
        for source in list(self.context._scripts):
            call("Page.addScriptToEvaluateOnNewDocument", {"source": source, "runImmediately": True})
        for name in list(self.context._bindings):
            call("Page.addScriptToEvaluateOnNewDocument", {"source": _binding_script(name), "runImmediately": True})

    def _apply_headers(self):
        try:
            self._call("Network.setExtraHTTPHeaders", {"headers": {**self.context._headers}})
        except Exception:
            pass

    def _add_script(self, source):
        self._call("Page.addScriptToEvaluateOnNewDocument", {"source": source, "runImmediately": True})

    def _install_binding(self, name):
        script = _binding_script(name)
        self._add_script(script)
        try:
            self._call("Runtime.evaluate", {"expression": HELPER + "\n" + script})
        except Exception:
            pass

    # -- protocol events (reader thread) ----------------------------------------------------------
    def _event(self, method, params):
        if method == "Page.lifecycleEvent":
            if params.get("frameId") == self._frame_id:
                loader = params.get("loaderId")
                if params.get("name") == "init":
                    self._lifecycle[loader] = set()
                    self._loader = loader
                self._lifecycle.setdefault(loader, set()).add(params.get("name"))
        elif method == "Page.frameNavigated":
            frame = params.get("frame") or {}
            if not frame.get("parentId"):
                self._frame_id = frame.get("id") or self._frame_id
                self._loader = frame.get("loaderId") or self._loader
                self._url = frame.get("url", self._url) + (frame.get("urlFragment") or "")
        elif method == "Page.frameStartedNavigating" or method == "Page.frameStartedLoading":
            if params.get("frameId") == self._frame_id:
                self._navigating = True
        elif method == "Page.frameStoppedLoading":
            if params.get("frameId") == self._frame_id:
                self._navigating = False
                if self._loader:
                    self._lifecycle.setdefault(self._loader, set()).update(("DOMContentLoaded", "load"))
        elif method == "Page.navigatedWithinDocument":
            if params.get("frameId") == self._frame_id:
                self._url = params.get("url") or self._url
        elif method == "Page.domContentEventFired":
            if self._loader:
                self._lifecycle.setdefault(self._loader, set()).add("DOMContentLoaded")
        elif method == "Page.loadEventFired":
            if self._loader:
                self._lifecycle.setdefault(self._loader, set()).update(("DOMContentLoaded", "load"))
        elif method == "Page.javascriptDialogOpening":
            self._post("Page.handleJavaScriptDialog", {"accept": False})
        elif method == "Network.requestWillBeSent":
            request = params.get("request") or {}
            self._requests[params.get("requestId")] = Request(
                request.get("url", ""), request.get("method", "GET"), (params.get("type") or "").lower(),
                {str(k).lower(): str(v) for k, v in (request.get("headers") or {}).items()},
                request.get("postData"))
        elif method == "Network.responseReceived":
            request_id = params.get("requestId")
            response = Response(self, request_id, params.get("response") or {}, params.get("type") or "",
                                self._requests.get(request_id))
            if params.get("type") == "Document" and params.get("frameId") == self._frame_id:
                self._documents[params.get("loaderId")] = response
            if self._listeners.get("response"):
                self._emit("response", response)
        elif method in ("Network.loadingFinished", "Network.loadingFailed"):
            self._finished.add(params.get("requestId"))
            self._requests.pop(params.get("requestId"), None)
        elif method == "Runtime.consoleAPICalled":
            if self._listeners.get("console"):
                frames = ((params.get("stackTrace") or {}).get("callFrames") or [{}])
                top = frames[0] if frames else {}
                message = ConsoleMessage(params.get("type"), " ".join(_console_text(a) for a in params.get("args") or []),
                                         {"url": top.get("url", ""), "lineNumber": top.get("lineNumber", 0),
                                          "columnNumber": top.get("columnNumber", 0)})
                self._emit("console", message)
        elif method == "Runtime.bindingCalled":
            if params.get("name") == "__ndbBind":
                self._playwright._post(lambda: self._run_binding(params.get("payload") or "{}",
                                                                 params.get("executionContextId")))
        elif method == "Runtime.executionContextCreated":
            self._contexts.add((params.get("context") or {}).get("id"))
        elif method == "Runtime.executionContextDestroyed":
            self._contexts.discard(params.get("executionContextId"))
        elif method == "Inspector.detached" or method == "Target.detachedFromTarget":
            self._gone()
        for callback in list(self._cdp_listeners.get(method, [])):
            self._playwright._post(lambda callback=callback: callback(params))

    # the scraper's thread
    def _run_binding(self, payload, context_id):
        request = json.loads(payload)
        name = request.get("name")
        args = request.get("args") or []
        found = self._bindings.get(name) or self.context._bindings.get(name)
        ok, result = True, None
        if found is None:
            ok, result = False, f"{name} is not exposed"
        else:
            callback, with_source = found
            try:
                value = callback({"context": self.context, "page": self, "frame": self.main_frame}, *args) \
                    if with_source else callback(*args)
                result = None if value is None else json.dumps(value, default=str)
            except Exception as exc:
                ok, result = False, str(exc) or exc.__class__.__name__
        if self._closed:
            return
        script = f"window.__ndbSettle && window.__ndbSettle({int(request.get('id') or 0)}, " \
                 f"{'true' if ok else 'false'}, {json.dumps(result)})"
        params = {"expression": script}
        if context_id:
            params["contextId"] = context_id
        self._post("Runtime.evaluate", params)

    def _gone(self):
        if self._closed:
            return
        self._closed = True
        self._ready.set()
        self._emit("close", self)
        if self._owned_context is not None:
            try:
                self._owned_context.close()
            except Exception:
                pass

    def _emit(self, event, *args):
        for callback in list(self._listeners.get(event, [])):
            self._playwright._post(lambda callback=callback: callback(*args))

    # -- running scripts ----------------------------------------------------------------------
    def _runtime(self, expression, timeout_ms=None):
        result = self._call("Runtime.evaluate", {"expression": expression, "awaitPromise": True,
                                                 "returnByValue": True, "userGesture": True,
                                                 "allowUnsafeEvalBlockedByCSP": True},
                            timeout=(timeout_ms or 300_000) / 1000)
        if result.get("exceptionDetails"):
            details = result["exceptionDetails"]
            exception = details.get("exception") or {}
            text = exception.get("description") or details.get("text") or "Evaluation failed"
            error = Error(text.splitlines()[0])
            error.syntax = exception.get("className") == "SyntaxError"
            raise error
        value = result.get("result") or {}
        if "unserializableValue" in value:
            text = value["unserializableValue"]
            try:
                return float(text)
            except ValueError:
                return None
        return value.get("value")

    def _evaluate(self, expression, arg=None, element_steps=None):
        expression = str(expression).strip()
        literal = json.dumps(arg, default=str)
        if element_steps is not None:
            script = ("(async () => {\n" + _shared().FIND + "\nconst __ndbEl = __ndbFind(" +
                      json.dumps(element_steps) + ")[0];\n"
                      "if (!__ndbEl) throw new Error('No element matches the locator');\n"
                      "const __ndbF = (\n" + expression + "\n);\n"
                      "return await __ndbF(__ndbEl, " + literal + ");\n})()")
            return self._runtime(script)
        script = ("(async () => { const __ndbV = (\n" + expression + "\n);\n"
                  "return typeof __ndbV === 'function' ? await __ndbV(" + literal + ") : await __ndbV; })()")
        try:
            return self._runtime(script)
        except Error as error:
            if not getattr(error, "syntax", False):
                raise
        return self._runtime(expression)  # statements: run as a script, its completion value

    def evaluate(self, expression, arg=None):
        return self._evaluate(expression, arg)

    def evaluate_handle(self, expression, arg=None):
        return self._evaluate(expression, arg)

    def add_init_script(self, script=None, path=None):
        self._add_script(_shared()._script_text(script, path))

    def add_script_tag(self, content=None, url=None, path=None, **_kwargs):
        if content or path:
            self._runtime(_shared()._script_text(content, path))
        elif url:
            self.evaluate("(src) => new Promise((ok, fail) => { const s = document.createElement('script');"
                          " s.src = src; s.onload = ok; s.onerror = fail; document.head.appendChild(s); })", url)

    def expose_binding(self, name, callback, handle=None):
        self._bindings[name] = (callback, True)
        self._install_binding(name)

    def expose_function(self, name, callback):
        self._bindings[name] = (callback, False)
        self._install_binding(name)

    # -- navigation ---------------------------------------------------------------------------
    def _timeout_for(self, timeout):
        if timeout is not None:
            return timeout
        return self._timeout if self._timeout is not None else self.context._timeout

    _EVENTS = {"load": "load", "domcontentloaded": "DOMContentLoaded", "networkidle": "networkIdle",
               "commit": "commit"}

    def _wait_loader(self, loader, wait_until, timeout, what):
        name = self._EVENTS.get(wait_until or "load", "load")
        if name == "commit":
            return
        names = {"DOMContentLoaded": ("DOMContentLoaded", "load"), "load": ("load",),
                 "networkIdle": ("networkIdle",)}[name]
        self._playwright._wait(lambda: self._closed or any(n in self._lifecycle.get(loader, ()) for n in names),
                               self._timeout_for(timeout), what)
        if self._closed:
            raise Error("Target page, context or browser has been closed")

    def _response_for(self, loader):
        response = self._documents.get(loader)
        if response is None:
            response = Response(self, "", {"url": self._url, "status": 200})
        return response

    def goto(self, url, wait_until="load", timeout=None, referer=None):
        params = {"url": url}
        if referer:
            params["referrer"] = referer
        result = self._call("Page.navigate", params, timeout=self._timeout_for(timeout) / 1000 or 60)
        if result.get("errorText"):
            raise Error(f"{result['errorText']} at {url}")
        loader = result.get("loaderId")
        if not loader:
            return None  # same-document navigation
        self._wait_loader(loader, wait_until, timeout, f'navigating to "{url}", waiting until "{wait_until}"')
        return self._response_for(loader)

    def _wait_new_loader(self, old, wait_until, timeout, what):
        self._playwright._wait(lambda: self._closed or (self._loader and self._loader != old),
                               self._timeout_for(timeout), what)
        loader = self._loader
        self._wait_loader(loader, wait_until, timeout, what)
        return self._response_for(loader)

    def reload(self, wait_until="load", timeout=None):
        old = self._loader
        self._call("Page.reload", {"ignoreCache": False})
        return self._wait_new_loader(old, wait_until, timeout, "reloading")

    def go_back(self, wait_until="load", timeout=None):
        history = self._call("Page.getNavigationHistory")
        index = history.get("currentIndex", 0)
        if index <= 0:
            return None
        old = self._loader
        self._call("Page.navigateToHistoryEntry", {"entryId": history["entries"][index - 1]["id"]})
        try:
            return self._wait_new_loader(old, wait_until, timeout, "going back")
        except TimeoutError:
            return None

    def set_content(self, html, wait_until="load", timeout=None):
        self._call("Page.setDocumentContent", {"frameId": self._frame_id, "html": html})

    def wait_for_load_state(self, state="load", timeout=None):
        if self._loader is None or self._url in ("", "about:blank") and self._navigating:
            # A popup attaches before its first document: wait for it to start.
            self._playwright._wait(lambda: self._closed or (self._loader and self._url not in ("", "about:blank")),
                                   self._timeout_for(timeout), f'waiting for load state "{state}"')
        self._wait_loader(self._loader, state, timeout, f'waiting for load state "{state}"')

    def wait_for_url(self, url, timeout=None, wait_until="load"):
        def matches():
            current = self.url
            if callable(url):
                return url(current)
            if hasattr(url, "search"):
                return bool(url.search(current))
            pattern = re.escape(str(url)).replace(r"\*\*", ".*").replace(r"\*", "[^/]*")
            return bool(re.fullmatch(pattern, current))

        self._playwright._wait(matches, self._timeout_for(timeout), f'waiting for URL "{url}"')
        self.wait_for_load_state(wait_until, timeout)

    def wait_for_timeout(self, timeout):
        self._playwright._pump((timeout or 0) / 1000)

    def wait_for_function(self, expression, arg=None, timeout=None, polling=None):
        interval = polling / 1000 if isinstance(polling, (int, float)) else 0.1
        limit = self._timeout_for(timeout)
        end = time.monotonic() + limit / 1000 if limit else None
        while True:
            try:
                value = self._evaluate(expression, arg)
            except Error as error:
                if "context was destroyed" not in str(error):
                    raise
                value = None
            if value:
                return value
            if end is not None and time.monotonic() > end:
                raise TimeoutError(f"Timeout {limit}ms exceeded while waiting for function.")
            self._playwright._pump(interval)

    def wait_for_selector(self, selector, state="visible", timeout=None, strict=None):
        locator = self.locator(selector).first
        locator.wait_for(state=state, timeout=timeout)
        return locator if state in ("attached", "visible") else None

    def wait_for_event(self, event, predicate=None, timeout=None):
        limit = self._timeout_for(timeout)
        if event == "close":
            self._playwright._wait(lambda: self._closed, limit, 'waiting for event "close"')
            return self
        if event == "response":
            return self.expect_response(predicate, timeout=timeout).value
        if event == "popup":
            box = []
            self.once("popup", box.append)
            self._playwright._wait(lambda: bool(box), limit, 'waiting for event "popup"')
            return box[0]
        raise TimeoutError(f"Timeout {limit}ms exceeded while waiting for event \"{event}\".")

    def expect_response(self, url_or_predicate=None, timeout=None):
        box = []

        def listener(response):
            if box:
                return
            try:
                hit = url_or_predicate(response) if callable(url_or_predicate) else \
                    _url_matches(url_or_predicate, response.url)
            except Exception:
                hit = False
            if hit:
                box.append(response)

        self.on("response", listener)

        def wait():
            try:
                self._playwright._wait(lambda: bool(box) or self._closed, self._timeout_for(timeout),
                                       f"waiting for response {url_or_predicate!r}")
            finally:
                self.remove_listener("response", listener)
            if not box:
                raise Error("Target page, context or browser has been closed")
            return box[0]

        return _Expect(wait)

    def expect_popup(self, predicate=None, timeout=None):
        return _Expect(lambda: self.wait_for_event("popup", predicate, timeout))

    def expect_navigation(self, url=None, wait_until="load", timeout=None):
        old = self._loader

        def wait():
            return self._wait_new_loader(old, wait_until, timeout, "waiting for navigation")

        return _Expect(wait)

    def expect_request(self, *args, **kwargs):
        raise Error("Waiting for requests needs the Full app's browser.")

    def route(self, *args, **kwargs):
        raise Error("Rerouting requests needs the Full app's browser.")

    def unroute(self, *args, **kwargs):
        pass

    # -- page state ---------------------------------------------------------------------------
    @property
    def url(self):
        return "" if self._closed else self._url

    def title(self):
        return self._evaluate("document.title") or ""

    def content(self):
        return self._evaluate(
            "(() => { let s = ''; if (document.doctype) s = new XMLSerializer().serializeToString(document.doctype);"
            " return s + (document.documentElement ? document.documentElement.outerHTML : ''); })()") or ""

    @property
    def frames(self):
        return [self.main_frame]

    @property
    def request(self):
        return self.context.request

    @property
    def viewport_size(self):
        size = self._evaluate("({width: window.innerWidth, height: window.innerHeight})") or {}
        return {"width": int(size.get("width") or 0), "height": int(size.get("height") or 0)}

    def set_viewport_size(self, size):
        self._call("Emulation.setDeviceMetricsOverride", {"width": int(size["width"]), "height": int(size["height"]),
                                                          "deviceScaleFactor": 0, "mobile": False})

    def set_default_timeout(self, timeout):
        self._timeout = timeout

    set_default_navigation_timeout = set_default_timeout

    def set_extra_http_headers(self, headers):
        self.context.set_extra_http_headers(headers)

    def emulate_media(self, media=None, color_scheme=None, **_kwargs):
        features = [{"name": "prefers-color-scheme", "value": color_scheme}] if color_scheme else []
        self._call("Emulation.setEmulatedMedia", {"media": media or "", "features": features})

    def bring_to_front(self):
        self._call("Page.bringToFront")

    def is_closed(self):
        return self._closed

    def close(self, **_kwargs):
        if self._closed:
            return
        try:
            self._browser._call("Target.closeTarget", {"targetId": self._target}, timeout=10)
        except Exception:
            pass
        self._gone()

    def screenshot(self, path=None, full_page=False, clip=None, type=None, quality=None, **_kwargs):  # noqa: A002
        kind = type or ("jpeg" if str(path or "").lower().endswith((".jpg", ".jpeg")) else "png")
        params = {"format": kind}
        if quality is not None and kind == "jpeg":
            params["quality"] = int(quality)
        if clip:
            params["clip"] = {"x": clip["x"], "y": clip["y"], "width": clip["width"], "height": clip["height"],
                              "scale": 1}
        elif full_page:
            metrics = self._call("Page.getLayoutMetrics")
            size = metrics.get("cssContentSize") or metrics.get("contentSize") or {}
            params["clip"] = {"x": 0, "y": 0, "width": size.get("width", 1280), "height": size.get("height", 900),
                              "scale": 1}
            params["captureBeyondViewport"] = True
        import base64

        data = base64.b64decode(self._call("Page.captureScreenshot", params).get("data") or "")
        if path:
            with open(path, "wb") as handle:
                handle.write(data)
        return data

    # -- elements -----------------------------------------------------------------------------
    def locator(self, selector, has_text=None, has_not_text=None, **_kwargs):
        shared = _shared()
        return shared.Locator(self, shared._steps(selector)).filter(has_text=has_text, has_not_text=has_not_text)

    def get_by_role(self, role, name=None, exact=False, **_kwargs):
        return _shared().Locator(self, []).get_by_role(role, name=name, exact=exact)

    def get_by_text(self, text, exact=False):
        return _shared().Locator(self, [["text", text, exact]])

    def query_selector(self, selector):
        found = self.locator(selector)
        return found.first if found.count() else None

    def query_selector_all(self, selector):
        return self.locator(selector).all()

    def click(self, selector, **kwargs):
        self.locator(selector).first.click(**kwargs)

    def dblclick(self, selector, **kwargs):
        self.locator(selector).first.click(click_count=2, **kwargs)

    def fill(self, selector, value, **kwargs):
        self.locator(selector).first.fill(value, **kwargs)

    def type(self, selector, text, **kwargs):  # noqa: A003
        self.locator(selector).first.type(text, **kwargs)

    def press(self, selector, key, **kwargs):
        self.locator(selector).first.press(key, **kwargs)

    def inner_text(self, selector, **kwargs):
        return self.locator(selector).first.inner_text(**kwargs)

    def inner_html(self, selector, **kwargs):
        return self.locator(selector).first.inner_html(**kwargs)

    def text_content(self, selector, **kwargs):
        return self.locator(selector).first.text_content(**kwargs)

    def get_attribute(self, selector, name, **kwargs):
        return self.locator(selector).first.get_attribute(name, **kwargs)

    def is_visible(self, selector, **_kwargs):
        return self.locator(selector).first.is_visible()

    def eval_on_selector(self, selector, expression, arg=None):
        return self.locator(selector).first.evaluate(expression, arg)

    def eval_on_selector_all(self, selector, expression, arg=None):
        return self.locator(selector).evaluate_all(expression, arg)

    # -- events -------------------------------------------------------------------------------
    def on(self, event, callback):
        self._listeners.setdefault(event, []).append(callback)

    def once(self, event, callback):
        def wrapper(*args):
            self.remove_listener(event, wrapper)
            callback(*args)

        self.on(event, wrapper)

    def remove_listener(self, event, callback):
        try:
            self._listeners.get(event, []).remove(callback)
        except ValueError:
            pass


def _binding_script(name: str) -> str:
    return ("(() => { const n = " + json.dumps(name) + "; if (!window.__ndbInvoke) return; "
            "Object.defineProperty(window, n, {value: (...args) => window.__ndbInvoke(n, args), "
            "configurable: true, writable: true}); })();")


class CDPSession:
    """`context.new_cdp_session(page)`: raw protocol calls on the page's session."""

    def __init__(self, page):
        self._page = page

    def send(self, method, params=None):
        return self._page._call(method, params or {})

    def on(self, event, callback):
        self._page._cdp_listeners.setdefault(event, []).append(callback)

    def remove_listener(self, event, callback):
        try:
            self._page._cdp_listeners.get(event, []).remove(callback)
        except ValueError:
            pass

    def detach(self):
        pass


# -- input ------------------------------------------------------------------------------------

_KEYS = {
    "Enter": (13, "\r", "Enter"), "Tab": (9, "\t", "Tab"), "Escape": (27, "", "Escape"),
    "Backspace": (8, "", "Backspace"), "Delete": (46, "", "Delete"), "Space": (32, " ", "Space"),
    "ArrowDown": (40, "", "ArrowDown"), "ArrowUp": (38, "", "ArrowUp"), "ArrowLeft": (37, "", "ArrowLeft"),
    "ArrowRight": (39, "", "ArrowRight"), "Home": (36, "", "Home"), "End": (35, "", "End"),
    "PageDown": (34, "", "PageDown"), "PageUp": (33, "", "PageUp"),
}
_MODIFIER_BITS = {"Alt": 1, "Control": 2, "Meta": 4, "Shift": 8}


class Mouse:
    def __init__(self, page):
        self._page = page
        self._x = self._y = 0.0
        self._buttons = 0

    def _send(self, kind, button="none", click_count=0, **extra):
        self._page._call("Input.dispatchMouseEvent", {"type": kind, "x": self._x, "y": self._y,
                                                      "button": button, "buttons": self._buttons,
                                                      "clickCount": click_count, **extra})

    def move(self, x, y, steps=1):
        start_x, start_y = self._x, self._y
        for step in range(1, max(1, steps) + 1):
            self._x = start_x + (x - start_x) * step / max(1, steps)
            self._y = start_y + (y - start_y) * step / max(1, steps)
            self._send("mouseMoved")

    def down(self, button="left", click_count=1):
        self._buttons |= {"left": 1, "right": 2, "middle": 4}[button]
        self._send("mousePressed", button, click_count)

    def up(self, button="left", click_count=1):
        self._buttons &= ~{"left": 1, "right": 2, "middle": 4}[button]
        self._send("mouseReleased", button, click_count)

    def click(self, x, y, button="left", click_count=1, delay=0):
        self.move(x, y)
        for count in range(1, max(1, click_count) + 1):
            self.down(button, count)
            if delay:
                self._page._playwright._pump(delay / 1000)
            self.up(button, count)
        self._page._playwright._pump(0.02)

    def dblclick(self, x, y, **kwargs):
        self.click(x, y, click_count=2, **kwargs)

    def wheel(self, delta_x, delta_y):
        self._send("mouseWheel", deltaX=delta_x, deltaY=delta_y)
        self._page._playwright._pump(0.05)


class Keyboard:
    def __init__(self, page):
        self._page = page

    def _key(self, key_name, modifiers=0):
        if key_name in _KEYS:
            code, text, key = _KEYS[key_name]
        elif len(key_name) == 1:
            key, text = key_name, key_name
            code = ord(key_name.upper()) if key_name.isascii() and key_name.isalnum() else 0
        else:
            key, text, code = key_name, "", 0
        if modifiers & 2 or modifiers & 4:
            text = ""
        base = {"key": key, "windowsVirtualKeyCode": code, "nativeVirtualKeyCode": code, "modifiers": modifiers}
        self._page._call("Input.dispatchKeyEvent", {"type": "keyDown" if text else "rawKeyDown", "text": text,
                                                    "unmodifiedText": text, **base})
        self._page._call("Input.dispatchKeyEvent", {"type": "keyUp", **base})

    def press(self, key, delay=0):
        parts = key.split("+")
        modifiers = 0
        for part in parts[:-1]:
            modifiers |= _MODIFIER_BITS.get(part, 0)
        self._key(parts[-1], modifiers)
        self._page._playwright._pump(max(0.01, delay / 1000))

    def type(self, text, delay=0):  # noqa: A003
        for char in str(text):
            self._key(char)
            if delay:
                self._page._playwright._pump(delay / 1000)

    def insert_text(self, text):
        self._page._call("Input.insertText", {"text": str(text)})

    def down(self, key):
        self.press(key)

    def up(self, key):
        pass
