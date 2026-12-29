"""Runs queued jobs: npia lines on the native pipeline, everything else on the browser worker."""

from __future__ import annotations

from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import replace
from typing import Callable, Optional

from noveldb.core import browser_install, net_timeouts
from noveldb.core.events import CancelToken, JobEvents, Prompts
from noveldb.core.queue.model import Job
from noveldb.core.settings.model import AppSettings
from noveldb.core.sources import NPIA_NATIVE


class JobDispatcher:
    """The `QueueRunner` executor.

    `settings` returns the current settings (snapshotted per job), `events_for(job)` the events
    sink for one job, and `browser` is the shared `BrowserWorker`.
    """

    def __init__(
        self,
        settings: Callable[[], AppSettings],
        auth,
        browser,
        events_for: Callable[[Job], JobEvents],
        prompts: Optional[Prompts] = None,
        npia_job_factory=None,
        external_job_factory=None,
    ) -> None:
        self._settings = settings
        self._auth = auth
        self._browser = browser
        self._events_for = events_for
        self._prompts = prompts or Prompts()
        if npia_job_factory is None:
            from noveldb.core.npia.job import NpiaJob as npia_job_factory
        if external_job_factory is None:
            from noveldb.core.external.job import ExternalJob as external_job_factory
        self._npia_job = npia_job_factory
        self._external_job = external_job_factory

    def __call__(self, job: Job, token: CancelToken, output_dir=None) -> dict:
        settings = self._settings()
        requested = settings.effective(job.source)
        if job.range_override:
            from noveldb.core import chapter_range

            low, high, listed = chapter_range.read(job.range_override)
            requested = replace(requested, range_from=low, range_to=high, range_list=listed)
            settings = replace(settings, overrides={}, shared=requested)
        widened = ""
        if job.source == "kpage" and requested.auto_purchase and not job.library_target and not job.upload_range:
            # Auto purchase only unlocks chapters the download reads, so its range is downloaded
            # too: "1-3" with auto purchase "4-12" is chapters 1 to 12, not 1 to 3 and no purchase.
            from noveldb.core import chapter_range

            before = (requested.range_from, requested.range_to, requested.range_list)
            low, high, listed = chapter_range.together(
                *before, requested.purchase_from, requested.purchase_to, requested.purchase_list)
            if (low, high, listed) != before:
                widened = (f"Auto purchase {chapter_range.named(requested.purchase_from, requested.purchase_to, requested.purchase_list)} "
                           f"is outside the chapter range {chapter_range.named(*before)}: "
                           f"downloading chapters {chapter_range.named(low, high, listed)}.")
                requested = replace(requested, range_from=low, range_to=high, range_list=listed)
                settings = replace(settings, overrides={}, shared=requested)
        job.download_ranged = requested.range_from is not None or requested.range_to is not None
        if not job.library_target and not job.upload_range:
            job.chapters = ([requested.range_from, requested.range_to, requested.range_list]
                            if job.download_ranged else [])
        if job.library_target:
            settings = replace(settings, overrides={}, shared=replace(requested, formats=("epub",),
                               range_from=None, range_to=None, append_range=False, use_cache=True,
                               generate_on_stop=False), upload=replace(settings.upload, auto_upload=False))
        elif len(job.upload_range or ()) >= 2:
            # The chapters to share, in this source's selected formats; cached chapters are reused.
            low, high = job.upload_range[:2]
            listed = str(job.upload_range[2]) if len(job.upload_range) > 2 else ""
            job.download_ranged = True
            job.chapters = [low, high, listed]
            settings = replace(settings, overrides={}, shared=replace(
                requested, range_from=low, range_to=high, range_list=listed, use_cache=True,
                auto_purchase=False, generate_on_stop=False))
        net_timeouts.configure_from(settings)  # the minimum waits this job runs with
        browser_install.configure_from(settings)
        events = self._events_for(job)
        if widened:
            events.log(widened)
        output_dir = output_dir or job.output_dir or None
        if job.engine == NPIA_NATIVE and not settings.sources.signed_in_browser:
            return self._npia_job(job.input, settings, self._auth, events, self._prompts, token, output_dir,
                                  browser=self._browser).run()
        url = job.input
        if settings.sources.signed_in_browser and job.source == "npia" and "://" not in url:
            from noveldb.core.npia.ids import novel_url

            url = novel_url(url.rsplit(",", 1)[-1].strip())
        external = self._external_job(url, settings, job.source, events, token, output_dir)
        # An Enter Browser window left open keeps the browser worker (and the profile) busy, so a
        # download would wait for it for ever. Close it: its sign-in is saved as it closes.
        release = getattr(getattr(self._browser, "_scraper", None), "release_login_browser", None)
        if not settings.sources.signed_in_browser and callable(release) and release():
            events.log("Enter Browser was still open; closing it so the download can start.")
        submit = self._browser.submit_everyday if settings.sources.signed_in_browser else self._browser.submit
        future = submit(external.run, log=external._log)
        while True:
            try:
                return future.result(timeout=0.25)
            except FutureTimeout:
                if token.cancelled:
                    external.stop()
