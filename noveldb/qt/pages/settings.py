"""Settings page: categories on the left (like the mobile Settings tab), one form each on the right.

Every option of the two old Tk windows lives here or on the Download page. Controls are bound to a
settings path ("images.quality") so each edit goes through `AppContext.update_settings` and every
form refreshes when settings change elsewhere.
"""

from __future__ import annotations

import threading
from dataclasses import replace
from typing import Callable

from PySide6.QtCore import QObject, QSize, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QBoxLayout,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSlider,
    QSpinBox,
    QStackedWidget,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from noveldb import features
from noveldb.core import browser_install, net_timeouts, paths, platform_services
from noveldb.core.catalog.urls import NOVELDB_NEXT_URL, valid_catalog_url
from noveldb.core.settings.model import GENERIC_CATALOG_URL
from noveldb.core.settings.model import (
    ACCENTS,
    NOVELDB_CATALOG_URL,
    ENGINE_LABELS,
    ENGINE_W2E,
    IMAGE_FORMATS,
    IMAGE_WIDTHS,
    NAMING_MODES,
    OUTPUT_FORMATS,
    SITE_ENGINES,
    engine_label,
    THEMES,
    UPLOAD_ZIP_MB_MAX,
    UPLOAD_ZIP_MB_MIN,
    AppSettings,
    SharedOverrides,
)
from noveldb.core.upload import ALL as UPLOAD_HOSTS
from noveldb.qt import icons
from noveldb.qt.context import AppContext
from noveldb.qt.scale import bind_rows, bind_size, bind_title, on_scale, ui_scale
from noveldb.qt.theme_palettes import ACCENT_LABELS
from noveldb.qt.widgets import ButtonFeedback, Chip, ComboBox, DoubleSpinBox, RangeField, SpinBox, flow, hint, section

THEME_LABELS = {"system": "System", "light": "Light", "dark": "Dark", "amoled": "AMOLED black"}
NAMING_LABELS = {"title": "Book title", "id": "Book ID"}
# Sources a per-source override can target (codenames, as the Download page shows them).
OVERRIDE_SOURCES = (
    "npia", "global_npia", "kpage", "sfc", "nweb", "mpia", "jara", "rbooks", "nseries", "floo", "qdn",
    "kobo", "ntk", "yeduji", "fenrir", "maru", "xiyuwx", "1qxs", "69shuba", "reader",
)


def _get(settings: AppSettings, path: str):
    value = settings
    for part in path.split("."):
        value = getattr(value, part)
    return value


def _set(settings: AppSettings, path: str, new):
    """`settings` with the field at a dotted path replaced (nested frozen dataclasses)."""
    head, _, rest = path.partition(".")
    if not rest:
        return replace(settings, **{head: new})
    return replace(settings, **{head: _set(getattr(settings, head), rest, new)})


class Form(QWidget):
    """A scrollable form whose controls are bound to settings paths."""

    def __init__(self, context: AppContext, title: str, panel: bool = False, bare: bool = False) -> None:
        """`panel`: a card for another page (no scroll area, smaller heading).
        `bare`: a plain column inside another form (no heading, no margins)."""
        super().__init__()
        self.context = context
        self._refreshers: list[Callable[[AppSettings], None]] = []
        panel = panel or bare
        body = QWidget() if not panel else self
        if not panel:
            bind_size(body, max_width=760)
        self.layout_ = QVBoxLayout(body)
        margins = (0, 0, 0, 0) if bare else (16, 12, 16, 14) if panel else (20, 16, 20, 16)
        self.layout_.setContentsMargins(*margins)
        self.layout_.setSpacing(8)
        if not bare:
            heading = bind_title(QLabel(title), 18 if panel else 22)
            self.layout_.addWidget(heading)
        if bare:
            pass
        elif panel:
            self.setObjectName("panel")
            self.setAttribute(Qt.WA_StyledBackground, True)
        else:
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setFrameShape(QScrollArea.NoFrame)
            scroll.setWidget(body)
            outer = QVBoxLayout(self)
            outer.setContentsMargins(0, 0, 0, 0)
            outer.addWidget(scroll)
        self._form: QFormLayout | None = None

    # -- layout helpers ------------------------------------------------------------------------

    def add(self, widget: QWidget) -> QWidget:
        self._form = None
        self.layout_.addWidget(widget)
        return widget

    def add_section(self, text: str) -> None:
        self.add(section(text))

    def add_hint(self, text: str) -> QLabel:
        return self.add(hint(text))

    def row(self, label: str, widget: QWidget) -> QWidget:
        if self._form is None:
            self._form = QFormLayout()
            self._form.setLabelAlignment(Qt.AlignLeft)
            self.layout_.addLayout(self._form)
        self._form.addRow(label, widget)
        return widget

    def finish(self) -> None:
        self.layout_.addStretch(1)
        self.context.settingsChanged.connect(self.refresh)
        self.refresh()

    def refresh(self) -> None:
        for refresher in self._refreshers:
            refresher(self.context.settings)

    def change(self, path: str, value) -> None:
        self.context.update_settings(lambda s: _set(s, path, value))

    # -- bound controls -------------------------------------------------------------------------

    def check(self, text: str, path: str, label: str = "") -> QCheckBox:
        box = QCheckBox(text)
        box.toggled.connect(lambda on: self.change(path, bool(on)))
        self._bind(box, lambda s: box.setChecked(bool(_get(s, path))))
        return self.row(label, box) if label else self.add(box)

    def spin(self, label: str, path: str, low: int, high: int, suffix: str = "") -> QSpinBox:
        box = SpinBox()
        box.setRange(low, high)
        box.setSuffix(suffix)
        box.setKeyboardTracking(False)
        box.valueChanged.connect(lambda v: self.change(path, int(v)))
        self._bind(box, lambda s: box.setValue(int(_get(s, path))))
        return self.row(label, box)

    def dspin(self, label: str, path: str, low: float, high: float, step: float = 0.5, suffix: str = "",
              decimals: int = 1) -> QDoubleSpinBox:
        box = DoubleSpinBox()
        box.setRange(low, high)
        box.setSingleStep(step)
        box.setDecimals(decimals)
        box.setSuffix(suffix)
        box.setKeyboardTracking(False)
        box.valueChanged.connect(lambda v: self.change(path, float(v)))
        self._bind(box, lambda s: box.setValue(float(_get(s, path))))
        return self.row(label, box)

    def combo(self, label: str, path: str, options: dict) -> QComboBox:
        box = ComboBox()
        for key, text in options.items():
            box.addItem(text, key)
        box.currentIndexChanged.connect(lambda _i: self.change(path, box.currentData()))

        def show(s):
            index = box.findData(_get(s, path))
            if index >= 0:
                box.setCurrentIndex(index)

        self._bind(box, show)
        return self.row(label, box)

    def text(self, label: str, path: str, placeholder: str = "", secret: bool = False) -> QLineEdit:
        edit = QLineEdit()
        edit.setPlaceholderText(placeholder)
        if secret:
            edit.setEchoMode(QLineEdit.Password)
        edit.editingFinished.connect(lambda: self.change(path, edit.text().strip()))

        def show(s):
            if not edit.hasFocus():
                edit.setText(str(_get(s, path) or ""))

        self._bind(edit, show)
        return self.row(label, edit)

    def path_picker(self, label: str, path: str, title: str, file_filter: str = "", folder: bool = False) -> QLineEdit:
        edit = QLineEdit()
        edit.editingFinished.connect(lambda: self.change(path, edit.text().strip()))
        browse = QPushButton("Browse...")

        def pick():
            start = edit.text().strip() or str(paths.default_output_dir())
            chosen = (QFileDialog.getExistingDirectory(self, title, start) if folder
                      else QFileDialog.getOpenFileName(self, title, start, file_filter)[0])
            if chosen:
                edit.setText(chosen)
                self.change(path, chosen)

        browse.clicked.connect(pick)
        holder = QWidget()
        row = QHBoxLayout(holder)
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(edit, 1)
        row.addWidget(browse)

        def show(s):
            if not edit.hasFocus():
                edit.setText(str(_get(s, path) or ""))

        self._bind(edit, show)
        self.row(label, holder)
        return edit

    def _bind(self, widget, show: Callable[[AppSettings], None]) -> None:
        def quiet(s):
            widget.blockSignals(True)
            try:
                show(s)
            finally:
                widget.blockSignals(False)

        self._refreshers.append(quiet)


# -- category forms ---------------------------------------------------------------------------------

