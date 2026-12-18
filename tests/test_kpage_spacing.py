"""Kpage blank-line spacers survive into the chapter, and the library reader keeps a book's layout CSS."""
import json
import zipfile

from external_scraper import ExternalScraper
from noveldb.core import library


def _chunk(*texts):
    paragraphs = [
        {"id": str(i), "type": "P", "text": "", "attributes": None,
         "childParagraphList": [{"id": str(i), "type": "TEXT", "text": text}]}
        for i, text in enumerate(texts)
    ]
    return json.dumps({"contentInfo": {"chapterId": 1, "contentId": 0, "styleList": [],
                                       "paragraphList": paragraphs}}).encode()


def test_nbsp_paragraphs_stay_blank_lines():
    scraper = ExternalScraper(logger=lambda *_: None)
    scraper.kpage_skip_last_page = False
    paras, _ = scraper._kpage_extract_from_json([_chunk("First.", "&nbsp;", "Second.", "Third.")])
    text, html = scraper._kpage_build_output(paras)
    assert html.split("\n") == ["<p>First.</p>", "<p>&#160;</p>", "<p>Second.</p>", "<p>Third.</p>"]
    assert text == "First.\n\nSecond.\nThird."


def test_layout_css_keeps_layout_only():
    css = """
    @charset "UTF-8";
    @media screen { p { color: red } }
    body { margin: 0 }
    .chapter > h1:first-child { display: none }
    p { font-family: serif; color: #333; line-height: 180%; margin-top: 10px; margin-bottom: 6px;
        text-indent: 1em; font-size: 100% }
    """
    out = library.layout_css(css, em_px=20)
    assert out == "p { line-height: 180%; margin-top: 0px; margin-bottom: 10px; text-indent: 20px }"


def test_chapter_css_reads_linked_stylesheet(tmp_path):
    epub = tmp_path / "book.epub"
    with zipfile.ZipFile(epub, "w") as archive:
        archive.writestr("OEBPS/css/style.css", "p { text-indent: 2em }")
        archive.writestr("OEBPS/text/ch1.xhtml",
                         '<html><head><link rel="stylesheet" href="../css/style.css"/>'
                         "<style>h3 { text-align: center }</style></head><body><p>x</p></body></html>")
    assert library.chapter_css(epub, "OEBPS/text/ch1.xhtml", em_px=10) == (
        "p { text-indent: 20px }\nh3 { text-align: center }")
