"""A Playwright-shaped hidden browser on QtWebEngine, for builds without Playwright (Lite).

The scraper drives its browser through Playwright's sync API. Lite builds have no Playwright, but
they have QtWebEngine (the Catalog's browser engine, Chromium too), so `sync_playwright()` falls
back to this module there: the same calls (launch a profile, open pages, goto, evaluate, bindings,
init scripts, cookies, locators, mouse and keyboard, an API request context) run on QtWebEngine.

Threads: Qt objects live on the GUI thread, so every Qt call is run there (`_gui`), while the
scraper waits on its own thread. As in Playwright, page events (bindings the page calls, console
messages, close) are delivered on the scraper's thread while it waits in one of these calls.

Not available here (they raise `Error`): watching or rerouting network responses
(`expect_response`, `route`) and connecting to a running Chrome (`connect_over_cdp`).
"""

from __future__ import annotations

import hashlib
import itertools
import json
import os
import queue
import re
import secrets
import threading
import time
from urllib.parse import urlsplit

from noveldb.core.external.browser_errors import Error, TimeoutError

DEFAULT_TIMEOUT_MS = 30_000
_TOKEN = "__ndb" + secrets.token_hex(6) + ":"
_ids = itertools.count(1)


def available() -> bool:
    """The app runs a QApplication with QtWebEngine: the fallback browser can start."""
    try:
        from PySide6.QtWidgets import QApplication
    except ImportError:
        return False
    from noveldb import features

    return isinstance(QApplication.instance(), QApplication) and features.has_webengine()


def sync_playwright() -> "Playwright":
    return Playwright()


# -- the GUI thread -----------------------------------------------------------------------------

_runner = None
_runner_lock = threading.Lock()


def _gui_thread():
    from PySide6.QtCore import QCoreApplication

    return QCoreApplication.instance().thread()


def _on_gui() -> bool:
    from PySide6.QtCore import QThread

    return QThread.currentThread() == _gui_thread()


def _get_runner():
    global _runner
    with _runner_lock:
        if _runner is None:
            from PySide6.QtCore import QObject, Qt, Signal, Slot

            class Runner(QObject):
                submit = Signal(object)

                def __init__(self):
                    super().__init__()
                    self.submit.connect(self.run, Qt.QueuedConnection)

                @Slot(object)
                def run(self, job):
                    job()

            runner = Runner()
            if not _on_gui():
                runner.moveToThread(_gui_thread())
            _runner = runner
    return _runner


def _gui(fn, *args, **kwargs):
    """`fn(*args, **kwargs)` run on the GUI thread; its result, or its error raised here."""
    if _on_gui():
        return fn(*args, **kwargs)
    box = {}
    done = threading.Event()

    def job():
        try:
            box["value"] = fn(*args, **kwargs)
        except BaseException as exc:  # noqa: BLE001 - handed back to the caller
            box["error"] = exc
        finally:
            done.set()

    _get_runner().submit.emit(job)
    while not done.wait(0.5):
        from PySide6.QtCore import QCoreApplication

        if QCoreApplication.instance() is None:
            raise Error("The app is closing.")
    if "error" in box:
        raise box["error"]
    return box.get("value")


def _qt_classes():
    """The Qt subclasses, made once (Qt is imported only when the fallback is used)."""
    global _QT
    if _QT is not None:
        return _QT
    from PySide6.QtCore import Qt
    from PySide6.QtWebEngineCore import QWebEnginePage, QWebEngineUrlRequestInterceptor
    from PySide6.QtWebEngineWidgets import QWebEngineView

    class QtPage(QWebEnginePage):
        def __init__(self, profile, owner):
            super().__init__(profile)
            self.owner = owner

        def javaScriptConsoleMessage(self, level, message, line, source):
            owner = self.owner
            if owner is not None:
                owner._console(level, message, line, source)

        def javaScriptAlert(self, origin, message):
            pass  # dialogs are dismissed, as in Playwright

        def javaScriptConfirm(self, origin, message):
            return False

        def createWindow(self, kind):
            owner = self.owner
            return owner._popup() if owner is not None else None

    class QtView(QWebEngineView):
        def __init__(self, owner):
            super().__init__()
            self.owner = owner

        def closeEvent(self, event):
            owner = self.owner
            super().closeEvent(event)
            if owner is not None:
                owner._closed_by_user()

    class Headers(QWebEngineUrlRequestInterceptor):
        def __init__(self):
            super().__init__()
            self.headers = {}

        def interceptRequest(self, info):
            for name, value in list(self.headers.items()):
                info.setHttpHeader(name.encode("latin-1"), str(value).encode("latin-1", "replace"))

    _QT = {"Page": QtPage, "View": QtView, "Headers": Headers, "Qt": Qt}
    return _QT


_QT = None


# -- scripts -----------------------------------------------------------------------------------

# In every document before its own scripts: the channel to Python (a console message carrying the
# process's token, through the console function as it was before the page could replace it),
# bindings, and the DOMContentLoaded signal.
HELPER = r"""
(() => {
  if (window.__ndbPost) return;
  const log = console.debug.bind(console);
  const post = (m) => log('__TOKEN__' + m);
  const calls = {};
  let seq = 0;
  const hide = (name, value) => Object.defineProperty(window, name, {value, configurable: true});
  hide('__ndbPost', post);
  hide('__ndbInvoke', (name, args) => new Promise((resolve, reject) => {
    const id = ++seq;
    calls[id] = {name, args: JSON.stringify(args), resolve, reject};
    post('call:' + id);
  }));
  hide('__ndbCall', (id) => calls[id] ? JSON.stringify({name: calls[id].name, args: calls[id].args}) : null);
  hide('__ndbSettle', (id, ok, text) => {
    const call = calls[id];
    if (!call) return;
    delete calls[id];
    if (ok) call.resolve(text === null ? undefined : JSON.parse(text));
    else call.reject(new Error(text));
  });
  const ready = () => post('dcl ' + location.href);
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', ready, {once: true});
  else ready();
})();
""".replace("__TOKEN__", _TOKEN)

