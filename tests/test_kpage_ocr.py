"""kpage novels served as page images: page kinds, lines, paragraphs, models and settings."""
import io
import types

import numpy as np
import pytest
from PIL import Image, ImageDraw

from noveldb.core.external import kpage_ocr as k
from noveldb.core.external.pipeline import ExternalPipelineMixin


def page(kind="text", size=(850, 1297)):
    image = Image.new("RGB", size, "white")
    draw = ImageDraw.Draw(image)
    if kind == "blank":
        return np.asarray(image)
    if kind == "tinted":
        image = Image.new("RGB", size, (235, 225, 200))
        draw = ImageDraw.Draw(image)
    for row in range(8):
        y = 120 + row * 80
        left = 108 if row % 3 == 0 else 86
        color = (200, 20, 20) if row == 2 else (0, 0, 0)
        # Letter-like strokes: short thin bars with gaps, the way a line of text looks.
        for x in range(left, 760, 26):
            draw.rectangle((x, y, x + 3, y + 34), fill=color)
            draw.rectangle((x, y + 15, x + 16, y + 18), fill=color)
        if row == 4:
            draw.line((left, y + 40, 760, y + 40), fill="black", width=2)  # underline
            draw.line((left, y + 17, 760, y + 17), fill=(30, 30, 200), width=2)  # strikethrough
    if kind == "colorblock":
        draw.rectangle((100, 800, 750, 1150), fill=(90, 160, 220))
    if kind == "greyfill":
        draw.rectangle((100, 800, 750, 1150), fill=(120, 120, 120))
    if kind == "lineart":
        image = Image.new("RGB", size, "white")
        draw = ImageDraw.Draw(image)
        draw.ellipse((200, 300, 650, 900), outline="black", width=3)
        draw.line((200, 600, 650, 600), fill="black", width=3)
    return np.asarray(image)


@pytest.mark.parametrize("kind, text", [
    ("text", True),  # black and red lettering, underline and strikethrough included
    ("colorblock", False),
    ("greyfill", False),
    ("tinted", False),
    ("lineart", False),
    ("blank", False),
])
def test_text_pages_are_told_from_pictures(kind, text):
    assert k.is_text_page(page(kind)) is text


def test_lines_are_cut_in_reading_order():
    lines = k.cut_lines(page())
    assert len(lines) == 8
    assert [line.top for line in lines] == sorted(line.top for line in lines)
    assert all(line.crop.size for line in lines)


def _line(left, top, right, text, height=40):
    return k.Line(left, top, right, top + height, np.zeros((1, 1, 3), np.uint8), text, 1.0)


def test_paragraphs_follow_indents_and_short_lines():
    lines = [
        _line(108, 100, 760, "웅굴라투스의 운동장만 한 이마가"),
        _line(86, 160, 400, "살짝 찌푸려졌다."),
        _line(108, 220, 760, "[형제여. 아직 스스로의 격을"),
        _line(86, 280, 760, "자각하지 못한 게로군. 이미 대자연"),
        _line(86, 340, 760, "이 그대와 함께하는데 모험가들의"),
        _line(86, 400, 740, "레벨 순위가 무슨 의미가 있겠는가.]"),
        _line(108, 460, 300, "또 나왔다."),
    ]
    assert k.paragraphs(lines) == [
        "웅굴라투스의 운동장만 한 이마가 살짝 찌푸려졌다.",
        "[형제여. 아직 스스로의 격을 자각하지 못한 게로군. 이미 대자연이 그대와 함께하는데 모험가들의 레벨 순위가 "
        "무슨 의미가 있겠는가.]",
        "또 나왔다.",
    ]


@pytest.mark.parametrize("before, after, joined", [
    ("그대는 이미 최", "강의 존재일", "그대는 이미 최강의 존재일"),  # mid-word wrap
    ("나", "는 랭킹", "나는 랭킹"),  # a lone syllable is a fragment
    ("모험가들의", "레벨 순위가", "모험가들의 레벨 순위가"),  # ends in a particle
    ("가려질 테니", "까.", "가려질 테니까."),  # the last syllable of a word, then the full stop
    ("말했다.", "그리고", "말했다. 그리고"),
])
def test_wrapped_lines_join(before, after, joined):
    assert k._join(before, after) == joined


def test_a_paragraph_goes_on_over_the_page_turn():
    first = k.PageText(["나는 돈을 많이 벌어야 한다.", "문제는 돈 많고 재능 넘치는 유저"])
    second = k.PageText(["들이 수두룩하다.", "그래서 나는 달렸다."], opens_paragraph=False)
    fresh = k.PageText(["새 문단이다."], opens_paragraph=True)
    assert k.join_pages([first, second, fresh]) == [
        "나는 돈을 많이 벌어야 한다.", "문제는 돈 많고 재능 넘치는 유저들이 수두룩하다.", "그래서 나는 달렸다.", "새 문단이다."]


