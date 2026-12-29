import json
from dataclasses import replace

import pytest

from external_scraper import ExternalScraper
from noveldb.core.external.job import AppSettings, ExternalJob
from noveldb.core.settings.desktop_config import export_config, import_config
from noveldb.core.text import extract_chapter_content_and_images


DOMAIN = "\u0062\u006f\u006f\u006b\u006b\u006f\u0072.com"
URL = f"https://020.{DOMAIN}/story"
PROSE = "그녀는 창문을 열고 조용히 밖을 내다보았다. " * 20


@pytest.mark.parametrize("case", ["missing", "hidden", "unloaded", "unrelated", "readable", "delayed", "replaced", "short"])
def test_bkr_no_picture_without_visible_reader_image(case):
    import shutil
    import subprocess
    from noveldb.core.external.extension_reader import _extension_files

    node = shutil.which("node")
    if not node:
        pytest.skip("Node required to exercise the bundled reader")
    script = (_extension_files() / "content.js").read_text(encoding="utf8")
    fixture = r"""
const mode = process.argv[2];
global.location = {hostname: process.argv[3], pathname: "/1-ep-test"};
let now = 0;
Date.now = () => now;
global.setTimeout = (fn, ms) => { now += ms; fn(); };
const element = {closest: () => null, getClientRects: () => [{}], checkVisibility: () => true};
const prose = {...element, tagName:"P", querySelector: () => null, get innerText() {
    if (mode === "short") return "봄 눈 밤 별 ".repeat(20);
    if (mode === "replaced" && now >= 20000 && now < 25000) return "";
    return mode === "readable" || (mode === "delayed" && now >= 24000) ? "가".repeat(80) : "각".repeat(300);
}};
const article = {...element, querySelector: () => prose, querySelectorAll: () => [prose]};
const control = {getClientRects: () => [{}], checkVisibility: () => true, textContent:"question"};
const img = {...control, tagName:"IMG", src:"data:image/png;base64,AA==",
    naturalWidth:mode === "unloaded" ? 0 : 300, checkVisibility: () => mode !== "hidden",
    getBoundingClientRect: () => ({width:300, height:200})};
const root = {
    querySelector: key => key.includes(" img") ? (mode === "missing" ? null : img) : control,
    querySelectorAll: key => mode === "missing" ? [] : [img]
};
global.document = {body:root, querySelectorAll: () => [article], querySelector: key =>
    ["unrelated", "delayed", "replaced"].includes(mode) ? null : root};
global.chrome = {runtime:{sendMessage: msg => {
    if (msg.op === "hello") return {id:"test"};
    console.log(msg.reason || msg.op, now);
    process.exit(0);
}}};
"""
    result = subprocess.run([node, "-", case, DOMAIN], input=(fixture + script).encode(),
                            capture_output=True, timeout=5, check=True)
    outcome, elapsed = result.stdout.split()
    assert outcome == (b"result" if case in ("readable", "delayed", "short") else b"scrambled")
    expected = {"readable": 0, "short": 0, "delayed": 24000, "replaced": 55000}.get(case, 30000)
    assert expected <= int(elapsed) < expected + 700


def test_cancelled_hidden_reader_close_skips_session_relaunch(monkeypatch):
    import subprocess
    from types import SimpleNamespace

    from noveldb.core.external import extension_reader

    monkeypatch.setattr(extension_reader.sys, "platform", "linux")
    waits = []
    calls = []

    class Process:
        pid = 1234

        def poll(self):
            return None

        def wait(self, timeout):
            waits.append(timeout)
            if len(waits) == 1:
                raise subprocess.TimeoutExpired("reader", timeout)

        def terminate(self):
            calls.append("terminate")

    window = object.__new__(extension_reader.ExtensionReaderWindow)
    window.scraper = SimpleNamespace(log=lambda message: calls.append(message))
    window.process = Process()
    window.server = None
    window.thread = None
    window.profile = SimpleNamespace(cleanup=lambda: calls.append("cleanup"))
    window._return_cookies = lambda: calls.append("cookies")
    window.close(cancelled=True)

    assert waits == [0.5, 0.5]
    assert calls == ["terminate", "cleanup"]


def test_bkr_stop_uses_fast_close_for_each_hidden_reader(monkeypatch):
    from noveldb.core.external import extension_reader

    calls = []

    class Window:
        def close(self, *, cancelled=False):
            calls.append(cancelled)

    monkeypatch.setattr(extension_reader, "ExtensionReaderWindow", Window)
    reader = ExternalScraper()
    reader._bkr_extension_windows = [Window(), Window()]
    reader._bkr_extension_window = reader._bkr_extension_windows[0]
    reader._stop_requested = True
    reader.close_bkr_reader()
    assert calls == [True, True]


def test_bkr_hidden_reader_leaves_picture_retries_to_chapter_setting(monkeypatch):
    reader = ExternalScraper()
    monkeypatch.setattr(reader, "_bkr_wait", lambda seconds=0: pytest.fail("unexpected fixed wait"))

    class Window:
        fresh = True
        last_error = ""
        calls = 0

        def read(self, url):
            self.calls += 1
            self.last_error = reader._BKR_PICTURE_MESSAGE
            return None

    window = Window()
    assert reader._bkr_read_hidden_with_retries(window, URL + "/1-ep-1", "1화") is None
    assert window.calls == 1


def test_bkr_hidden_reader_does_not_retry_a_site_limit(monkeypatch):
    reader = ExternalScraper()
    monkeypatch.setattr(reader, "_bkr_wait", lambda seconds=0: pytest.fail("unexpected wait"))

    class Window:
        fresh = True
        last_error = ""
        calls = 0

        def read(self, url):
            self.calls += 1
            self.last_error = reader._BKR_LIMIT_MESSAGE
            return None

    window = Window()
    assert reader._bkr_read_hidden_with_retries(window, URL + "/1-ep-1", "1화") is None
    assert window.calls == 1


def test_bkr_hidden_reader_restarts_a_stalled_browser_before_retry():
    reader = ExternalScraper()

    class Window:
        fresh = True
        last_error = 'The hidden reader did not open the episode.'
        restarts = 0

        def restart(self):
            self.restarts += 1
            self.last_error = ''

        def read(self, _url):
            return [{"text": PROSE}]

    window = Window()
    assert reader._bkr_read_hidden_with_retries(window, URL + "/1-ep-1", "1\uD654")
    assert window.restarts == 1


def test_bkr_hidden_reader_refreshes_after_scrambled_prose():
    reader = ExternalScraper()

    class Window:
        fresh = True
        last_error = reader._BKR_SCRAMBLED_MESSAGE
        resets = 0

        def reset_fresh(self):
            self.resets += 1
            self.last_error = ""

        def read(self, _url):
            return [{"text": PROSE}]

    window = Window()
    assert reader._bkr_read_hidden_with_retries(window, URL + "/1-ep-1", "1\uD654")
    assert window.resets == 1


