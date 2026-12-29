"""Chrome session integration. Only a disposable test browser and a loopback book are used."""
import re
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

import pytest

from noveldb.core import browser_install
from noveldb.core.events import CallbackEvents, CancelToken
from noveldb.core.external import cdp_browser as cdp, everyday_chrome as daily
from noveldb.core.external.browser_worker import BrowserWorker
from noveldb.core.jobs import JobDispatcher
from noveldb.core.queue.model import Job
from noveldb.core.settings.desktop_config import export_config, import_config
from noveldb.core.settings.model import AppSettings


def dispatch(folder, url, log, worker=None):
    settings = AppSettings()
    settings = replace(settings, sources=replace(settings.sources, signed_in_browser=True, regular_browser=True),
                       shared=replace(settings.shared, formats=("txt",), interval_min=0, interval_max=0,
                                      use_cache=False, max_retries=0, threads=2))
    owned = worker is None
    worker = worker or BrowserWorker()
    try:
        dispatcher = JobDispatcher(lambda: settings, None, worker, lambda job: CallbackEvents(log=log.append))
        return dispatcher(Job(url, source="reader", range_override="2-3", output_dir=str(folder)), CancelToken())
    finally:
        if owned:
            worker.shutdown()


def test_browser_setting_roundtrip():
    settings = AppSettings()
    assert not settings.sources.signed_in_browser
    settings = replace(settings, sources=replace(settings.sources, signed_in_browser=True, regular_browser=True))
    restored = import_config(export_config(settings))
    assert restored.sources.signed_in_browser and restored.sources.regular_browser


def test_unavailable_never_opens_profile(tmp_path, monkeypatch):
    monkeypatch.setattr(daily, "chrome_endpoint", lambda: "ws://127.0.0.1:1/devtools/browser/test")
    monkeypatch.setattr(browser_install, "launch_options", lambda *a: pytest.fail("app profile fallback"))
    with pytest.raises(RuntimeError, match="chrome://inspect"):
        dispatch(tmp_path, "https://example.org/book", [])