# Finds a locator's elements: a list of steps from `_steps`.
FIND = r"""
const __ndbFind = (steps) => {
  const text = (e) => ((e.innerText !== undefined ? e.innerText : e.textContent) || '');
  const norm = (s) => String(s).toLowerCase().replace(/\s+/g, ' ').trim();
  const visible = (e) => {
    if (!e.getClientRects || !e.getClientRects().length) return false;
    const style = getComputedStyle(e);
    return style.visibility !== 'hidden' && style.display !== 'none';
  };
  const ROLES = {
    button: 'button, input[type=button], input[type=submit], input[type=reset], [role=button]',
    link: 'a[href], [role=link]',
    textbox: 'input:not([type]), input[type=text], input[type=email], input[type=password], input[type=search], input[type=tel], input[type=url], textarea, [role=textbox]',
    checkbox: 'input[type=checkbox], [role=checkbox]',
    heading: 'h1, h2, h3, h4, h5, h6, [role=heading]',
    img: 'img, [role=img]',
  };
  const label = (e) => norm(e.getAttribute('aria-label') || e.value || e.alt || e.title || text(e));
  let set = [document];
  for (const [kind, a, b, c] of steps) {
    const out = new Set();
    if (kind === 'css') {
      for (const root of set) for (const e of root.querySelectorAll(a)) out.add(e);
      set = [...out];
    } else if (kind === 'xpath') {
      for (const root of set) {
        const found = document.evaluate(a, root, null, XPathResult.ORDERED_NODE_SNAPSHOT_TYPE, null);
        for (let i = 0; i < found.snapshotLength; i++) {
          const node = found.snapshotItem(i);
          if (node.nodeType === 1) out.add(node);
        }
      }
      set = [...out];
    } else if (kind === 'text') {
      const needle = norm(a);
      const hit = (e) => b ? norm(text(e)) === needle : norm(text(e)).includes(needle);
      for (const root of set) for (const e of root.querySelectorAll('*')) {
        if (/^(SCRIPT|STYLE|HEAD|TITLE|NOSCRIPT)$/.test(e.tagName) || !hit(e)) continue;
        if (![...e.children].some(hit)) out.add(e);
      }
      set = [...out];
    } else if (kind === 'role') {
      const query = ROLES[a] || `[role="${a}"]`;
      for (const root of set) for (const e of root.querySelectorAll(query)) {
        if (b === null || b === undefined) out.add(e);
        else if (c ? label(e) === norm(b) : label(e).includes(norm(b))) out.add(e);
      }
      set = [...out];
    } else if (kind === 'hasText') {
      set = set.filter((e) => norm(text(e)).includes(norm(a)));
    } else if (kind === 'hasNotText') {
      set = set.filter((e) => !norm(text(e)).includes(norm(a)));
    } else if (kind === 'visible') {
      set = set.filter(visible);
    } else if (kind === 'nth') {
      const i = a < 0 ? set.length + a : a;
      set = set[i] ? [set[i]] : [];
    }
  }
  return set.filter((e) => e && e.nodeType === 1);
};
"""


def _wrap(expression: str, arg, element_steps=None) -> str:
    """JS that runs a Playwright `evaluate` expression and returns its result as text.

    'V<json>' a value, 'U' undefined, 'E<message>' an error, 'P' a promise (its result is kept in
    `window.__ndbResults[id]` once settled). A script that is not an expression (statements) fails
    to parse here, and is then run as a script (`_Page._evaluate`).
    """
    call = "__ndbV = __ndbV(__ndbArg);"
    if element_steps is not None:
        arg = {"steps": element_steps, "arg": arg}
        call = ("const __ndbEl = __ndbFind(__ndbArg.steps)[0];"
                "if (!__ndbEl) throw new Error('No element matches the locator');"
                "__ndbV = __ndbV(__ndbEl, __ndbArg.arg);")
    return (
        "(() => {\n" + (FIND if element_steps is not None else "") +
        "const __ndbArg = JSON.parse(" + json.dumps(json.dumps(arg, default=str)) + ");\n"
        "const __ndbSer = (v) => { try { const s = JSON.stringify(v, (k, x) => "
        "(typeof Node !== 'undefined' && x instanceof Node) ? {} : x); "
        "return s === undefined ? 'U' : 'V' + s; } catch (e) { return 'Vnull'; } };\n"
        "const __ndbErr = (e) => 'E' + ((e && (e.stack || e.message)) || String(e));\n"
        "let __ndbV;\n"
        "try {\n__ndbV = (\n" + expression + "\n);\n"
        "if (typeof __ndbV === 'function') { " + call + " }\n"
        "} catch (e) { return __ndbErr(e); }\n"
        "if (__ndbV && typeof __ndbV.then === 'function') {\n"
        "  const store = (window.__ndbResults = window.__ndbResults || {});\n"
        "  __ndbV.then((v) => { store[__ID__] = __ndbSer(v); }, (e) => { store[__ID__] = __ndbErr(e); });\n"
        "  return 'P';\n"
        "}\n"
        "return __ndbSer(__ndbV);\n"
        "})()"
    )


def _decode(text):
    if not isinstance(text, str) or not text:
        return False, None
    kind, body = text[0], text[1:]
    if kind == "V":
        return True, json.loads(body)
    if kind == "U":
        return True, None
    if kind == "E":
        raise Error(body.splitlines()[0] if body else "Evaluation failed")
    return False, None


def _plain(value):
    """A value QtWebEngine handed back from a script, with whole floats as ints (as Playwright)."""
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, list):
        return [_plain(item) for item in value]
    if isinstance(value, dict):
        return {key: _plain(item) for key, item in value.items()}
    return value


_EXTENSIONS = re.compile(r""":has-text\((["'])(.*?)\1\)|:visible\b""")


def _steps(selector: str) -> list:
    """A Playwright selector as locator steps (CSS, text=, xpath=, >>, :has-text(), :visible)."""
    steps = []
    for part in re.split(r"\s+>>\s+", selector.strip()):
        if part.startswith("text="):
            value = part[5:].strip()
            exact = len(value) > 1 and value[0] == value[-1] and value[0] in "\"'"
            steps.append(["text", value[1:-1] if exact else value, exact])
            continue
        if part.startswith("xpath=") or part.startswith("//") or part.startswith("(//"):
            steps.append(["xpath", part[6:] if part.startswith("xpath=") else part])
            continue
        if part.startswith("css="):
            part = part[4:]
        filters = []
        for match in _EXTENSIONS.finditer(part):
            filters.append(["hasText", match.group(2)] if match.group(0).startswith(":has-text") else ["visible"])
        css = _EXTENSIONS.sub("", part).strip() or "*"
        steps.append(["css", css])
        steps.extend(filters)
    return steps


# -- cookies -----------------------------------------------------------------------------------

def _cookie_dict(cookie) -> dict:
    from PySide6.QtNetwork import QNetworkCookie

    same = {QNetworkCookie.SameSite.None_: "None", QNetworkCookie.SameSite.Strict: "Strict"}
    expires = -1
    if not cookie.isSessionCookie():
        expires = cookie.expirationDate().toSecsSinceEpoch()
    return {
        "name": bytes(cookie.name()).decode("utf-8", "replace"),
        "value": bytes(cookie.value()).decode("utf-8", "replace"),
        "domain": cookie.domain(),
        "path": cookie.path() or "/",
        "expires": float(expires),
        "httpOnly": cookie.isHttpOnly(),
        "secure": cookie.isSecure(),
        "sameSite": same.get(cookie.sameSitePolicy(), "Lax"),
    }


def _cookie_key(cookie: dict) -> tuple:
    return cookie.get("name"), cookie.get("domain"), cookie.get("path") or "/"


def _cookie_matches(cookie: dict, url: str) -> bool:
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    domain = (cookie.get("domain") or "").lower()
    if domain.startswith("."):
        if host != domain[1:] and not host.endswith(domain):
            return False
    elif host != domain:
        return False
    if not (parts.path or "/").startswith(cookie.get("path") or "/"):
        return False
    if cookie.get("secure") and parts.scheme != "https":
        return False
    expires = cookie.get("expires") or -1
    return not (0 < expires < time.time())


# -- Playwright objects ------------------------------------------------------------------------