@pytest.mark.parametrize("reason", [
    ExternalScraper._BKR_PICTURE_MESSAGE,
    ExternalScraper._BKR_SCRAMBLED_MESSAGE,
])
def test_bkr_single_reader_failure_does_not_block_configured_retries(reason):
    reader = ExternalScraper()
    reader._playwright = object()

    class Window:
        fresh = True
        last_error = ""

        def read(self, _url):
            self.last_error = reason
            return None

    reader._bkr_extension_window = Window()
    assert reader._bkr_parse_chapter(URL + "/1-ep-1", "1\uD654") is None
    assert reader.abort_reason == ""


def test_bkr_scrambled_prose_marks_reader_for_fresh_retry():
    reader = ExternalScraper()
    reader._playwright = object()

    class Window:
        fresh = True
        last_error = ""

        def read(self, _url):
            return [{"text": "각" * 300}]

    reader._bkr_extension_window = Window()
    assert reader._bkr_parse_chapter(URL + "/1-ep-1", "1\uD654") is None
    assert reader._bkr_extension_window.last_error == reader._BKR_SCRAMBLED_MESSAGE
    assert reader.abort_reason == ""


def test_bkr_configured_ten_retries_are_used_after_a_picture_failure():
    import queue
    from types import SimpleNamespace

    from external_dialog import ExternalNovelDialog

    attempts = []
    logs = []

    def retry(_index, _chapter, **_kwargs):
        attempts.append(1)
        return {"chapterName": "5\uD654", "contentText": PROSE} if len(attempts) == 10 else None

    scraper = SimpleNamespace(
        _context=True, abort_reason="",
        parse_chapter_batch=lambda chapters, **kwargs: [None] * len(chapters),
        parse_chapter=retry, close_bkr_reader=lambda: None,
    )
    dialog = SimpleNamespace(
        _scraper=scraper, _book_data={"_bkr": True}, _downloading=True,
        _download_cancelled=False, _chapter_results=[], _msg_queue=queue.Queue(),
        _apply_scraper_options=lambda: None,
        _sleep_while_downloading=lambda _seconds: True, _log=logs.append,
    )
    ExternalNovelDialog._do_download(
        dialog, [{"name": "5\uD654"}], 0, 1, 0, num_threads=4, retry_passes=10)
    assert len(attempts) == 10
    assert any("retry 10/10" in message for message in logs)
    assert not any("Failed after 10 retries" in message for message in logs)


@pytest.mark.parametrize("brand", ["HeadlessChrome", "Chrome"])
def test_bkr_headless_reader_route_is_temporary(brand):
    api = pytest.importorskip("playwright.sync_api")
    original = f"Mozilla/5.0 {brand}/132.0.0.0 Safari/537.36"
    seen = []

    def respond(route):
        headers = route.request.all_headers()
        ua = headers["user-agent"]
        seen.append(ua)
        # The site serves decoy text unless the client hints match regular
        # Chrome and a language is sent.
        headless = ("HeadlessChrome" in ua or "HeadlessChrome" in headers.get("sec-ch-ua", "")
                    or not headers.get("accept-language"))
        if "/1-ep-" in route.request.url:
            assert '"Google Chrome"' in headers["sec-ch-ua"]
        text = "힣" * 500 if headless else PROSE
        route.fulfill(content_type="text/html; charset=utf-8", body=f'<article class="novel-reader"><p>{text}</p></article>')

    with api.sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        context = browser.new_context(user_agent=original)
        context.route("**/*", respond)
        page = context.new_page()
        reader = ExternalScraper()
        for n in (1, 2):
            chapter = reader._bkr_parse_chapter(f"{URL}/1-ep-{n}", str(n), page)
            assert chapter and chapter["contentText"] == PROSE.strip()
        page.goto(URL)
        assert seen == [original.replace("HeadlessChrome/", "Chrome/")] * 2 + [original]
        browser.close()


def test_bkr_identity_matches_real_chrome_brands():
    # Real Chrome 158 sends exactly this list; the site rejects made-up ones.
    assert ExternalScraper._bkr_chrome_brands(158) == [
        ("Chromium", "158"), ("Not.A/Brand", "24"), ("Google Chrome", "158")]
    assert ExternalScraper._bkr_chrome_brands(141) == [
        ("Google Chrome", "141"), ("Not?A_Brand", "8"), ("Chromium", "141")]
    headless = {"brands": [{"brand": "HeadlessChrome", "version": "148"}, {"brand": "Chromium", "version": "148"},
                           {"brand": "Not/A)Brand", "version": "99"}], "platform": "Windows"}
    identity = ExternalScraper._bkr_identity("Mozilla/5.0 HeadlessChrome/148.0.1.2 Safari/537.36", headless)
    assert identity["userAgent"] == "Mozilla/5.0 Chrome/148.0.1.2 Safari/537.36"
    assert identity["acceptLanguage"]
    assert [b["brand"] for b in identity["userAgentMetadata"]["brands"]] == ["Google Chrome", "Chromium", "Not/A)Brand"]
    fallback = ExternalScraper._bkr_identity("Mozilla/5.0 HeadlessChrome/158.0.0.0 Safari/537.36")
    assert fallback["userAgentMetadata"]["brands"][1] == {"brand": "Not.A/Brand", "version": "24"}


def test_bkr_prose_and_image_references():
    reader = ExternalScraper()
    reader._book_data = {"coverUrl": URL + "/cover.jpg"}
    assert reader._bkr_build_chapter("1화", []) is None
    assert reader._bkr_build_chapter("1화", [{"text": "댓글을 불러오는 중"}]) is None
    assert reader._bkr_build_chapter("1화", [{"text": "쭚봇퉘튑밊" * 100}]) is None
    image = {"url": URL + "/page.jpg"}
    result = reader._bkr_build_chapter("1화", [
        {"text": PROSE}, {"url": URL + "/cover.jpg?w=160"}, image, image,
    ])
    assert result["_bkrProse"] and result["contentText"] == PROSE
    assert result["images"] == [image]
    assert result["contentHtml"].count("<img") == 1
    assert "cover.jpg" not in result["contentHtml"]


@pytest.mark.parametrize("enabled,everywhere,url,expected", [
    (False, True, URL, False),
    (True, False, URL, True),
    (True, False, f"https://{DOMAIN}.example.org/story", False),
    (True, True, "https://example.org/story", True),
])
def test_skip_scope_survives_transfer(enabled, everywhere, url, expected):
    settings = AppSettings()
    images = replace(settings.images, skip_chapter_images=enabled, skip_images_all_sites=everywhere)
    restored = import_config(export_config(replace(settings, images=images)))
    job = ExternalJob(url, restored)
    job._book_data = {"bookUrl": url}
    assert job._skip_chapter_images() is expected


