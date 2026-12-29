"""npia's browser fallback: a chapter the direct request cannot read is opened in the browser."""

import io
import json
import threading
import zipfile
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace

import pytest
import requests
from PIL import Image

from downloader_core import AccessBlockedError, DownloaderCore, RateLimitedError
from external_scraper import ExternalScraper
from noveldb.core.events import CallbackEvents
from noveldb.core.external.browser_worker import BrowserWorker
from noveldb.core.npia import pipeline
from noveldb.core.npia.ids import SITE_DOMAIN
from noveldb.core.npia.job import NpiaJob
from noveldb.core.settings.desktop_config import import_config
from noveldb.core.settings.model import AppSettings

GOOD = json.dumps({"s": [{"text": "from the browser"}]})


def test_browser_fallback_defaults_off_without_overriding_saved_choice():
    assert not AppSettings().npia.use_browser_fallback
    assert not import_config({}).npia.use_browser_fallback
    assert import_config({"use_browser_fallback": True}).npia.use_browser_fallback


class Scraper:
    """Stands in for ExternalScraper on the browser worker's thread."""

    def __init__(self, logger=None, answer=lambda url: GOOD):
        self._context = None
        self.answer = answer
        self.reads, self.cleaned, self.profiles = [], 0, []

    def use_profile(self, number, url=None):
        self.profiles.append(number)

    def npia_viewer_payload(self, chapter_url, chapter_name, book_url="", login_key=""):
        assert threading.current_thread().name == "browser-worker"
        self._context = object()
        self.reads.append((chapter_url, book_url, login_key))
        return self.answer(chapter_url)

    def cleanup(self):
        self.cleaned += 1


def run(tmp_path, monkeypatch, direct, answer=lambda url: GOOD, chapters=2, enabled=True, saved_key="", key="guest",
        session=None, formats=("txt",)):
    """`session`: chapters are rendered for real and their images requested with it."""
    class Downloader(DownloaderCore):
        def fetch_metadata(self, novel_id):
            return {"title": "Book", "author": "A"}

        def fetch_notice_ids(self, novel_id):
            return []

        def fetch_chapter_list(self, novel_id, **kwargs):
            return [{"id": str(i), "title": f"Chapter {i}"} for i in range(1, chapters + 1)]

        def download_chapter_content(self, chapter_id, max_retries, **options):
            if direct is None:
                return super().download_chapter_content(chapter_id, max_retries, **options)
            return direct(chapter_id)

    if session is None:
        monkeypatch.setattr(pipeline, "extract_chapter_content_and_images",
                            lambda content, *args, **kwargs: (f"<p>{content}</p>", [], 0))
    s = AppSettings()
    s = replace(s, shared=replace(s.shared, use_cache=False, formats=formats, interval_min=0, interval_max=0, threads=1),
                npia=replace(s.npia, include_notices=False, use_browser_fallback=enabled),
                secrets=replace(s.secrets, loginkey=saved_key))
    scraper = Scraper(answer=answer)
    worker = BrowserWorker(scraper_factory=lambda logger: scraper)
    logs = []
    try:
        result = NpiaJob("77", s, SimpleNamespace(session=session, loginkey=key), events=CallbackEvents(log=logs.append),
                         output_dir=str(tmp_path), downloader_factory=Downloader, browser=worker).run()
        worker.submit(lambda _s: None).result(5)
    finally:
        monkeypatch.setattr(scraper, "cleanup", lambda: None)
        worker.shutdown()
    return result, scraper, logs


def blocked(_id):
    raise AccessBlockedError("viewer access restricted")


@pytest.mark.parametrize("body", ["not JSON", "", "<html>error</html>"])
def test_bad_http_200_goes_straight_to_browser(tmp_path, monkeypatch, body):
    calls = []

    def post(url, **kwargs):
        calls.append(url)
        return SimpleNamespace(status_code=200, text=body if len(calls) == 1 else GOOD)

    session = requests.Session()
    monkeypatch.setattr(session, "post", post)
    result, scraper, logs = run(tmp_path, monkeypatch, None, chapters=1, session=session)
    assert result["ok"] and len(calls) == len(scraper.reads) == 1, logs
    assert not any("Retrying" in line or "Cooldown" in line for line in logs)


def test_bad_http_200_retries_when_browser_off(tmp_path, monkeypatch):
    responses = iter(["not JSON", GOOD])
    session = requests.Session()
    monkeypatch.setattr(session, "post", lambda *a, **kw: SimpleNamespace(status_code=200, text=next(responses)))
    result, scraper, logs = run(tmp_path, monkeypatch, None, chapters=1, session=session, enabled=False)
    assert result["ok"] and not scraper.reads, logs
    assert any("recovered on attempt 2" in line for line in logs)


@pytest.mark.parametrize("direct", [lambda _id: None, blocked])
def test_failed_chapters_are_read_in_the_browser(tmp_path, monkeypatch, direct):
    result, scraper, logs = run(tmp_path, monkeypatch, direct)
    assert result["ok"] and not result["warnings"], (result, logs)
    assert [r[0] for r in scraper.reads] == [f"https://{SITE_DOMAIN}/viewer/{i}" for i in (1, 2)]
    assert scraper.reads[0][1] == f"https://{SITE_DOMAIN}/novel/77"
    assert scraper.cleaned == 1  # the browser opened for this book is closed after it


