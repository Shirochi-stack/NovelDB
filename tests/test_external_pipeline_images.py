"""Image saving details of the external-source pipeline: saved pages, mirrors, Stop while building."""

import io
import re
import zipfile
from types import SimpleNamespace

import pytest
from PIL import Image

from downloader_core import DownloaderCore
from external_dialog import ExternalNovelDialog
from noveldb.core.external.pipeline import ExternalPipelineMixin, _OutputStopped


class Saver(ExternalPipelineMixin):
    def __init__(self):
        self._download_cancelled = False
        self.tried = []
        self.dead = set()

    def _download_image_python(self, url, label="Image", **_options):
        self.tried.append(url)
        return None if url.split("/")[2] in self.dead else b"x" * 200


def test_a_saved_page_file_is_read_and_a_missing_one_is_none(tmp_path):
    page = tmp_path / "page"
    page.write_bytes(b"RIFF....WEBP")
    assert ExternalPipelineMixin._decode_image_data_url(f"file:{page}") == b"RIFF....WEBP"
    assert ExternalPipelineMixin._decode_image_data_url(f"file:{tmp_path / 'gone'}") is None


def test_a_mirror_that_failed_is_tried_last_next_time():
    saver = Saver()
    saver.dead = {"dead.test"}
    urls = ["https://dead.test/a.js", "https://live.test/a.js"]
    assert saver._download_image_mirrors(urls, "page 1")
    assert saver.tried == urls
    saver.tried.clear()
    assert saver._download_image_mirrors(["https://dead.test/b.js", "https://live.test/b.js"], "page 2")
    assert saver.tried == ["https://live.test/b.js"]


def test_every_mirror_failing_gives_none_after_one_try_each():
    saver = Saver()
    saver.dead = {"a.test", "b.test"}
    assert saver._download_image_mirrors(["https://a.test/1", "https://b.test/1"], "page") is None
    assert len(saver.tried) == 2


def test_stop_counts_only_when_pressed_while_the_file_is_built():
    saver = Saver()
    assert not saver._generation_stopped()  # outside a build
    saver._generation_stop_baseline = False  # a build started with no Stop
    assert not saver._generation_stopped()
    saver._download_cancelled = True  # Stop pressed during the build
    assert saver._generation_stopped()
    saver._generation_stop_baseline = True  # a build that Stop with "generate on stop" started
    assert not saver._generation_stopped()
    assert issubclass(_OutputStopped, BaseException) and not issubclass(_OutputStopped, Exception)


def test_scrambled_korean_text_is_flagged_and_real_text_is_not():
    import random

    from noveldb.core.external.pipeline import _scrambled_text

    real = "붉은 지붕에 쌓여 있던 눈이 조금씩 높이를 줄였다. 하얀숲을 지나오는 바람에 봄기운이 실려 와서인지 " * 12
    rng = random.Random(7)
    scrambled = " ".join("".join(chr(0xAC00 + rng.randrange(11172)) for _ in range(4)) for _ in range(150))
    assert not _scrambled_text({"contentText": real})
    assert _scrambled_text({"contentText": scrambled})
    assert _scrambled_text({"contentHtml": f"<p>{scrambled}</p>"})
    assert not _scrambled_text({"contentText": scrambled[:100]})  # too short to tell


class Setting:
    def __init__(self, value):
        self.value = value

    def get(self):
        return self.value


def linked_images_dialog(tmp_path, content, urls, compress=False):
    """A one-chapter book whose text writes its image addresses its own way; the list has them in full."""
    picture = io.BytesIO()
    Image.new("RGB", (40, 30), "red").save(picture, "PNG")
    dialog = object.__new__(ExternalNovelDialog)
    dialog._book_data = {"bookname": "Images", "author": "Author", "bookUrl": "https://site.test/novel/1"}
    dialog._chapter_results = [{
        "chapterName": "One",
        "chapterUrl": "https://site.test/viewer/2",
        "contentHtml": content,
        "images": [{"url": url, "name": url.rsplit("/", 1)[1].split("?")[0]} for url in urls],
    }]
    dialog._parent_gui = SimpleNamespace(
        var_compress_images=Setting(compress), var_jpeg_quality=Setting(80), var_image_format=Setting("WEBP"))
    dialog._scraper = None
    dialog._var_kpage_dedupe_images = Setting(False)
    dialog._var_ext_image_workers = Setting(1)
    dialog._get_output_dir = lambda: str(tmp_path)
    dialog._log = lambda _message: None
    dialog._kpage_extra_css = lambda: ""
    dialog._generate_txt = lambda *_args: pytest.fail("fell back to TXT")
    dialog.fetched = []

    def download(url, *_args, **_options):
        dialog.fetched.append(url)
        return picture.getvalue()

    dialog._download_image_python = download
    return dialog


LINKED = (
    '<p>a</p><img id="i" src="//img.test/box/1_ori.file" class="venobox"><p>b</p>'
    "<img src='//img.test/box/2.png?a=1&amp;b=2'>"
    '<img src="/box/3.png"><img src="https://img.test/4.png">'
)
LINKED_URLS = [
    "https://img.test/box/1_ori.file", "https://img.test/box/2.png?a=1&b=2",
    "https://site.test/box/3.png", "https://img.test/4.png",
]
SOURCE = re.compile(r"""<img\b[^>]*\bsrc=["']([^"']+)""")


@pytest.mark.parametrize("compress", [False, True])
def test_every_epub_image_is_linked_from_its_chapter(tmp_path, compress):
    dialog = linked_images_dialog(tmp_path, LINKED, LINKED_URLS, compress)
    dialog._generate_epub("Images", "Author")
    with zipfile.ZipFile(tmp_path / "Images.epub") as book:
        stored = {name.rsplit("/", 1)[1] for name in book.namelist() if name.startswith("OEBPS/Images/ch")}
        chapter = book.read("OEBPS/Text/chapter0001.xhtml").decode("utf-8")
    assert len(stored) == 4
    assert {source.removeprefix("../Images/") for source in SOURCE.findall(chapter)} == stored
    assert all(name.endswith(".webp" if compress else ".png") for name in stored)
    assert [dialog.fetched.count(url) for url in LINKED_URLS] == [1, 1, 1, 1]  # none again inline


def test_every_pdf_image_is_linked_from_its_chapter(monkeypatch, tmp_path):
    made = {}
    monkeypatch.setattr(DownloaderCore, "generate_pdf", lambda _self, _meta, _path, chapters, _css, **options:
                        made.update(chapters=chapters, **options))
    dialog = linked_images_dialog(tmp_path, LINKED, LINKED_URLS)
    dialog._generate_pdf("Images", "Author")
    sources = SOURCE.findall(made["chapters"][0]["html"])
    assert len(sources) == 4
    assert {source.removeprefix("../Images/") for source in sources} == set(made["image_map"])


def test_an_address_that_is_not_a_listed_image_is_left_as_written():
    from noveldb.core.external.pipeline import _full_image_sources

    chapter = {"chapterUrl": "https://site.test/v/1", "images": [{"url": "https://img.test/a.png"}]}
    text = '<p>//img.test/a.png</p><img data-src="//img.test/a.png" src="//other.test/b.png"><img alt="x">'
    assert _full_image_sources(text, chapter) == text
    assert _full_image_sources('<img src="//img.test/a.png">', {"images": chapter["images"]}) == (
        '<img src="https://img.test/a.png">')  # an older cached chapter without its address