def general_form(context: AppContext) -> Form:
    f = Form(context, "General")
    f.add_section("Appearance")
    f.combo("Theme", "ui.theme", {k: THEME_LABELS[k] for k in THEMES})
    f.combo("Accent", "ui.accent", {k: ACCENT_LABELS.get(k, k) for k in ACCENTS})
    f.add_section("Display scaling")
    f.check("Pick the scale for this screen automatically", "ui.auto_dpi_scale", " ")
    f.check("Scale the interface with the window size", "ui.scale_with_window", " ")
    scale = f.dspin("Interface scale", "ui.gui_scale_factor", 0.5, 3.0, 0.05, "x", decimals=2)
    import dpi_setup

    running = (dpi_setup.get_scale_factor(), dpi_setup.get_system_scale())
    detected = hint("")
    restart = QPushButton("Restart now")
    restart.clicked.connect(lambda: context.toolRequested.emit("restart"))
    holder = QWidget()
    row = QHBoxLayout(holder)
    row.setContentsMargins(0, 0, 0, 0)
    row.addWidget(detected, 1)
    row.addWidget(restart)
    f.add(holder)

    def show_scale(s):
        scale.setEnabled(not s.ui.auto_dpi_scale)
        wanted = dpi_setup._get_default_scale_for_resolution() if s.ui.auto_dpi_scale else s.ui.gui_scale_factor
        text = (f"Now {running[0]:.2f}x on a {running[1]:.2f}x screen "
                f"({'automatic' if s.ui.auto_dpi_scale else 'manual'}).")
        pending = abs(float(wanted) - float(running[0])) > 0.001
        restart.setVisible(pending)
        detected.setText(text + (f" {float(wanted):.2f}x applies after a restart." if pending else ""))

    f._refreshers.append(show_scale)

    f.add_section("Downloads")
    f.path_picker("Save to", "output.output_dir", "Save downloads to", folder=True)
    f.check("Ask for a folder each time", "output.ask_each_time", " ")
    f.spin("Downloads at once", "queue.max_concurrent_jobs", 1, 3)
    f.combo("File names", "shared.naming_mode", {k: NAMING_LABELS[k] for k in NAMING_MODES})
    f.add_hint("A download of a chapter range is named after the range, such as \"Title (4-7)\", so it "
               "never replaces the whole book or another range.")
    f.spin("Retries per chapter", "shared.max_retries", 0, 50)
    if platform_services.shutdown_supported():
        f.check("Shut down the computer when the whole queue finishes", "output.shutdown_after_success", " ")
    network_section(f)
    app_updates_section(f, context)
    f.finish()
    return f


def network_section(f: Form) -> None:
    """Settings > General > Network: the two minimum waits (noveldb.core.net_timeouts)."""
    f.add_section("Network")
    low, high = net_timeouts.MIN_SECONDS, net_timeouts.MAX_SECONDS
    f.spin("Request timeout", "shared.request_timeout", low, high, " s")
    f.spin("Page load wait", "shared.page_load_timeout", low, high, " s")
    f.add_hint("Minimum wait for a server or a page. Sources that need longer keep their own.")


def app_updates_section(f: Form, context: AppContext) -> None:
    """Settings › General › App updates: the version in use, the daily check, and Check now."""
    from noveldb.core import app_update
    from noveldb.qt.app_update import UpdateOffer

    f.add_section("App updates")
    info = app_update.build_info()
    f.add_hint(f"This copy: {info.describe()}.")
    f.check("Check for app updates automatically", "updates.check_automatically", " ")
    f.add_hint("Checks the NovelDB releases on GitHub once a day. An update is downloaded only when you choose "
               "Update, and installed only after its size and SHA-256 match the release's manifest.")
    check_now = QPushButton("Check for app updates now")
    feedback = ButtonFeedback(check_now)
    install = QPushButton("Update now")
    install.hide()
    status = f.add_hint("")
    status.hide()
    offer = UpdateOffer(f, context)
    found = {"update": None}

    def check():
        feedback.busy("Checking")
        context.check_app_update()

    def checked(result, automatic):
        if automatic and result.status != "update":
            return
        status.setText(result.message)
        status.show()
        found["update"] = result.update
        install.setVisible(result.update is not None)
        if feedback._spin.isActive():
            feedback.done(result.status not in ("failed",),
                          {"update": "Update found", "current": "Up to date", "failed": "Failed"}.get(
                              result.status, "Checked"))

    check_now.clicked.connect(check)
    check_now.setEnabled(info.can_update)
    install.clicked.connect(lambda: found["update"] and offer.install(found["update"]))
    context.appUpdateChecked.connect(checked)
    f.add(flow(check_now, install))
    if not info.can_update:
        status.setText(app_update.check(info).message)
        status.show()


def npia_account_panel(context: AppContext) -> Form:
    """The npia account (shown on the Download page)."""
    f = Form(context, "npia login", panel=True)
    email = QLineEdit()
    email.setPlaceholderText("Email")
    password = QLineEdit()
    password.setEchoMode(QLineEdit.Password)
    key = QLineEdit()
    key.setEchoMode(QLineEdit.Password)
    key.setPlaceholderText("Optional: a session key instead of signing in")
    f.row("Email", email)
    f.row("Password", password)
    f.row("Session key", key)
    status = hint("Signed in." if context.signed_in else "Not signed in: only free chapters can be read.")
    save = QPushButton("🔑 Sign in")
    save.setToolTip("Save credentials and sign in")
    save.setAccessibleName("Save and sign in")
    save.setProperty("primary", True)
    save_feedback = ButtonFeedback(save)

    def fill():
        secrets = context.settings.secrets
        email.setText(secrets.email)
        password.setText(secrets.password)
        key.setText(secrets.loginkey)

    def sign_in():
        e, p, k = email.text().strip(), password.text(), key.text().strip()
        old = context.settings.secrets
        if (e, p) != (old.email, old.password) and k == old.loginkey:
            k = ""  # a new account: the old session key belongs to the previous one
            key.clear()
        context.update_settings(lambda s: replace(s, secrets=replace(s.secrets, email=e, password=p, loginkey=k)))
        context.save_now()
        status.setText("Signing in...")
        save_feedback.busy("Signing in")
        context.sign_in()

    save.clicked.connect(sign_in)
    def signed_in(ok):
        status.setText("Signed in." if ok else "Not signed in: only free chapters can be read.")
        if save_feedback._spin.isActive():
            save_feedback.done(ok, "Signed in" if ok else "Not signed in")

    context.signedInChanged.connect(signed_in)
    google = QPushButton("🌐 Google")
    google.setToolTip("Sign in with Google")
    google.setAccessibleName("Sign in with Google")

    def with_google():
        from noveldb.qt.google_login import google_login

        google_login(context, f.window())
        fill()

    google.clicked.connect(with_google)
    f.add(status)
    f.add(flow(save, google))
    f.check("Sign in when the app starts", "npia.auto_login")
    f.add_hint("Credentials are kept in config.json on this computer. Settings exports leave them out.")
    fill()
    f.finish()
    return f


def npia_form(context: AppContext) -> Form:
    f = Form(context, "npia login")
    f.add_hint("Your npia account (email, password, session key, Google sign-in) is on the Download page.")
    go = QPushButton("Show the account")
    go.clicked.connect(lambda: context.toolRequested.emit("show_account"))
    f.add(flow(go))
    f.check("Sign in when the app starts", "npia.auto_login")

    f.add_section("Downloads")
    f.combo("Engine", "npia.engine", {"native": "Native (login, font mapping, notices)", "browser": "Browser"})
    f.check("Download author notices", "npia.include_notices")
    f.check("Use the browser when a chapter cannot be read directly", "npia.use_browser_fallback")
    f.path_picker("Font mapping", "npia.mapping_path", "Choose the font mapping file", "JSON (*.json);;All files (*)")
    f.add_hint("npia chapter text is decoded through this mapping when it uses a scrambled font.")
    f.add_section("Tag search")
    tag_search = QPushButton("Open tag search")
    tag_search.clicked.connect(lambda: context.toolRequested.emit("tag_search"))
    f.add(flow(tag_search))
    f.add_hint("Find novel IDs by tag, scrape all novels or read the Top 100, with a live log.")
    f.finish()
    return f


