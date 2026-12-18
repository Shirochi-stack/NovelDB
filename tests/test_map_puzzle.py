from io import BytesIO
from types import SimpleNamespace

from PIL import Image

from external_scraper import ExternalScraper
from noveldb.core.external import map_puzzle


def _png():
    image = Image.new('RGB', (800, 600), 'white')
    out = BytesIO()
    image.save(out, format='PNG')
    return out.getvalue()


def _row(text, x, y):
    return ([[x - 10, y - 5], [x + 10, y - 5], [x + 10, y + 5], [x - 10, y + 5]], text, .98)


def test_map_labels_match_requested_order(monkeypatch):
    rows = [
        _row('Daycare', 220, 140),
        _row('ljoeunjipa', 570, 290),
        _row('Villa', 570, 309),
        _row('Tap each place below on the map in order', 250, 390),
        _row('ljoeunjipVilla', 150, 430),
        _row('Daycare', 350, 430),
        _row('Submit', 680, 530),
    ]
    monkeypatch.setattr(map_puzzle, '_ocr', lambda: lambda image: (rows, None))
    assert map_puzzle.positions(_png()) == ([(570, 273), (220, 123)], (680, 530))


def test_map_labels_stop_on_ambiguous_match(monkeypatch):
    rows = [
        _row('Daycare', 220, 140), _row('Daycare', 570, 290),
        _row('Tap each place below on the map in order', 250, 390),
        _row('Daycare', 350, 430), _row('Submit', 680, 530),
    ]
    monkeypatch.setattr(map_puzzle, '_ocr', lambda: lambda image: (rows, None))
    assert map_puzzle.positions(_png()) is None


def test_hidden_sign_in_clicks_map_then_submit(monkeypatch):
    monkeypatch.setattr(map_puzzle, 'positions', lambda image: ([(570, 273), (220, 123)], (680, 530)))
    clicks = []
    page = SimpleNamespace(
        screenshot=lambda **kwargs: _png(),
        mouse=SimpleNamespace(click=lambda x, y: clicks.append((x, y))),
        wait_for_timeout=lambda ms: None,
        evaluate=lambda script: {'captcha': len(clicks) != 3},
    )
    assert ExternalScraper()._kpage_try_picture_puzzle(page)
    assert clicks == [(570, 273), (220, 123), (680, 530)]


def test_short_place_name_and_numbered_answer(monkeypatch):
    rows = [
        _row('CU', 220, 140), _row('Convenience', 570, 260), _row('Store', 570, 280),
        _row('Tap each place below on the map in order', 250, 390),
        _row('ConvenienceStore', 150, 430), _row('CU', 350, 430),
        _row('Submit', 680, 530),
    ]
    monkeypatch.setattr(map_puzzle, '_ocr', lambda: lambda image: (rows, None))
    assert map_puzzle.positions(_png()) == ([(570, 243), (220, 123)], (680, 530))

    monkeypatch.setattr(map_puzzle, 'positions', lambda image: None)
    monkeypatch.setattr(map_puzzle, 'icon_answer', lambda image: ('12', (350, 440), (680, 530)))
    clicks, typed = [], []
    page = SimpleNamespace(
        screenshot=lambda **kwargs: _png(),
        mouse=SimpleNamespace(click=lambda x, y: clicks.append((x, y))),
        keyboard=SimpleNamespace(type=typed.append),
        wait_for_timeout=lambda ms: None,
        evaluate=lambda script: {'captcha': len(clicks) != 2},
    )
    assert ExternalScraper()._kpage_try_picture_puzzle(page)
    assert clicks == [(350, 440), (680, 530)] and typed == ['12']


def test_hidden_sign_in_waits_for_picture_to_load(monkeypatch):
    reads, waits, clicks = [], [], []
    def delayed(image):
        reads.append(1)
        return ([(220, 123)], (680, 530)) if len(reads) == 3 else None

    monkeypatch.setattr(map_puzzle, 'positions', delayed)
    monkeypatch.setattr(map_puzzle, 'icon_answer', lambda image: None)
    page = SimpleNamespace(
        screenshot=lambda **kwargs: _png(),
        mouse=SimpleNamespace(click=lambda x, y: clicks.append((x, y))),
        wait_for_timeout=waits.append,
        evaluate=lambda script: {'captcha': len(clicks) != 2},
    )
    assert ExternalScraper()._kpage_try_picture_puzzle(page)
    assert len(reads) == 3 and waits[:2] == [500, 500]
    assert clicks == [(220, 123), (680, 530)]
