"""The TurboLite browser driver: the computer's own Chrome/Edge/Brave/Chromium over the DevTools
protocol (noveldb/core/external/cdp_browser.py), and the portable Chromium it downloads when no such
browser is installed (noveldb/core/browser_install.py)."""

import io
import json
import sys
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from noveldb.core import browser_install

PAGE = """<!DOCTYPE html><html><head><meta charset="utf-8"><title>Test</title></head><body>
<input id="name"><button onclick="document.getElementById('out').textContent = 'Hello ' +
document.getElementById('name').value">Go</button><div id="out"></div>
<ul><li>First</li><li>Second</li><li class="hidden" style="display:none">Third</li></ul>
<a href="/other">Other</a><a id="pop" href="/popup" target="_blank">Pop</a>
<script>fetch('/data.json').then(r => r.json()).then(d => { window.__data = d; });</script></body></html>"""


class Handler(BaseHTTPRequestHandler):
    zip_bytes = b""
    index = b""

    def do_GET(self):  # noqa: N802
        if self.path == "/cookie":
            body = f"<pre>cookie={self.headers.get('Cookie', '')} ua={self.headers.get('User-Agent', '')}</pre>"
            self._send(200, body.encode(), "text/html; charset=utf-8", "Set-Cookie: served=yes; Path=/")
        elif self.path == "/missing":
            self._send(404, b"<h1>Not here</h1>", "text/html")
        elif self.path == "/data.json":
            self._send(200, b'{"answer": 42}', "application/json")
        elif self.path == "/index.json":
            self._send(200, self.index, "application/json")
        elif self.path == "/chrome.zip":
            self._send(200, self.zip_bytes, "application/zip")
        else:
            self._send(200, PAGE.encode(), "text/html; charset=utf-8")

    def _send(self, status, data, kind, extra=None):
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        if extra:
            name, value = extra.split(": ", 1)
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


@pytest.fixture
def server():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()


def _installed():
    browser_install.configure("")
    kind, path = browser_install.installed_browser()
    if not path:
        for candidates in (browser_install.brave_candidates(), browser_install.chromium_candidates()):
            path = browser_install._first(candidates)
            if path:
                break
    return path


needs_browser = pytest.mark.skipif(not _installed(), reason="no Chromium-family browser installed")


@needs_browser
def test_the_scraper_api_works_on_the_system_browser(server, tmp_path):
    from noveldb.core.external import cdp_browser as cb
    from noveldb.core.external.browser_errors import Error

    found = {}
    pw = cb.sync_playwright().start()
    context = pw.chromium.launch_persistent_context(str(tmp_path / "profile"), headless=True, user_agent="UA-Test/1")
    try:
        context.add_init_script(script="window.__fromInit = 7;")
        page = context.new_page()
        messages, responses = [], []
        page.on("console", lambda message: messages.append(message.text))
        page.on("response", lambda response: responses.append(response.url))
        with page.expect_response(lambda r: r.url.endswith("/data.json")) as data:
            response = page.goto(server + "/", wait_until="domcontentloaded")
        found["data"] = data.value.json()
        found["status"] = response.status
        found["title"] = page.title()
        found["sum"] = page.evaluate("1 + 1")
        found["function"] = page.evaluate("() => document.title")
        found["async"] = page.evaluate("async (x) => { await new Promise((r) => setTimeout(r, 50)); return x * 2; }", 21)
        found["statements"] = page.evaluate("var a = 5; a * 2")
        found["object"] = page.evaluate("() => ({list: [1, 'two', null], flag: true})")
        found["undefined"] = page.evaluate("() => undefined")
        found["init"] = page.evaluate("window.__fromInit")
        try:
            page.evaluate("() => { throw new Error('boom'); }")
        except Error as exc:
            found["error"] = str(exc)
        page.expose_binding("pyAdd", lambda source, a, b: {"total": a + b, "page": source["page"] is page})
        found["binding"] = page.evaluate("() => window.pyAdd(2, 3)")
        page.locator("#name").fill("Ann")
        page.locator("button:has-text('Go')").click()
        page.wait_for_selector("#out:has-text('Hello')", timeout=5000)
        found["clicked"] = page.locator("#out").inner_text()
        found["items"] = page.locator("li").count()
        found["visible_items"] = page.locator("li:visible").all_inner_texts()
        found["text"] = page.locator("text=Second").count()
        found["link"] = page.get_by_role("link", name="Other").get_attribute("href")
        found["content"] = "<li>First</li>" in page.content()
        page.evaluate("console.log('hello console')")
        page.wait_for_timeout(200)
        found["console"] = "hello console" in messages
        found["responses"] = any(url.endswith("/data.json") for url in responses)
        with page.expect_popup() as popup:
            page.locator("#pop").click()
        popup.value.wait_for_load_state()
        found["popup"] = popup.value.url.endswith("/popup")
        popup.value.close()
        session = context.new_cdp_session(page)
        found["cdp"] = session.send("Runtime.evaluate", {"expression": "6 * 7", "returnByValue": True})["result"]["value"]
        context.add_cookies([{"name": "given", "value": "1", "domain": "127.0.0.1", "path": "/"}])
        page.goto(server + "/cookie")
        found["cookie_page"] = page.locator("pre").inner_text()
        found["binding_after_navigation"] = page.evaluate("() => window.pyAdd(1, 1)")["total"]
        found["cookies"] = sorted(c["name"] for c in context.cookies(server + "/"))
        reply = context.request.get(server + "/cookie")
        found["request"] = (reply.status, reply.text())
        found["missing"] = page.goto(server + "/missing").status
        found["reload"] = page.reload().status
        try:
            page.goto("http://127.0.0.1:9/", timeout=15000)
        except Error as exc:
            found["unreachable"] = str(exc)
        found["shot"] = page.screenshot()[:4]
    finally:
        context.close()
    found["closed"] = page.is_closed()
    pw.stop()

    assert found["data"] == {"answer": 42} and found["responses"]
    assert found["status"] == 200 and found["title"] == "Test"
    assert (found["sum"], found["function"], found["async"], found["statements"]) == (2, "Test", 42, 10)
    assert found["object"] == {"list": [1, "two", None], "flag": True}
    assert found["undefined"] is None and found["init"] == 7
    assert "boom" in found["error"]
    assert found["binding"] == {"total": 5, "page": True}
    assert found["binding_after_navigation"] == 2
    assert found["clicked"] == "Hello Ann"
    assert found["items"] == 3 and found["visible_items"] == ["First", "Second"]
    assert found["text"] == 1 and found["link"] == "/other"
    assert found["content"] and found["console"]
    assert found["popup"] and found["cdp"] == 42
    assert "given=1" in found["cookie_page"] and "UA-Test/1" in found["cookie_page"]
    assert {"given", "served"} <= set(found["cookies"])
    status, text = found["request"]
    assert status == 200 and "given=1" in text and "served=yes" in text and "UA-Test/1" in text
    assert found["missing"] == 404 and found["reload"] == 404
    assert "net::" in found["unreachable"]
    assert found["shot"] == b"\x89PNG"
    assert found["closed"] is True


