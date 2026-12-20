"""Stop reaches a download waiting between chapters (the rate-limit wait used to ignore it)."""

import threading
import time


def test_the_wait_between_chapters_ends_when_stop_is_pressed():
    from external_scraper import ExternalScraper

    scraper = ExternalScraper(logger=lambda message: None)
    threading.Timer(0.3, lambda: setattr(scraper, "_stop_requested", True)).start()
    started = time.monotonic()
    scraper._sleep_interval(7, 7)
    assert time.monotonic() - started < 1.5


def test_the_wait_still_lasts_without_stop():
    from external_scraper import ExternalScraper

    scraper = ExternalScraper(logger=lambda message: None)
    started = time.monotonic()
    delay = scraper._sleep_interval(0.3, 0.3)
    assert delay == 0.3 and time.monotonic() - started >= 0.29