class OverridesForm(Form):
    """Per-source overrides: pick a source, then which shared values it replaces."""

    FIELDS = (
        ("threads", "Threads"), ("interval_min", "Rate limit min (s)"), ("interval_max", "Rate limit max (s)"),
        ("use_cache", "Use cache"), ("cache_images", "Cache images"), ("number_chapters", "Number chapters"),
        ("separate_txt", "Separate TXT"),
    )

    def __init__(self, context: AppContext) -> None:
        super().__init__(context, "Per-source overrides")
        self.add_hint("Every source uses the shared settings except for the values ticked here. No source "
                      "has an override until you add one.")
        self.source = ComboBox()
        self.source.addItem("Choose a source", None)
        for source in OVERRIDE_SOURCES:
            self.source.addItem(source, source)
        self.source.currentIndexChanged.connect(self.refresh)
        self.row("Source", self.source)
        self.summary = self.add_hint("")
        self.controls = {}
        for name, label in self.FIELDS:
            toggle = QCheckBox(label)
            if name in ("threads",):
                value = SpinBox()
                value.setRange(1, 64)
            elif name.startswith("interval"):
                value = DoubleSpinBox()
                value.setRange(0, 300)
                value.setDecimals(1)
                value.setSingleStep(0.5)
            else:
                value = QCheckBox("On")
            holder = QWidget()
            row = QHBoxLayout(holder)
            row.setContentsMargins(0, 0, 0, 0)
            row.addWidget(toggle)
            row.addStretch(1)
            row.addWidget(value)
            self.add(holder)
            toggle.toggled.connect(lambda on, n=name: self._toggle(n, on))
            signal = value.toggled if isinstance(value, QCheckBox) else value.valueChanged
            signal.connect(lambda v, n=name: self._value(n, v))
            self.controls[name] = (toggle, value)
        self.format_toggle = QCheckBox("Formats")
        self.format_chips = {fmt: Chip("Folder" if fmt == "folder" else fmt.upper(), on_change=lambda on, x=fmt: self._format(x, on)) for fmt in OUTPUT_FORMATS}
        self.format_toggle.toggled.connect(lambda on: self._toggle("formats", on))
        self.add(self.format_toggle)
        self.add(flow(*self.format_chips.values()))
        self.range_toggle = QCheckBox("Chapter range (4 or 4-7; empty for every chapter)")
        self.range = RangeField(lambda _low, _high, _listed: self._range(), "4 or 4-7")
        self.range_toggle.toggled.connect(lambda _on: self._range())
        holder = QWidget()
        row = QHBoxLayout(holder)
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(self.range_toggle)
        row.addStretch(1)
        row.addWidget(self.range)
        self.add(holder)
        reset = QPushButton("Use the shared settings for this source")
        reset.clicked.connect(lambda: self._update(lambda _o: SharedOverrides()))
        self.add(reset)
        self.finish()

    @property
    def current(self) -> str:
        return self.source.currentData()

    def _update(self, change) -> None:
        source = self.current
        if source is None:
            return
        self.context.update_settings(lambda s: s.with_override(source, change(s.override(source))))

    def _toggle(self, name: str, on: bool) -> None:
        shared = self.context.settings.shared
        self._update(lambda o: replace(o, **{name: getattr(shared, name) if on else None}))

    def _value(self, name: str, value) -> None:
        if self.controls[name][0].isChecked():
            cast = float if name.startswith("interval") else (int if name == "threads" else bool)
            self._update(lambda o: replace(o, **{name: cast(value)}))

    def _format(self, fmt: str, on: bool) -> None:
        if not self.format_toggle.isChecked():
            return
        current = list(self.context.settings.effective(self.current).formats)
        current = [f for f in current if f != fmt] + ([fmt] if on else [])
        if current:
            self._update(lambda o: replace(o, formats=tuple(f for f in OUTPUT_FORMATS if f in current)))

    def _range(self) -> None:
        if self.range_toggle.isChecked():
            from noveldb.core import chapter_range

            typed = self.range.text().strip()
            run = self.context.settings.effective(self.current)
            # An untouched field keeps the stored range (an open end of older settings included).
            low, high = ((run.range_from, run.range_to) if typed == chapter_range.text(run.range_from, run.range_to)
                         else chapter_range.parse(typed))
            self._update(lambda o: replace(o, range_from=low, range_to=high, range_override=True))
        else:
            self._update(lambda o: replace(o, range_from=None, range_to=None, range_override=False))

    def refresh(self) -> None:
        if not hasattr(self, "controls"):
            return
        s = self.context.settings
        override = s.override(self.current)
        run = s.effective(self.current)
        names = override.overridden()
        if self.current is None:
            overridden = [source for source in OVERRIDE_SOURCES if not s.override(source).is_empty]
            self.summary.setText("Sources with overrides: " + ", ".join(overridden) + "." if overridden
                                 else "No source has an override.")
        else:
            self.summary.setText(f"Overrides: {', '.join(names)}." if names else "Uses the shared settings.")
        widgets = [w for pair in self.controls.values() for w in pair]
        widgets += [self.format_toggle, self.range_toggle, *self.format_chips.values()]
        for widget in widgets:
            widget.blockSignals(True)
        try:
            for name, (toggle, value) in self.controls.items():
                on = getattr(override, name) is not None
                toggle.setChecked(on)
                value.setEnabled(on)
                current = getattr(run, name)
                if isinstance(value, QCheckBox):
                    value.setChecked(bool(current))
                else:
                    value.setValue(current)
            self.format_toggle.setChecked(override.formats is not None)
            for fmt, chip in self.format_chips.items():
                chip.setChecked(fmt in run.formats)
                chip.setEnabled(override.formats is not None)
            self.range_toggle.setChecked(override.has_range)
            self.range.set_range(run.range_from, run.range_to)
            self.range.setEnabled(override.has_range)
            chosen = self.current is not None
            for toggle, _value in self.controls.values():
                toggle.setEnabled(chosen)
            self.format_toggle.setEnabled(chosen)
            self.range_toggle.setEnabled(chosen)
        finally:
            for widget in widgets:
                widget.blockSignals(False)


def _hidden_browser_rows(f: Form, context: AppContext) -> None:
    """Which browser the hidden browser runs, and the one-time Chromium download (Full only)."""
    f.path_picker("Browser program", "sources.browser_path", "Chrome, Edge or Chromium program")
    status = f.add_hint("")
    download = QPushButton("Download Chromium now")
    download.setToolTip("Only needed when Chrome and Edge are not installed (about 170 MB, once).")
    f.add(download)
    state = {"running": False, "error": ""}

    def show(_settings=None):
        if state["running"]:
            status.setText("Downloading Chromium... (progress in the log)")
        elif state["error"]:
            status.setText(state["error"])
        else:
            status.setText(browser_install.describe())
        download.setEnabled(not state["running"])

    def run():
        try:
            browser_install.install_chromium(log=lambda text: context.hub.log("", text))
            state["error"] = ""
        except Exception as exc:  # shown under the button
            state["error"] = browser_install.describe_launch_error(exc)
        finally:
            state["running"] = False

    timer = QTimer(f, interval=500)

    def tick():
        show()
        if not state["running"]:
            timer.stop()

    timer.timeout.connect(tick)

    def start():
        if state["running"]:
            return
        browser_install.prepare()
        state.update(running=True, error="")
        show()
        threading.Thread(target=run, name="chromium-download", daemon=True).start()
        timer.start()

    download.clicked.connect(start)
    f._refreshers.append(show)


def sources_form(context: AppContext) -> Form:
    f = Form(context, "Source options")
    f.add_section("kpage")
    f.check("Skip the last page of each chapter", "sources.kpage.skip_last_page")
    f.check("Keep filler pages", "sources.kpage.keep_filler")
    f.check("Drop repeated images", "sources.kpage.dedupe_images")
    f.spin("Leading images to check", "sources.kpage.dedupe_leading_images", 0, 20)
    if features.has_ocr():
        from noveldb.core.external import kpage_ocr

        f.check("OCR novel pages (novels served as page images)", "sources.kpage.ocr_pages")
        f.combo("OCR model", "sources.kpage.ocr_model",
                {key: label for key, (label, *_rest) in kpage_ocr.MODELS.items()})
        f.text("Custom model id", "sources.kpage.ocr_custom_model", "Hugging Face id, e.g. owner/name")
        f.check("Remove the title card each chapter opens with", "sources.kpage.ocr_title_card")
        f.add_hint("Some kpage novels have no text, only pages with the prose drawn on them. With OCR on, "
                   "those pages are read into text; illustrations and webtoon chapters stay pictures. "
                   "The model downloads on first use into the app's data folder. A custom id (an ONNX line "
                   "recognizer with its character list, or a GGUF model with its mmproj) replaces the "
                   "model chosen above. Episodes often open with the novel's title and number (\"<title> 002화\", "
                   "\"- 1권 5화\"); with the title card removed, the chapter's own title takes its place.")
    f.add_section("ntk")
    f.check("Use the npia cover when the book is also on npia", "sources.ntk_npia_cover")
    f.add_section("syosetu")
    # The setting's name is older than the codenames: it is syosetu's cover, not nweb's.
    f.check("Look up the Amazon.co.jp cover when the book page has none (ncode only, not novel18)",
            "sources.nweb_store_cover")
    f.add_section("kobo")
    f.check("Horizontal page layout", "sources.kobo_horizontal_layout")
    f.add_section("twkan")
    f.combo("Chinese script", "sources.twkan_script",
            {"traditional": "Traditional (繁體)", "simplified": "Simplified (简体)"})
    f.add_section("Browser")
    if features.has_playwright():
        _hidden_browser_rows(f, context)
    f.check("Use regular browser (installed Chrome with an app profile)", "sources.regular_browser")
    everyday = f.check("Use everyday Chrome for browser downloads (overrides Use regular browser)",
                       "sources.signed_in_browser")
    icons.mark_experimental_chrome(everyday)
    f.add_hint("Download opens Chrome setup if needed. Enable remote debugging and allow the connection "
               "when Download asks. NovelDB uses new tabs in that session. If Chrome is unavailable, "
               "the download stops without opening an app profile.")
    from noveldb.qt.browser_selection import extension_button
    f.add(extension_button())
    f.add_hint("For optional manual imports, load this folder in your browser’s extension manager "
               "with Developer mode → Load unpacked. Use Tools → Import browser selections.")
    f.check("Disable profile rotation", "sources.disable_profile_rotation")
    f.add_hint("With several Enter Browser profiles, auto purchase gives each locked chapter to the next "
               "profile in turn. Tick this to keep it on the profile selected on the Download page.")
    f.finish()
    return f