def test_export_filters_chapters_without_changing_cached_data(tmp_path):
    settings = import_config({"skip_chapter_images": True})
    job = ExternalJob(URL, settings, output_dir=str(tmp_path))
    job._book_data = {"bookUrl": URL, "_bkr": True, "coverUrl": URL + "/cover.jpg"}
    job._var_number_chapters.set(True)
    assert job._numbered_title(1, "1화") == "1화"
    chapter = {"contentHtml": '<p>Story</p><img src="a.jpg"/>', "images": [{"url": "a.jpg"}]}
    job._chapter_results = [chapter]
    assert job._without_chapter_images(chapter) == {"contentHtml": "<p>Story</p>", "images": []}
    assert chapter["images"] and "<img" in chapter["contentHtml"]
    assert job._preferred_external_cover(job._book_data, [chapter])[0] == URL + "/cover.jpg"


def test_npia_skip_retains_surrounding_text():
    payload = json.dumps({"s": [{"text": 'before<img src="https://example.org/a.jpg"/>after'}]})
    markup, images, failures = extract_chapter_content_and_images(
        payload, None, None, False, 80, "JPEG", print, lambda: 1, skip_images=True)
    assert markup == "<p>beforeafter</p>"
    assert not images and not failures


def test_bkr_reloads_incomplete_list_and_never_returns_preview(monkeypatch):
    api = pytest.importorskip("playwright.sync_api")
    with api.sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page()
        reader = ExternalScraper()
        reader._page = page
        monkeypatch.setattr(reader, "_bkr_wait", lambda *args: True)
        preview = ('<script data-page="app" type="application/json">{"props":{"episodesTotal":2}}</script>'
                   '<a class="ep-a" href="/story/2-ep-2">2\uD654</a>')
        full = preview + '<a class="ep-a" href="/story/1-ep-1">1\uD654</a>'
        replies = iter([preview, full, preview, preview, preview])
        page.route("**/*", lambda route: route.fulfill(body=next(replies), content_type="text/html; charset=utf-8"))
        monkeypatch.setattr(reader, "_open_book_page", lambda url: bool(page.goto(url)))
        book = reader._bkr_parse_book(URL)
        assert [row["name"] for row in book["chapters"]] == ["1\uD654", "2\uD654"]
        assert reader._bkr_parse_book(URL) is None
        browser.close()


def test_bkr_book_verification_stops_reloads_and_explains_missing_list(monkeypatch):
    api = pytest.importorskip("playwright.sync_api")
    with api.sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page()
        reader = ExternalScraper()
        reader._page = page
        monkeypatch.setattr(reader, "_bkr_wait", lambda *args: True)
        monkeypatch.setattr(page, "wait_for_timeout", lambda ms: None)
        loads = []

        def respond(route):
            loads.append(route.request.url)
            route.fulfill(content_type="text/html; charset=utf-8", body=(
                "<main role='status'>\uC790\uB3D9 \uC218\uC9D1 \uD504\uB85C\uADF8\uB7A8\uC778\uC9C0 "
                "\uD655\uC778\uD558\uACE0 \uC788\uC2B5\uB2C8\uB2E4</main>"))

        page.route("**/*", respond)
        monkeypatch.setattr(reader, "_open_book_page", lambda url: bool(page.goto(url)))
        assert reader._bkr_parse_book(URL) is None
        assert reader.abort_reason == "Reader verification is required before the episode list is available."
        assert len(loads) == 1
        browser.close()


@pytest.mark.parametrize("kind,puzzle", [
    ("symbols", '<p>Flower → Fish → Moon</p><img id="im" width="100" height="100" '
     'src="data:image/gif;base64,R0lGODlhAQABAAD/ACwAAAAAAQABAAACADs=" />'),
    ("slider", '<div data-bk-puzzle><button aria-label="\uC870\uAC01 \uBC00\uAE30">'
     '\uC870\uAC01\uC744 \uC624\uB978\uCABD\uC73C\uB85C \uB04C\uC5B4\uC11C '
     '\uB9DE\uCD94\uC138\uC694</button></div>'),
])
def test_bkr_book_notice_does_not_preempt_visible_picture_check(monkeypatch, kind, puzzle):
    api = pytest.importorskip("playwright.sync_api")
    with api.sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page()
        reader = ExternalScraper()
        reader._page = page
        notice = ("\uC790\uB3D9 \uC218\uC9D1 \uD504\uB85C\uADF8\uB7A8\uC778\uC9C0 "
                  "\uD655\uC778\uD558\uACE0 \uC788\uC2B5\uB2C8\uB2E4")
        challenge = f'<main role="status">{notice}{puzzle}</main>'
        listing = ('<script data-page="app" type="application/json">'
                   '{"props":{"episodesTotal":1}}</script>'
                   '<a class="ep-a" href="/story/1-ep-1">1\uD654</a>')
        page.route("**/*", lambda route: route.fulfill(
            body=challenge, content_type="text/html; charset=utf-8"))
        monkeypatch.setattr(reader, "_open_book_page", lambda url: bool(page.goto(url)))
        attempts = []

        def solve(target):
            attempts.append(kind)
            target.set_content(listing)
            return True

        monkeypatch.setattr(reader, "_bkr_try_symbols" if kind == "symbols" else
                            "_bkr_try_puzzle", solve)
        book = reader._bkr_parse_book(URL)
        assert attempts == [kind]
        assert book and len(book["chapters"]) == 1
        assert not reader.abort_reason
        browser.close()


def test_bkr_reloads_scrambled_episode_before_advancing(monkeypatch):
    api = pytest.importorskip("playwright.sync_api")
    with api.sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page()
        reader = ExternalScraper()
        monkeypatch.setattr(reader, "_bkr_wait", lambda *args: True)
        monkeypatch.setattr(page, "wait_for_timeout", lambda ms: None)
        replies = iter(["\ud7a3" * 500, PROSE])
        page.route("**/*", lambda route: route.fulfill(
            body=f'<article class="novel-reader"><p>{next(replies)}</p></article>',
            content_type="text/html; charset=utf-8"))
        result = reader._bkr_parse_chapter(URL + "/957-ep-123", "957", page)
        assert result["contentText"] == PROSE.strip()
        browser.close()


