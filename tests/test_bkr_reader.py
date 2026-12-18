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


@pytest.mark.parametrize("platform", ["android", "ios"])
def test_bkr_mobile_recovers_stalled_list_and_reader(platform):
    from pathlib import Path
    api = pytest.importorskip("playwright.sync_api")
    root = Path(__file__).resolve().parents[1]
    paths = list((root / platform / ("sources/src" if platform == "android" else "NpiaKit/Sources/NpiaSources")).rglob("generic-lib.js"))
    assert len(paths) == 1
    assert paths[0].read_bytes() == (root / "scripts/generic/generic-lib.js").read_bytes()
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
        assert page.evaluate("delays.includes(7000) && delays.includes(3000)")
        browser.close()