ENGINE_HINTS = {
    "native": "The app's own scrapers for the sites it knows best.",
    "novel_downloader": "novel-downloader's rules, mostly Chinese and Japanese sites.",
    ENGINE_W2E: "WebToEpub's parsers for 650+ sites, mostly English translations.",
    "lnreader": "LNReader's plugins for 320+ novel sites in many languages.",
    "lncrawl": "lightnovel-crawler's sources for 400+ novel sites.",
    "fanficfare": "FanFicFare's adapters for 100+ fan-fiction archives and forums.",
    "haruneko": "HaruNeko's websites for 800+ manga and webtoon sites.",
    "mangapeak": "Article Image Queue's MangaPeak reader.",
    "tako": "Tako's MangaDex and MangaHere readers.",
    "gallerydl": "gallery-dl's extractors for manga sites (mangatown, mangadex, mangafire and more).",
    "generic": "Reads any other site: its chapter list and text, without site rules.",
}


def engine_hint(name: str) -> str:
    """An engine's line in the list: what it reads (a custom engine: its sites)."""
    if name in ENGINE_HINTS:
        return ENGINE_HINTS[name]
    from noveldb.core.engines import custom_engines
    found = custom_engines.info(name)
    if not found:
        return "Custom engine (its file is missing)."
    if found.get("userscript"):
        if found.get("everywhere"):
            return ("Your userscript, for any site: it reads a link in the hidden browser when its turn comes. "
                    "Above the generic fallback, it reads links before the fallback does.")
        return "Your userscript for " + (", ".join(found["sites"]) or "its sites") + ". It reads a link in the hidden browser."
    return "Your engine for " + (", ".join(found["sites"]) if found["sites"] else "the sites it knows") + "."


def engines_form(context: AppContext) -> Form:
    """The site engines a link tries, in order, and the rule engines' opt-in updates."""
    from noveldb.core import engine_updates

    f = Form(context, "Site engines")
    f.add_hint("Each link tries these in order until one finds chapters. Drag to reorder, "
               "and untick an engine to skip it.")
    engines = QListWidget()
    engines.setDragDropMode(QAbstractItemView.InternalMove)
    engines.setDefaultDropAction(Qt.MoveAction)
    engines.setSelectionMode(QAbstractItemView.SingleSelection)
    bind_size(engines, max_width=560)
    f.add(engines)

    def current_items():
        return [engines.item(i) for i in range(engines.count())]

    def store():
        order = tuple(item.data(Qt.UserRole) for item in current_items())
        disabled = tuple(item.data(Qt.UserRole) for item in current_items()
                         if item.checkState() != Qt.Checked)
        if len(disabled) == len(order):
            show(context.settings)  # one engine always stays on
            return
        context.update_settings(lambda s: replace(s, engines=replace(s.engines, order=order, disabled=disabled)))

    def move(step):
        row = engines.currentRow()
        target = row + step
        if row < 0 or not 0 <= target < engines.count():
            return
        item = engines.takeItem(row)
        engines.insertItem(target, item)
        engines.setCurrentRow(target)
        store()

    up, down, default = QPushButton("Move up"), QPushButton("Move down"), QPushButton("Default order")
    up.clicked.connect(lambda: move(-1))
    down.clicked.connect(lambda: move(1))
    default.clicked.connect(lambda: context.update_settings(
        lambda s: replace(s, engines=replace(s.engines, order=SITE_ENGINES, disabled=()))))
    f.add(flow(up, down, default))

    # Custom engines: a Python file of the user's (noveldb.core.engines.custom_engines has the format).
    add_custom, remove_custom = QPushButton("Add custom engine…"), QPushButton("Remove")
    add_custom.setToolTip("Import a Python engine, a ZIP with one Python engine, a userscript (.user.js), or the Tako Chrome ZIP.")
    remove_custom.setToolTip("Remove the selected custom engine.")

    def add_engine():
        path, _ = QFileDialog.getOpenFileName(engines, "Add a custom engine", "", "Engine files (*.py *.zip *.js)")
        if not path:
            return
        from noveldb.core.engines import custom_engines
        answer = QMessageBox.question(
            engines, "Add a custom engine",
            ("A userscript runs in NovelDB's own browser on the pages you send it, signed in as you are there, and "
             "may make requests through NovelDB. Only add one you wrote or trust.\n\nAdd it?")
            if path.lower().endswith(".js") else
            "A custom engine is Python code that runs inside NovelDB, with NovelDB's access to your files "
            "and logins. Only add one you wrote or trust.\n\nAdd it?")
        if answer != QMessageBox.Yes:
            return
        try:
            name = custom_engines.add(path)
        except ValueError as e:
            QMessageBox.warning(engines, "Add a custom engine", f"This file is not an engine: {e}.")
            return
        if name == "tako":
            context.update_settings(lambda s: replace(s, engines=replace(
                s.engines, disabled=tuple(engine for engine in s.engines.disabled if engine != name))))
            show(context.settings)
            QMessageBox.information(engines, "Add a custom engine", "Tako readers enabled.")
            return
        show(context.settings)
        store()  # its place in the order (before the generic fallback) is saved
        found = custom_engines.info(name) or {}
        note = ""
        if found.get("everywhere"):
            note = ("\n\nIt matches every site, so it was put below the generic fallback: it reads a link only when "
                    "nothing above it does. Drag it above the generic fallback to have it read links first.")
        QMessageBox.information(engines, "Add a custom engine",
                                f"Added {found.get('label', name)}"
                                + (f" for {', '.join(found['sites'])}." if found.get("sites") else ".") + note)

    def remove_engine():
        item = engines.currentItem()
        name = item.data(Qt.UserRole) if item else ""
        from noveldb.core.engines import custom_engines
        if not custom_engines.is_custom(name):
            return
        custom_engines.remove(name)
        context.update_settings(lambda s: replace(s, engines=replace(
            s.engines, order=tuple(e for e in s.engines.order if e != name),
            disabled=tuple(e for e in s.engines.disabled if e != name))))
        show(context.settings)

    add_custom.clicked.connect(add_engine)
    remove_custom.clicked.connect(remove_engine)
    remove_custom.setEnabled(False)
    engines.currentItemChanged.connect(lambda item, _old: remove_custom.setEnabled(
        bool(item) and str(item.data(Qt.UserRole) or "").startswith("custom:")))
    f.add(flow(add_custom, remove_custom))
    f.check("Dynamic priority", "engines.dynamic_priority")
    dynamic_hint = f.add_hint("")

    def show_dynamic(_s=None):
        try:
            from noveldb.core.engines import site_index

            listed = sum(site_index.counts().values())
        except Exception:
            listed = 0
        dynamic_hint.setText(
            "On: a link only tries the engines (in the order above) that list its site, then the Generic "
            "fallback, so engines that can't read it are skipped at once. The site lists are read from the "
            f"engines themselves and cached ({listed:,} sites); they are rebuilt when an engine updates. "
            "Off: every engine is tried in turn. Sites the built-in scrapers own are unaffected.")

    f._refreshers.append(show_dynamic)

    def show(s):
        engines.blockSignals(True)
        try:
            selected = engines.currentItem().data(Qt.UserRole) if engines.currentItem() else None
            engines.clear()
            for position, name in enumerate(s.engines.full_order(), 1):
                item = QListWidgetItem(f"{position}. {engine_label(name)}  —  {engine_hint(name)}")
                item.setData(Qt.UserRole, name)
                item.setFlags(item.flags() | Qt.ItemIsUserCheckable | Qt.ItemIsDragEnabled)
                item.setFlags(item.flags() & ~Qt.ItemIsDropEnabled)
                item.setCheckState(Qt.Unchecked if name in s.engines.disabled else Qt.Checked)
                item.setSizeHint(QSize(0, ui_scale.px(36)))
                engines.addItem(item)
                if name == selected:
                    engines.setCurrentItem(item)
            engines.setFixedHeight(ui_scale.px(36) * engines.count() + ui_scale.px(6))
        finally:
            engines.blockSignals(False)

    on_scale(engines, lambda: show(context.settings))
    engines.itemChanged.connect(lambda _item: store())
    engines.model().rowsMoved.connect(lambda *_args: store())
    f._refreshers.append(show)

    f.add_section("Updates")
    in_use = {engine.name: f.add_hint("") for engine in engine_updates.ENGINES}
    status = f.add_hint("")
    status.hide()
    messages = {}

    def show_bundles(_s=None):
        for engine in engine_updates.ENGINES:
            bundle = engine_updates.current(engine)
            in_use[engine.name].setText(
                f"{engine.title}: {bundle.label}." if bundle else f"{engine.title}: missing from this build.")

    f._refreshers.append(show_bundles)
    f.check("Update the novel-downloader rules automatically", "engines.nd_auto_update")
    f.check("Update the WebToEpub parsers automatically", "engines.webtoepub_auto_update")
    f.check("Update the LNReader plugins automatically", "engines.lnreader_auto_update")
    f.check("Update the lightnovel-crawler sources automatically", "engines.lncrawl_auto_update")
    f.check("Update the HaruNeko websites automatically", "engines.haruneko_auto_update")
    f.check("Update the FanFicFare adapters automatically", "engines.fanficfare_auto_update")
    f.check("Update the gallery-dl extractors automatically", "engines.gallerydl_auto_update")
    f.add_hint("All are on by default and checked once a day. Updates come from NovelDB's GitHub releases, "
               "where a daily job rebuilds each engine from its official repository and checks that it loads "
               "before publishing it. A downloaded update that fails to load is set aside.")
    check_now = QPushButton("Check for updates now")
    check_feedback = ButtonFeedback(check_now)
    pending = set()

    def check():
        messages.clear()
        pending.update(engine.name for engine in engine_updates.ENGINES)
        check_feedback.busy("Checking")
        context.check_engine_updates()

    def checked(result):
        show_bundles()
        messages[result.engine.name] = result
        status.setText("\n".join(r.message for r in messages.values()))
        status.show()
        pending.discard(result.engine.name)
        if not pending and check_feedback._spin.isActive():
            results = list(messages.values())
            failed = any(r.status == "failed" for r in results)
            updated = any(r.status == "updated" for r in results)
            check_feedback.done(not failed, "Failed" if failed else "Updated" if updated else "Up to date")

    check_now.clicked.connect(check)
    context.engineUpdateChecked.connect(checked)
    f.add(flow(check_now))

    def opted_in():
        now = {e.name for e in engine_updates.ENGINES if context.settings.engines.auto_update(e.name)}
        if now - opted_in.before:
            context.check_engine_updates(automatic=True)
        opted_in.before = now

    opted_in.before = {e.name for e in engine_updates.ENGINES if context.settings.engines.auto_update(e.name)}
    context.settingsChanged.connect(opted_in)
    credits = [
        ("novel-downloader", "the 404 Novel Project", "AGPL-3.0", "https://github.com/404-novel-project/novel-downloader"),
        ("WebToEpub", "David Teviotdale and contributors", "GPL-3.0", "https://github.com/dteviot/WebToEpub"),
        ("LNReader plugins", "the LNReader team", "MIT", "https://github.com/LNReader/lnreader-plugins"),
        ("lightnovel-crawler", "its contributors", "GPL-3.0", "https://github.com/lncrawl/lightnovel-crawler"),
        ("FanFicFare", "Jim Miller and contributors", "Apache-2.0", "https://github.com/JimmXinu/FanFicFare"),
        ("HaruNeko", "its contributors", "Unlicense", "https://github.com/manga-download/haruneko"),
        ("gallery-dl", "Mike Fährmann and contributors", "GPL-2.0", "https://github.com/mikf/gallery-dl"),
    ]
    # One source per line.
    credit_label = f.add_hint("<br>".join(f"<b>{name}</b> by {author} ({license_}): <a href=\"{url}\">{url}</a>"
                           for name, author, license_, url in credits)
               + "<br>HaruNeko's DRM and image-descrambling code is not included, so the few sites that need it "
                 "stop with a message.")
    credit_label.setOpenExternalLinks(True)
    f.finish()
    return f