def test_bkr_bot_check_stops_the_download_instead_of_retrying(monkeypatch):
    # The site shows a bot-check notice instead of the reader: say so once and read no more episodes.
    api = pytest.importorskip("playwright.sync_api")
    with api.sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page()
        reader = ExternalScraper()
        monkeypatch.setattr(reader, "_bkr_wait", lambda *args: True)
        monkeypatch.setattr(page, "wait_for_timeout", lambda ms: None)
        loads = []

        def respond(route):
            loads.append(route.request.url)
            route.fulfill(content_type="text/html; charset=utf-8", body=(
                "<main><div>자동 수집 프로그램인지 "
                "확인하고 있습니다</div></main>"))

        page.route("**/*", respond)
        assert reader._bkr_parse_chapter(URL + "/1-ep-1", "1", page) is None
        assert reader.abort_reason == ExternalScraper._BKR_BOT_CHECK_MESSAGE
        assert reader._bkr_parse_chapter(URL + "/1-ep-2", "2", page) is None
        assert len(loads) == 1
        browser.close()


def test_bkr_scrambled_reader_stops_after_one_episode(monkeypatch):
    api = pytest.importorskip("playwright.sync_api")
    with api.sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page()
        reader = ExternalScraper()
        monkeypatch.setattr(reader, "_bkr_wait", lambda *args: True)
        monkeypatch.setattr(page, "wait_for_timeout", lambda ms: None)
        loads = []

        def respond(route):
            loads.append(route.request.url)
            route.fulfill(content_type="text/html; charset=utf-8", body=(
                '<article class="novel-reader"><p>' + "\uD7A3" * 500 + '</p></article>'))

        page.route("**/*", respond)
        assert reader._bkr_parse_chapter(URL + "/1-ep-1", "1", page) is None
        assert reader.abort_reason == reader._BKR_SCRAMBLED_MESSAGE
        assert reader._bkr_parse_chapter(URL + "/1-ep-2", "2", page) is None
        assert len(loads) == 2
        browser.close()


def test_bkr_hidden_reader_refreshes_a_scrambled_session(monkeypatch):
    from noveldb.core.external import extension_reader

    created = []

    class FakeWindow:
        def __init__(self, _scraper, *, fresh=False):
            self.fresh = fresh
            self.last_error = ''
            self.closed = False
            self.reset_count = 0
            created.append(self)

        def read(self, _url):
            if self.fresh:
                return [{"text": PROSE}]
            self.last_error = ExternalScraper._BKR_SCRAMBLED_MESSAGE
            return None

        def close(self):
            self.closed = True

        def reset_fresh(self):
            self.fresh = True
            self.last_error = ''
            self.reset_count += 1

    monkeypatch.setattr(extension_reader, 'ExtensionReaderWindow', FakeWindow)
    reader = ExternalScraper()
    reader._playwright = object()
    chapter = reader._bkr_parse_chapter(URL + '/1-ep-1', '1')
    assert chapter['contentText'] == PROSE
    assert not reader.abort_reason
    assert len(created) == 1 and created[0].fresh
    assert created[0].reset_count == 1
    reader.close_bkr_reader()
    assert created[0].closed


def test_bkr_hidden_readers_process_a_batch_concurrently(monkeypatch):
    import threading
    from noveldb.core.external import extension_reader

    together = threading.Barrier(3)
    created = []

    class FakeWindow:
        def __init__(self, _scraper, *, fresh=False):
            self.fresh = fresh
            self.last_error = ''
            self.closed = False
            created.append(self)

        def read(self, _url):
            if not self.fresh:
                together.wait(timeout=3)
                self.last_error = ExternalScraper._BKR_SCRAMBLED_MESSAGE
                return None
            return [{'text': PROSE}]

        def reset_fresh(self):
            self.fresh = True
            self.last_error = ''

        def close(self):
            self.closed = True

    monkeypatch.setattr(extension_reader, 'ExtensionReaderWindow', FakeWindow)
    reader = ExternalScraper()
    reader._book_data = {'_bkr': True}
    reader._playwright = object()
    chapters = [{'url': URL + f'/{i}-ep-{i}', 'name': str(i)} for i in range(1, 4)]
    reported = []
    result = reader.parse_chapter_batch(
        chapters, interval=0, interval_max=0,
        success_callback=lambda index, chapter: reported.append((index, chapter['chapterName'])))
    assert [chapter['chapterName'] for chapter in result] == ['1', '2', '3']
    assert sorted(reported) == [(0, '1'), (1, '2'), (2, '3')]
    assert len(created) == 3 and all(window.fresh for window in created)
    assert not reader.abort_reason
    reader.close_bkr_reader()
    assert all(window.closed for window in created)


def test_bkr_hidden_readers_start_together_with_a_long_batch_interval(monkeypatch):
    import threading
    from noveldb.core.external import extension_reader

    together = threading.Barrier(4)

    class FakeWindow:
        def __init__(self, _scraper):
            self.last_error = ''
            self.fresh = True

        def read(self, _url):
            together.wait(timeout=2)
            return [{'text': PROSE}]

        def close(self):
            pass

    monkeypatch.setattr(extension_reader, 'ExtensionReaderWindow', FakeWindow)
    reader = ExternalScraper()
    reader._book_data = {'_bkr': True}
    reader._playwright = object()
    chapters = [{'url': URL + f'/{i}-ep-{i}', 'name': str(i)} for i in range(1, 5)]
    result = reader.parse_chapter_batch(chapters, interval=3, interval_max=7)
    assert [chapter['chapterName'] for chapter in result] == ['1', '2', '3', '4']
    reader.close_bkr_reader()


@pytest.mark.parametrize("reason", [
    ExternalScraper._BKR_PICTURE_MESSAGE,
    ExternalScraper._BKR_SCRAMBLED_MESSAGE,
    'The hidden reader did not open the episode.',
])
def test_bkr_retryable_failure_does_not_cancel_other_parallel_readers(monkeypatch, reason):
    from noveldb.core.external import extension_reader

    class Window:
        def __init__(self, _scraper):
            self.last_error = ""
            self.fresh = True

        def read(self, url):
            if "/2-ep-" in url:
                self.last_error = reason
                return None
            return [{"text": PROSE}]

        def close(self):
            pass

    monkeypatch.setattr(extension_reader, "ExtensionReaderWindow", Window)
    reader = ExternalScraper()
    reader._book_data = {"_bkr": True}
    reader._playwright = object()
    chapters = [{"url": URL + f"/{i}-ep-{i}", "name": str(i)} for i in range(1, 5)]
    result = reader.parse_chapter_batch(chapters, interval=3, interval_max=7)
    assert [bool(chapter) for chapter in result] == [True, False, True, True]
    assert reader.abort_reason == ""
    reader.close_bkr_reader()


