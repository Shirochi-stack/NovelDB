"""One queued npia download, run by `NpiaPipelineMixin` without a window.

Each job has its own `DownloaderCore` and option snapshot and shares the app's signed-in
`NpiaAuth`. Interface work goes through `JobEvents` (log, status, progress) and `Prompts` (save
path, confirmation), so the Qt app, tests and the command line all run the same pipeline.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from concurrent.futures import TimeoutError as FutureTimeout
from typing import Optional

from downloader_core import AccessBlockedError, DownloaderCore, validate_chapter_payload
from noveldb.core.events import CancelToken, JobEvents, Prompts, format_eta
from noveldb.core.npia.pipeline import NpiaPipelineMixin
from noveldb.core.settings.legacy_vars import npia_values
from noveldb.core.settings.model import AppSettings

_logger = logging.getLogger("ND")


def _font_mapper(path: str):
    if not path or not os.path.isfile(path):
        return None
    try:
        from font_mapper import FontMapper

        return FontMapper(path)
    except Exception:
        return None


class NpiaJob(NpiaPipelineMixin):
    # After this many chapters in a row the browser could not read either, it is left alone for the
    # rest of the book: chapters that are not bought fail the same way there, a page load each.
    BROWSER_MISSES = 3
    # How long a chapter waits for the browser while another download is using it.
    BROWSER_WAIT_SECONDS = 300

    def __init__(
        self,
        novel_input: str,
        settings: AppSettings,
        auth,
        events: Optional[JobEvents] = None,
        prompts: Optional[Prompts] = None,
        cancel: Optional[CancelToken] = None,
        output_dir: Optional[str] = None,
        downloader_factory=DownloaderCore,
        browser=None,
    ) -> None:
        for name, value in npia_values(settings, novel_input, output_dir).items():
            setattr(self, name, value)
        self.events = events or JobEvents()
        self.prompts = prompts or Prompts()
        self.cancel_token = cancel or CancelToken()
        self.auth = auth
        self.downloader = downloader_factory(auth, self.log_message)
        self.font_mapper = _font_mapper(settings.npia.mapping_path)
        self.image_lock = threading.Lock()
        self.image_no = 1
        self.progress_value = 0
        self.progress_total = 0
        self._progress_start_time = None
        self._img_downloaded_count = 0
        self._stop_requested = False
        self._last_download_result = None
        # Browser fallback: the shared `BrowserWorker`, or None when it is off or there is none.
        self._browser = browser if settings.npia.use_browser_fallback else None
        self._browser_profile = settings.sources.browser_profile
        # The session key only when it belongs to an account; a guest key would hide the profile's sign-in.
        saved_key = settings.secrets.loginkey
        self._browser_key = saved_key if saved_key and saved_key == getattr(auth, "loginkey", "") else ""
        self._browser_lock = threading.Lock()
        self._browser_misses = 0
        self._browser_book = None
        self._browser_opened = False

    # -- browser fallback ----------------------------------------------------------

    def _browser_available(self, novel_id) -> bool:
        return self._browser is not None and not self._stop_requested and (
            novel_id != self._browser_book or self._browser_misses < self.BROWSER_MISSES
        )

    def _read_in_browser(self, chapter: dict, novel_id) -> Optional[str]:
        """The viewer JSON of a chapter the direct request could not read, or None."""
        if self._browser is None:
            return None
        with self._browser_lock:  # one page at a time, whatever the threads
            if novel_id != self._browser_book:
                self._browser_book, self._browser_misses = novel_id, 0
            if not self._browser_available(novel_id):
                return None
            title = chapter.get("title") or chapter["id"]
            self.log_message(f"Browser fallback: opening {title} in the browser.")
            try:
                payload = self._browser_payload(chapter, novel_id)
                if self._stop_requested:
                    return None
                if payload:
                    validate_chapter_payload(payload)
                    self._browser_misses = 0
                    self.log_message(f"Browser fallback: read {title}.")
                    return payload
                reason = "no chapter content"
            except AccessBlockedError as exc:
                self.log_message(f"Browser fallback: {title} blocked. {exc}")
                raise
            except Exception as exc:
                reason = str(exc) or type(exc).__name__
            self._browser_misses += 1
            self.log_message(f"Browser fallback: could not read {title} ({reason}).")
            if self._browser_misses >= self.BROWSER_MISSES:
                self.log_message(f"Browser fallback: {self._browser_misses} chapters in a row could not be read; "
                                 "not using the browser for the rest of this book.")
            return None

    def _browser_payload(self, chapter: dict, novel_id) -> Optional[str]:
        from noveldb.core.npia.ids import SITE_URL, novel_url

        def read(scraper):
            scraper.use_profile(self._browser_profile, novel_url(novel_id))
            if getattr(scraper, "_context", None) is None:
                self._browser_opened = True  # opened for this book, so closed after it
            return scraper.npia_viewer_payload(
                f"{SITE_URL.rstrip('/')}/viewer/{chapter['id']}", chapter.get("title") or chapter["id"],
                novel_url(novel_id), self._browser_key)

        # An Enter Browser window left open keeps the browser busy, as for every other download.
        release = getattr(getattr(self._browser, "_scraper", None), "release_login_browser", None)
        if callable(release) and release():
            self.log_message("Enter Browser was still open; closing it so the chapter can be read.")
        future = self._browser.submit(read, log=self.log_message)
        deadline = time.monotonic() + self.BROWSER_WAIT_SECONDS
        while True:
            try:
                return future.result(timeout=0.25)
            except FutureTimeout:
                if future.done():
                    raise
                if self._stop_requested:
                    future.cancel()
                    return None
                if time.monotonic() > deadline and future.cancel():
                    raise RuntimeError("the browser is busy with another download") from None

    def _close_browser(self) -> None:
        if self._browser_opened:
            self._browser.submit(lambda scraper: scraper.cleanup(), log=self.log_message)

    # -- hooks ---------------------------------------------------------------------

    def log_message(self, message):
        _logger.info(message)
        self.events.log(str(message))

    def _ui_status(self, text):
        self.events.status(text)

    def _ui_images(self, count):
        self.events.images(count)

    def _ui_warn(self, title, message, **kwargs):
        self.log_message(f"{title}: {message}")
        self.prompts.warn(title, message)

    def _ui_confirm(self, title, message, **kwargs):
        return self.prompts.confirm(title, message)

    def _ui_ask_save_path(self, **kwargs):
        folder = kwargs.get("initialdir") or ""
        name = kwargs.get("initialfile") or ""
        suggested = os.path.join(folder, name) if folder else name
        return self.prompts.ask_save_path(kwargs.get("title") or "Save", suggested, kwargs.get("defaultextension") or "") or ""

    def _update_progress(self, value=None, total=None, status_text=None):
        if total is not None:
            self.progress_total = total
            if self._progress_start_time is None and total:
                self._progress_start_time = time.time()
        if value is not None:
            self.progress_value = value
        if status_text is not None:
            self.events.status(status_text)
        self.events.progress(
            self.progress_value,
            self.progress_total,
            format_eta(self.progress_value, self.progress_total, self._progress_start_time),
        )

    # -- running -------------------------------------------------------------------

    def stop(self) -> None:
        self._stop_requested = True
        self.downloader.stop_signal = True

    def run(self) -> dict:
        """Download the novel; returns the queue result (ok, title, outputs, warnings, error)."""
        done = threading.Event()
        watcher = threading.Thread(target=self._watch_cancel, args=(done,), daemon=True)
        watcher.start()
        try:
            result = self._download_worker() or {}
        finally:
            done.set()
            self._close_browser()
        return self.queue_result(result, stopped=self._stop_requested)

    def _watch_cancel(self, done: threading.Event) -> None:
        """Turn a queue cancel into the pipeline's stop flags while the download runs."""
        while not done.is_set():
            if self.cancel_token.wait(0.25):
                self.stop()
                return

    @staticmethod
    def queue_result(result: dict, stopped: bool = False) -> dict:
        status = result.get("status", "failed")
        outputs = [p for p in (result.get("output_paths") or {}).values() if p]
        if not outputs and result.get("output_path"):
            outputs = [result["output_path"]]
        warnings = []
        if result.get("failed_chapters"):
            warnings.append(f"{len(result['failed_chapters'])} chapter(s) failed")
        if result.get("blocked_chapters"):
            warnings.append(f"{len(result['blocked_chapters'])} chapter(s) blocked")
        if result.get("image_failures"):
            warnings.append(f"{result['image_failures']} image(s) failed")
        ok = status not in ("failed", "cancelled", "stopped") and not stopped
        return {
            "ok": ok,
            "cancelled": stopped,
            "title": result.get("title") or "",
            "outputs": outputs,
            "warnings": warnings,
            "error": result.get("error") or ("" if ok else status),
            "status": "Done with warnings" if (ok and warnings) else ("Done" if ok else ""),
            "raw": result,
        }
