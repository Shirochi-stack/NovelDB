"""The QtWebEngine browser Lite builds use in place of Playwright (noveldb/qt/webengine_browser.py).

The scraper calls it from a worker thread while the app's GUI thread runs Qt, as here.
"""

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

pytest.importorskip("PySide6.QtWebEngineWidgets")

PAGE = """<!DOCTYPE html><html><head><meta charset="utf-8"><title>Test</title></head><body>
<input id="name"><button onclick="document.getElementById('out').textContent = 'Hello ' +
document.getElementById('name').value">Go</button><div id="out"></div>
<ul><li>First</li><li>Second</li><li class="hidden" style="display:none">Third</li></ul>
<a href="/other">Other</a></body></html>"""


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        if self.path == "/cookie":
            body = f"<pre>cookie={self.headers.get('Cookie', '')} ua={self.headers.get('User-Agent', '')}</pre>"
            self._send(200, body, "Set-Cookie: served=yes; Path=/")
        elif self.path == "/missing":
            self._send(404, "<h1>Not here</h1>")
        else:
            self._send(200, PAGE)

    def _send(self, status, body, extra=None):
        data = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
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


def _scenario(base, folder):
    from noveldb.core.external.browser_errors import Error
    from noveldb.qt import webengine_browser as wb

    found = {}
    pw = wb.sync_playwright().start()
    context = pw.chromium.launch_persistent_context(str(folder), headless=True, user_agent="UA-Test/1")
    context.add_init_script(script="window.__fromInit = 7;")
    page = context.new_page()
    messages = []
    page.on("console", lambda message: messages.append(message.text))
    response = page.goto(base + "/", wait_until="domcontentloaded")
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
    context.add_cookies([{"name": "given", "value": "1", "domain": "127.0.0.1", "path": "/"}])
    page.goto(base + "/cookie")
    found["cookie_page"] = page.locator("pre").inner_text()
    found["binding_after_navigation"] = page.evaluate("() => window.pyAdd(1, 1)")["total"]
    found["cookies"] = sorted(c["name"] for c in context.cookies(base + "/"))
    reply = context.request.get(base + "/cookie")
    found["request"] = (reply.status, reply.text())
    found["missing"] = page.goto(base + "/missing").status
    try:
        page.goto("http://127.0.0.1:9/", timeout=15000)
    except Error as exc:
        found["unreachable"] = str(exc)
    found["shot"] = page.screenshot()[:4]
    context.close()
    found["closed"] = page.is_closed()
    pw.stop()
    return found


def test_the_scraper_api_works_from_a_worker_thread(qtbot, server, tmp_path):
    box = {}

    def work():
        try:
            box["found"] = _scenario(server, tmp_path / "profile")
        except BaseException as exc:  # noqa: BLE001 - reported below
            import traceback

            box["error"] = traceback.format_exc()

    worker = threading.Thread(target=work, daemon=True)
    worker.start()
    qtbot.waitUntil(lambda: not worker.is_alive(), timeout=120_000)
    assert "error" not in box, box.get("error")
    found = box["found"]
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
    assert "given=1" in found["cookie_page"] and "UA-Test/1" in found["cookie_page"]
    assert {"given", "served"} <= set(found["cookies"])
    status, text = found["request"]
    assert status == 200 and "given=1" in text and "served=yes" in text and "UA-Test/1" in text
    assert found["missing"] == 404
    assert "net::" in found["unreachable"]
    assert found["shot"] == b"\x89PNG"
    assert found["closed"] is True


def test_the_scraper_falls_back_to_it_without_playwright(qtbot, monkeypatch):
    import external_scraper as es
    from noveldb.qt import webengine_browser

    monkeypatch.setattr(es, "_sync_playwright", None)
    assert isinstance(es.sync_playwright(), webengine_browser.Playwright)


def test_selectors():
    from noveldb.qt.webengine_browser import _steps

    assert _steps("button[type=submit]:visible") == [["css", "button[type=submit]"], ["visible"]]
    assert _steps('li:has-text("New") >> a') == [["css", "li"], ["hasText", "New"], ["css", "a"]]
    assert _steps('text="Exact"') == [["text", "Exact", True]]
    assert _steps("//div[@id='x']") == [["xpath", "//div[@id='x']"]]