class Playwright:
    """`sync_playwright()`: start/stop and `chromium`."""

    def __init__(self):
        self.chromium = BrowserType(self)
        self._contexts = []
        self._jobs = queue.SimpleQueue()

    def start(self):
        _get_runner()
        return self

    def stop(self):
        for context in list(self._contexts):
            try:
                context.close()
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
            if _on_gui():
                from PySide6.QtCore import QCoreApplication, QEventLoop

                QCoreApplication.processEvents(QEventLoop.AllEvents, int(min(left, 0.02) * 1000) or 1)
                time.sleep(min(left, 0.002))
            else:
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
        """Wait (running page events) until `done()` is true; TimeoutError after `timeout_ms`."""
        end = None if not timeout_ms else time.monotonic() + timeout_ms / 1000
        while not done():
            if end is not None and time.monotonic() > end:
                raise TimeoutError(f"Timeout {int(timeout_ms)}ms exceeded{': ' + what if what else ''}.")
            self._pump(0.01)


class BrowserType:
    name = "chromium"

    def __init__(self, playwright):
        self._playwright = playwright

    def launch_persistent_context(self, user_data_dir, **options):
        folder = str(user_data_dir).rstrip("\\/") + "-qtwebengine" if user_data_dir else ""
        return BrowserContext(self._playwright, folder, options)

    def launch(self, **options):
        return Browser(self._playwright, options)

    def connect_over_cdp(self, *args, **kwargs):
        raise Error("Connecting to Chrome needs the Full build's browser.")


class Browser:
    def __init__(self, playwright, options):
        self._playwright = playwright
        self._options = options
        self.contexts = []

    @property
    def version(self) -> str:
        from PySide6.QtWebEngineCore import qWebEngineChromiumVersion

        return qWebEngineChromiumVersion()

    def new_context(self, **options):
        context = BrowserContext(self._playwright, "", {**self._options, **options})
        self.contexts.append(context)
        return context

    def new_page(self, **options):
        return self.new_context(**options).new_page()

    def close(self):
        for context in list(self.contexts):
            context.close()
        self.contexts.clear()

    def is_connected(self):
        return True


_profiles = {}  # folder -> (profile, cookies, interceptor), kept for the process (Qt needs them)


class BrowserContext:
    """A profile: persistent (a folder) or off the record."""

    def __init__(self, playwright, folder, options):
        self._playwright = playwright
        self._options = options
        self._pages = []
        self._scripts = []
        self._bindings = {}
        self._listeners = {}
        self._closed = False
        self._visible = options.get("headless") is False
        self._timeout = DEFAULT_TIMEOUT_MS
        self.user_agent = options.get("user_agent") or ""
        self.ignore_https_errors = bool(options.get("ignore_https_errors"))
        self.request = APIRequestContext(self)
        _gui(self._make_profile, folder)
        playwright._contexts.append(self)
        if options.get("extra_http_headers"):
            self.set_extra_http_headers(options["extra_http_headers"])
        # The cookie store reports the saved cookies one by one: let it finish.
        last, steady = -1, 0
        for _ in range(40):
            count = _gui(lambda: len(self._cookies))
            steady = steady + 1 if count == last else 0
            if steady >= 3:
                break
            last = count
            self._playwright._pump(0.05)

    # GUI thread
    def _make_profile(self, folder):
        from PySide6.QtWebEngineCore import QWebEngineProfile, QWebEngineScript

        held = _profiles.get(folder) if folder else None
        if held is None:
            if folder:
                os.makedirs(folder, exist_ok=True)
                name = "noveldb-" + hashlib.sha1(os.path.abspath(folder).encode("utf-8")).hexdigest()[:12]
                profile = QWebEngineProfile(name)
                profile.setPersistentStoragePath(folder)
                profile.setCachePath(os.path.join(folder, "cache"))
                profile.setPersistentCookiesPolicy(QWebEngineProfile.ForcePersistentCookies)
            else:
                profile = QWebEngineProfile()
            cookies = {}
            store = profile.cookieStore()
            store.cookieAdded.connect(lambda c: cookies.__setitem__(_cookie_key(_cookie_dict(c)), _cookie_dict(c)))
            store.cookieRemoved.connect(lambda c: cookies.pop(_cookie_key(_cookie_dict(c)), None))
            interceptor = _qt_classes()["Headers"]()
            profile.setUrlRequestInterceptor(interceptor)
            helper = QWebEngineScript()
            helper.setName("ndb-helper")
            helper.setSourceCode(HELPER)
            helper.setInjectionPoint(QWebEngineScript.DocumentCreation)
            helper.setWorldId(QWebEngineScript.MainWorld)
            helper.setRunsOnSubFrames(True)
            profile.scripts().insert(helper)
            store.loadAllCookies()
            held = (profile, cookies, interceptor)
            if folder:
                _profiles[folder] = held
        self._profile, self._cookies, self._interceptor = held
        self._folder = folder
        if self.user_agent:
            self._profile.setHttpUserAgent(self.user_agent)
        else:
            self.user_agent = self._profile.httpUserAgent()

    @property
    def pages(self):
        return [page for page in self._pages if not page._closed]

    @property
    def browser(self):
        return None

    def new_page(self):
        if self._closed:
            raise Error("Target page, context or browser has been closed")
        page = Page(self)
        self._pages.append(page)
        return page

    def set_default_timeout(self, timeout):
        self._timeout = timeout

    set_default_navigation_timeout = set_default_timeout

    def set_extra_http_headers(self, headers):
        _gui(lambda: self._interceptor.headers.update({str(k): str(v) for k, v in dict(headers).items()}))

    def _extra_headers(self):
        return _gui(lambda: dict(self._interceptor.headers))

    def add_init_script(self, script=None, path=None):
        source = _script_text(script, path)

        def add():
            from PySide6.QtWebEngineCore import QWebEngineScript

            item = QWebEngineScript()
            item.setName(f"ndb-init-{next(_ids)}")
            item.setSourceCode(source)
            item.setInjectionPoint(QWebEngineScript.DocumentCreation)
            item.setWorldId(QWebEngineScript.MainWorld)
            item.setRunsOnSubFrames(True)
            self._profile.scripts().insert(item)
            self._scripts.append(item)

        _gui(add)

    def expose_binding(self, name, callback, handle=None):
        self._bindings[name] = (callback, True)
        self.add_init_script(script=_binding_script(name))
        for page in self.pages:
            page._inject_binding(name)

    def expose_function(self, name, callback):
        self._bindings[name] = (callback, False)
        self.add_init_script(script=_binding_script(name))
        for page in self.pages:
            page._inject_binding(name)

    # cookies
    def cookies(self, urls=None):
        cookies = _gui(lambda: list(self._cookies.values()))
        if urls:
            urls = [urls] if isinstance(urls, str) else list(urls)
            cookies = [c for c in cookies if any(_cookie_matches(c, url) for url in urls)]
        return [dict(c) for c in cookies]

    def add_cookies(self, cookies):
        def add():
            from PySide6.QtCore import QDateTime, QUrl
            from PySide6.QtNetwork import QNetworkCookie

            store = self._profile.cookieStore()
            same = {"None": QNetworkCookie.SameSite.None_, "Strict": QNetworkCookie.SameSite.Strict,
                    "Lax": QNetworkCookie.SameSite.Lax}
            for item in cookies:
                name, value = str(item.get("name") or ""), str(item.get("value") or "")
                if not name:
                    continue
                domain, path = item.get("domain") or "", item.get("path") or "/"
                if item.get("url"):
                    parts = urlsplit(item["url"])
                    domain = domain or parts.hostname or ""
                    path = item.get("path") or "/"
                secure = bool(item.get("secure"))
                cookie = QNetworkCookie(name.encode("utf-8"), value.encode("utf-8"))
                if domain.startswith("."):
                    cookie.setDomain(domain)
                cookie.setPath(path)
                expires = item.get("expires")
                if expires not in (None, -1) and float(expires) > 0:
                    cookie.setExpirationDate(QDateTime.fromSecsSinceEpoch(int(float(expires))))
                cookie.setSecure(secure)
                cookie.setHttpOnly(bool(item.get("httpOnly")))
                if item.get("sameSite") in same:
                    cookie.setSameSitePolicy(same[item["sameSite"]])
                origin = QUrl(f"{'https' if secure or not item.get('url') else urlsplit(item['url']).scheme}://"
                              f"{domain.lstrip('.')}{path}")
                store.setCookie(cookie, origin)
                held = {"name": name, "value": value, "domain": domain, "path": path,
                        "expires": float(expires) if expires not in (None,) else -1.0,
                        "httpOnly": bool(item.get("httpOnly")), "secure": secure,
                        "sameSite": item.get("sameSite") or "Lax"}
                self._cookies[_cookie_key(held)] = held

        _gui(add)

    def clear_cookies(self, **_filters):
        def clear():
            self._profile.cookieStore().deleteAllCookies()
            self._cookies.clear()

        _gui(clear)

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
        if event != "close":
            raise TimeoutError(f"Timeout {timeout}ms exceeded while waiting for event \"{event}\".")
        self._playwright._wait(lambda: self._closed, self._timeout if timeout is None else timeout,
                               'waiting for event "close"')
        return self

    def expect_page(self, *args, **kwargs):
        raise Error("Waiting for popups needs the Full build's browser.")

    def route(self, *args, **kwargs):
        raise Error("Rerouting requests needs the Full build's browser.")

    def unroute(self, *args, **kwargs):
        pass

    def grant_permissions(self, *args, **kwargs):
        pass

    def close(self, **_kwargs):
        if self._closed:
            return
        for page in list(self._pages):
            page.close()
        self._closed = True

        def drop():
            for item in self._scripts:
                self._profile.scripts().remove(item)
            self._scripts.clear()
            if not self._folder:
                self._profile.deleteLater()

        try:
            _gui(drop)
        except Exception:
            pass
        if self in self._playwright._contexts:
            self._playwright._contexts.remove(self)
        self._emit("close", self)

    def _page_closed_by_user(self):
        if self._visible and not self.pages and not self._closed:
            self._closed = True
            self._emit("close", self)