class ImageColumns(QWidget):
    def __init__(self, left: QWidget, right: QWidget) -> None:
        super().__init__()
        self.left = left
        self.right = right
        self.columns = QBoxLayout(QBoxLayout.TopToBottom, self)
        self.columns.setContentsMargins(0, 0, 0, 0)
        self.columns.setSpacing(12)
        self.columns.addWidget(left, 1)
        self.columns.addWidget(right, 1)

    def minimumSizeHint(self) -> QSize:
        width = max(self.left.minimumSizeHint().width(), self.right.minimumSizeHint().width())
        return QSize(width, self.columns.minimumSize().height())

    def resizeEvent(self, event) -> None:
        combined_width = self.left.minimumSizeHint().width() + self.right.minimumSizeHint().width()
        wide = event.size().width() >= combined_width + self.columns.spacing()
        self.columns.setDirection(QBoxLayout.LeftToRight if wide else QBoxLayout.TopToBottom)
        super().resizeEvent(event)


def images_form(context: AppContext, panel: bool = False) -> Form:
    f = Form(context, "Images", panel=panel)
    left, right = Form(context, "", bare=True), Form(context, "", bare=True)
    f.add(ImageColumns(left, right))

    left.check("Skip chapter images (keep cover)", "images.skip_chapter_images")
    scope = left.combo("Skip images for", "images.skip_images_all_sites", {False: "BKR only", True: "All sites"})
    left.check("Save image addresses only", "images.save_image_urls_only")
    compress = left.check("Compress chapter images", "images.compress")
    compress.setToolTip("Re-encode chapter images using the format and quality below, including for CBZ, Folder and ZIP.")
    quality = left.spin("Quality", "images.quality", 1, 100)
    fmt = left.combo("Format", "images.format", {k: k for k in IMAGE_FORMATS})
    width = left.combo("Max width", "images.max_width", {w: f"{w} px" if w else "Original" for w in IMAGE_WIDTHS})
    width.setToolTip("Chapter images wider than this are scaled down when they are compressed. "
                     "The proportions are kept and smaller images are not enlarged.")
    workers = left.spin("Workers (npia)", "images.compression_workers", 1, 32)
    target = left.check("Recompress to fit a size", "images.recompress_target_enable")
    target_mb = left.dspin("Target size", "images.recompress_target_mb", 1, 2000, 1, " MB")

    gifs = right.check("Convert animated GIFs", "images.convert_gifs")
    static = right.check("First frame only", "images.static_only")
    static.setToolTip("Keep only the first frame of animated images.")
    right.add_section("Cover")
    cover = right.check("Compress the cover", "images.compress_cover")
    cover_quality = right.spin("Quality", "images.cover_quality", 1, 100)
    cover_format = right.combo("Format", "images.cover_format", {k: k for k in IMAGE_FORMATS})
    stitching = Form(context, "", bare=True)
    stitching.setObjectName("stitchingSection")
    f.add(stitching)
    stitching.add_section("Stitching")
    stitch = stitching.check("Stitch Webtoon images", "images.stitch_images")
    stitch.setToolTip("Applies to Folder and ZIP exports in Webtoon mode.")
    stitching.add(QLabel("Max strip height"))
    height_row = QWidget()
    height_layout = QHBoxLayout(height_row)
    height_layout.setContentsMargins(0, 0, 0, 0)
    height_slider = QSlider(Qt.Horizontal)
    height_input = SpinBox()
    unlimited = 32_001
    height_slider.setObjectName("stitchHeightSlider")
    height_slider.setAccessibleName("Max strip height. Far right is Unlimited.")
    height_slider.setRange(1, unlimited)
    height_slider.valueChanged.connect(
        lambda value: stitching.change("images.stitch_height", 0 if value == unlimited else value))
    stitching._bind(height_slider, lambda s: height_slider.setValue(s.images.stitch_height or unlimited))
    height_input.setObjectName("stitchHeightInput")
    height_input.setAccessibleName("Max strip height in pixels")
    height_input.setRange(0, unlimited - 1)
    height_input.setSpecialValueText("Unlimited")
    height_input.valueChanged.connect(lambda value: stitching.change("images.stitch_height", value))
    stitching._bind(height_input, lambda s: height_input.setValue(s.images.stitch_height))
    height_slider.setSingleStep(100)
    height_slider.setTracking(False)
    height_input.setKeyboardTracking(False)
    height_input.setSuffix(" px")
    bind_size(height_input, fixed_width=134)
    height_layout.addWidget(height_slider, 1)
    endpoint = QLabel("∞")
    endpoint.setToolTip("Drag to the far right for one strip per chapter.")
    height_layout.addWidget(endpoint)
    height_layout.addWidget(height_input)
    stitching.add(height_row)
    stitch_folders = stitching.check("Always create chapter subfolders", "images.stitch_chapter_folders")
    stitch_folders.setToolTip("Chapters with multiple stitched strips always get a subfolder. This includes single-strip chapters too.")

    def gate(s):
        scope.setEnabled(s.images.skip_chapter_images)
        on = not s.images.save_image_urls_only
        for widget in (compress, gifs, static, workers, target, cover, stitch):
            widget.setEnabled(on)
        height_row.setEnabled(on and s.images.stitch_images)
        stitch_folders.setEnabled(on and s.images.stitch_images)
        for widget in (quality, fmt, width):
            widget.setEnabled(on and s.images.compress)
        target_mb.setEnabled(on and s.images.recompress_target_enable)
        cover_quality.setEnabled(on and s.images.compress_cover)
        cover_format.setEnabled(on and s.images.compress_cover)

    f._refreshers.append(gate)
    f.add_hint("Saving image addresses only turns the other image options off.")
    left.finish()
    right.finish()
    stitching.finish()
    f.finish()
    return f