def test_bkr_hidden_reader_bridge_accepts_only_the_current_episode():
    import threading
    from noveldb.core.external.extension_reader import ExtensionReaderWindow

    reader = ExternalScraper()
    window = object.__new__(ExtensionReaderWindow)
    window.scraper = reader
    window.lock = threading.RLock()
    first = URL + '/1-ep-1'
    window.task = {'id': 'first', 'url': first, 'event': threading.Event(),
                   'seen': threading.Event(), 'result': None, 'error': ''}
    assert window._request({'op': 'hello', 'source': 'https://example.org', 'url': first}) == {}
    assert window._request({'op': 'hello', 'source': first}) == {'id': 'first', 'done': False}
    assert window.task['seen'].is_set()
    assert window._request({'op': 'result', 'source': URL + '/2-ep-2',
                            'id': 'first', 'parts': [{'text': PROSE}]}) == {}
    assert not window.task['event'].is_set()
    assert window._request({'op': 'result', 'source': first, 'id': 'first',
                            'parts': [{'text': PROSE}]}) == {}
    assert window.task['result'] == [{'text': PROSE}]
    assert window.task['event'].is_set()
    window.task = {'id': 'second', 'url': URL + '/2-ep-2', 'event': threading.Event(),
                   'seen': threading.Event(), 'result': None, 'error': ''}
    assert window._request({'op': 'next', 'source': first, 'id': 'first'}) == {
        'id': 'second', 'url': URL + '/2-ep-2'}


def test_bkr_verification_limit_waits_before_retry(monkeypatch):
    reader = ExternalScraper()
    clock = [100.0]
    waits = []
    loads = []

    def wait(seconds=0):
        deadline = max(clock[0] + seconds, getattr(reader, '_bkr_retry_at', 0))
        waits.append(deadline - clock[0])
        clock[0] = deadline
        return True

    def load(url, name, page):
        loads.append(clock[0])
        reader._bkr_rate_limited = True
        return None

    monkeypatch.setattr('external_scraper.time.monotonic', lambda: clock[0])
    monkeypatch.setattr(reader, '_bkr_wait', wait)
    monkeypatch.setattr(reader, '_bkr_load_chapter', load)
    assert reader._bkr_parse_chapter(URL + '/1-ep-1', '1', object()) is None
    assert loads == [100.0, 160.0]
    assert waits == [0.0, 60.0]
    assert reader.abort_reason == reader._BKR_LIMIT_MESSAGE


@pytest.mark.parametrize("platform", ["android", "ios"])
def test_bkr_mobile_recovers_stalled_list_and_reader(platform):
    from pathlib import Path
    api = pytest.importorskip("playwright.sync_api")
    root = Path(__file__).resolve().parents[1]
    paths = list((root / platform / ("sources/src" if platform == "android" else "NpiaKit/Sources/NpiaSources")).rglob("generic-lib.js"))
    assert len(paths) == 1
    assert paths[0].read_text(encoding="utf-8") == (root / "scripts/generic/generic-lib.js").read_text(encoding="utf-8")
    with api.sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page()
        preview = ('<script data-page="app" type="application/json">{"props":{"episodesTotal":2}}</script>'
                   '<a class="ep-a" href="/story/2-ep-2">2\ud654</a>'
                   '<button>\uc774\uc804 \ud68c\ucc28 \ub354 \ubcf4\uae30</button>')
        page.route("**/*", lambda route: route.fulfill(body=preview, content_type="text/html; charset=utf-8"))
        page.goto(URL)
        page.evaluate("""prose => {
            window.delays = [];
            window.setTimeout = (fn, ms) => { delays.push(ms); queueMicrotask(fn); };
            let clicks = 0;
            document.querySelector("button").onclick = () => {
                if (++clicks === 2) document.querySelector("a").insertAdjacentHTML(
                    "afterend", '<a class="ep-a" href="/story/1-ep-1">1화</a>');
            };
            window.fetch = async () => new Response("", {status:429, headers:{"Retry-After":"7"}});
            let calls = 0;
            window.__GEN_transport = async () => ({
                value:'<article class="novel-reader"><p>' + (++calls === 1 ? '힣'.repeat(500) : prose) + '</p></article>'
            });
        }""", PROSE)
        page.add_script_tag(content=paths[0].read_text(encoding="utf-8"))
        book = json.loads(page.evaluate("() => window.__GEN_parseBook(location.href)"))
        assert [c["name"] for c in book["chapters"]] == ["1\ud654", "2\ud654"]
        data = json.loads(page.evaluate("c => window.__GEN_parseChapter(c)", book["chapters"][0]))
        assert PROSE.strip() in data["contentText"]
        assert page.evaluate("delays.includes(3000) && !delays.includes(7000)")
        browser.close()


@pytest.mark.parametrize("platform", ["android", "ios"])
def test_bkr_mobile_reports_verification_instead_of_incomplete_list(platform):
    from pathlib import Path
    api = pytest.importorskip("playwright.sync_api")
    root = Path(__file__).resolve().parents[1]
    bundle = (root / platform / ("app/src/main/assets/catalog" if platform == "android"
                                 else "NpiaKit/Sources/NpiaWebEngine/Resources/catalog") / "generic-lib.js")
    with api.sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page()
        page.route("**/*", lambda route: route.fulfill(
            body=("<main role='status'>\uC790\uB3D9 \uC218\uC9D1 \uD504\uB85C\uADF8\uB7A8\uC778\uC9C0 "
                  "\uD655\uC778\uD558\uACE0 \uC788\uC2B5\uB2C8\uB2E4</main>"),
            content_type="text/html; charset=utf-8"))
        page.goto(URL)
        page.evaluate("""() => {
            const native = window.setTimeout;
            window.setTimeout = (fn, ms, ...args) =>
                typeof fn === 'function' && ms === 250
                    ? queueMicrotask(() => fn(...args)) : native(fn, ms, ...args);
        }""")
        page.add_script_tag(content=bundle.read_text(encoding="utf-8"))
        result = json.loads(page.evaluate("() => window.__GEN_parseBook(location.href)"))
        assert result["error"] == "Reader verification is required before the episode list is available."
        browser.close()


def test_bkr_mobile_reads_live_pages_concurrently_without_a_decoy_fetch():
    from pathlib import Path
    api = pytest.importorskip('playwright.sync_api')
    bundle = (Path(__file__).resolve().parents[1] / 'scripts/generic/generic-lib.js')
    with api.sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page()
        page.route('**/*', lambda route: route.fulfill(body='<main></main>', content_type='text/html'))
        page.goto(URL)
        page.add_script_tag(content=bundle.read_text(encoding='utf-8'))
        result = page.evaluate("""async ({base, prose}) => {
            let active = 0, peak = 0;
            const operations = [];
            window.__GEN_transport = async request => {
                operations.push(request.op);
                active++;
                peak = Math.max(peak, active);
                await new Promise(resolve => setTimeout(resolve, 40));
                active--;
                return {value: '<article class="novel-reader"><p>' + prose + '</p></article>'};
            };
            const chapters = await Promise.all([1, 2, 3].map(index =>
                window.__GEN_parseChapter({url: base + '/' + index + '-ep-' + index,
                    name: String(index), bookUrl: base})));
            return {peak, operations, chapters: chapters.map(JSON.parse)};
        }""", {'base': URL, 'prose': PROSE})
        assert result['peak'] == 3
        assert result['operations'] == ['window'] * 3
        assert [chapter['contentText'] for chapter in result['chapters']] == [PROSE.strip()] * 3
        browser.close()