def test_model_choice_and_custom_ids():
    assert k.resolve("ppocrv5").repo == "monkt/paddleocr-onnx"
    assert k.resolve("nonsense").key == k.DEFAULT_MODEL
    custom = k.resolve("qota", "https://huggingface.co/someone/korean-rec/onnx")
    assert (custom.kind, custom.repo, custom.files["folder"]) == ("custom", "someone/korean-rec", "onnx")
    with pytest.raises(k.OcrUnavailable):
        k.resolve("qota", "justaname")
    assert set(k.MODELS) == {"qota", "ppocrv5", "paddleocr-vl"}


def test_custom_repositories_pick_their_files():
    listing = {"onnx/model.onnx": (10, None), "onnx/model_int8.onnx": (5, None),
               "preprocessor_config.json": (1, None), "README.md": (1, None)}
    spec = k._custom_files(k.resolve("", "a/b"), listing)
    assert (spec.kind, spec.files) == ("rec", {"model": "onnx/model.onnx", "characters": "preprocessor_config.json"})
    gguf = k._custom_files(k.resolve("", "a/b"), {"m-Q4.gguf": (5, None), "m-BF16.gguf": (9, None),
                                                  "mmproj-m.gguf": (3, None)})
    assert (gguf.kind, gguf.files) == ("vl", {"model": "m-BF16.gguf", "mmproj": "mmproj-m.gguf"})
    with pytest.raises(k.OcrUnavailable):
        k._custom_files(k.resolve("", "a/b"), {"weights.safetensors": (1, None)})


class _Reader:
    def read(self, lines):
        for number, line in enumerate(lines):
            line.text, line.score = f"줄 {number}.", 0.99


def _png(rgb):
    buffer = io.BytesIO()
    Image.fromarray(rgb).save(buffer, "PNG")
    return buffer.getvalue()


def test_pictures_are_not_read():
    assert k.read_page(_Reader(), _png(page("colorblock"))) is None
    text = k.read_page(_Reader(), _png(page("text")))
    assert text and text.paragraphs


def _job(**values):
    job = types.SimpleNamespace()
    for name, value in values.items():
        setattr(job, name, types.SimpleNamespace(get=lambda value=value: value))
    return job


def test_cached_chapters_follow_the_ocr_setting():
    differs = ExternalPipelineMixin._kpage_cached_ocr_differs
    on = _job(_var_kpage_ocr_pages=True, _var_kpage_ocr_model="qota", _var_kpage_ocr_custom_model="")
    off = _job(_var_kpage_ocr_pages=False)
    pictures = {"contentHtml": '<div class="kpage-image-chapter"></div>', "_kpageReadType": "Both"}
    webtoon = dict(pictures, _kpageReadType="Scroll")
    read = {"contentHtml": "<p>글</p>", "_kpageOcr": k.read_stamp("qota")}
    assert differs(on, pictures) and not differs(off, pictures)
    assert not differs(on, webtoon)
    assert differs(off, read) and not differs(on, read)
    other_model = _job(_var_kpage_ocr_pages=True, _var_kpage_ocr_model="ppocrv5", _var_kpage_ocr_custom_model="")
    assert differs(other_model, read)
    # Read before the cover and title handling: read again.
    assert differs(on, dict(read, _kpageOcr="qota"))


def test_the_cover_page_is_recognised_however_it_is_saved():
    from PIL import Image, ImageDraw

    def picture(quality, shade=0):
        image = Image.new("RGB", (360, 508), (30, 120, 60))
        draw = ImageDraw.Draw(image)
        draw.ellipse((60, 80, 300, 320), fill=(220, 200 - shade, 40))
        draw.rectangle((40, 380, 320, 470), fill=(150, 20, 120))
        out = io.BytesIO()
        image.save(out, "JPEG", quality=quality)
        return out.getvalue()

    cover = k.page_print(picture(90))
    assert k.same_print(cover, k.page_print(picture(60)))
    other = Image.new("RGB", (360, 508), (30, 120, 60))
    ImageDraw.Draw(other).rectangle((0, 0, 180, 508), fill=(240, 240, 240))
    out = io.BytesIO()
    other.save(out, "JPEG")
    assert not k.same_print(cover, k.page_print(out.getvalue()))


def test_the_first_line_matching_the_title_is_spotted():
    assert k.is_title("사상 최강의 드루이드 (1)", "사상 최강의 드루이드 (1)")
    assert k.is_title("사상 최강의 드루이드(1)", "사상 최강의 드루이드 (1)")  # spacing read differently
    assert k.is_title("사상 최강의 드르이드 (1)", "사상 최강의 드루이드 (1)")  # one character misread
    assert not k.is_title("프롤로그", "사상 최강의 드루이드 (1)")
    assert not k.is_title("사상 최강의 드루이드가 숲으로 들어가자 모두가 고개를 숙였다.", "사상 최강의 드루이드 (1)")