def text_form(context: AppContext) -> Form:
    f = Form(context, "Text and PDF")
    f.add_section("Text")
    f.check("Separate TXT files (one file per chapter, in a folder per book)", "shared.separate_txt")
    f.check("Strip leading spaces", "text.strip_leading_spaces")
    f.check("Remove line breaks inside paragraphs", "text.remove_newlines")
    f.check("Blank line between paragraphs", "text.blank_paragraph_lines")
    f.check("Also save the chapter HTML (npia)", "text.save_html")
    f.add_section("PDF")
    f.check("Table of contents", "text.pdf_toc")
    f.check("Page numbers", "text.pdf_page_numbers")
    f.check("Counter layout", "text.pdf_counter_layout")
    f.finish()
    return f


def upload_form(context: AppContext) -> Form:
    f = Form(context, "Upload and share")
    automatic = QCheckBox("Upload finished files")

    def automatic_upload(on):
        from noveldb.qt.uploads import ensure_agreement

        if on and not ensure_agreement(context, f):
            on = False
        f.change("upload.auto_upload", on)
        f.refresh()

    automatic.toggled.connect(automatic_upload)
    f._bind(automatic, lambda s: automatic.setChecked(s.upload.auto_upload and s.upload.agreement_accepted))
    f.add(automatic)
    f.add_hint("Automatically upload each download's finished files using the hosts and ZIP settings below.")
    f.add_hint("Hosts are tried in this order until one accepts the file.")
    chips = {}

    def toggle(host_id, on):
        hosts = [h for h in context.settings.upload.hosts if h != host_id] + ([host_id] if on else [])
        if hosts:
            context.update_settings(lambda s: replace(s, upload=replace(s.upload, hosts=tuple(hosts))))
        else:
            chips[host_id].set_quietly(True)

    for host in UPLOAD_HOSTS:
        chips[host.id] = Chip(host.display_name, on_change=lambda on, h=host.id: toggle(h, on))
    f.add(flow(*chips.values()))

    def show(s):
        order = list(s.upload.hosts)
        for host in UPLOAD_HOSTS:
            chip = chips[host.id]
            chip.set_quietly(host.id in order)
            chip.setText(f"{order.index(host.id) + 1}. {host.display_name}" if host.id in order else host.display_name)

    f._refreshers.append(show)
    f.check("Copy links to the clipboard after uploading", "upload.copy_link")
    f.add_section("ZIP bundles")
    f.check("Bundle several files into ZIP uploads", "upload.zip_bundle")
    biggest = f.spin("Largest ZIP", "upload.zip_max_mb", UPLOAD_ZIP_MB_MIN, UPLOAD_ZIP_MB_MAX, " MB")
    biggest.setSingleStep(64)
    f._refreshers.append(lambda s: biggest.setEnabled(s.upload.zip_bundle))
    f.add_hint("Two or more files are packed into as few ZIPs as fit under this size, one link each (for example "
               "11 books in 3 ZIPs gives 3 links). A host with a smaller limit lowers it. A file bigger than the "
               "limit uploads on its own.")
    f.add_section("Accounts")
    f.text("pixeldrain", "secrets.pixeldrain_key", "API key", secret=True)
    f.text("gofile", "secrets.gofile_token", "Account token (optional)", secret=True)
    f.text("catbox", "secrets.catbox_userhash", "User hash (optional)", secret=True)
    f.add_section("Google Drive")
    drive_status = f.add_hint("")
    drive_sign_in = QPushButton("Sign in to Google")
    drive_disconnect = QPushButton("Disconnect")
    drive_sign_in.clicked.connect(context.sign_in_google_drive)
    drive_disconnect.clicked.connect(context.disconnect_google_drive)
    f.add(flow(drive_sign_in, drive_disconnect))
    f.text("Folder ID (optional)", "upload.google_drive_folder_id", "Leave empty to use My Drive")
    f.add_hint("Google opens in your system browser. Uploads use the account you authorize and are shared with anyone who has the link.")

    def show_drive():
        busy = context.google_drive_busy
        signed_in = context.google_drive.signed_in
        drive_sign_in.setEnabled(not busy)
        drive_sign_in.setText("Waiting for Google..." if busy else "Sign in to Google")
        drive_disconnect.setEnabled(signed_in and not busy)
        drive_status.setText(context.google_drive_error or (
            "Signed in to Google Drive" if signed_in else "Sign in to use Google Drive"))

    context.googleDriveChanged.connect(show_drive)
    f._refreshers.append(lambda s: show_drive())
    agreed = f.add_hint("")
    f._refreshers.append(lambda s: agreed.setText(
        "You agreed to the sharing terms." if s.upload.agreement_accepted
        else "You will be asked to confirm you may share files the first time you upload."))
    f.finish()
    return f


def catalog_form(context: AppContext) -> Form:
    f = Form(context, "Catalog site")
    url = QLineEdit()
    url.setPlaceholderText(NOVELDB_CATALOG_URL)
    error = hint("")

    def save(text):
        value = valid_catalog_url(text)
        if value is None:
            error.setText("Enter a full address starting with http:// or https://, or use one of the catalogs below")
            save_feedback.done(False, "Check the address")
            return
        error.setText("")
        url.setText(value)
        f.change("catalog.url", value)
        context.save_now()
        save_feedback.done(True)

    url.returnPressed.connect(lambda: save(url.text()))
    save_button = QPushButton("Save")
    save_feedback = ButtonFeedback(save_button)
    save_button.clicked.connect(lambda: save(url.text()))
    holder = QWidget()
    row = QHBoxLayout(holder)
    row.setContentsMargins(0, 0, 0, 0)
    row.addWidget(url, 1)
    row.addWidget(save_button)
    f.add(holder)
    use_default = QPushButton("Use NovelDB")
    use_default.clicked.connect(lambda: save(NOVELDB_CATALOG_URL))
    use_next = QPushButton("Use NovelDB Next")
    use_next.clicked.connect(lambda: save(NOVELDB_NEXT_URL))
    use_generic = QPushButton("Use Generic search")
    use_generic.setToolTip("Search the 100 most visited sites the site engines know, by title or tag")
    use_generic.clicked.connect(lambda: save(GENERIC_CATALOG_URL))
    f.add(flow(use_default, use_next, use_generic))
    f.add(error)
    f.check("Fill the window (widen sites that keep their page in a narrow column)", "catalog.fill_width")
    f.check("Send outside links to the link cart", "catalog.cart_links")
    f.spin("Generic search's offline cache", "catalog.offline_cache_mb", 0, 5000, " MB")
    cache_hint = f.add_hint("")
    clear_cache = QPushButton("Clear the offline cache")

    def show_cache(_s=None) -> None:
        from noveldb.core.catalog.offline_cache import OfflineCache

        used = OfflineCache(lambda: context.settings.catalog.offline_cache_mb).size()
        cache_hint.setText(
            f"Keeps the book details and the small covers Generic search has shown, so they load at once next "
            f"time (details for {3} days; covers until the compression settings change). Using "
            f"{used / 1048576:.1f} MB. 0 turns it off.")

    def clear() -> None:
        from noveldb.core.catalog.offline_cache import OfflineCache

        OfflineCache(lambda: 1).clear()
        show_cache()

    clear_cache.clicked.connect(clear)
    f.add(flow(clear_cache))
    f._refreshers.append(show_cache)
    download = icons.inline(icons.DOWNLOAD, 18)
    f.add_hint("This applies only to sites other than NovelDB, NovelDB Next and the sites NovelDB downloads from. "
               f"There, links to book pages go to the link cart and their buttons read {download} Download. "
               "Turn this off to open them in your browser instead. On the sites NovelDB downloads from, links "
               f"to other sites open in your browser, and a page it can download gets a {download} Download button "
               "(bottom right) that adds the page to the link cart.")
    def show(s):
        if not url.hasFocus():
            url.setText(s.catalog.url)

    f._refreshers.append(show)
    f.finish()
    return f