def test_bkr_mobile_retries_an_unmatched_picture_on_a_new_page():
    from pathlib import Path
    api = pytest.importorskip('playwright.sync_api')
    bundle = Path(__file__).resolve().parents[1] / 'scripts/generic/generic-lib.js'
    with api.sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page()
        page.route('**/*', lambda route: route.fulfill(body='<main></main>', content_type='text/html'))
        page.goto(URL)
        page.add_script_tag(content=bundle.read_text(encoding='utf-8'))
        result = page.evaluate("""async ({base, prose}) => {
            const original = window.setTimeout;
            window.setTimeout = (callback, ms, ...args) => ms === 3000
                ? queueMicrotask(() => callback(...args)) : original(callback, ms, ...args);
            let calls = 0;
            window.__GEN_transport = async () => ({value: ++calls === 1 ? 'BKR:puzzle' :
                '<article class="novel-reader"><p>' + prose + '</p></article>'});
            const chapter = JSON.parse(await window.__GEN_parseChapter({url:base + '/1-ep-1',
                name:'1', bookUrl:base}));
            return {calls, chapter};
        }""", {'base': URL, 'prose': PROSE})
        assert result['calls'] == 2
        assert result['chapter']['contentText'] == PROSE.strip()
        browser.close()


def test_bkr_mobile_limit_in_one_episode_does_not_fail_another():
    from pathlib import Path
    api = pytest.importorskip('playwright.sync_api')
    bundle = (Path(__file__).resolve().parents[1] / 'scripts/generic/generic-lib.js')
    with api.sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page()
        page.route('**/*', lambda route: route.fulfill(body='<main></main>', content_type='text/html'))
        page.goto(URL)
        page.add_script_tag(content=bundle.read_text(encoding='utf-8'))
        result = page.evaluate("""async ({base, prose}) => {
            const original = window.setTimeout;
            window.setTimeout = (callback, ms, ...args) => ms >= 60000
                ? queueMicrotask(() => callback(...args)) : original(callback, ms, ...args);
            window.__GEN_transport = async request => request.url.includes('/1-ep-1')
                ? {value: 'BKR:429'}
                : {value: '<article class="novel-reader"><p>' + prose + '</p></article>'};
            return await Promise.all([1, 2].map(index =>
                window.__GEN_parseChapter({url: base + '/' + index + '-ep-' + index,
                    name: String(index), bookUrl: base}).then(JSON.parse)));
        }""", {'base': URL, 'prose': PROSE})
        assert 'temporarily limited' in result[0]['error']
        assert result[1]['contentText'] == PROSE.strip()
        browser.close()


def test_bkr_mobile_picture_position_matches_dark_hole():
    from pathlib import Path
    api = pytest.importorskip("playwright.sync_api")
    source = (Path(__file__).resolve().parents[1] / "scripts/generic/generic-lib.js").read_text(encoding="utf-8")
    solver = "function bkrPuzzleDisplacement(image) {" + source.split(
        "function bkrPuzzleDisplacement(image) {", 1)[1].split("\nasync function waitForBkrReader", 1)[0]
    with api.sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page()
        result = page.evaluate("""() => {
            SOLVER
            const canvas = document.createElement('canvas');
            canvas.width = 480; canvas.height = 240;
            const ctx = canvas.getContext('2d');
            ctx.fillStyle = '#854c70'; ctx.fillRect(0, 0, 480, 240);
            ctx.fillStyle = '#b9773b'; ctx.fillRect(70, 130, 48, 48);
            ctx.fillStyle = '#121b1d'; ctx.fillRect(280, 130, 48, 48);
            ctx.strokeStyle = '#fafafa'; ctx.lineWidth = 3;
            ctx.strokeRect(70, 130, 48, 48);
            ctx.strokeRect(280, 130, 48, 48);
            return bkrPuzzleDisplacement(ctx.getImageData(0, 0, 480, 240));
        }""".replace("SOLVER", solver))
        assert result == 210
        browser.close()


def test_bkr_mobile_submits_matched_position_in_hidden_page():
    from pathlib import Path
    api = pytest.importorskip("playwright.sync_api")
    source = (Path(__file__).resolve().parents[1] / "scripts/generic/generic-lib.js").read_text(encoding="utf-8")
    solver = "function bkrPuzzleDisplacement(image) {" + source.split(
        "function bkrPuzzleDisplacement(image) {", 1)[1].split("\nasync function waitForBkrReader", 1)[0]
    reader = "async function waitForBkrReader(url, scrambled, displacement) {" + source.split(
        "async function waitForBkrReader(url, scrambled, displacement) {", 1)[1].split(
        "\nasync function bkrCooldown", 1)[0]
    with api.sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page()
        page.route("**/*", lambda route: route.fulfill(body="<main></main>", content_type="text/html"))
        page.goto(URL + "/1-ep-1")
        result = page.evaluate("""async prose => {
            SOLVER
            READER
            const canvas = document.createElement('canvas');
            canvas.width = 480; canvas.height = 240;
            const ctx = canvas.getContext('2d');
            ctx.fillStyle = '#854c70'; ctx.fillRect(0, 0, 480, 240);
            ctx.fillStyle = '#b9773b'; ctx.fillRect(70, 130, 48, 48);
            ctx.fillStyle = '#121b1d'; ctx.fillRect(280, 130, 48, 48);
            ctx.strokeStyle = '#fafafa'; ctx.lineWidth = 3;
            ctx.strokeRect(70, 130, 48, 48);
            ctx.strokeRect(280, 130, 48, 48);
            const image = document.createElement('img');
            image.src = canvas.toDataURL(); image.style.cssText = 'width:480px;height:240px';
            const puzzle = document.createElement('div');
            puzzle.setAttribute('data-bk-puzzle', ''); puzzle.append(image);
            const handle = document.createElement('button');
            handle.setAttribute('aria-label', '\uC870\uAC01 \uBC00\uAE30');
            handle.style.cssText = 'position:absolute;left:10px;top:260px;width:30px;height:30px';
            handle.addEventListener('keydown', event => {
                if (event.key === 'Enter' && Math.abs(parseInt(handle.style.left) - 220) <= 1)
                    document.body.innerHTML = '<article class="novel-reader"><p>' + prose + '</p></article>';
                if (event.key === 'ArrowRight' || event.key === 'ArrowLeft') {
                    const direction = event.key === 'ArrowRight' ? 1 : -1;
                    handle.style.left = (parseInt(handle.style.left) + direction * (event.shiftKey ? 1 : 4)) + 'px';
                }
            });
            puzzle.append(handle); document.body.append(puzzle);
            return await waitForBkrReader(location.href, () => false, bkrPuzzleDisplacement);
        }""".replace("SOLVER", solver).replace("READER", reader), PROSE)
        assert PROSE in result
        browser.close()


