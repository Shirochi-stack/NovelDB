"""twkan.com's Simplified Chinese choice: the conversion, the host check and the saved setting."""

import dataclasses

from noveldb.core import chinese_script
from noveldb.core.external.pipeline import ExternalPipelineMixin as Pipeline
from noveldb.core.settings import desktop_config
from noveldb.core.settings.legacy_vars import Value
from noveldb.core.settings.model import AppSettings


def test_converts_traditional_characters_and_leaves_the_rest():
    assert chinese_script.to_simplified("<p>第一章 這裡說話 abc</p>") == "<p>第一章 这里说话 abc</p>"
    assert chinese_script.to_simplified("") == ""
    assert chinese_script.to_simplified(None) is None


def test_only_twkan_is_a_script_host():
    assert chinese_script.is_script_host("https://twkan.com/book/82888.html")
    assert chinese_script.is_script_host("https://m.twkan.com/book/1.html")
    assert not chinese_script.is_script_host("https://nottwkan.com/")
    assert not chinese_script.is_script_host("")


def test_the_choice_round_trips_through_the_desktop_config():
    assert AppSettings().sources.twkan_script == "traditional"
    s = AppSettings()
    s = dataclasses.replace(s, sources=dataclasses.replace(s.sources, twkan_script="simplified"))
    exported = desktop_config.export_config(s)
    assert exported["ext_twkan_script"] == "simplified"
    assert desktop_config.import_config(exported).sources.twkan_script == "simplified"
    assert desktop_config.import_config({"ext_twkan_script": "bogus"}).sources.twkan_script == "traditional"


class _Job:
    def __init__(self, script, url):
        self._var_twkan_script = Value(script)
        self._book_data = {"bookUrl": url, "bookname": "1984：從川菜館開始", "chapters": [{"name": "第一章 說話"}]}


def test_pipeline_converts_only_twkan_books_set_to_simplified():
    assert Pipeline._simplified_chinese(_Job("simplified", "https://twkan.com/book/1.html"))
    assert not Pipeline._simplified_chinese(_Job("traditional", "https://twkan.com/book/1.html"))
    assert not Pipeline._simplified_chinese(_Job("simplified", "https://ixdzs.tw/read/1/"))

    book = Pipeline._simplified_book(_Job("simplified", "https://twkan.com/book/1.html")._book_data)
    assert book["bookname"] == "1984：从川菜馆开始"
    assert book["chapters"][0]["name"] == "第一章 说话"
    assert "author" not in book

    original = {"chapterName": "第二章 這裡", "contentHtml": "<p>說</p>"}
    chapter = Pipeline._simplified_chapter(original)
    assert chapter == {"chapterName": "第二章 这里", "contentHtml": "<p>说</p>"}
    assert original["contentHtml"] == "<p>說</p>"


def test_source_options_page_offers_the_choice_and_saves_it(tmp_path, monkeypatch, qtbot):
    from PySide6.QtWidgets import QComboBox
    from noveldb.qt.context import AppContext
    from noveldb.qt.pages.settings import sources_form

    monkeypatch.setenv("NOVELDB_HOME", str(tmp_path))
    ctx = AppContext(start_workers=False)
    form = sources_form(ctx)
    qtbot.addWidget(form)
    box = next(b for b in form.findChildren(QComboBox) if b.findData("simplified") >= 0)
    assert box.currentData() == "traditional"
    box.setCurrentIndex(box.findData("simplified"))
    qtbot.waitUntil(lambda: ctx.settings.sources.twkan_script == "simplified")