def _script_text(script=None, path=None) -> str:
    if path:
        with open(path, encoding="utf-8") as handle:
            return handle.read()
    if isinstance(script, dict):
        return script.get("content") or ""
    return script or ""


def _binding_script(name: str) -> str:
    return ("(() => { const n = " + json.dumps(name) + "; if (!window.__ndbInvoke) return; "
            "Object.defineProperty(window, n, {value: (...args) => window.__ndbInvoke(n, args), "
            "configurable: true, writable: true}); })();")


class ConsoleMessage:
    TYPES = {0: "log", 1: "warning", 2: "error"}

    def __init__(self, level, text, line, source):
        self.type = self.TYPES.get(int(getattr(level, "value", level)), "log")
        self.text = text
        self.location = {"url": source, "lineNumber": line, "columnNumber": 0}
        self.args = []

    def __repr__(self):
        return f"<ConsoleMessage {self.type}: {self.text[:80]!r}>"


class Response:
    """A navigation's response: status, URL, headers and the page's text."""

    def __init__(self, page, url, status, headers):
        self._page = page
        self.url = url
        self.status = status
        self.status_text = ""
        self.headers = headers
        self.ok = 200 <= status < 300 or status == 0
        self.request = None

    def all_headers(self):
        return dict(self.headers)

    def header_value(self, name):
        return self.headers.get(name.lower())

    def text(self):
        return self._page.evaluate(
            "() => document.contentType && document.contentType.indexOf('html') >= 0 ? null : "
            "(document.body ? document.body.innerText : '')") or self._page.content()

    def body(self):
        return self.text().encode("utf-8")

    def json(self):
        return json.loads(self.text())

    def finished(self):
        return None


class _Navigation:
    def __init__(self, url=""):
        self.url = url
        self.started = False
        self.dcl = False
        self.done = False
        self.ok = True
        self.error = ""
        self.status = 0
        self.headers = {}


