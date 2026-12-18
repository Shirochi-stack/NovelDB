"""The mobile picture check reaches a separate frame without showing a browser tab."""

import json
from pathlib import Path

import pytest


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "kpage" / "picture.js"


def test_mobile_picture_clicks_requested_map_places_in_order():
    api = pytest.importorskip("playwright.sync_api")
    with api.sync_playwright() as pw:
        browser = pw.chromium.launch()
        context = browser.new_context(viewport={"width": 1280, "height": 800})
        context.add_init_script(path=str(SCRIPT))

        def route(request):
            if "frame." in request.request.url:
                request.fulfill(body="""
                    <button id="cu" style="position:absolute;left:85px;top:80px;width:30px;height:30px">CU</button>
                    <button id="pharmacy" style="position:absolute;left:285px;top:110px;width:30px;height:30px">P</button>
                    <button id="submit" type="submit" style="position:absolute;left:285px;top:535px">Submit</button>
                    <script>
                        for (const button of document.querySelectorAll('button')) button.onclick = () =>
                            parent.postMessage({kind:'test-click', id:button.id}, '*');
                    </script>
                """, content_type="text/html")
            else:
                request.fulfill(body="""
                    <iframe src="https://frame.npia.test/" style="position:absolute;left:100px;top:100px;width:690px;height:650px;border:0"></iframe>
                """, content_type="text/html")

        context.route("**/*", route)
        page = context.new_page()
        page.goto("https://npia.test/")
        page.wait_for_function("!!window.__npiaSolvePicture && document.querySelector('iframe')?.contentWindow")
        words = [
            ("Tap each place below on the map in order", 110, 405, 550, 435),
            ("CU", 140, 485, 170, 515), ("Pharmacy", 300, 485, 410, 515),
            ("CU", 185, 205, 215, 235), ("Pharmacy", 345, 235, 455, 265),
            ("Submit", 380, 635, 460, 665),
        ]
        snapshot = json.dumps({"width": 1280, "height": 800, "png": "AA==", "words": [
            {"text": text, "left": left, "top": top, "right": right, "bottom": bottom}
            for text, left, top, right, bottom in words
        ]})
        result = page.evaluate("""async raw => {
            window.clicks = [];
            window.addEventListener('message', event => {
                if (event.data?.kind === 'test-click') window.clicks.push(event.data.id);
            });
            const solved = await window.__npiaSolvePicture(raw);
            await new Promise(resolve => setTimeout(resolve, 100));
            return {solved, clicks:window.clicks};
        }""", snapshot)
        assert result == {"solved": True, "clicks": ["cu", "pharmacy", "submit"]}
        browser.close()
