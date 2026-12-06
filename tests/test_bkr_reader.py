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
        headless = "HeadlessChrome" in ua or "HeadlessChrome" in headers.get("sec-ch-ua", "")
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