class Page:
    """A tab: a QWebEnginePage, shown in a window when the context is visible."""

    def __init__(self, context, qt_page=None):
        self.context = context
        self._playwright = context._playwright
        self._closed = False
        self._listeners = {}
        self._bindings = {}
        self._timeout = None
        self._generation = 0
        self._nav = _Navigation()
        self.mouse = Mouse(self)
        self.keyboard = Keyboard(self)
        self.main_frame = Frame(self)
        _gui(self._make, qt_page)

    # GUI thread
    def _make(self, qt_page=None):
        qt = _qt_classes()
        self._q = qt_page or qt["Page"](self.context._profile, self)
        self._q.owner = self
        view = qt["View"](self)
        view.setPage(self._q)
        view.resize(1280, 900)
        if not self.context._visible:
            view.setAttribute(qt["Qt"].WA_DontShowOnScreen, True)
        else:
            view.setWindowTitle("NovelDB browser")
        view.show()
        self._view = view
        self._q.loadingChanged.connect(self._loading_changed)
        if self.context.ignore_https_errors:
            self._q.certificateError.connect(lambda error: error.acceptCertificate())
        self._q.runJavaScript(HELPER, 0)

    def _loading_changed(self, info):
        """Tracks the current navigation. A load that ends before the navigation `goto` asked for has
        started belongs to the page's previous navigation (which the new one cancelled)."""
        from PySide6.QtWebEngineCore import QWebEngineLoadingInfo

        status = info.status()
        kinds = QWebEngineLoadingInfo.LoadStatus
        nav = self._nav
        loaded = info.url().toString()
        if status == kinds.LoadStartedStatus:
            self._generation += 1
            if nav.done:
                self._nav = nav = _Navigation(loaded)
            elif not nav.started and nav.url and loaded == "about:blank" and nav.url != loaded:
                return  # the new view's empty page, not the navigation asked for
            nav.started = True
            nav.loading = loaded
            return
        if not nav.started:
            return
        if nav.url and nav.url != "about:blank" and loaded == "about:blank" and getattr(nav, "loading", "") != loaded:
            return  # the empty first page finishing late
        try:
            headers = info.responseHeaders()
            if headers:
                nav.headers = {bytes(k).decode("latin-1").lower(): bytes(v).decode("latin-1")
                               for k, v in headers.items()}
        except Exception:
            pass
        if status == kinds.LoadFailedStatus:
            if info.errorDomain() == QWebEngineLoadingInfo.ErrorDomain.HttpStatusCodeDomain:
                nav.status = info.errorCode()
            else:
                nav.ok = False
                nav.error = f"net::{info.errorString() or 'ERR_FAILED'} ({info.errorCode()})"
        elif status == kinds.LoadStoppedStatus:
            nav.ok = False
            nav.error = "net::ERR_ABORTED"
        nav.dcl = True
        nav.done = True

    def _console(self, level, message, line, source):
        if message.startswith(_TOKEN):
            self._channel(message[len(_TOKEN):])
            return
        if not source and message.startswith("Uncaught SyntaxError"):
            return  # `evaluate` trying a script as an expression first (`_wrap`), not the page's
        listeners = self._listeners.get("console")
        if listeners:
            msg = ConsoleMessage(level, message, line, source)
            for callback in list(listeners):
                self._playwright._post(lambda callback=callback: callback(msg))

    def _channel(self, message):
        if message.startswith("dcl "):
            href = message[4:]
            nav = self._nav
            # The page left behind (often the empty first page) may report late: not this navigation.
            real_target = nav.url and nav.url != "about:blank"
            if nav.started and (href != "about:blank" or not real_target):
                nav.dcl = True
        elif message.startswith("call:"):
            call_id = int(message[5:])
            generation = self._generation
            self._q.runJavaScript(f"window.__ndbCall({call_id})", 0,
                                  lambda text: self._playwright._post(
                                      lambda: self._run_binding(call_id, text, generation)))

    # the scraper's thread
    def _run_binding(self, call_id, text, generation):
        if not text:
            return
        request = json.loads(text)
        name = request.get("name")
        args = json.loads(request.get("args") or "[]")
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
        if self._closed or generation != self._generation:
            return
        script = f"window.__ndbSettle && window.__ndbSettle({call_id}, {'true' if ok else 'false'}, " \
                 f"{json.dumps(result)})"
        try:
            _gui(lambda: self._q.runJavaScript(script, 0))
        except Exception:
            pass

    def _popup(self):
        if not self.context._visible:
            return None
        page = Page(self.context)
        self.context._pages.append(page)
        self._emit("popup", page)
        self.context._emit("page", page)
        return page._q

    def _closed_by_user(self):
        if not self._closed:
            self._closed = True
            self._emit("close", self)
            self.context._page_closed_by_user()

    def _emit(self, event, *args):
        for callback in list(self._listeners.get(event, [])):
            self._playwright._post(lambda callback=callback: callback(*args))

    # -- running scripts ----------------------------------------------------------------------
    def _js(self, script, timeout_ms=None):
        """The value of `script` (QtWebEngine's conversion), waiting on the scraper's thread."""
        self._check_open()
        box = {}

        def run():
            self._q.runJavaScript(script, 0, lambda value: box.__setitem__("value", value))

        _gui(run)
        limit = timeout_ms if timeout_ms is not None else 300_000
        self._playwright._wait(lambda: "value" in box or self._closed, limit, "running a script")
        self._check_open()
        return box.get("value")

    def _evaluate(self, expression, arg=None, element_steps=None):
        expression = str(expression).strip()
        call_id = next(_ids)
        generation = self._generation
        first = self._js(_wrap(expression, arg, element_steps).replace("__ID__", str(call_id)))
        if isinstance(first, str) and first == "P":
            take = (f"(() => {{ const s = window.__ndbResults; if (!s || !({call_id} in s)) return null; "
                    f"const v = s[{call_id}]; delete s[{call_id}]; return v; }})()")
            while True:
                text = self._js(take)
                if text:  # QtWebEngine hands JS null back as None or ""
                    return _decode(text)[1]
                if self._generation != generation:
                    raise Error("Execution context was destroyed, most likely because of a navigation")
                self._playwright._pump(0.01)
        if isinstance(first, str) and first and first[0] in "VUE":
            return _decode(first)[1]
        if element_steps is not None:
            raise Error("The locator's function could not be parsed")
        return _plain(self._js(expression))  # statements: run as a script, its completion value

    def evaluate(self, expression, arg=None):
        return self._evaluate(expression, arg)

    def evaluate_handle(self, expression, arg=None):
        return self._evaluate(expression, arg)

    def add_init_script(self, script=None, path=None):
        source = _script_text(script, path)

        def add():
            from PySide6.QtWebEngineCore import QWebEngineScript

            item = QWebEngineScript()
            item.setName(f"ndb-page-{next(_ids)}")
            item.setSourceCode(source)
            item.setInjectionPoint(QWebEngineScript.DocumentCreation)
            item.setWorldId(QWebEngineScript.MainWorld)
            item.setRunsOnSubFrames(True)
            self._q.scripts().insert(item)

        _gui(add)

    def add_script_tag(self, content=None, url=None, path=None, **_kwargs):
        if content or path:
            self._js(_script_text(content, path))
        elif url:
            self.evaluate("(src) => new Promise((ok, fail) => { const s = document.createElement('script');"
                          " s.src = src; s.onload = ok; s.onerror = fail; document.head.appendChild(s); })", url)

    def expose_binding(self, name, callback, handle=None):
        self._bindings[name] = (callback, True)
        self.add_init_script(script=_binding_script(name))
        self._inject_binding(name)

    def expose_function(self, name, callback):
        self._bindings[name] = (callback, False)
        self.add_init_script(script=_binding_script(name))
        self._inject_binding(name)

    def _inject_binding(self, name):
        try:
            self._js(HELPER + "\n" + _binding_script(name))
        except Exception:
            pass

    # -- navigation ---------------------------------------------------------------------------
    def _timeout_for(self, timeout):
        if timeout is not None:
            return timeout
        return self._timeout if self._timeout is not None else self.context._timeout

    def goto(self, url, wait_until="load", timeout=None, referer=None):
        self._check_open()

        def start():
            from PySide6.QtCore import QByteArray, QUrl
            from PySide6.QtWebEngineCore import QWebEngineHttpRequest

            self._nav = _Navigation(url)
            if referer:
                request = QWebEngineHttpRequest(QUrl(url))
                request.setHeader(QByteArray(b"Referer"), QByteArray(referer.encode("latin-1", "replace")))
                self._q.load(request)
            else:
                self._q.load(QUrl(url))
            return self._nav

        nav = _gui(start)
        return self._finish_navigation(nav, url, wait_until, timeout)

    def _finish_navigation(self, nav, url, wait_until, timeout):
        timeout = self._timeout_for(timeout)
        if wait_until in ("commit", "domcontentloaded"):
            done = lambda: nav.dcl or nav.done or not nav.ok or self._closed  # noqa: E731
        else:
            done = lambda: nav.done or not nav.ok or self._closed  # noqa: E731
        self._playwright._wait(done, timeout, f'navigating to "{url}", waiting until "{wait_until}"')
        self._check_open()
        if not nav.ok:
            raise Error(f"{nav.error} at {url}")
        if wait_until == "networkidle":
            self._playwright._pump(0.5)
        status = nav.status
        if not status:
            try:
                status = int(self._evaluate(
                    "(() => { const e = performance.getEntriesByType('navigation')[0];"
                    " return e && e.responseStatus || 0; })()") or 0)
            except Exception:
                status = 0
        return Response(self, self.url, status or 200, dict(nav.headers))

    def reload(self, wait_until="load", timeout=None):
        def start():
            from PySide6.QtWebEngineCore import QWebEnginePage

            self._nav = _Navigation(self._q.url().toString())
            self._q.triggerAction(QWebEnginePage.WebAction.Reload)
            return self._nav

        nav = _gui(start)
        return self._finish_navigation(nav, self.url, wait_until, timeout)

    def go_back(self, wait_until="load", timeout=None):
        def start():
            from PySide6.QtWebEngineCore import QWebEnginePage

            self._nav = _Navigation()
            self._q.triggerAction(QWebEnginePage.WebAction.Back)
            return self._nav

        nav = _gui(start)
        try:
            return self._finish_navigation(nav, "", wait_until, timeout)
        except TimeoutError:
            return None

    def set_content(self, html, wait_until="load", timeout=None):
        def start():
            from PySide6.QtCore import QUrl

            self._nav = _Navigation("")
            self._q.setHtml(html, QUrl("about:blank"))
            return self._nav

        nav = _gui(start)
        self._finish_navigation(nav, "about:blank", wait_until, timeout)

    def wait_for_load_state(self, state="load", timeout=None):
        nav = self._nav
        if state == "domcontentloaded":
            done = lambda: nav.dcl or nav.done or self._closed  # noqa: E731
        else:
            done = lambda: nav.done or not nav.started or self._closed  # noqa: E731
        self._playwright._wait(done, self._timeout_for(timeout), f'waiting for load state "{state}"')
        if state == "networkidle":
            self._playwright._pump(0.5)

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
        end = time.monotonic() + self._timeout_for(timeout) / 1000 if self._timeout_for(timeout) else None
        while True:
            value = self._evaluate(expression, arg)
            if value:
                return value
            if end is not None and time.monotonic() > end:
                raise TimeoutError(f"Timeout {self._timeout_for(timeout)}ms exceeded while waiting for function.")
            self._playwright._pump(interval)

    def wait_for_selector(self, selector, state="visible", timeout=None, strict=None):
        locator = self.locator(selector).first
        locator.wait_for(state=state, timeout=timeout)
        return locator if state in ("attached", "visible") else None

    def wait_for_event(self, event, predicate=None, timeout=None):
        if event != "close":
            raise TimeoutError(f"Timeout {timeout}ms exceeded while waiting for event \"{event}\".")
        self._playwright._wait(lambda: self._closed, self._timeout_for(timeout), 'waiting for event "close"')
        return self

    def expect_response(self, *args, **kwargs):
        raise Error("Watching network responses needs the Full build's browser.")

    expect_request = expect_navigation = expect_popup = expect_response

    def route(self, *args, **kwargs):
        raise Error("Rerouting requests needs the Full build's browser.")

    def unroute(self, *args, **kwargs):
        pass

    # -- page state ---------------------------------------------------------------------------
    @property
    def url(self):
        if self._closed:
            return ""
        return _gui(lambda: self._q.url().toString())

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
        size = _gui(lambda: self._view.size())
        return {"width": size.width(), "height": size.height()}

    def set_viewport_size(self, size):
        _gui(lambda: self._view.resize(int(size["width"]), int(size["height"])))

    def set_default_timeout(self, timeout):
        self._timeout = timeout

    set_default_navigation_timeout = set_default_timeout

    def set_extra_http_headers(self, headers):
        self.context.set_extra_http_headers(headers)

    def emulate_media(self, **_kwargs):
        pass

    def bring_to_front(self):
        def front():
            if self.context._visible:
                self._view.raise_()
                self._view.activateWindow()

        _gui(front)

    def is_closed(self):
        return self._closed

    def _check_open(self):
        if self._closed:
            raise Error("Target page, context or browser has been closed")

    def close(self, **_kwargs):
        if self._closed:
            return
        self._closed = True

        def drop():
            view, page = self._view, self._q
            view.owner = None
            page.owner = None
            view.close()
            view.deleteLater()
            page.deleteLater()

        try:
            _gui(drop)
        except Exception:
            pass
        self._emit("close", self)

    def screenshot(self, path=None, full_page=False, clip=None, type=None, quality=None, **_kwargs):  # noqa: A002
        def grab():
            from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QRect

            image = self._view.grab().toImage()
            if clip:
                ratio = image.devicePixelRatio() or 1
                image = image.copy(QRect(int(clip["x"] * ratio), int(clip["y"] * ratio),
                                         int(clip["width"] * ratio), int(clip["height"] * ratio)))
            data = QByteArray()
            buffer = QBuffer(data)
            buffer.open(QIODevice.WriteOnly)
            kind = (type or ("jpeg" if str(path or "").lower().endswith((".jpg", ".jpeg")) else "png")).upper()
            image.save(buffer, "JPG" if kind == "JPEG" else kind, quality if quality is not None else -1)
            return bytes(data)

        data = _gui(grab)
        if path:
            with open(path, "wb") as handle:
                handle.write(data)
        return data

    # -- elements -----------------------------------------------------------------------------
    def locator(self, selector, has_text=None, has_not_text=None, **_kwargs):
        located = Locator(self, _steps(selector))
        return located.filter(has_text=has_text, has_not_text=has_not_text)

    def get_by_role(self, role, name=None, exact=False, **_kwargs):
        return Locator(self, []).get_by_role(role, name=name, exact=exact)

    def get_by_text(self, text, exact=False):
        return Locator(self, [["text", text, exact]])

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