@pytest.mark.parametrize("label", ["사람인지 확인합니다", "Verify you are human", "Newsletter"])
def test_bkr_background_check_uses_original_episode(monkeypatch, label):
    api = pytest.importorskip("playwright.sync_api")
    with api.sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={"width": 800, "height": 600})
        reader = ExternalScraper()
        monkeypatch.setattr(reader, "_bkr_wait", lambda *args: True)
        monkeypatch.setattr(page, "wait_for_timeout", lambda ms: None)
        loads = []

        def respond(route):
            loads.append(route.request.url)
            route.fulfill(content_type="text/html; charset=utf-8", body=(
                f'<main>자동 수집 프로그램인지 확인<input type="checkbox" aria-label="{label}" '
                'style="position:fixed;left:380px;top:280px;width:40px;height:40px" '
                'onclick="document.querySelector(\'main\').remove();'
                'document.querySelector(\'article\').className=\'novel-reader\'"></main>'
                f'<article><p>{PROSE}</p></article>'))

        reader.show_verification = lambda *args: pytest.fail("BKR must stay off-screen")
        page.route("**/*", respond)
        result = reader._bkr_parse_chapter(URL + "/1-ep-1", "1", page)
        if label == "Newsletter":
            assert not page.get_by_role("checkbox").is_checked()
            assert result is None and reader.abort_reason
        else:
            assert result["contentText"] == PROSE.strip() and not reader.abort_reason
        assert len(loads) == 1
        browser.close()


def test_bkr_checkbox_appearance():
    from PIL import Image, ImageDraw

    image = Image.new("RGB", (300, 65), "white")
    assert not ExternalScraper._bkr_empty_box(image)
    draw = ImageDraw.Draw(image)
    draw.rectangle((9, 21, 32, 44), outline="black", width=2)
    assert ExternalScraper._bkr_empty_box(image)
    draw.rectangle((9, 21, 32, 44), outline=(137, 137, 137))
    assert ExternalScraper._bkr_empty_box(image)
    assert ExternalScraper._bkr_empty_box(image.crop((0, 0, 301, 66)))
    draw.line((14, 30, 25, 38), fill="black", width=2)
    assert not ExternalScraper._bkr_empty_box(image)


def test_bkr_slider_after_checkbox_stops_without_popup(monkeypatch):
    api = pytest.importorskip("playwright.sync_api")
    with api.sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page()
        reader = ExternalScraper()
        monkeypatch.setattr(reader, "_bkr_wait", lambda *args: True)
        monkeypatch.setattr(page, "wait_for_timeout", lambda ms: None)
        reader.show_verification = lambda *args: pytest.fail("Unexpected popup")
        page.route("**/*", lambda route: route.fulfill(content_type="text/html; charset=utf-8", body=(
            '<main>자동 수집 프로그램인지 확인<input type="checkbox" aria-label="사람인지 확인하십시오" '
            'onclick="this.after(\'조각을 오른쪽으로 끌어서 맞추세요\')"></main>')))
        assert reader._bkr_parse_chapter(URL + "/1-ep-1", "1", page) is None
        assert page.get_by_role("checkbox").is_checked()
        assert reader.abort_reason == reader._BKR_SLIDER_MESSAGE
        browser.close()


@pytest.mark.parametrize("outcome", ["solve", "close", "stop", "navigate", "timeout"])
def test_bkr_slider_handoff_preserves_tab_and_stops_safely(monkeypatch, outcome):
    from types import SimpleNamespace

    api = pytest.importorskip("playwright.sync_api")
    with api.sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page()
        reader = ExternalScraper()
        monkeypatch.setattr(reader, "_bkr_wait", lambda *args: True)
        loads, visibility = [], []

        def respond(route):
            loads.append(route.request.url)
            route.fulfill(content_type="text/html; charset=utf-8", body=(
                '<main>자동 수집 프로그램인지 확인 조각을 오른쪽으로 끌어서 맞추세요</main>'))

        def advance(ms):
            if ms != 400:
                return
            if outcome == "solve":
                page.set_content(f'<article class="novel-reader"><p>{PROSE}</p></article>')
            elif outcome == "close":
                page.close()
            elif outcome == "stop":
                reader.stop()
            elif outcome == "navigate":
                page.goto("about:blank")
            elif outcome == "timeout":
                from types import SimpleNamespace
                import external_scraper
                future = external_scraper.time.monotonic() + 91
                monkeypatch.setattr("external_scraper.time", SimpleNamespace(monotonic=lambda: future))

        monkeypatch.setattr(page, "wait_for_timeout", advance)
        page.route("**/*", respond)
        reader._bkr_window = SimpleNamespace(page=page, set_visible=visibility.append, close=lambda: None)
        result = reader._bkr_parse_chapter(URL + "/1-ep-1", "1", page)
        assert len(loads) == 1
        assert visibility == []
        if outcome == "solve":
            assert result["contentText"] == PROSE.strip() and not reader.abort_reason
        else:
            assert result is None and reader.abort_reason
        reader.close_bkr_reader()
        browser.close()


@pytest.mark.parametrize("outcome", ["refresh", "limited", "limited_before"])
def test_bkr_reader_verification_transitions(monkeypatch, outcome):
    from types import SimpleNamespace

    api = pytest.importorskip("playwright.sync_api")
    with api.sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page()
        logs, visibility, loads = [], [], []
        reader = ExternalScraper(logger=logs.append)
        monkeypatch.setattr(reader, "_bkr_wait", lambda *args: True)
        reader._bkr_window = SimpleNamespace(page=page, set_visible=visibility.append, close=lambda: None)

        def respond(route):
            loads.append(route.request.url)
            body = ('Too many verifications in a short time. Please try again in 1 hour.'
                    if outcome == 'limited_before' or len(loads) > 1 else '<div data-bk-puzzle>Loading</div>')
            route.fulfill(content_type='text/html; charset=utf-8', body=body)

        stages = iter([
            '<main></main>',
            '<button aria-label="조각 밀기">Slide</button>',
            '<main>잠시 후 새 그림을 눌러 주십시오.</main>',
            '<main>잠시 후 새 그림을 눌러 주십시오.</main>',
            ('짧은 시간에 확인이 너무 많이 반복되어 잠시 이용이 제한되었습니다.'
             if outcome == 'limited' else f'<article class="novel-reader"><p>{PROSE}</p></article>'),
        ])

        def advance(ms):
            if ms == 400:
                assert visibility == []
                page.set_content(next(stages))

        monkeypatch.setattr(page, "wait_for_timeout", advance)
        page.route("**/*", respond)
        result = reader._bkr_parse_chapter(URL + "/1-ep-1", "1", page)
        assert len(loads) == (1 if outcome == 'refresh' else 2)
        assert visibility == []
        assert sum("Waiting for a new puzzle image" in line for line in logs) == int(outcome != 'limited_before')
        if outcome == 'refresh':
            assert not reader.abort_reason and result['contentText'] == PROSE.strip()
        else:
            assert reader.abort_reason == reader._BKR_LIMIT_MESSAGE and result is None
        reader.close_bkr_reader()
        browser.close()