def advanced_form(context: AppContext) -> Form:
    f = Form(context, "Advanced")
    f.add_section("Debug")
    f.check("Chapter timing", "shared.chapter_timing")
    f.add_hint("Adds each chapter’s scrape duration to its completion log and the total download, file generation, and upload time at the end.")
    f.add_section("Folders")
    buttons = []
    for label, target in (
        ("Settings folder", lambda: paths.config_path().parent),
        ("Logs", paths.logs_dir),
        ("Cache", paths.cache_dir),
        ("App data", paths.data_dir),
    ):
        button = QPushButton(label)
        button.clicked.connect(lambda _=False, t=target: platform_services.open_path(t()))
        buttons.append(button)
    f.add(flow(*buttons))
    f.add_hint(f"Settings file: {paths.config_path()}")

    f.add_section("Settings file")
    export = QPushButton("Export settings (without accounts)...")

    def do_export():
        target, _ = QFileDialog.getSaveFileName(f, "Export settings", "noveldb-settings.json", "JSON (*.json)")
        if not target:
            return
        from noveldb.core.settings.desktop_config import export_config
        from noveldb.core.settings.store import write_raw

        write_raw(export_config(context.settings, None, include_secrets=False), target)
        context.hub.message.emit(f"Settings exported to {target}")
        export_feedback.done(True, "Exported")

    export_feedback = ButtonFeedback(export)
    export.clicked.connect(do_export)
    reset = QPushButton("Reset settings...")

    def do_reset():
        answer = QMessageBox.question(f, "Reset settings",
                                      "Reset every setting to its default? Accounts and keys are kept.")
        if answer == QMessageBox.Yes:
            context.update_settings(lambda s: replace(AppSettings(), secrets=s.secrets))
            context.save_now()

    reset.clicked.connect(do_reset)
    f.add(flow(export, reset))
    f.finish()
    return f


def _sfc_session_saved() -> bool:
    """True when an sfc app session (session_APP) is saved, so bought VIP chapters download as text."""
    import json
    import os

    try:
        from external_scraper import _get_app_data_dir, _get_base_dir
    except Exception:
        return False
    texts = [os.environ.get("NPIA_SFC_COOKIE") or ""]
    for base in (_get_base_dir(), _get_app_data_dir()):
        try:
            path = os.path.join(base, "sfc_app_cookie.txt")
            if os.path.exists(path):
                with open(path, encoding="utf-8", errors="ignore") as handle:
                    texts.append(handle.read())
        except Exception:
            pass
    try:
        cfg = str(paths.config_path(_get_base_dir()))
        if os.path.exists(cfg):
            with open(cfg, encoding="utf-8") as handle:
                texts.append(str(json.load(handle).get("sfc_cookie") or ""))
    except Exception:
        pass
    return any("session_APP=" in text for text in texts)


class SessionSites(QObject):
    """Reads the login browsers' cookie lists on a worker thread (noveldb.core.external.sessions)."""

    ready = Signal(object)

    def load(self) -> None:
        def run():
            try:
                from noveldb.core.external.sessions import saved_sites

                found = saved_sites()
            except Exception:
                found = []
            self.ready.emit(found)

        threading.Thread(target=run, name="saved-sessions", daemon=True).start()


def saved_sign_in_section(f: Form, context: AppContext) -> None:
    """Automatic sign-in: the account a browser profile signs in to kpage with again by itself."""
    from noveldb.core.external import profile_accounts, saved_logins

    f.add_section("Accounts")
    f.add_hint(
        "Save a profile's account here and a download that finds the profile signed out signs in again "
        "by itself. The password is kept encrypted by this computer's own account protection, never as "
        "text. If a picture puzzle appears, answer it in the verification dialog."
    )
    profile = ComboBox()
    account = QLineEdit()
    account.setPlaceholderText("Account (email or phone number)")
    password = QLineEdit()
    password.setEchoMode(QLineEdit.Password)
    password.setPlaceholderText("Password")
    save = QPushButton("Save")
    forget = QPushButton("Forget")
    status = hint("")
    f.sign_in = (profile, account, password, save, forget, status)  # reachable for tests
    f.add(flow(profile, account, password, save, forget, spacing=8))
    f.add(status)

    def number() -> int:
        return int(profile.currentData() or 1)

    shown: list = []

    def show(*_args) -> None:
        saved = saved_logins.accounts("kpage")
        seen = profile_accounts.load()
        count = max(1, context.settings.sources.browser_profiles)
        if shown == [(count, saved, seen)]:
            return  # another setting changed: what is being typed here stays
        shown[:] = [(count, saved, seen)]
        chosen = number() if profile.count() else context.settings.sources.browser_profile
        profile.blockSignals(True)
        profile.clear()
        for n in range(1, count + 1):
            profile.addItem(profile_accounts.label(n, seen) + ("  ✓" if n in saved else ""), n)
        profile.setCurrentIndex(max(0, min(count, chosen) - 1))
        profile.blockSignals(False)
        picked()
        if not saved_logins.available():
            status.setText("This system has no password protection the app can use, so nothing can be saved here.")
            for widget in (account, password, save):
                widget.setEnabled(False)
        elif saved:
            status.setText("Signs in automatically: " + ", ".join(
                f"profile #{n} ({name})" for n, name in sorted(saved.items())) + ".")
        else:
            status.setText("No account saved yet.")

    def picked(*_args) -> None:
        saved = saved_logins.accounts("kpage")
        # The saved account, else the one the profile was last seen signed in with.
        account.setText(saved.get(number()) or profile_accounts.load().get(number(), ""))
        password.clear()
        forget.setEnabled(number() in saved)

    def keep() -> None:
        if not account.text().strip() or not password.text():
            status.setText("Enter the account and its password first.")
            return
        ok = saved_logins.save("kpage", number(), account.text(), password.text())
        password.clear()
        show()
        if not ok:
            status.setText("The password could not be protected on this system; nothing was saved.")

    def drop() -> None:
        saved_logins.remove("kpage", number())
        show()

    profile.currentIndexChanged.connect(picked)
    save.clicked.connect(keep)
    password.returnPressed.connect(keep)
    forget.clicked.connect(drop)
    f._refreshers.append(show)


class KpageSignIns(QObject):
    """How each profile's kpage sign-in goes; told from the browser worker thread."""

    progressed = Signal(int, str)
    finished = Signal(object)


