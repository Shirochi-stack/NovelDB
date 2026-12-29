"""Download page: what to download and how, like the mobile Add tab."""

from __future__ import annotations

from dataclasses import replace
from time import monotonic
from typing import Optional

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QGuiApplication, QIcon
from PySide6.QtWidgets import (
    QCheckBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSplitter,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from noveldb.core import browser_install, paths
from noveldb.core.settings.model import NPIA, OUTPUT_FORMATS
from noveldb.core.sources import BROWSER, detect_source, engine_for, input_url_and_range, split_inputs
from noveldb.qt.context import AppContext
from noveldb.qt import icons
from noveldb.qt.scale import bind_size, bind_title, on_scale
from noveldb.qt.widgets import Chip, RangeField, dspin, field_group, flow, hint, section, set_quietly, spin

NL = chr(10)
FORMAT_LABELS = {"epub": "EPUB", "txt": "TXT", "pdf": "PDF", "cbz": "CBZ", "folder": "Folder", "zip": "ZIP"}
NPIA_FORMATS = ("epub", "txt", "pdf", "folder", "zip")


class InputBox(QPlainTextEdit):
    """URL/ID box that also accepts dropped links and text files."""

    def __init__(self) -> None:
        super().__init__()
        self.setAcceptDrops(True)
        self.setPlaceholderText(
            "Paste novel links, npia IDs or \"Title,ID\" lines - one per line. Add 4, 4-7 or 4,7 after a link for its own chapters.\n"
            "Lines starting with # are skipped."
        )
        self.setTabChangesFocus(True)

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls() or event.mimeData().hasText():
            event.acceptProposedAction()
        else:
            super().dragEnterEvent(event)

    def dropEvent(self, event):
        mime = event.mimeData()
        lines = []
        for url in mime.urls() if mime.hasUrls() else []:
            if url.isLocalFile() and url.toLocalFile().lower().endswith(".txt"):
                try:
                    with open(url.toLocalFile(), "r", encoding="utf-8-sig") as handle:
                        lines.extend(handle.read().splitlines())
                except OSError:
                    continue
            elif url.scheme() in ("http", "https"):
                lines.append(url.toString())
        if not lines and mime.hasText():
            lines = mime.text().splitlines()
        if lines:
            self.append_lines(lines)
            event.acceptProposedAction()

    def append_lines(self, lines) -> None:
        existing = self.toPlainText().rstrip("\n")
        added = "\n".join(line.strip() for line in lines if line.strip())
        self.setPlainText(f"{existing}\n{added}" if existing else added)


# The log column's share of the Download page. It stays the same at every window size and scale;
# dragging the splitter sets a new share for the session.
LOG_SHARE = 0.4


class DownloadPage(QWidget):
    openCart = Signal()
    queued = Signal(int)
    toolRequested = Signal(str)
    stitchingRequested = Signal()

    def __init__(self, context: AppContext) -> None:
        super().__init__()
        self.context = context
        self._source: Optional[str] = None  # source whose run settings the controls edit
        self._lines: list[tuple[str, Optional[str]]] = []

        self.input = InputBox()
        self.input.setMinimumHeight(90)
        self.input.setMaximumHeight(150)
        paste = QPushButton("Paste")
        paste.clicked.connect(self._paste)
        clear = QPushButton("Clear")
        clear.clicked.connect(self.input.clear)
        self.cart_button = QPushButton()
        icons.set_icon(self.cart_button, icons.CART)
        self.cart_button.clicked.connect(self.openCart.emit)
        from noveldb.qt.tools import TOOLS, available

        tools_menu = QMenu(self)
        for tool, label in TOOLS:
            if tool == "-":
                tools_menu.addSeparator()
                continue
            if tool == "webtoons_emulator_toggle":
                self._add_webtoons_emulator_toggle(tools_menu, label, available)
                continue
            action = tools_menu.addAction(label)
            ok, reason = available(tool)
            action.setEnabled(ok)
            if reason:
                action.setToolTip(reason)
            action.triggered.connect(lambda _=False, t=tool: self.toolRequested.emit(t))
        tools_menu.setToolTipsVisible(True)
        tools = QToolButton()
        tools.setText("Tools")
        tools.setProperty("menu", True)
        bind_size(tools_menu, min_width=320)
        tools.setPopupMode(QToolButton.InstantPopup)
        tools.setMenu(tools_menu)

        # Browser sign-in, as the old external window had it: Enter Browser with the regular Chrome
        # profile switch. Enter App (sfc) is in the Tools menu, next to the other sfc session tools.
        enter_browser = QPushButton("Enter Browser")
        icons.set_icon(enter_browser, icons.MINING)
        bind_size(enter_browser, min_width=150)
        self.enter_browser = enter_browser
        self._enter_browser_ok, self._enter_browser_reason = available("enter_browser")
        enter_browser.clicked.connect(lambda: self.toolRequested.emit("enter_browser"))
        # Off while a download runs: it would open the same browser profile the download is using.
        context.hub.jobChanged.connect(lambda _job_id: self._update_enter_browser())
        self._update_enter_browser()
        self.regular_browser = QCheckBox("Use regular browser")
        self.regular_browser.setToolTip("Use installed Chrome with the selected app profile.")
        self.regular_browser.toggled.connect(lambda on: context.update_settings(
            lambda s: replace(s, sources=replace(s.sources, regular_browser=on))))
        self.signed_in_browser = QCheckBox("Use everyday Chrome")
        self.signed_in_browser.setToolTip("Overrides Use regular browser for downloads. "
                                           "Uses your running Chrome session. Enable chrome://inspect/#remote-debugging.")
        self.signed_in_browser.toggled.connect(lambda on: context.update_settings(
            lambda s: replace(s, sources=replace(s.sources, signed_in_browser=on))))
        # Enter Browser profiles: each keeps its own sign-in sessions, so several accounts of one site
        # can stay signed in. Downloads use the profile selected here.
        # A menu button like Tools (a combo box's popup came up one row tall under the app's style).
        self.profile = QToolButton()
        self.profile.setProperty("menu", True)
        self.profile.setPopupMode(QToolButton.InstantPopup)
        self.profile.setToolTip("The Enter Browser profile in use. Each profile keeps its own sign-in sessions; "
                                "downloads use the selected one. \"New Profile\" adds another.")
        self.profile_menu = QMenu(self)
        bind_size(self.profile_menu, min_width=180)
        self.profile.setMenu(self.profile_menu)
        self._profiles_shown = (0, 0)
        # The account each profile is signed in with appears once a download has seen it.
        self.profile_menu.aboutToShow.connect(self._refresh_profiles)
        context.hub.jobChanged.connect(self._profiles_after_job)
        browser_row = flow(enter_browser, self.profile, self.regular_browser, self.signed_in_browser, spacing=10)
        # The run button sits with the box it acts on, not at the bottom of the page.
        self.download = QPushButton("Download")
        icons.set_icon(self.download, icons.DOWNLOAD)
        self.download.setProperty("primary", True)
        self.download.setCursor(Qt.PointingHandCursor)
        self.download.setToolTip("Queue the links above and everything in the link cart.")
        self.download.clicked.connect(self._download)
        # Upload without a trip to the Queue page: it asks which saved folders and files to send.
        self.upload = QPushButton("Upload...")
        self.upload.setToolTip("Upload saved downloads and get share links. It asks which folders and files "
                               "to send: the finished downloads and everything else in the Save to folder.")
        self.upload.clicked.connect(self._upload)
        self.summary = hint("")
        # The buttons wrap instead of being cut off when the column is narrow; the summary sits below.
        # The rows are as far apart as the flow's own wrapped rows, so a wrapped Link cart sits evenly
        # between the buttons and the browser row.
        input_actions = QVBoxLayout()
        input_actions.setSpacing(8)
        # Download sits before the link cart it also queues, so a narrow column wraps the cart button, not it.
        input_actions.addWidget(flow(paste, clear, tools, self.download, self.cart_button, self.upload))
        input_actions.addWidget(self.summary)
        input_actions.addWidget(browser_row)
        self.chrome_status = QLabel()
        self.chrome_status.setWordWrap(True)
        open_setup = QPushButton("Open Chrome setup")
        open_setup.clicked.connect(self._open_chrome_setup)
        copy_setup = QPushButton("Copy Chrome setup address")
        copy_setup.clicked.connect(lambda: QGuiApplication.clipboard().setText(browser_install.CHROME_SETUP_URL))
        self.chrome_help = QWidget()
        chrome_layout = QVBoxLayout(self.chrome_help)
        chrome_layout.setContentsMargins(0, 0, 0, 0)
        chrome_layout.addWidget(self.chrome_status)
        chrome_layout.addWidget(flow(open_setup, copy_setup))
        self.chrome_help.hide()
        input_actions.addWidget(self.chrome_help)
        self.summary.hide()

        self.detected = QWidget()
        self.detected_layout = None
        self.detected_holder = QVBoxLayout()
        self.detected_holder.setContentsMargins(0, 0, 0, 0)
        self.scope = hint("")

        # Run settings ---------------------------------------------------------------
        self.format_chips = {fmt: Chip(FORMAT_LABELS[fmt], on_change=lambda on, f=fmt: self._toggle_format(f, on))
                             for fmt in OUTPUT_FORMATS}
        formats_row = flow(*self.format_chips.values())
        self.separate_txt = Chip("Separate TXT files", on_change=lambda on: self._run(separate_txt=on))
        self.separate_txt.setToolTip("Save one TXT file per chapter, in a folder per book.")
        self.separate_txt_row = flow(self.separate_txt)
        self.manga_layout = Chip("Manga", on_change=lambda _on: self._set_export_layout(False))
        self.webtoon_layout = Chip("Webtoon", on_change=lambda _on: self._set_export_layout(True))
        self.stitching_settings = QPushButton("Stitching settings")
        self.stitching_settings.clicked.connect(self.stitchingRequested)
        self.export_layout_row = flow(QLabel("Image layout"), self.manga_layout,
                                      self.webtoon_layout, self.stitching_settings)

        self.threads = spin(1, 1, 64, lambda v: self._run(threads=v))
        self.workers_label = QLabel("Image Workers")
        self.workers = spin(1, 1, 32, self._set_workers)
        workers_group = QWidget()
        wl = QHBoxLayout(workers_group)
        wl.setContentsMargins(0, 0, 0, 0)
        wl.setSpacing(6)
        wl.addWidget(self.workers_label)
        wl.addWidget(self.workers)
        threads_row = flow(field_group("Threads", self.threads), workers_group, spacing=18)

        self.interval_min = dspin(2.0, 0.0, 300.0, lambda v: self._run(interval_min=v))
        self.interval_max = dspin(5.0, 0.0, 300.0, lambda v: self._run(interval_max=v))
        self.retries = spin(5, 0, 50, lambda v: self._run(max_retries=v))
        rate_row = flow(field_group("Rate Limiting  Min", self.interval_min),
                        field_group("Max", self.interval_max),
                        field_group("Retries", self.retries), spacing=18)

        # One field each, typed like pages in a print dialog (4 or 4-7), so both fit on a row.
        self.range = RangeField(lambda low, high, listed: self._run(range_from=low, range_to=high, range_list=listed),
                                allow_bare_end=True)
        self.auto_purchase = Chip("Auto purchase", on_change=lambda on: self._run(auto_purchase=on))
        self.auto_purchase.setToolTip(
            "Unlocks the paid chapters in its range with the account's free tickets before downloading "
            "them: a gift ticket first, then a wait-for-free ticket, then tickets you already hold. "
            "It never pays with cash. Its chapters are downloaded as well as the chapter range: "
            "1-3 with auto purchase 4-12 downloads chapters 1 to 12. kpage only for now.")
        from noveldb.core import chapter_range

        self.purchase_range = RangeField(
            lambda low, high, listed: self._run(purchase_from=low, purchase_to=high, purchase_list=listed),
            chapter_range.PURCHASE_PLACEHOLDER)
        purchase_group = QWidget()
        pl = QHBoxLayout(purchase_group)
        pl.setContentsMargins(0, 0, 0, 0)
        pl.setSpacing(6)
        pl.addWidget(self.auto_purchase)
        pl.addWidget(self.purchase_range)
        range_row = flow(field_group("Chapter range", self.range), purchase_group, spacing=18)

        self.skip_paid = Chip("Skip paid", on_change=lambda on: self._run(skip_paid=on))
        self.number_chapters = Chip("Number chapters", on_change=lambda on: self._run(number_chapters=on))
        self.generate_on_stop = Chip("Generate on stop", on_change=lambda on: self._run(generate_on_stop=on))
        self.use_cache = Chip("Use cache", on_change=lambda on: self._run(use_cache=on))
        self.cache_images = Chip("Cache images", on_change=lambda on: self._run(cache_images=on))
        self.author_notices = Chip("Download Author Notices", on_change=lambda on: context.update_settings(
            lambda s: replace(s, npia=replace(s.npia, include_notices=on))))
        self.author_notices.setToolTip("Include npia author notices when downloading with the native engine.")
        self.browser_fallback = Chip("Browser fallback", on_change=lambda on: context.update_settings(
            lambda s: replace(s, npia=replace(s.npia, use_browser_fallback=on))))
        self.browser_fallback.setToolTip("Open an npia chapter in the browser when it cannot be read directly.")
        # The npia chips stay in place whatever is typed, so they can be set before a link is pasted.
        # In one group, so a narrow column wraps them together and they stay side by side.
        npia_chips = QWidget()
        nl = QHBoxLayout(npia_chips)
        nl.setContentsMargins(0, 0, 0, 0)
        nl.setSpacing(8)
        nl.addWidget(self.author_notices)
        nl.addWidget(self.browser_fallback)
        chips_row = flow(self.skip_paid, self.number_chapters, self.generate_on_stop, self.use_cache,
                         self.cache_images, npia_chips)

        # Output -----------------------------------------------------------------------
        self.folder = QLineEdit()
        self.folder.setPlaceholderText(str(paths.default_output_dir()))
        self.folder.editingFinished.connect(self._folder_edited)
        browse = QPushButton("Browse...")
        browse.clicked.connect(self._browse)
        self.ask_each_time = QCheckBox("Ask each time")
        self.ask_each_time.toggled.connect(
            lambda on: context.update_settings(lambda s: replace(s, output=replace(s.output, ask_each_time=on))))
        folder_row = QHBoxLayout()
        folder_row.addWidget(QLabel("Save to"))
        folder_row.addWidget(self.folder, 1)
        folder_row.addWidget(browse)
        folder_row.addWidget(self.ask_each_time)
        from noveldb.core import platform_services

        self.shutdown = QCheckBox("Shut down computer after successful download")
        self.shutdown.setToolTip("When the whole queue finishes without failures, shut down after a "
                                 "60-second countdown you can cancel.")
        self.shutdown.toggled.connect(lambda on: context.update_settings(
            lambda s: replace(s, output=replace(s.output, shutdown_after_success=on))))
        self.shutdown.setVisible(platform_services.shutdown_supported())

        body = QWidget()
        layout = QVBoxLayout(body)
        layout.setContentsMargins(18, 12, 12, 12)
        layout.setSpacing(6)
        title = bind_title(QLabel("Download"), 24)
        layout.addWidget(title)
        layout.addWidget(self.input)
        layout.addLayout(input_actions)
        layout.addLayout(self.detected_holder)
        layout.addWidget(section("Output formats"))
        layout.addWidget(formats_row)
        layout.addWidget(self.separate_txt_row)
        layout.addWidget(self.export_layout_row)
        layout.addWidget(section("Speed"))
        layout.addWidget(self.scope)
        layout.addWidget(threads_row)
        layout.addWidget(rate_row)
        layout.addWidget(section("Chapters"))
        layout.addWidget(range_row)
        layout.addWidget(chips_row)
        layout.addWidget(section("Save"))
        layout.addLayout(folder_row)
        layout.addWidget(self.shutdown)
        layout.addStretch(1)

        # Right-hand column: the npia account and image options (the window has the room).
        from noveldb.qt.pages.settings import images_form, npia_account_panel

        self.account = npia_account_panel(context)
        self.images = images_form(context, panel=True)
        side = QWidget()
        side_layout = QVBoxLayout(side)
        side_layout.setContentsMargins(0, 12, 8, 12)
        side_layout.setSpacing(10)
        side_layout.addWidget(self.account)
        side_layout.addWidget(self.images)
        side_layout.addStretch(1)
        bind_size(side, min_width=360, max_width=480)
        # The options keep a compact width (scaled with the window) inside their share of the page.
        bind_size(body, min_width=420, max_width=640)
        columns = QWidget()
        bind_size(columns, max_width=640 + 480 + 16)
        columns_layout = QHBoxLayout(columns)
        columns_layout.setContentsMargins(0, 0, 0, 0)
        columns_layout.setSpacing(8)
        columns_layout.addWidget(body, 1)
        columns_layout.addWidget(side, 0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.NoFrame)
        scroll.setWidget(columns)
        # The log sits in a column on the right of this page, as in the old window; the main
        # window moves its one log panel here while this page is shown.
        self.log_dock = QWidget()
        bind_size(self.log_dock, min_width=360)
        dock_layout = QVBoxLayout(self.log_dock)
        dock_layout.setContentsMargins(0, 8, 8, 8)
        dock_layout.setSpacing(0)
        self.split = QSplitter(Qt.Horizontal)
        self.split.setHandleWidth(12)
        self.split.setChildrenCollapsible(False)
        self.split.addWidget(scroll)
        self.split.addWidget(self.log_dock)
        self.split.splitterMoved.connect(self._split_moved)
        self._log_share = LOG_SHARE
        # Minimum widths scale too; refit before the window paints at the new scale.
        on_scale(self, self._fit_split, now=False)
        outer = QHBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        outer.addWidget(self.split)

        self._detect_timer = QTimer(self)
        self._detect_timer.setSingleShot(True)
        self._detect_timer.setInterval(250)
        self._detect_timer.timeout.connect(self._detect)
        self.input.textChanged.connect(self._detect_timer.start)
        # Clickable right away; `_download` detects again before queueing.
        self.input.textChanged.connect(self._text_changed)
        # Downloads starting and ending turn the button into Stop and back.
        context.hub.jobChanged.connect(lambda _job_id: self._update_download_button())
        context.settingsChanged.connect(self.refresh)
        context.cartChanged.connect(self._refresh_cart)
        # The box keeps its links across restarts: saved a moment after each change and when the
        # app closes, put back when it opens.
        self._box_path = paths.data_dir() / "download-box.txt"
        self._restore_box()
        self._box_timer = QTimer(self)
        self._box_timer.setSingleShot(True)
        self._box_timer.setInterval(600)
        self._box_timer.timeout.connect(self._save_box)
        self.input.textChanged.connect(self._box_timer.start)
        application = QGuiApplication.instance()
        if application is not None:
            application.aboutToQuit.connect(self._save_box)
        self._refresh_cart()
        self._detect()

    def _restore_box(self) -> None:
        try:
            text = self._box_path.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            return
        if text.strip():
            self.input.setPlainText(text)

    def _save_box(self) -> None:
        try:
            text = self.input.toPlainText()
            if text.strip():
                self._box_path.write_text(text, encoding="utf-8")
            else:
                self._box_path.unlink(missing_ok=True)
        except (OSError, RuntimeError):  # the folder is gone, or the page is (the app is closing)
            pass

    def _fit_split(self) -> None:
        """Give the log its fixed share of the page (at least its minimum width), the options the rest."""
        total = self.split.width() - self.split.handleWidth()
        if total < 600:
            return
        log = max(self.log_dock.minimumWidth(), round(total * self._log_share))
        self.split.setSizes([total - log, log])

    def _split_moved(self, *_args) -> None:
        left, log = self.split.sizes()
        if left + log > 0:
            self._log_share = log / (left + log)

    def showEvent(self, event):
        super().showEvent(event)
        QTimer.singleShot(0, self._fit_split)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit_split()

    # -- input -------------------------------------------------------------------------

    def _paste(self) -> None:
        text = QGuiApplication.clipboard().text()
        if text.strip():
            self.input.append_lines(text.splitlines())

    def add_lines(self, lines) -> None:
        self.input.append_lines(lines)

    def _detect(self) -> None:
        lines = split_inputs(self.input.toPlainText())
        engine_pref = "browser" if self.context.settings.sources.signed_in_browser else self.context.settings.npia.engine
        self._lines = [(line, detect_source(line)) for line in lines]
        chips = []
        for line, source in self._lines[:40]:
            if source is None:
                text = f"? {line[:40]}"
            else:
                engine = engine_for(line, source, engine_pref)
                label = source + (" (browser)" if source == NPIA and engine == BROWSER else "")
                text = f"{label} - {line[:48]}"
            chip = QLabel(text)
            chip.setProperty("hint", source is None)
            chip.setStyleSheet("padding: 2px 8px; border-radius: 6px; border: 1px solid palette(mid);")
            chip.setToolTip(line)
            chips.append(chip)
        if len(self._lines) > 40:
            chips.append(hint(f"+{len(self._lines) - 40} more"))
        if self.detected_layout is not None:
            self.detected.setParent(None)
            self.detected.deleteLater()
        self.detected = flow(*chips, spacing=6) if chips else QWidget()
        self.detected_layout = self.detected.layout()
        self.detected_holder.addWidget(self.detected)
        sources = [source for _line, source in self._lines if source]
        self._source = sources[0] if sources else None
        unknown = sum(1 for _line, source in self._lines if source is None)
        self._update_download_button()
        self.summary.setText(f"{unknown} line(s) not recognised" if unknown else "")
        self.summary.setVisible(bool(unknown))
        self.refresh()

    # -- run settings --------------------------------------------------------------------

    def refresh(self) -> None:
        s = self.context.settings
        source = self._source
        run = s.effective(source)
        override = s.override(source)
        npia = source == NPIA
        mixed = len({src for _l, src in self._lines if src}) > 1
        if npia and override.is_empty:
            note = "Shared settings. Changes made here for npia are kept as npia's own override."
        elif source and not override.is_empty:
            note = f"{source} overrides: {', '.join(override.overridden())}. Other values are shared."
        elif source:
            note = "Shared settings (used by every source without its own override)."
        else:
            note = "Shared settings."
        if mixed:
            note += " Several sources detected: these controls edit the first one; each line downloads with its own source's settings."
        self.scope.setText(note)

        for fmt, chip in self.format_chips.items():
            chip.set_quietly(fmt in run.formats)
            chip.setVisible(not (npia and fmt not in NPIA_FORMATS))
        self.separate_txt.set_quietly(run.separate_txt)
        self.separate_txt_row.setVisible("txt" in run.formats)
        self.author_notices.set_quietly(s.npia.include_notices)
        self.browser_fallback.set_quietly(s.npia.use_browser_fallback)
        self.export_layout_row.setVisible("folder" in run.formats or "zip" in run.formats)
        self.manga_layout.set_quietly(not s.images.webtoon_export)
        self.webtoon_layout.set_quietly(s.images.webtoon_export)
        self.stitching_settings.setVisible(s.images.webtoon_export)
        set_quietly(self.threads, run.threads)
        self.workers_label.setText("Compression Workers" if npia else "Image Workers")
        set_quietly(self.workers, s.images.compression_workers if npia else run.image_workers)
        lo, hi = run.interval_range
        set_quietly(self.interval_min, lo)
        set_quietly(self.interval_max, hi)
        set_quietly(self.retries, run.max_retries)
        self.range.set_range(run.range_from, run.range_to, run.range_list)
        self.auto_purchase.set_quietly(run.auto_purchase)
        self.purchase_range.set_range(run.purchase_from, run.purchase_to, run.purchase_list)
        self.purchase_range.setEnabled(run.auto_purchase)
        self.skip_paid.set_quietly(run.skip_paid)
        self.number_chapters.set_quietly(run.number_chapters)
        self.generate_on_stop.set_quietly(run.generate_on_stop)
        self.use_cache.set_quietly(run.use_cache)
        self.cache_images.set_quietly(run.cache_images)
        if not self.folder.hasFocus():
            self.folder.setText(s.output.output_dir)
        set_quietly(self.ask_each_time, s.output.ask_each_time)
        set_quietly(self.signed_in_browser, s.sources.signed_in_browser)
        self.regular_browser.setEnabled(not s.sources.signed_in_browser)
        self.profile.setVisible(not s.sources.signed_in_browser)
        self.enter_browser.setVisible(not s.sources.signed_in_browser)
        set_quietly(self.regular_browser, s.sources.regular_browser)
        self._update_download_button()
        self._show_profiles(s.sources.browser_profiles, s.sources.browser_profile)
        set_quietly(self.shutdown, s.output.shutdown_after_success)

    def _show_profiles(self, count: int, current: int) -> None:
        from noveldb.core.external import profile_accounts

        count = max(1, count)
        current = min(max(1, current), count)
        accounts = profile_accounts.load()
        shown = (count, current, tuple(sorted(accounts.items())))
        if self._profiles_shown == shown:
            return
        self._profiles_shown = shown
        account = accounts.get(current, "")
        # The button stays short; the menu and the tooltip have the whole name.
        short = account if len(account) <= 26 else account[:25] + "…"
        self.profile.setText(f"Profile #{current} ({short})" if account else f"Profile #{current}")
        self.profile.setToolTip(
            (f"Profile #{current} is signed in to kpage as {account}. " if account else "")
            + "The Enter Browser profile in use. Each profile keeps its own sign-in sessions; downloads use the "
              "selected one. \"New Profile\" adds another. The account shows once a kpage download has used the profile.")
        menu = self.profile_menu
        menu.clear()
        for number in range(1, count + 1):
            action = menu.addAction(profile_accounts.label(number, accounts))
            action.setCheckable(True)
            action.setChecked(number == current)
            action.triggered.connect(lambda _=False, n=number: self._profile_chosen(n))
        menu.addSeparator()
        menu.addAction("New Profile").triggered.connect(lambda _=False: self._profile_chosen(0))
        # Deletes the selected profile (select another one first to delete that). The last
        # profile stays: downloads always have one to use.
        self.delete_profile = menu.addAction(f"Delete Profile #{current}...")
        self.delete_profile.setEnabled(count > 1)
        self.delete_profile.triggered.connect(lambda _=False: self._delete_profile())

    def _delete_profile(self) -> None:
        """Delete the selected profile: its browser data (the sign-ins) is removed and the
        profiles after it move up one number."""
        from PySide6.QtWidgets import QMessageBox

        from noveldb.core.external import profile_accounts, profiles

        sources = self.context.settings.sources
        count = max(1, sources.browser_profiles)
        number = min(max(1, sources.browser_profile), count)
        if count < 2:
            return
        browser = self.context.browser
        entering = bool(getattr(getattr(browser, "_scraper", None), "_login_wait_active", False))
        if entering or getattr(self, "_browser_opening", False) or any(job.active for job in self.context.runner.jobs):
            QMessageBox.information(
                self, "Delete profile",
                ("Enter Browser is open." if entering else "A download is using the browser profiles.")
                + " Delete the profile when it has finished.")
            return
        name = profile_accounts.label(number)
        later = "" if number == count else (
            f"\n\nProfile #{number + 1} becomes #{number}." if count == number + 1
            else f"\n\nProfiles #{number + 1} to #{count} move up one number.")
        answer = QMessageBox.question(
            self, "Delete profile",
            f"Delete {name}?\n\nIts sign-ins on every site are removed from this computer and cannot be "
            f"brought back.{later}",
            QMessageBox.Yes | QMessageBox.Cancel, QMessageBox.Cancel)
        if answer != QMessageBox.Yes:
            return
        if browser is not None:
            # The downloader's own browser may still hold the profile of the last download.
            try:
                browser.submit(lambda scraper: scraper.cleanup()).result(timeout=15)
            except Exception:
                pass
        try:
            profiles.delete(number, count)
        except profiles.ProfileInUse as error:
            QMessageBox.information(self, "Delete profile",
                                    f"Nothing was deleted: {error}. Close its browser window and try again.")
            return
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, "Delete profile", f"The profile could not be deleted: {error}")
            return
        self.context.update_settings(lambda s: replace(s, sources=replace(
            s.sources, browser_profiles=count - 1, browser_profile=min(number, count - 1))))
        self.context.hub.log("", f"{name} deleted." + ("" if number == count else
                                                      f" The profiles after it moved up one number."))

    def _upload(self) -> None:
        from noveldb.qt.uploads import upload_saved

        upload_saved(self.context, self)

    def _refresh_profiles(self) -> None:
        sources = self.context.settings.sources
        self._show_profiles(sources.browser_profiles, sources.browser_profile)

    def _profiles_after_job(self, _job_id: str) -> None:
        # A running download reports progress many times a second; look for a newly seen account
        # at most every two seconds.
        now = monotonic()
        if now - getattr(self, "_profiles_read", 0.0) >= 2.0:
            self._profiles_read = now
            self._refresh_profiles()

    def _profile_chosen(self, number: int) -> None:
        """Profile `number` was picked; 0 is "New Profile", which adds one and selects it."""

        def change(s):
            count = s.sources.browser_profiles
            if not number:
                count += 1  # as many profiles as wanted
                return replace(s, sources=replace(s.sources, browser_profiles=count, browser_profile=count))
            return replace(s, sources=replace(s.sources, browser_profile=int(number)))

        self.context.update_settings(change)
        chosen = self.context.settings.sources.browser_profile
        self.context.hub.log("", f"Browser profile #{chosen} selected" + ("" if number else " (new: sign in with Enter Browser)") + ".")

    def _run(self, **changes) -> None:
        source = self._source
        self.context.update_settings(lambda s: s.edit_run_settings(source, lambda run: replace(run, **changes)))

    def _set_export_layout(self, webtoon: bool) -> None:
        self.context.update_settings(lambda s: replace(s, images=replace(s.images, webtoon_export=webtoon)))
        self.manga_layout.set_quietly(not webtoon)
        self.webtoon_layout.set_quietly(webtoon)

    def _toggle_format(self, fmt: str, on: bool) -> None:
        current = list(self.context.settings.effective(self._source).formats)
        if on and fmt not in current:
            current.append(fmt)
        elif not on and fmt in current:
            if len(current) == 1:  # keep at least one format
                self.format_chips[fmt].set_quietly(True)
                return
            current.remove(fmt)
        ordered = tuple(f for f in OUTPUT_FORMATS if f in current)
        self._run(formats=ordered)

    def _set_workers(self, value: int) -> None:
        if self._source == NPIA:
            self.context.update_settings(lambda s: replace(s, images=replace(s.images, compression_workers=value)))
        else:
            self._run(image_workers=value)

    # -- output ----------------------------------------------------------------------------

    def _folder_edited(self) -> None:
        value = self.folder.text().strip()
        self.context.update_settings(lambda s: replace(s, output=replace(s.output, output_dir=value)))

    def _browse(self) -> None:
        start = self.folder.text().strip() or str(paths.default_output_dir())
        folder = QFileDialog.getExistingDirectory(self, "Save downloads to", start)
        if folder:
            self.folder.setText(folder)
            self._folder_edited()

    def _output_dir(self) -> Optional[str]:
        """The folder for this batch; None when the user cancelled the folder prompt."""
        s = self.context.settings.output
        folder = s.output_dir or str(paths.default_output_dir())
        if s.ask_each_time:
            chosen = QFileDialog.getExistingDirectory(self, "Save these downloads to", folder)
            return chosen or None
        return folder

    def queue_lines(self, lines) -> int:
        """Queue every recognised line (asking for a folder when set to); the cart drops them."""
        valid = [line for line in split_inputs(NL.join(lines)) if detect_source(line)]
        if not valid:
            return 0
        folder = self._output_dir()
        if folder is None:
            return 0
        jobs = self.context.enqueue_text(NL.join(valid), folder)
        self.context.cart.remove_all([input_url_and_range(line)[0] for line in valid])
        self.queued.emit(len(jobs))
        return len(jobs)

    def _download_lines(self) -> list[str]:
        """What Download queues: the recognised lines above, then the cart's links that are not among them."""
        lines = [line for line, source in self._lines if source]
        seen = {input_url_and_range(line)[0] for line in lines}
        return lines + [url for url in self.context.cart.urls if url not in seen]

    def show_browser_opening(self, opening: bool, profile: int = 0) -> None:
        """While the Enter Browser window is on its way the button says so; Chrome takes a few
        seconds to set up a profile it has not used before, and nothing else shows that it is coming."""
        self._browser_opening = opening
        if opening:
            self.enter_browser.setText("Opening...")
            self.context.hub.message.emit(
                f"Opening Enter Browser{f' (profile #{profile})' if profile else ''}... "
                "the first time with a new profile takes a few seconds.")
        else:
            self.enter_browser.setText("Enter Browser")
        self._update_enter_browser()

    def _add_webtoons_emulator_toggle(self, menu, label, available) -> None:
        """A full-width checkable Tools-menu item that enables the (experimental, high-ban-risk)
        webtoons Emulator Download route. The whole row is clickable and the label reads "On"/"Off";
        turning it on the first time shows the one-time warning."""
        from noveldb.qt.tools import warn_webtoons_emulator

        action = menu.addAction(label)
        action.setCheckable(True)
        ok, reason = available("webtoons_android_open")  # same Windows-only gate as the emulator tools
        action.setEnabled(ok)
        action.setToolTip(reason or "Fetch paid webtoons episodes through a rooted Android emulator. "
                                    "Experimental and untested — high risk the account is banned.")
        self._webtoons_emulator_action = action

        def show(on):
            action.setChecked(on)
            action.setText(f"{label}:  {'On' if on else 'Off'}")

        show(self.context.settings.sources.webtoons_emulator_download)

        def on_triggered(on):
            if on and not warn_webtoons_emulator(self, self.context):
                show(False)  # user declined the warning — revert
                return
            self.context.update_settings(
                lambda s: replace(s, sources=replace(s.sources, webtoons_emulator_download=on)))
            show(on)

        action.triggered.connect(on_triggered)

    def _update_enter_browser(self) -> None:
        downloading = any(job.active for job in self.context.runner.jobs)
        opening = getattr(self, "_browser_opening", False)
        self.enter_browser.setEnabled(self._enter_browser_ok and not downloading and not opening)
        self.enter_browser.setToolTip(
            self._enter_browser_reason
            or ("Available again when the downloads finish (they use the same browser profile)." if downloading
                else "Open a browser window to sign in to the site of the first link, then close it before "
                     "downloading."))

    def _text_changed(self) -> None:
        if self._stop_mode() or getattr(self, "_showing_stop", False):
            self._update_download_button()  # new links in the box: Download again; the queued ones: Stop
        if not self._stop_mode():
            self.download.setEnabled(bool(self.input.toPlainText().strip()) or len(self.context.cart) > 0)

    def _stop_mode(self) -> bool:
        """True while the button is Stop: downloads are running and the box holds nothing new to
        queue (the links stay in the box after Download, so only a changed box means more to add)."""
        if not any(job.active for job in self.context.runner.jobs):
            return False
        text = self.input.toPlainText().strip()
        return (not text or text == getattr(self, "_queued_text", None)) and len(self.context.cart) == 0

    def _open_chrome_setup(self) -> None:
        if not browser_install.open_chrome_setup():
            self.chrome_status.setText(f"Could not open Chrome. Paste {browser_install.CHROME_SETUP_URL} "
                                       "into your everyday Chrome address bar.")

    def _update_download_button(self) -> None:
        stop = self._stop_mode()
        if self.context.settings.sources.signed_in_browser:
            waiting = next((job.status for job in self.context.runner.running()
                            if job.status.startswith("Waiting for Chrome")), "")
            if waiting.startswith("Waiting for Chrome approval"):
                self.chrome_status.setText(waiting)
            else:
                self.chrome_status.setText((waiting + NL if waiting else "") +
                    "Download opens Chrome setup if needed. Check “Allow remote debugging "
                    "for this browser instance”. Choose Allow when Chrome asks to connect.")
            self.chrome_help.setVisible(bool(waiting) or not stop)
        else:
            self.chrome_help.hide()
        if stop != getattr(self, "_showing_stop", False):
            self._showing_stop = stop
            # Red Stop while downloads run, the primary Download button otherwise.
            self.download.setProperty("primary", not stop)
            self.download.setProperty("danger", stop)
            icons.set_icon(self.download, icons.DOWNLOAD) if not stop else self.download.setIcon(QIcon())
            self.download.style().unpolish(self.download)
            self.download.style().polish(self.download)
        if stop:
            self.download.setEnabled(True)
            self.download.setText("Stop")
            self.download.setToolTip("Stop every running and waiting download.\n"
                                     "With Generate on stop, what was downloaded is still written: "
                                     "press Stop again to skip that too.")
            return
        count = len(self._download_lines())
        self.download.setEnabled(count > 0)
        self.download.setText(f"Download {count}" if count > 1 else "Download")
        self.download.setToolTip("Queue the links above and everything in the link cart.")

    def _download(self) -> None:
        if self._stop_mode():
            self.context.runner.cancel_all()
            return
        # One press queues the links above and the link cart; queued links leave the cart. The
        # links stay in the box, so a book can be queued again with other settings.
        self._detect()
        self._queued_text = self.input.toPlainText().strip()
        self.queue_lines(self._download_lines())
        self._update_download_button()

    def _refresh_cart(self) -> None:
        count = len(self.context.cart)
        self.cart_button.setText(f"Link cart ({count})")
        self.cart_button.setEnabled(count > 0)
        self._update_download_button()
