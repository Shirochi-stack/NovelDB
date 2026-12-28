"""Reader picture check instructions seen in both language settings."""

import base64
from pathlib import Path

from PIL import Image

from noveldb.core.external.symbol_puzzle import _regions, _request, _scores, solve


SAMPLE = Path(__file__).parent / "fixtures" / "reader_symbols_sample.webp"
UMBRELLA = Path(__file__).parent / "fixtures" / "reader_symbols_umbrella.webp"
ORDER = "Please press in the order of Flower → Fish → Moon"


def test_symbol_order_instructions():
    assert _request("Please press in the order of Flower → Fish → Moon") == (
        "order", ["flower", "fish", "moon"])
    assert _request("\ubb3c\uace0\uae30 → \uc5f4\uc1e0 → \uc790\ub3d9\ucc28 \uc21c\uc11c\ub85c \ub20c\ub7ec \uc8fc\uc138\uc694") == (
        "order", ["fish", "key", "car"])


def test_symbol_grid_instructions():
    assert _request("\ubcc4\uc774 \uc788\ub294 \uce78\uc744 \ubaa8\ub450 \uace0\ub978 \ub4a4 \ud655\uc778\uc744 \ub20c\ub7ec \uc8fc\uc138\uc694") == (
        "grid", ["star"])
    assert _request("Select all squares containing flowers") == (
        "grid", ["flower"])


def test_symbol_order_rescales_larger_picture_and_keeps_large_distractor():
    answer = solve(SAMPLE.read_bytes(), ORDER)
    assert answer == {"kind": "order", "width": 801, "height": 500,
                      "points": [(355, 310), (536, 128), (172, 180)]}


def test_symbol_order_matches_ambiguous_umbrella():
    assert solve(UMBRELLA.read_bytes(), "Umbrella → Flower → Cup") == {
        "kind": "order", "width": 320, "height": 200,
        "points": [(169, 161), (253, 74), (71, 157)],
    }


def test_mobile_symbol_detection_rescales_tap_points():
    from playwright.sync_api import sync_playwright

    bundle = Path(__file__).parents[1] / "scripts" / "generic" / "generic-lib.js"
    source = bundle.read_text(encoding="utf-8")
    start = source.index("async function bkrSymbolAnswer(root)")
    end = source.index("async function waitForBkrReader", start)
    function = source[start:end]
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page()
        page.add_script_tag(content=function)
        for fixture, question, expected in (
            (SAMPLE, ORDER, [[355, 310], [536, 128], [172, 180]]),
            (UMBRELLA, "Umbrella → Flower → Cup", [[169, 161], [253, 74], [71, 157]]),
        ):
            picture = Image.open(fixture).convert("RGB")
            picture = picture.resize((480, round(picture.height * 480 / picture.width)),
                                     Image.Resampling.BICUBIC)
            regions = _regions(picture, "order")
            assert len(regions) >= 4
            scores = _scores(picture, regions)[1].tolist()
            image = "data:image/webp;base64," + base64.b64encode(fixture.read_bytes()).decode("ascii")
            answer = page.evaluate("""async ({image, scores, question}) => {
                document.body.innerHTML = `<div id="challenge"><p></p><img id="im"></div>`;
                document.querySelector('p').textContent = question;
                document.querySelector('#im').src = image;
                window.__npiaSymbolVision = async ({count}) => count === scores.length ? {scores} : null;
                return await bkrSymbolAnswer(document.querySelector('#challenge'));
            }""", {"image": image, "scores": scores, "question": question})
            assert answer == {"kind": "order", "width": Image.open(fixture).width,
                              "height": Image.open(fixture).height, "points": expected}
        browser.close()