@needs_browser
def test_connect_over_cdp_reaches_a_running_browser(server, tmp_path):
    from noveldb.core.external import cdp_browser as cb

    process, ws_url = cb._start_process(_installed(), str(tmp_path / "running"), True, [])
    try:
        port = ws_url.split(":")[2].split("/")[0]
        pw = cb.sync_playwright().start()
        browser = pw.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
        context = browser.contexts[0]
        page = context.pages[0] if context.pages else context.new_page()
        page.goto(server + "/")
        assert page.title() == "Test" and browser.is_connected()
        browser.close()
    finally:
        process.kill()


def test_the_scraper_falls_back_to_it_without_playwright_or_qtwebengine(monkeypatch):
    import external_scraper as es
    from noveldb.core.external import cdp_browser
    from noveldb.qt import webengine_browser

    monkeypatch.setattr(es, "_sync_playwright", None)
    monkeypatch.setattr(webengine_browser, "available", lambda: False)
    assert isinstance(es.sync_playwright(), cdp_browser.Playwright)
    monkeypatch.setenv("NOVELDB_DISABLE_SYSTEM_BROWSER", "1")
    with pytest.raises(es.BrowserUnavailableError):
        es.sync_playwright()


def test_the_portable_chromium_downloads_itself(server, tmp_path, monkeypatch):
    target = browser_install._portable_platform()
    name = {"win64": "chrome-win64/chrome.exe", "win32": "chrome-win32/chrome.exe",
            "mac-arm64": "chrome-mac-arm64/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing",
            "mac-x64": "chrome-mac-x64/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing",
            "linux64": "chrome-linux64/chrome"}[target]
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as bundle:
        info = zipfile.ZipInfo(name)
        info.external_attr = 0o755 << 16
        bundle.writestr(info, b"#!/bin/sh\n")
    Handler.zip_bytes = buffer.getvalue()
    Handler.index = json.dumps({"channels": {"Stable": {"version": "150.0.1.2", "downloads": {
        "chrome": [{"platform": target, "url": server + "/chrome.zip"}]}}}}).encode()
    monkeypatch.setattr(browser_install, "PORTABLE_INDEX", server + "/index.json")
    monkeypatch.setattr(browser_install, "portable_dir", lambda: tmp_path / "cft")
    said = []
    path = browser_install.install_portable(said.append)
    assert path.replace("\\", "/").endswith(name.split("/", 1)[1])
    assert browser_install.portable_executable() == path
    assert any("portable Chromium" in line for line in said)
    # Already there: no second download.
    Handler.zip_bytes = b""
    assert browser_install.install_portable() == path
    if sys.platform != "win32":
        import os

        assert os.access(path, os.X_OK)