class Frame:
    """The page's main frame (frames inside it are not reachable here)."""

    def __init__(self, page):
        self.page = page
        self.parent_frame = None
        self.name = ""

    @property
    def url(self):
        return self.page.url

    def __getattr__(self, name):
        return getattr(self.page, name)


class Locator:
    def __init__(self, page, steps, exact=False):
        self.page = page
        self._steps = steps
        self._exact = exact

    def _with(self, *steps):
        return Locator(self.page, self._steps + [list(step) for step in steps], self._exact)

    def locator(self, selector, has_text=None, has_not_text=None, **_kwargs):
        return Locator(self.page, self._steps + _steps(selector), self._exact).filter(
            has_text=has_text, has_not_text=has_not_text)

    @property
    def first(self):
        return self._with(["nth", 0])

    @property
    def last(self):
        return self._with(["nth", -1])

    def nth(self, index):
        return self._with(["nth", int(index)])

    def filter(self, has_text=None, has_not_text=None, visible=None, **_kwargs):
        located = self
        if has_text is not None:
            located = located._with(["hasText", getattr(has_text, "pattern", has_text)])
        if has_not_text is not None:
            located = located._with(["hasNotText", getattr(has_not_text, "pattern", has_not_text)])
        if visible:
            located = located._with(["visible"])
        return located

    def get_by_role(self, role, name=None, exact=False, **_kwargs):
        return self._with(["role", role, getattr(name, "pattern", name), bool(exact)])

    def get_by_text(self, text, exact=False):
        return self._with(["text", text, exact])

    def _run(self, expression, arg=None):
        return self.page._evaluate(expression, arg, element_steps=self._steps)

    def _all(self, expression, arg=None):
        script = ("(a) => { " + FIND + " return (" + expression + ")(__ndbFind(a.steps), a.arg); }")
        return self.page._evaluate(script, {"steps": self._steps, "arg": arg})

    def count(self):
        return int(self._all("(els) => els.length") or 0)

    def all(self):  # noqa: A003
        return [self.nth(index) for index in range(self.count())]

    def wait_for(self, state="visible", timeout=None):
        check = {
            "attached": "(els) => els.length > 0",
            "detached": "(els) => els.length === 0",
            "visible": "(els) => els.some((e) => e.getClientRects().length && getComputedStyle(e).visibility !== 'hidden')",
            "hidden": "(els) => !els.some((e) => e.getClientRects().length && getComputedStyle(e).visibility !== 'hidden')",
        }[state]
        limit = self.page._timeout_for(timeout)
        end = time.monotonic() + limit / 1000 if limit else None
        while not self._all(check):
            if end is not None and time.monotonic() > end:
                raise TimeoutError(f"Timeout {limit}ms exceeded waiting for locator to be {state}.")
            self.page._playwright._pump(0.1)

    def _ready(self, timeout, state="attached"):
        self.wait_for(state=state, timeout=timeout)

    def is_visible(self, **_kwargs):
        return bool(self._all("(els) => !!els[0] && els[0].getClientRects().length > 0 && "
                              "getComputedStyle(els[0]).visibility !== 'hidden'"))

    def is_checked(self, **_kwargs):
        return bool(self._run("(e) => !!e.checked"))

    def is_enabled(self, **_kwargs):
        return bool(self._run("(e) => !e.disabled"))

    def evaluate(self, expression, arg=None, **_kwargs):
        return self._run(expression, arg)

    def evaluate_all(self, expression, arg=None):
        return self._all(expression, arg)

    def inner_text(self, timeout=None, **_kwargs):
        self._ready(timeout)
        return self._run("(e) => e.innerText") or ""

    def text_content(self, timeout=None, **_kwargs):
        self._ready(timeout)
        return self._run("(e) => e.textContent")

    def inner_html(self, timeout=None, **_kwargs):
        self._ready(timeout)
        return self._run("(e) => e.innerHTML") or ""

    def input_value(self, timeout=None, **_kwargs):
        self._ready(timeout)
        return self._run("(e) => e.value") or ""

    def get_attribute(self, name, timeout=None, **_kwargs):
        self._ready(timeout)
        return self._run("(e, n) => e.getAttribute(n)", name)

    def all_inner_texts(self):
        return self._all("(els) => els.map((e) => e.innerText)") or []

    def all_text_contents(self):
        return self._all("(els) => els.map((e) => e.textContent)") or []

    def bounding_box(self, timeout=None, **_kwargs):
        self._ready(timeout)
        return self._run("(e) => { const r = e.getBoundingClientRect();"
                         " return {x: r.x, y: r.y, width: r.width, height: r.height}; }")

    def scroll_into_view_if_needed(self, timeout=None, **_kwargs):
        self._ready(timeout)
        self._run("(e) => e.scrollIntoView({block: 'center', inline: 'center'})")

    def _center(self, timeout):
        self._ready(timeout, "visible")
        self.scroll_into_view_if_needed(timeout)
        box = self.bounding_box(timeout)
        return box["x"] + box["width"] / 2, box["y"] + box["height"] / 2

    def click(self, timeout=None, force=False, click_count=1, button="left", position=None, **_kwargs):
        x, y = self._center(timeout)
        if position:
            box = self.bounding_box(timeout)
            x, y = box["x"] + position["x"], box["y"] + position["y"]
        self.page.mouse.click(x, y, button=button, click_count=click_count)

    def dblclick(self, **kwargs):
        self.click(click_count=2, **kwargs)

    def hover(self, timeout=None, **_kwargs):
        self.page.mouse.move(*self._center(timeout))

    def focus(self, timeout=None, **_kwargs):
        self._ready(timeout)
        self._run("(e) => e.focus()")

    def fill(self, value, timeout=None, **_kwargs):
        self._ready(timeout, "visible")
        self._run(
            "(e, v) => { e.focus();"
            " const proto = e instanceof HTMLTextAreaElement ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;"
            " const set = Object.getOwnPropertyDescriptor(proto, 'value');"
            " if (e.isContentEditable) e.textContent = v; else if (set && set.set) set.set.call(e, v); else e.value = v;"
            " e.dispatchEvent(new Event('input', {bubbles: true}));"
            " e.dispatchEvent(new Event('change', {bubbles: true})); }", str(value))

    def clear(self, **kwargs):
        self.fill("", **kwargs)

    def check(self, timeout=None, **_kwargs):
        if not self.is_checked():
            self.click(timeout=timeout)

    def uncheck(self, timeout=None, **_kwargs):
        if self.is_checked():
            self.click(timeout=timeout)

    def select_option(self, value=None, timeout=None, **_kwargs):
        self._ready(timeout)
        self._run("(e, v) => { e.value = v; e.dispatchEvent(new Event('change', {bubbles: true})); }", value)

    def press(self, key, timeout=None, **_kwargs):
        self.focus(timeout)
        self.page.keyboard.press(key)

    def type(self, text, delay=0, timeout=None, **_kwargs):  # noqa: A003
        self.focus(timeout)
        self.page.keyboard.type(text, delay=delay)

    press_sequentially = type

    def dispatch_event(self, kind, event_init=None, timeout=None, **_kwargs):
        self._ready(timeout)
        self._run("(e, a) => e.dispatchEvent(new Event(a[0], Object.assign({bubbles: true}, a[1] || {})))",
                  [kind, event_init])

    def screenshot(self, path=None, timeout=None, **kwargs):
        self.scroll_into_view_if_needed(timeout)
        return self.page.screenshot(path=path, clip=self.bounding_box(timeout), **kwargs)


