from io import BytesIO

import pytest
from PIL import Image, ImageDraw

from external_scraper import ExternalScraper
from noveldb.core.external.puzzle_position import displacement


def picture(*, piece=True, target=True):
    image = Image.new('RGB', (480, 240), (91, 45, 43))
    draw = ImageDraw.Draw(image)
    for x, fill, enabled in ((122, (140, 65, 43), piece), (326, (10, 20, 22), target)):
        if enabled:
            draw.rectangle((x, 154, x + 43, 211), fill=fill, outline='white', width=2)
    out = BytesIO()
    image.save(out, format='PNG')
    return out.getvalue()


def test_color_match_requires_one_piece_and_one_hole():
    assert displacement(picture()) == 204
    assert displacement(picture(piece=False)) is None
    assert displacement(picture(target=False)) is None


def test_outline_match_ignores_unrelated_dark_patch():
    image = Image.open(BytesIO(picture()))
    ImageDraw.Draw(image).rectangle((225, 20, 265, 70), fill=(10, 20, 22))
    out = BytesIO()
    image.save(out, format='PNG')
    assert displacement(out.getvalue()) == 204


def test_reader_moves_and_submits_matched_position():
    api = pytest.importorskip('playwright.sync_api')
    from base64 import b64encode

    with api.sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page()
        source = b64encode(picture()).decode()
        page.set_content(f'''
            <div data-bk-puzzle>
              <img width="480" height="240" src="data:image/png;base64,{source}">
              <div style="position:relative;width:480px;height:70px">
                <button aria-label="조각 밀기" style="position:absolute;left:122px;width:50px">Move</button>
              </div>
            </div>
            <script>
              window.submitted = 0;
              document.querySelector('[aria-label]').onkeydown = function(e) {{
                if (e.key === 'Enter') {{ submitted++; return; }}
                e.preventDefault();
                this.style.left = parseInt(this.style.left) +
                    (e.shiftKey ? 1 : 4) * (e.key === 'ArrowLeft' ? -1 : 1) + 'px';
              }};
            </script>''')
        assert page.evaluate(ExternalScraper._BKR_KEYBOARD_HELP)
        assert ExternalScraper()._bkr_try_puzzle(page)
        assert page.locator('[aria-label="조각 밀기"]').evaluate('el => parseInt(el.style.left)') == 326
        assert page.evaluate('submitted') == 1
        browser.close()