def kpage_form(context: AppContext) -> Form:
    """kpage login: the account each browser profile signs in with, and one button that signs
    every profile in, off-screen, asking for a verification code when the site sends one."""
    from noveldb.core.external import profile_accounts, saved_logins

    f = Form(context, "kpage login")
    f.add_hint(
        "Each browser profile keeps its own kpage sign-in. Save the account a profile uses, then Log in "
        "signs each profile in off-screen, one after another. A profile signs "
        "in the way it last did: with the account its browser remembers on kpage, else with the account "
        "saved here. When kpage sends a verification code, a box asks for it, naming the profile; when it "
        "asks you to approve the sign-in on your phone, a message says so and the app waits."
    )
    saved_sign_in_section(f, context)

    f.add_section("Log in")
    table = QTreeWidget()
    table.setHeaderLabels(["Profile", "Account", "Status"])
    table.setRootIsDecorated(False)
    table.setMinimumHeight(160)
    table.setSelectionMode(QAbstractItemView.ExtendedSelection)
    table.setContextMenuPolicy(Qt.CustomContextMenu)
    table.setToolTip("Right-click a profile (or several) to sign just those in again")
    log_in = QPushButton("🔑 Log in")
    log_in.setProperty("primary", True)
    log_in.setToolTip("Sign every profile with an account in to kpage, off-screen")
    summary = hint("")
    f.kpage_log_in = (table, log_in, summary)  # reachable for tests
    f.add(table)
    f.add(flow(log_in, spacing=8))
    f.add(summary)
    signals = KpageSignIns(f)
    status: dict = {}
    running = [False]

    def profiles() -> dict:
        """{profile: account} of the profiles that have one to sign in with: saved here, or last seen."""
        count = max(1, context.settings.sources.browser_profiles)
        seen, saved = profile_accounts.load(), saved_logins.accounts("kpage")
        return {n: saved.get(n) or seen.get(n, "") for n in range(1, count + 1) if n in saved or seen.get(n)}

    def show(*_args) -> None:
        table.clear()
        found = profiles()
        for number, account in found.items():
            table.addTopLevelItem(QTreeWidgetItem([f"#{number}", account, status.get(number, "")]))
        for column in range(3):
            table.resizeColumnToContents(column)
        log_in.setEnabled(bool(found) and context.browser is not None and not running[0])
        if not found:
            summary.setText("No profile has an account yet: save one above, or sign in once with Enter Browser.")
        elif not summary.text() or summary.text().startswith("No profile"):
            summary.setText(f"{len(found)} profile(s) to sign in.")

    def progressed(number: int, text: str) -> None:
        status[number] = text
        show()

    def finished(results) -> None:
        running[0] = False
        log_in.setEnabled(True)
        if isinstance(results, dict):
            done = sum(1 for reason in results.values() if not reason)
            summary.setText(f"{done} of {len(results)} profile(s) signed in.")
        else:
            summary.setText(f"Log in stopped: {results}")
        show()

    def start(only=None) -> None:
        """Signs in every profile in the list, or only the profiles `only` names."""
        numbers = [n for n in profiles() if only is None or n in only]
        if not numbers or context.browser is None or running[0]:
            return
        running[0] = True
        log_in.setEnabled(False)
        if only is None:
            status.clear()
        for number in numbers:
            status[number] = "Waiting..."
        summary.setText("Signing in, one profile after another...")
        show()

        def run(scraper):
            return scraper.kpage_sign_in_profiles(numbers, progress=signals.progressed.emit)

        def done(future):
            try:
                signals.finished.emit(future.result())
            except Exception as exc:
                signals.finished.emit(str(exc) or type(exc).__name__)

        context.browser.submit(run, log=lambda text: context.hub.log("", text)).add_done_callback(done)

    for changed in f.sign_in[3:5]:  # an account saved or forgotten above changes the list
        changed.clicked.connect(lambda: QTimer.singleShot(0, show))
    signals.progressed.connect(progressed, Qt.QueuedConnection)
    signals.finished.connect(finished, Qt.QueuedConnection)
    def chosen() -> list:
        return [int(item.text(0).lstrip("#")) for item in table.selectedItems()]

    def menu(position) -> None:
        item = table.itemAt(position)
        if item is not None and not item.isSelected():
            table.clearSelection()
            item.setSelected(True)
        numbers = chosen()
        if not numbers:
            return
        pop = QMenu(table)
        label = f"Log in profile #{numbers[0]} again" if len(numbers) == 1 else f"Log in these {len(numbers)} profiles again"
        again = pop.addAction("🔑 " + label)
        again.setEnabled(context.browser is not None and not running[0])
        again.triggered.connect(lambda: start(set(numbers)))
        pop.exec(table.viewport().mapToGlobal(position))

    table.customContextMenuRequested.connect(menu)
    table.itemDoubleClicked.connect(lambda item, _column: start({int(item.text(0).lstrip("#"))}))
    log_in.clicked.connect(lambda: start())
    f._refreshers.append(show)
    f.finish()
    return f


def sessions_form(context: AppContext) -> Form:
    """Saved logins, like the mobile Enter App tab: the sfc app session, the shared login browser,
    and a pointer to the npia account."""
    from noveldb.qt.tools import available

    f = Form(context, "Saved sessions")
    f.add_hint(
        "The logins the app has saved. They let you download chapters your account has bought; "
        "nothing is ever purchased."
    )

    def button(text: str, tool: str) -> QPushButton:
        btn = QPushButton(text)
        if tool == "enter_browser":
            icons.set_icon(btn, icons.MINING)
        ok, reason = available(tool)
        if not ok:
            btn.setEnabled(False)
            btn.setToolTip(reason)
        btn.clicked.connect(lambda: context.toolRequested.emit(tool))
        return btn

    f.add_section("sfc")
    sfc_status = QLabel("")
    sfc_status.setWordWrap(True)
    f.add(sfc_status)
    f.add(flow(
        button("Enter App / paste cookie", "sfc_app"),
        button("Import from emulator", "sfc_android_import"),
        button("Open Android emulator", "sfc_android_open"),
        button("Copy app cookie", "sfc_copy"),
        spacing=8,
    ))
    f.add_hint(
        "The app session (session_APP) makes bought VIP chapters download as text. Open the Android "
        "emulator, sign in to the sfc app there, then Import — or paste an app cookie with Enter App."
    )

    f.add_section("Website logins (qdn, rbooks, jara, kobo and more)")
    f.add_hint(
        "These sources sign in through one shared browser. Open it, sign in to the site(s) you use, "
        "then close it — the logins are saved to the browser profile and reused for downloads."
    )
    f.add(flow(button("Enter Browser", "enter_browser"), spacing=8))
    f.add_hint("kpage accounts, and signing every browser profile in at once, are on the \"kpage login\" page.")

    f.add_section("Sites with saved browser logins")
    f.add_hint("Every site the login browsers keep cookies for, so you can check a login is saved. "
               "“Logged in” means a login-type cookie that hasn't expired. Cookie values are never shown.")
    sites_filter = QLineEdit()
    sites_filter.setPlaceholderText("Find a site")
    sites_filter.setClearButtonEnabled(True)
    sites_table = QTreeWidget()
    sites_table.setHeaderLabels(["Site", "Logged in", "Cookies", "Expires", "Browser"])
    sites_table.setRootIsDecorated(False)
    sites_table.setSortingEnabled(True)
    sites_table.setMinimumHeight(260)
    sites_status = QLabel("")
    refresh_sites = QPushButton("Refresh")
    f.add(flow(sites_filter, refresh_sites, spacing=8))
    f.add(sites_table)
    f.add(sites_status)
    loaded = SessionSites(f)

    def show_sites(found) -> None:
        import time as clock

        sites_table.clear()
        for site in found:
            expires = clock.strftime("%Y-%m-%d", clock.localtime(site.expires)) if site.expires else "when closed"
            item = QTreeWidgetItem([site.site, "Yes" if site.login else "", str(site.cookies), expires,
                                    ", ".join(site.profiles)])
            sites_table.addTopLevelItem(item)
        for column in range(5):
            sites_table.resizeColumnToContents(column)
        logged = sum(1 for site in found if site.login)
        sites_status.setText(f"{len(found)} sites, {logged} with a login." if found else
                             "No saved browser cookies yet. Sign in with Enter Browser to save a login.")
        filter_sites(sites_filter.text())

    def filter_sites(text: str) -> None:
        for index in range(sites_table.topLevelItemCount()):
            item = sites_table.topLevelItem(index)
            item.setHidden(bool(text) and text.lower() not in item.text(0).lower())

    def load_sites() -> None:
        sites_status.setText("Reading the browser profiles…")
        loaded.load()

    loaded.ready.connect(show_sites)
    sites_filter.textChanged.connect(filter_sites)
    refresh_sites.clicked.connect(load_sites)
    load_sites()

    f.add_section("npia")
    f.add_hint(
        "Your npia account (email, password, session key, Google sign-in) is on the \"npia login\" "
        "page in this list, and on the Download page."
    )

    def refresh_sfc(*_args) -> None:
        sfc_status.setText(
            "App session saved: bought VIP chapters download as text."
            if _sfc_session_saved() else
            "No app session saved: only free chapters download as text."
        )

    context.hub.message.connect(lambda _msg: refresh_sfc())
    f._refreshers.append(lambda _s: refresh_sfc())
    f.finish()
    return f


CATEGORIES = (
    ("General", general_form),
    ("npia login", npia_form),
    ("kpage login", kpage_form),
    ("Saved sessions", sessions_form),
    ("Per-source overrides", OverridesForm),
    ("Source options", sources_form),
    ("Site engines", engines_form),
    ("Images", images_form),
    ("Text and PDF", text_form),
    ("Upload and share", upload_form),
    ("Catalog site", catalog_form),
    ("Advanced", advanced_form),
)


class SettingsPage(QWidget):
    def __init__(self, context: AppContext) -> None:
        super().__init__()
        self.context = context
        self.categories = QListWidget()
        self.categories.setObjectName("sidebar")
        bind_size(self.categories, fixed_width=190)
        self.stack = QStackedWidget()
        self.forms = {}
        for name, build in CATEGORIES:
            item = QListWidgetItem(name)
            item.setSizeHint(QSize(0, ui_scale.px(40)))
            self.categories.addItem(item)
            form = build(context)
            self.forms[name] = form
            self.stack.addWidget(form)
        bind_rows(self.categories, 40)
        self.categories.currentRowChanged.connect(self.stack.setCurrentIndex)
        self.categories.setCurrentRow(0)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self.categories)
        layout.addWidget(self.stack, 1)

    def show_category(self, name: str) -> None:
        names = [n for n, _ in CATEGORIES]
        if name in names:
            self.categories.setCurrentRow(names.index(name))

    def show_stitching(self) -> None:
        self.show_category("Images")
        images = self.forms["Images"]
        scroll = images.findChild(QScrollArea)
        stitching = images.findChild(QWidget, "stitchingSection")
        QTimer.singleShot(0, lambda: scroll.ensureWidgetVisible(stitching))