@pytest.fixture
def image_server():
    """A local image host: `/a.png` is a picture, anything else is missing."""
    picture = io.BytesIO()
    Image.new("RGB", (32, 32), "red").save(picture, "PNG")
    requested = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            requested.append(self.path)
            body = picture.getvalue() if self.path == "/a.png" else b""
            self.send_response(200 if body else 404)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield SimpleNamespace(url=f"http://127.0.0.1:{server.server_port}", requested=requested)
    server.shutdown()
    server.server_close()
    thread.join(5)


def illustrated(url):
    return json.dumps({"s": [{"text": "from the browser"}, {"text": f'<img src="{url}">'}]})


def test_an_illustrated_chapter_read_in_the_browser_keeps_its_image(tmp_path, monkeypatch, image_server):
    with requests.Session() as session:
        result, scraper, logs = run(tmp_path, monkeypatch, lambda _id: None, chapters=1, session=session,
                                    formats=("epub",), answer=lambda url: illustrated(image_server.url + "/a.png"))
    assert result["ok"] and not result["warnings"], (result, logs)
    assert len(scraper.reads) == 1 and image_server.requested == ["/a.png"]
    epub = next(path for path in result["outputs"] if path.endswith(".epub"))
    with zipfile.ZipFile(epub) as book:
        images = [name for name in book.namelist() if "/Images/" in name]
        assert len(images) == 1, book.namelist()
        with Image.open(io.BytesIO(book.read(images[0]))) as image:
            assert image.size == (32, 32)
        name = images[0].rsplit("/", 1)[-1]
        chapter = next(text for text in (book.read(n).decode("utf-8") for n in book.namelist() if n.endswith(".xhtml"))
                       if "from the browser" in text)
        assert f"Images/{name}" in chapter


def test_a_missing_image_does_not_lose_the_chapter_read_in_the_browser(tmp_path, monkeypatch, image_server):
    with requests.Session() as session:
        result, _scraper, logs = run(tmp_path, monkeypatch, lambda _id: None, chapters=1, session=session,
                                     answer=lambda url: illustrated(image_server.url + "/gone.png"))
    assert result["ok"] and result["warnings"] == ["1 image(s) failed"], (result, logs)
    assert not result["raw"]["failed_chapters"]


def test_the_browser_stays_closed_when_it_is_not_needed_or_off(tmp_path, monkeypatch):
    _result, scraper, _logs = run(tmp_path, monkeypatch, lambda _id: GOOD)
    assert scraper.reads == [] and scraper.cleaned == 0
    result, scraper, _logs = run(tmp_path, monkeypatch, lambda _id: None, enabled=False)
    assert scraper.reads == [] and len(result["raw"]["failed_chapters"]) == 2


def test_a_rate_limit_is_not_retried_in_the_browser(tmp_path, monkeypatch):
    def limited(_id):
        raise RateLimitedError("HTTP 429")

    result, scraper, _logs = run(tmp_path, monkeypatch, limited)
    assert scraper.reads == []
    assert len(result["raw"]["blocked_chapters"]) == 1


def test_browser_login_notice_stops_the_queue(tmp_path, monkeypatch):
    result, scraper, logs = run(tmp_path, monkeypatch, lambda _id: None, answer=blocked)
    assert len(scraper.reads) == len(result["raw"]["blocked_chapters"]) == 1, logs
    assert any("viewer access restricted" in line for line in logs)


def test_the_browser_is_left_alone_after_misses_in_a_row(tmp_path, monkeypatch):
    _result, scraper, _logs = run(tmp_path, monkeypatch, lambda _id: None, answer=lambda url: None, chapters=6)
    assert len(scraper.reads) == NpiaJob.BROWSER_MISSES
    # A chapter that is read in between starts the count again.
    _result, scraper, _logs = run(tmp_path, monkeypatch, lambda _id: None, chapters=6,
                                  answer=lambda url: GOOD if url.endswith("/3") else "{}")
    assert len(scraper.reads) == 6


def test_only_an_account_key_goes_to_the_browser(tmp_path, monkeypatch):
    _result, scraper, _logs = run(tmp_path, monkeypatch, lambda _id: None, saved_key="mine", key="mine")
    assert scraper.reads[0][2] == "mine"
    _result, scraper, _logs = run(tmp_path, monkeypatch, lambda _id: None, saved_key="", key="guest")
    assert scraper.reads[0][2] == ""


class Cookies:
    def __init__(self, *cookies):
        self.jar = {(c["name"], c["domain"]): dict(c) for c in cookies}

    def cookies(self, urls=None):
        return [dict(c) for c in self.jar.values()]

    def add_cookies(self, cookies):
        for c in cookies:
            if c.get("expires") == 1:
                self.jar.pop((c["name"], c["domain"]), None)
            else:
                self.jar[(c["name"], c["domain"])] = dict(c)


@pytest.mark.parametrize("own", [True, False])
def test_the_profile_gets_its_own_session_back(monkeypatch, own):
    scraper = ExternalScraper(logger=lambda text: None)
    cookie = {"name": "LOGINKEY", "value": "profile", "domain": "." + SITE_DOMAIN, "path": "/", "expires": -1}
    scraper._context = Cookies(*([cookie] if own else []))
    monkeypatch.setattr(scraper, "_start_npia_browser", lambda url: True)
    during = []

    def respond(*_args):
        during.extend(c["value"] for c in scraper._context.cookies())
        raise RuntimeError("page crashed")

    monkeypatch.setattr(scraper, "_npia_viewer_response", respond)
    with pytest.raises(RuntimeError):
        scraper.npia_viewer_payload("u", "n", "", "account")
    assert during == ["account"]
    assert [c["value"] for c in scraper._context.cookies()] == (["profile"] if own else [])
    scraper._context = None