# -- input ------------------------------------------------------------------------------------

_KEYS = {
    "Enter": ("Key_Return", "\r"), "Tab": ("Key_Tab", "\t"), "Escape": ("Key_Escape", ""),
    "Backspace": ("Key_Backspace", ""), "Delete": ("Key_Delete", ""), "Space": ("Key_Space", " "),
    "ArrowDown": ("Key_Down", ""), "ArrowUp": ("Key_Up", ""), "ArrowLeft": ("Key_Left", ""),
    "ArrowRight": ("Key_Right", ""), "Home": ("Key_Home", ""), "End": ("Key_End", ""),
    "PageDown": ("Key_PageDown", ""), "PageUp": ("Key_PageUp", ""),
}
_MODIFIERS = {"Control": "ControlModifier", "Shift": "ShiftModifier", "Alt": "AltModifier", "Meta": "MetaModifier"}


def _target(page):
    view = page._view
    return view.focusProxy() or view


class Mouse:
    def __init__(self, page):
        self._page = page
        self._x = self._y = 0.0

    def _send(self, kind, x, y, button="left", buttons=None):
        from PySide6.QtCore import QEvent, QPointF, Qt
        from PySide6.QtGui import QMouseEvent
        from PySide6.QtWidgets import QApplication

        qt_button = {"left": Qt.LeftButton, "right": Qt.RightButton, "middle": Qt.MiddleButton}[button]
        target = _target(self._page)
        local = QPointF(x, y)
        event = QMouseEvent(kind, local, target.mapToGlobal(local),
                            qt_button if kind != QEvent.MouseMove else Qt.NoButton,
                            qt_button if buttons is None else buttons, Qt.NoModifier)
        QApplication.sendEvent(target, event)

    def move(self, x, y, steps=1):
        from PySide6.QtCore import QEvent, Qt

        self._page._check_open()
        start_x, start_y = self._x, self._y
        for step in range(1, max(1, steps) + 1):
            px = start_x + (x - start_x) * step / max(1, steps)
            py = start_y + (y - start_y) * step / max(1, steps)
            _gui(self._send, QEvent.MouseMove, px, py, buttons=Qt.NoButton)
        self._x, self._y = x, y

    def down(self, button="left", click_count=1):
        from PySide6.QtCore import QEvent

        _gui(self._send, QEvent.MouseButtonPress, self._x, self._y, button)

    def up(self, button="left", click_count=1):
        from PySide6.QtCore import QEvent, Qt

        _gui(self._send, QEvent.MouseButtonRelease, self._x, self._y, button, Qt.NoButton)

    def click(self, x, y, button="left", click_count=1, delay=0):
        self.move(x, y)
        for _ in range(max(1, click_count)):
            self.down(button)
            if delay:
                self._page._playwright._pump(delay / 1000)
            self.up(button)
        self._page._playwright._pump(0.05)

    def dblclick(self, x, y, **kwargs):
        self.click(x, y, click_count=2, **kwargs)

    def wheel(self, delta_x, delta_y):
        self._page._evaluate("(d) => window.scrollBy(d[0], d[1])", [delta_x, delta_y])
        self._page._playwright._pump(0.05)


