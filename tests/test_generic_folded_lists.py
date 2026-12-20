"""The generic engine on book pages that show only part of the list (twkan: a newest-first "latest
chapters" box, a catalogue folded behind "expand all")."""

from bs4 import BeautifulSoup

from noveldb.core.engines import generic


def _chapters(numbers):
    return [{"name": f"第{n}章 標題", "url": f"https://twkan.com/txt/1/{1000 + n}"} for n in numbers]


def test_a_latest_box_starts_mid_book():
    assert generic._starts_mid_book(_chapters([421, 420, 419, 418, 417, 416]))
    assert not generic._starts_mid_book(_chapters([1, 2, 3, 4]))


def test_a_folded_catalogue_has_a_gap():
    assert generic._has_gap(_chapters(list(range(1, 31)) + list(range(416, 422))))
    assert not generic._has_gap(_chapters(range(1, 40)))


def test_traditional_chinese_full_list_links():
    soup = BeautifulSoup(
        '<a href="/book/1/index.html" class="btn more-btn">完整目錄</a>'
        '<a href="javascript:;">目錄</a><a href="/all.html">全部小說</a>', "html.parser")
    assert generic.full_list_links(soup, "https://twkan.com/book/1.html") == ["https://twkan.com/book/1/index.html"]


def test_the_load_more_clicker_knows_traditional_wording():
    assert "展[开開]全部" in generic.SCROLL_TO_END and "全部章[节節]" in generic.SCROLL_TO_END
