"""npia's browser fallback: a chapter the direct request cannot read is opened in the browser."""

import json
import threading
from dataclasses import replace
from types import SimpleNamespace

import pytest

from downloader_core import AccessBlockedError, RateLimitedError
from external_scraper import ExternalScraper
from noveldb.core.events import CallbackEvents
from noveldb.core.external.browser_worker import BrowserWorker
from noveldb.core.npia import pipeline
from noveldb.core.npia.ids import SITE_DOMAIN
from noveldb.core.npia.job import NpiaJob
from noveldb.core.settings.model import AppSettings

GOOD = json.dumps({"s": [{"text": "from the browser"}]})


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


def run(tmp_path, monkeypatch, direct, answer=lambda url: GOOD, chapters=2, enabled=True, saved_key="", key="guest"):
    class Downloader:
        stop_signal = False

        def __init__(self, auth, log):
            pass

        def fetch_metadata(self, novel_id):
            return {"title": "Book", "author": "A"}

        def fetch_notice_ids(self, novel_id):
            return []

        def fetch_chapter_list(self, novel_id, **kwargs):
            return [{"id": str(i), "title": f"Chapter {i}"} for i in range(1, chapters + 1)]

        def download_chapter_content(self, chapter_id, max_retries):
            return direct(chapter_id)

    monkeypatch.setattr(pipeline, "extract_chapter_content_and_images",
                        lambda content, *args, **kwargs: (f"<p>{content}</p>", [], 0))
    s = AppSettings()
    s = replace(s, shared=replace(s.shared, use_cache=False, formats=("txt",), interval_min=0, interval_max=0, threads=1),
                npia=replace(s.npia, include_notices=False, use_browser_fallback=enabled),
                secrets=replace(s.secrets, loginkey=saved_key))
    scraper = Scraper(answer=answer)
    worker = BrowserWorker(scraper_factory=lambda logger: scraper)
    logs = []
    try:
        result = NpiaJob("77", s, SimpleNamespace(session=None, loginkey=key), events=CallbackEvents(log=logs.append),
                         output_dir=str(tmp_path), downloader_factory=Downloader, browser=worker).run()
        worker.submit(lambda _s: None).result(5)
    finally:
        monkeypatch.setattr(scraper, "cleanup", lambda: None)
        worker.shutdown()
    return result, scraper, logs


def blocked(_id):
    raise AccessBlockedError("viewer access restricted")


@pytest.mark.parametrize("direct", [lambda _id: None, blocked])
def test_failed_chapters_are_read_in_the_browser(tmp_path, monkeypatch, direct):
    result, scraper, logs = run(tmp_path, monkeypatch, direct)
    assert result["ok"] and not result["warnings"], (result, logs)
    assert [r[0] for r in scraper.reads] == [f"https://{SITE_DOMAIN}/viewer/{i}" for i in (1, 2)]
    assert scraper.reads[0][1] == f"https://{SITE_DOMAIN}/novel/77"
    assert scraper.cleaned == 1  # the browser opened for this book is closed after it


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