def test_bkr_keyboard_help_preserves_user_control():
    api = pytest.importorskip("playwright.sync_api")
    with api.sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page()
        page.set_content("""
            <button id="other">Other</button>
            <section data-bk-puzzle>
              <span id="original">Original description</span>
              <button id="handle" aria-label="조각 밀기" aria-describedby="original">Move</button>
            </section>
            <script>
              window.inputs = [];
              for (const type of ['keydown', 'click', 'pointerdown', 'submit'])
                document.addEventListener(type, e => inputs.push(e.type));
            </script>""")
        assert page.evaluate(ExternalScraper._BKR_KEYBOARD_HELP)
        assert page.evaluate("document.activeElement.id") == "handle"
        assert page.locator("#handle").get_attribute("aria-describedby") == "original nd-bkr-keyboard-help-instructions"
        page.locator("#other").focus()
        assert page.evaluate(ExternalScraper._BKR_KEYBOARD_HELP)
        assert page.evaluate("document.activeElement.id") == "other"
        assert page.locator("#nd-bkr-keyboard-help").count() == 1
        assert "Shift" in page.locator("#nd-bkr-keyboard-help").inner_text()
        assert page.evaluate("inputs") == []
        browser.close()


def test_bkr_user_directed_position_and_nudges():
    api = pytest.importorskip("playwright.sync_api")
    with api.sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page()
        page.set_content("""
            <div data-bk-puzzle>
              <div style="position:relative;width:320px;height:50px">
                <button aria-label="조각 밀기" style="position:absolute;width:60px;left:20px">Move</button>
              </div>
            </div>
            <script>
              window.submitted = 0;
              document.querySelector('button').onkeydown = function(e) {
                if (e.key === 'Enter') { submitted++; return; }
                e.preventDefault();
                const delta = (e.shiftKey ? 1 : 4) * (e.key === 'ArrowLeft' ? -1 : 1);
                this.style.left = parseInt(this.style.left) + delta + 'px';
              };
            </script>""")
        handle = page.locator('[aria-label="조각 밀기"]')
        def position():
            return handle.evaluate("el => parseInt(el.style.left)")
        assert page.evaluate(ExternalScraper._BKR_KEYBOARD_HELP)
        assert position() == 20
        bar = page.get_by_role("button", name="Choose position")
        bar.click()
        assert position() == 130
        page.get_by_role("button", name="Move left 1").click()
        assert position() == 129
        page.get_by_role("button", name="Move right 4").click()
        assert position() == 133
        bar.click(position={"x": bar.bounding_box()["width"] / 4, "y": 15})
        assert position() == 65
        assert page.evaluate("submitted") == 0
        page.keyboard.press("Enter")
        assert page.evaluate("submitted") == 1
        browser.close()


def test_bkr_429_identifies_verification_and_ignores_assets():
    from types import SimpleNamespace

    logs = []
    reader = ExternalScraper(logger=logs.append)
    response = lambda path, kind: SimpleNamespace(
        status=429, url=f"https://020.{DOMAIN}{path}", headers={},
        request=SimpleNamespace(resource_type=kind))
    reader._bkr_rate_limit(response('/_cap', 'xhr'))
    assert any('episode verification' in line and 'if needed' in line for line in logs)
    previous = reader._bkr_retry_at
    reader._bkr_rate_limit(response('/image.jpg', 'image'))
    assert reader._bkr_retry_at == previous and len(logs) == 1


def test_bkr_stale_limit_notice_does_not_hide_valid_chapter():
    api = pytest.importorskip('playwright.sync_api')
    with api.sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page()
        page.route('**/*', lambda route: route.fulfill(
            content_type='text/html; charset=utf-8',
            body=('<div>Too many verifications in a short time.</div>'
                  f'<article class="novel-reader"><p>{PROSE}</p></article>')))
        logs = []
        reader = ExternalScraper(logger=logs.append)
        chapter = reader._bkr_parse_chapter(URL + '/1-ep-1', '1', page)
        assert chapter and chapter['contentText'] == PROSE.strip()
        assert not reader.abort_reason
        assert any('stale verification notice' in line for line in logs)
        browser.close()


def test_bkr_private_reader_carries_only_site_cookies():
    from types import SimpleNamespace
    from noveldb.core.external.reader_window import ReaderWindow

    target = SimpleNamespace(received=[])
    target.add_cookies = target.received.extend
    source = SimpleNamespace(cookies=lambda: [
        {'domain': f'.{DOMAIN}', 'name': 'session', 'value': 'one'},
        {'domain': 'unrelated.example', 'name': 'other', 'value': 'two'},
    ])
    window = ReaderWindow.__new__(ReaderWindow)
    window.scraper = ExternalScraper()
    window._copy_site_cookies(source, target)
    assert [cookie['name'] for cookie in target.received] == ['session']


def test_bkr_private_reader_inherits_only_site_storage():
    from types import SimpleNamespace
    from noveldb.core.external.reader_window import ReaderWindow

    scripts = []
    source = SimpleNamespace(storage_state=lambda: {'origins': [
        {'origin': f'https://020.{DOMAIN}', 'localStorage': [{'name': 'reader', 'value': 'saved'}]},
        {'origin': 'https://unrelated.example', 'localStorage': [{'name': 'other', 'value': 'ignore'}]},
    ]})
    target = SimpleNamespace(add_init_script=lambda **kwargs: scripts.append(kwargs['script']))
    window = ReaderWindow.__new__(ReaderWindow)
    window.scraper = ExternalScraper()
    window.scraper._context = source
    window.page = SimpleNamespace(context=target)
    window._inherit_site_storage()
    assert len(scripts) == 1 and 'reader' in scripts[0] and 'saved' in scripts[0]
    assert 'unrelated.example' not in scripts[0] and 'ignore' not in scripts[0]