class Keyboard:
    def __init__(self, page):
        self._page = page

    def _send(self, key_name, text, modifiers=()):
        from PySide6.QtCore import QEvent, Qt
        from PySide6.QtGui import QKeyEvent
        from PySide6.QtWidgets import QApplication

        mods = Qt.NoModifier
        for name in modifiers:
            mods |= getattr(Qt, _MODIFIERS[name])
        if key_name in _KEYS:
            key, text = getattr(Qt, _KEYS[key_name][0]), _KEYS[key_name][1]
        elif len(key_name) == 1:
            key = getattr(Qt, f"Key_{key_name.upper()}", Qt.Key_unknown) if key_name.isalnum() and \
                key_name.isascii() else Qt.Key_unknown
            text = key_name if not (mods & Qt.ControlModifier) else ""
        else:
            key = getattr(Qt, f"Key_{key_name}", Qt.Key_unknown)
        target = _target(self._page)
        self._page._view.setFocus()
        for kind in (QEvent.KeyPress, QEvent.KeyRelease):
            QApplication.sendEvent(target, QKeyEvent(kind, key, mods, text))

    def press(self, key, delay=0):
        parts = key.split("+")
        _gui(self._send, parts[-1], "", [part for part in parts[:-1] if part in _MODIFIERS])
        self._page._playwright._pump(max(0.02, delay / 1000))

    def type(self, text, delay=0):  # noqa: A003
        for char in str(text):
            _gui(self._send, char, char)
            self._page._playwright._pump(max(0.005, delay / 1000))

    def insert_text(self, text):
        self._page._evaluate("(t) => document.execCommand('insertText', false, t)", str(text))

    def down(self, key):
        self.press(key)

    def up(self, key):
        pass


# -- requests ---------------------------------------------------------------------------------

class APIResponse:
    def __init__(self, response):
        self._response = response
        self.status = response.status_code
        self.status_text = response.reason or ""
        self.ok = 200 <= self.status < 300
        self.url = response.url
        self.headers = {key.lower(): value for key, value in response.headers.items()}

    def headers_array(self):
        return [{"name": key, "value": value} for key, value in self._response.headers.items()]

    def all_headers(self):
        return dict(self.headers)

    def body(self):
        return self._response.content

    def text(self):
        return self._response.text

    def json(self):
        return self._response.json()

    def dispose(self):
        pass


class APIRequestContext:
    """`context.request`: HTTP requests with the profile's cookies and user agent."""

    def __init__(self, context):
        self._context = context

    def fetch(self, url_or_request, method=None, headers=None, data=None, form=None, multipart=None,
              params=None, timeout=None, fail_on_status_code=None, ignore_https_errors=None,
              max_redirects=None, **_kwargs):
        import requests

        url = str(url_or_request)
        context = self._context
        sent = {"User-Agent": context.user_agent} if context.user_agent else {}
        sent.update(context._extra_headers())
        sent.update({str(k): str(v) for k, v in (headers or {}).items()})
        if not any(key.lower() == "cookie" for key in sent):
            jar = "; ".join(f"{c['name']}={c['value']}" for c in context.cookies(url))
            if jar:
                sent["Cookie"] = jar
        options = {"headers": sent, "params": params, "allow_redirects": max_redirects != 0,
                   "timeout": (timeout or DEFAULT_TIMEOUT_MS) / 1000,
                   "verify": not (ignore_https_errors or context.ignore_https_errors)}
        if isinstance(data, (dict, list)):
            options["json"] = data
        elif data is not None:
            options["data"] = data
        if form is not None:
            options["data"] = form
        if multipart is not None:
            options["files"] = {key: (value["name"], value["buffer"], value.get("mimeType"))
                                if isinstance(value, dict) else (None, str(value))
                                for key, value in multipart.items()}
        try:
            response = requests.request((method or "GET").upper(), url, **options)
        except requests.Timeout as exc:
            raise TimeoutError(f"Timeout {timeout or DEFAULT_TIMEOUT_MS}ms exceeded: {url}") from exc
        except requests.RequestException as exc:
            raise Error(f"{exc} at {url}") from exc
        kept = []
        for cookie in response.cookies:
            kept.append({"name": cookie.name, "value": cookie.value or "",
                         "domain": cookie.domain or (urlsplit(response.url).hostname or ""),
                         "path": cookie.path or "/", "expires": float(cookie.expires or -1),
                         "secure": bool(cookie.secure), "httpOnly": False})
        if kept:
            context.add_cookies(kept)
        if fail_on_status_code and not (200 <= response.status_code < 400):
            raise Error(f"{response.status_code} {response.reason} at {url}")
        return APIResponse(response)

    def get(self, url, **kwargs):
        return self.fetch(url, method="GET", **kwargs)

    def post(self, url, **kwargs):
        return self.fetch(url, method="POST", **kwargs)

    def put(self, url, **kwargs):
        return self.fetch(url, method="PUT", **kwargs)

    def patch(self, url, **kwargs):
        return self.fetch(url, method="PATCH", **kwargs)

    def delete(self, url, **kwargs):
        return self.fetch(url, method="DELETE", **kwargs)

    def head(self, url, **kwargs):
        return self.fetch(url, method="HEAD", **kwargs)

    def dispose(self):
        pass
