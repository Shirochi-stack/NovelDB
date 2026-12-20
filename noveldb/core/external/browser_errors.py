"""Errors the hidden browser raises, shared by Playwright builds and the QtWebEngine fallback.

The scraper catches `PlaywrightTimeoutError`; without Playwright (Lite) that name is `TimeoutError`
here, which the QtWebEngine browser (noveldb/qt/webengine_browser.py) raises.
"""


class Error(Exception):
    """A browser call failed (Playwright's `Error`)."""


class TimeoutError(Error):  # noqa: A001 - the name Playwright uses
    """A browser call ran out of time (Playwright's `TimeoutError`)."""