def test_settings_page_offers_the_three_models(tmp_path, monkeypatch, qtbot):
    from PySide6.QtWidgets import QComboBox

    from noveldb import features
    from noveldb.qt.context import AppContext
    from noveldb.qt.pages.settings import sources_form

    monkeypatch.setenv("NOVELDB_HOME", str(tmp_path))
    monkeypatch.setattr(features, "has_ocr", lambda: True)
    ctx = AppContext(start_workers=False)
    form = sources_form(ctx)
    qtbot.addWidget(form)
    box = next(b for b in form.findChildren(QComboBox) if b.findData("paddleocr-vl") >= 0)
    assert [box.itemData(i) for i in range(box.count())] == ["qota", "ppocrv5", "paddleocr-vl"]
    box.setCurrentIndex(box.findData("ppocrv5"))
    assert ctx.settings.sources.kpage.ocr_model == "ppocrv5"


def test_settings_round_trip():
    from dataclasses import replace

    from noveldb.core.settings import desktop_config
    from noveldb.core.settings.model import AppSettings

    base = AppSettings()
    kpage = replace(base.sources.kpage, ocr_pages=True, ocr_model="paddleocr-vl", ocr_custom_model="a/b")
    settings = replace(base, sources=replace(base.sources, kpage=kpage))
    back = desktop_config.import_config(desktop_config.export_config(settings), AppSettings())
    assert (back.sources.kpage.ocr_pages, back.sources.kpage.ocr_model, back.sources.kpage.ocr_custom_model) == (
        True, "paddleocr-vl", "a/b")


def test_title_cards_from_real_episodes_are_found():
    druid = "사상 최강의 드루이드"
    # Title and episode in brackets; the author's own chapter name under it stays.
    assert k.title_card(["사상 최강의 드루이드 (3)", "게임이 과연 돈이 될까 (2)", "무시무시한 덩치에서"],
                        druid, ["사상 최강의 드루이드 (3)"]) == 1
    # Title and a zero-padded episode with 화 on one line; "1. ..." is the chapter name.
    assert k.title_card(["나 빼고 다 뉴비 002화", "1. 마나소드 오프라인!", "본문"], "나 빼고 다 뉴비",
                        ["나 빼고 다 뉴비 2화"]) == 1
    # Title alone, then volume and episode on the next line.
    assert k.title_card(["SSS급 뽑기 플레이어", "- 1권 5화", "본문"], "SSS급 뽑기 플레이어",
                        ["SSS급 뽑기 플레이어 5화"]) == 2
    # The marker on the third line takes the second with it.
    assert k.title_card(["SSS급 뽑기 플레이어", "부제", "5화", "본문"], "SSS급 뽑기 플레이어", []) == 3
    # A bare episode number.
    assert k.title_card(["002", "본문"], "아무 소설", []) == 1
    # A title with no marker after it stays, and so does a chapter that opens with prose.
    assert k.title_card(["SSS급 뽑기 플레이어", "본문이 이어진다.", "더 많은 본문"], "SSS급 뽑기 플레이어", []) == 0
    assert k.title_card(["나는 돈을 많이 벌어야 한다.", "3"], druid, ["사상 최강의 드루이드 (1)"]) == 0
    # A misread character in the title still counts.
    assert k.title_card(["사상 최강의 드르이드 (3)", "본문"], druid, []) == 1
    # OCR dropped the opening bracket.
    assert k.title_card(["사상 최강의 드루이드 3)", "본문"], druid, []) == 1
    # A long title set over two lines, the episode on the third (55032207).
    rogue = "빙의한 망나니가 알고 보니 무림 흑막"
    card = ["빙의한 망나니가", "알고 보니 무림 흑막", "2화", "이건 또 뭔 소리래?"]
    assert k.title_card(card, rogue, ["빙의한 망나니가 알고 보니 무림 흑막 2화"]) == 3
    assert k.title_card(card, rogue, ["2화"]) == 3
    assert k.title_card(card, rogue, []) == 3
    # Only the novel's first line, then prose: nothing goes.
    assert k.title_card(["빙의한 망나니가", "어디야?", "본문"], rogue, []) == 0


def test_the_line_under_the_card_names_the_chapter():
    for line in ("게임이 과연 돈이 될까 (1)", "게임이 과연 돈이 될까(4)", "프롤로그", "1. 마나소드 오프라인!"):
        assert k.chapter_subtitle(line) == line
    # Speech, sentences and long lines are the story, not a name.
    for line in ('"어 낯선 천장이다."', "“공자님, 정신이 드십니까?”", "나는 돈을 많이 벌어야 한다.",
                 "여기는 어디야?", "가" * 41, ""):
        assert k.chapter_subtitle(line) == ""


def test_episode_markers():
    for line in ("002", "002화", "(3)", "제3화", "#3", "EP.3", "- 1권 5화", "1권 5화", "3회"):
        assert k.is_number_line(line), line
    for line in ("1. 마나소드 오프라인!", "게임이 과연 돈이 될까 (2)", "3명이 왔다.", ""):
        assert not k.is_number_line(line), line


def test_the_title_card_setting_changes_the_cache_stamp():
    assert k.read_stamp("qota") != k.read_stamp("qota", "", False)