def test_open_chrome_setup(monkeypatch, tmp_path):
    from noveldb.core import chrome_setup
    from unittest.mock import Mock

    calls = []
    thread = Mock()
    monkeypatch.setattr(chrome_setup.tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(chrome_setup.threading, "Thread", thread)
    monkeypatch.setattr(browser_install, "chrome_candidates", lambda: [__file__])
    monkeypatch.setattr(browser_install.subprocess, "Popen", calls.append)
    assert browser_install.open_chrome_setup()
    guide, = tmp_path.glob("*.html")
    assert calls == [[__file__, "--new-window", guide.as_uri()]]
    content = guide.read_text(encoding="utf8")
    assert "chrome://inspect/#remote-debugging" in content and "Copy address" in content
    chrome, path, title, url = thread.call_args.kwargs["args"]
    assert chrome == __file__ and path == guide and title in content and url == browser_install.CHROME_SETUP_URL
    thread.return_value.start.assert_called_once()
    monkeypatch.setattr(browser_install, "chrome_candidates", lambda: [])
    assert not browser_install.open_chrome_setup()
    assert len(calls) == 1


@pytest.mark.parametrize("case", ["ok", "other_window", "changed_tab", "edited", "lost_focus"])
def test_setup_navigation_is_scoped_to_the_guide(case):
    from noveldb.core.chrome_setup import _navigate_bar
    from unittest.mock import Mock

    user, window, edit, value = Mock(), Mock(), Mock(), Mock()
    user.GetForegroundWindow.return_value = 2 if case == "other_window" else 1
    window.CurrentName = "Other tab" if case == "changed_tab" else "Setup - Chrome"
    edit.CurrentHasKeyboardFocus = True
    value.CurrentValue = "changed" if case == "edited" else "file:///test.html"

    def set_value(text):
        value.CurrentValue = text
        edit.CurrentHasKeyboardFocus = case != "lost_focus"

    value.SetValue.side_effect = set_value
    _navigate_bar(user, 1, window, "Setup", edit, value, "test.html", browser_install.CHROME_SETUP_URL)
    if case == "ok":
        value.SetValue.assert_called_once_with("chrome://inspect/#remote-debugging")
        assert [call.args[:3] for call in user.PostMessageW.call_args_list] == [(1, 256, 13), (1, 257, 13)]
    else:
        user.PostMessageW.assert_not_called()


def test_setup_wait_can_stop_without_launching_a_profile(monkeypatch):
    opened = []
    monkeypatch.setattr(browser_install, "open_chrome_setup", lambda: opened.append(True) or True)
    reader = daily.EverydayScraper()
    monkeypatch.setattr(daily, "chrome_endpoint", lambda: (_ for _ in ()).throw(RuntimeError(daily.SETUP)))
    updates = []

    def report(text):
        updates.append(text)
        reader._stop_requested = True

    with pytest.raises(RuntimeError, match="Stopped"):
        reader.start(status=report)
    assert opened == [True]
    assert updates[0].startswith("Waiting for Chrome setup (120s)")


def test_cancel_during_setup_is_not_a_failure(tmp_path, monkeypatch):
    def unavailable():
        raise RuntimeError(daily.SETUP)

    monkeypatch.setattr(daily, "chrome_endpoint", unavailable)
    monkeypatch.setattr(browser_install, "open_chrome_setup", lambda: False)
    token = CancelToken()
    settings = AppSettings()
    settings = replace(settings, sources=replace(settings.sources, signed_in_browser=True))
    worker = BrowserWorker()
    updates = []

    def report(text):
        updates.append(text)
        if text.startswith("Waiting for Chrome setup"):
            token.cancel()

    try:
        dispatcher = JobDispatcher(lambda: settings, None, worker, lambda job: CallbackEvents(status=report))
        result = dispatcher(Job("https://example.org/book", source="reader", output_dir=str(tmp_path)), token)
        assert result["cancelled"] and not result.get("error")
        assert any(text.startswith("Waiting for Chrome setup") for text in updates)
    finally:
        worker.shutdown()


def test_existing_chrome_session(tmp_path, monkeypatch):
    executable = browser_install.system_browser()[1]
    if not executable:
        pytest.skip("Chrome or Chromium required")
    logs, hits = [], []

    class Fixture(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            if self.path == "/proc/episode_list" and "TEST_SESSION" in self.headers.get("Cookie", ""):
                rows = "".join(f'<tr><td><i id="bookmark_{i}"></i>Chapter {i}</b></td></tr>'
                               for i in (101, 102, 103))
                self.wfile.write(rows.encode())

        def do_GET(self):
            hits.append(self.path)
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            if self.path == "/signin":
                self.send_header("Set-Cookie", "session=TEST_SESSION; HttpOnly; Path=/")
                body = "<title>Existing tab</title>"
            elif "TEST_SESSION" not in self.headers.get("Cookie", ""):
                body = "Signed out"
            elif self.path.startswith("/novel/"):
                body = '<meta property="og:title" content="Fixture">'
            elif self.path.startswith("/viewer/"):
                body = ('<div hidden>로그인이 필요한 회차입니다.</div>'
                        f"<script>fetch('/proc/viewer_data/{self.path.split('/')[-1]}')</script>")
            elif self.path.startswith("/proc/viewer_data/"):
                body = '{"s":[{"text":"Episode ' + self.path.split("/")[-1] + '"}]}'
            elif self.path == "/story":
                body = "<h1>Test</h1>" + "".join(
                    f'<a class="ep-a" href="/story/{n}-ep-{n}">{n}화</a>' for n in [3, 2, 1])
            else:
                text = "그녀는 창문을 열고 조용히 밖을 내다보았다. " * 20
                hidden = "힣" * 3000
                body = (f'<style>.unused{{display:none}}</style><article class="novel-reader">'
                        f'<p class="unused">{hidden}</p><section><div>{self.path} '
                        f'<span class="unused">{hidden}</span>{text}</div></section>'
                        '<aside><p>unrelated</p></aside></article>')
            self.end_headers()
            self.wfile.write(body.encode())

    with ThreadingHTTPServer(("127.0.0.1", 0), Fixture) as site, cdp.sync_playwright() as driver:
        Thread(target=site.serve_forever, daemon=True).start()
        origin = f"http://127.0.0.1:{site.server_port}"
        profile = tmp_path / "existing"
        context = driver.chromium.launch_persistent_context(profile, executable_path=executable, headless=True)
        tab = context.pages[0]
        tab.goto(origin + "/signin")
        active = tmp_path / "existing-custom" / "DevToolsActivePort"
        port, path = active.read_text().splitlines()
        monkeypatch.setattr(daily, "chrome_endpoint", lambda: f"ws://127.0.0.1:{port}{path}")
        monkeypatch.setattr(daily.EverydayScraper, "_is_bkr", staticmethod(lambda url: url.startswith(origin)))
        # Serve the production reader on the fixture host only for this test.
        content = (daily._extension_files() / "content.js").read_text(encoding="utf-8")
        (tmp_path / "content.js").write_text(re.sub(r'const domain = .*?;', 'const domain = "127.0.0.1";',
                                                    content), encoding="utf-8")
        monkeypatch.setattr(daily, "_extension_files", lambda: tmp_path)
        monkeypatch.setattr(browser_install, "launch_options", lambda *a: pytest.fail("app profile fallback"))
        worker = BrowserWorker()
        try:
            result = dispatch(tmp_path, origin + "/story", logs, worker)
            assert result["ok"], (result, logs, hits)
            assert sorted(h for h in hits if "-ep-" in h) == ["/story/2-ep-2", "/story/3-ep-3"]
            text = Path(result["outputs"][0]).read_text(encoding="utf-8")
            assert text.index("2-ep-2") < text.index("3-ep-3")
            assert "힣" not in text and "unrelated" not in text
            assert text.count("그녀는 창문을") == 40
            assert "TEST_SESSION" not in str(logs) + text
            assert tab.title() == "Existing tab" and context.pages == [tab]
            # A second provider uses the same approved connection. Route its
            # fixture URLs to loopback without replacing the provider parser.
            from noveldb.core.npia.ids import novel_url, SITE_URL

            goto = cdp.Page.goto

            def local(page, url, **kwargs):
                assert url.startswith(SITE_URL)
                kwargs.pop("referer", None)
                return goto(page, origin + "/" + url[len(SITE_URL):], **kwargs)

            monkeypatch.setattr(cdp.Page, "goto", local)
            monkeypatch.setattr(daily, "chrome_endpoint", lambda: pytest.fail("second approval"))
            result = dispatch(tmp_path, novel_url("433986"), logs, worker)
            assert result["ok"], (result, logs, hits)
            text = Path(result["outputs"][0]).read_text(encoding="utf-8")
            assert text.index("Episode 102") < text.index("Episode 103")
            assert "TEST_SESSION" not in str(logs) + text
            worker.disconnect_everyday().result(5)
            assert worker._everyday is None and tab.title() == "Existing tab" and context.pages == [tab]
        finally:
            worker.shutdown()
            site.shutdown()
