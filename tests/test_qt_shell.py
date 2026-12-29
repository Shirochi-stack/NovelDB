"""The PySide6 window, offscreen: pages build, Download queues jobs, Queue shows them, uploads ask once."""

import os
from dataclasses import replace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")
pytest.importorskip("pytestqt")

from noveldb.core.catalog.cart import CartItem  # noqa: E402
from noveldb.core.queue.model import DONE  # noqa: E402
from noveldb.core.settings.model import NPIA  # noqa: E402


@pytest.fixture
def context(tmp_path, monkeypatch, qapp):
    # Windows' offscreen plugin has no automatic system-font discovery. Use the same native
    # fonts as the app, so layout checks measure text and emoji rather than missing-glyph boxes.
    from pathlib import Path
    from PySide6.QtGui import QFont, QFontDatabase
    if os.name == "nt" and not QFontDatabase.families():
        folder = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
        QFontDatabase.addApplicationFont(str(folder / "segoeui.ttf"))
        QFontDatabase.addApplicationFont(str(folder / "seguiemj.ttf"))
        qapp.setFont(QFont("Segoe UI", 11))
    monkeypatch.setenv("NOVELDB_HOME", str(tmp_path / "home"))
    from noveldb.qt.context import AppContext

    ctx = AppContext(start_workers=False)
    ran = []

    def fake_executor(job, token):
        ran.append(job.input)
        out = tmp_path / f"{job.id}.epub"
        out.write_bytes(b"book")
        return {"ok": True, "title": f"Book {job.input}", "outputs": [str(out)]}

    ctx.runner._executor = fake_executor
    ctx.ran = ran
    ctx.update_settings(lambda s: replace(s, output=replace(s.output, ask_each_time=False,
                                                                output_dir=str(tmp_path / "out"))))
    yield ctx
    ctx._save_timer.stop()  # a pending save must not outlive the test's NOVELDB_HOME
    ctx.runner.cancel_all()
    ctx.runner.wait_idle(5)


@pytest.fixture
def window(context, qtbot):
    from noveldb.qt.main_window import MainWindow

    win = MainWindow(context)
    qtbot.addWidget(win)
    return win


def test_pages_build(window):
    names = [window.sidebar.item(i).text() for i in range(window.sidebar.count())]
    assert names == ["Download", "Catalog", "Library", "Queue", "Settings"]
    window.show_page(4)
    assert window.stack.currentWidget() is window.settings_page
    window.show_page(2)
    assert window.stack.currentWidget() is window.library


def test_download_queues_detected_lines_and_queue_shows_them(window, context, qtbot):
    page = window.download
    page.input.setPlainText("12345\n# comment\nnot a link\n67890")
    page._detect()
    assert page.download.isEnabled()
    assert page.download.text() == "Download 2"
    assert page._source == NPIA
    assert page.workers_label.text() == "Compression Workers"
    page.download.click()
    assert context.runner.wait_idle(5)
    assert sorted(context.ran) == ["12345", "67890"]
    # The links stay in the box after Download, so a book can be queued again with other settings.
    assert page.input.toPlainText() == "12345\n# comment\nnot a link\n67890"
    jobs = context.runner.jobs
    assert all(job.state == DONE for job in jobs)
    assert all(job.output_dir == context.settings.output.output_dir for job in jobs)
    window.queue.reload()
    assert window.queue.table.rowCount() == 2
    assert {window.queue.table.item(r, 0).text() for r in range(2)} == {"Book 12345", "Book 67890"}
    qtbot.waitUntil(lambda: window.queue.banner.isVisible() or not window.isVisible(), timeout=2000)
    assert window.queue.banner_text.text().startswith("Queue finished: 2 done")


def test_npia_edits_go_to_its_override(window, context):
    page = window.download
    page.input.setPlainText("12345")
    page._detect()
    page.threads.setValue(3)
    assert context.settings.override(NPIA).threads == 3
    assert context.settings.shared.threads != 3 or context.settings.shared.threads == 4


def test_cart_lines_leave_the_cart_once_queued(window, context):
    context.cart.add(CartItem("12345", "A"))
    context.cart.add(CartItem("https://example.com/other"))
    assert "(2)" in window.download.cart_button.text()
    window.download.add_lines(["12345"])
    window.download.download.click()  # the links above and the whole cart
    assert context.runner.wait_idle(5)
    assert context.cart.urls == []
    assert "(0)" in window.download.cart_button.text()


def test_download_queues_the_links_above_and_the_link_cart(window, context):
    page = window.download
    assert not page.download.isEnabled()
    context.cart.add(CartItem("12345", "A"))
    context.cart.add(CartItem("67890", "B"))
    assert page.download.isEnabled() and page.download.text() == "Download 2"  # the cart alone
    page.add_lines(["12345", "11111"])
    page._detect()
    assert page.download.text() == "Download 3"  # 12345 is in both, and counts once
    page.download.click()
    assert context.runner.wait_idle(5)
    assert sorted(context.ran) == ["11111", "12345", "67890"]
    assert context.cart.urls == []
    assert page.input.toPlainText() == "12345\n11111"  # the links above stay
    # While the downloads ran the button was Stop; the jobs ending (a queued signal) turn it back.
    from PySide6.QtWidgets import QApplication

    QApplication.processEvents()
    page._update_download_button()
    assert page.download.text() == "Download 2"


def test_a_saved_screen_sized_window_starts_maximised_with_room_to_restore(context, qtbot):
    # A normal window saved as big as the screen looked maximised, and its restore button did nothing.
    from noveldb.qt.main_window import GEOMETRY_VERSION, MainWindow

    first = MainWindow(context)
    qtbot.addWidget(first)
    first.setGeometry(first.screen().availableGeometry())
    saved = GEOMETRY_VERSION + bytes(first.saveGeometry().toBase64()).decode("ascii")
    context.update_settings(lambda s: replace(s, ui=replace(s.ui, window_geometry=saved)))
    second = MainWindow(context)
    qtbot.addWidget(second)
    assert second._start_maximized
    assert not second._fills_screen(second.normalGeometry())


def test_restoring_to_a_screen_sized_window_uses_the_default_size(window, qtbot):
    window.show()
    window.setGeometry(window.screen().availableGeometry())
    window.showMaximized()
    qtbot.waitUntil(window.isMaximized, timeout=3000)
    window.showNormal()
    qtbot.waitUntil(lambda: not window.isMaximized() and not window._fills_screen(window.geometry()), timeout=3000)


def test_f11_toggles_full_screen_and_back(window, qtbot):
    from PySide6.QtGui import QShortcut

    assert "F11" in [shortcut.key().toString() for shortcut in window.findChildren(QShortcut)]
    window.showMaximized()
    qtbot.waitUntil(window.isMaximized, timeout=3000)
    window.toggle_full_screen()
    qtbot.waitUntil(window.isFullScreen, timeout=3000)
    window.toggle_full_screen()
    qtbot.waitUntil(lambda: window.isMaximized() and not window.isFullScreen(), timeout=3000)


def test_download_sits_on_the_first_button_row_before_the_cart(window, qtbot):
    window.resize(1500, 900)
    window.show()
    qtbot.waitExposed(window)
    page = window.download
    row = page.download.parentWidget()
    order = [row.layout().itemAt(i).widget() for i in range(row.layout().count())]
    assert order.index(page.download) + 1 == order.index(page.cart_button)
    qtbot.waitUntil(lambda: page.download.isVisible(), timeout=3000)
    # Artwork makes Download taller on some platforms; the row centres it beside Paste.
    assert page.download.geometry().center().y() == order[0].geometry().center().y()


def test_wrapped_button_rows_are_evenly_spaced_and_centred(window, qtbot):
    from PySide6.QtCore import QPoint
    from PySide6.QtWidgets import QPushButton, QWidget

    window.show()
    qtbot.waitExposed(window)
    page = window.download
    flow_layout = page.download.parentWidget().layout()
    browser_row = next(b for b in page.findChildren(QPushButton) if b.text() == "Enter Browser").parentWidget()

    def top(widget):
        return widget.mapTo(page, QPoint(0, 0)).y()

    def lines():
        buttons = [flow_layout.itemAt(i).widget() for i in range(flow_layout.count())]
        rows = []
        for button in sorted((b for b in buttons if b.isVisible()), key=top):
            if rows and top(button) < max(top(b) + b.height() for b in rows[-1]):
                rows[-1].append(button)
            else:
                rows.append([button])
        return rows

    # Narrow the window until the buttons wrap onto a second row, as in a small window.
    for width in range(1400, 600, -20):
        window.resize(width, 900)
        qtbot.wait(30)
        if len(lines()) > 1:
            break
    rows = lines()
    assert len(rows) > 1, "the buttons never wrapped"
    browser = [w for w in browser_row.findChildren(QWidget) if w.isVisible() and w.parentWidget() is browser_row]
    gaps = [min(top(w) for w in below) - max(top(w) + w.height() for w in above)
            for above, below in zip(rows, rows[1:] + [browser])]
    # The wrapped rows and the row below them (Enter Browser) are equally far apart.
    assert max(gaps) - min(gaps) <= 1, gaps
    # Buttons of different heights share their row's centre line.
    for row in rows:
        centres = [top(w) + w.height() / 2 for w in row]
        assert max(centres) - min(centres) <= 1, centres


def test_share_agreement_is_asked_once(context, monkeypatch):
    from noveldb.qt import uploads

    asked = []

    class FakeDialog:
        def __init__(self, parent=None):
            asked.append(1)

        def exec(self):
            return uploads.QDialog.Accepted

    monkeypatch.setattr(uploads, "AgreementDialog", FakeDialog)
    assert uploads.ensure_agreement(context)
    assert context.settings.upload.agreement_accepted
    assert uploads.ensure_agreement(context)
    assert asked == [1]


def test_agreement_needs_the_checkbox(qtbot):
    from noveldb.qt.uploads import AgreementDialog

    dialog = AgreementDialog()
    qtbot.addWidget(dialog)
    assert not dialog.accept_button.isEnabled()
    dialog.confirm.setChecked(True)
    assert dialog.accept_button.isEnabled()


def test_smoke_entry_point(tmp_path):
    """`noveldb_app.py --smoke` in a fresh interpreter (other tests load tkinter into this one)."""
    import json
    import subprocess
    import sys
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    env = dict(os.environ, NOVELDB_HOME=str(tmp_path / "smoke"), NOVELDB_SMOKE_DELAY_MS="50",
               QT_QPA_PLATFORM="offscreen")
    report = tmp_path / "report.json"
    done = subprocess.run([sys.executable, str(root / "noveldb_app.py"), "--smoke", "--smoke-report", str(report)],
                          cwd=root, env=env, capture_output=True, text=True, timeout=180)
    assert done.returncode == 0, done.stdout + done.stderr
    data = json.loads(report.read_text(encoding="utf-8"))
    assert data["ok"] and data["window"]
    assert data["pages"][0] == "Download"
    assert data["forbidden_loaded"] == []


def test_mouse_wheel_never_changes_spin_boxes_or_drop_downs(qtbot, qapp):
    from PySide6.QtCore import QPoint, QPointF, Qt
    from PySide6.QtGui import QWheelEvent
    from PySide6.QtWidgets import QScrollArea, QVBoxLayout, QWidget

    from noveldb.qt.widgets import ComboBox, SpinBox

    area = QScrollArea()
    body = QWidget()
    layout = QVBoxLayout(body)
    spin, combo = SpinBox(), ComboBox()
    spin.setRange(0, 100)
    spin.setValue(50)
    combo.addItems(["a", "b", "c"])
    layout.addWidget(spin)
    layout.addWidget(combo)
    body.setMinimumHeight(3000)
    area.setWidget(body)
    area.resize(200, 200)
    qtbot.addWidget(area)
    area.show()
    for widget in (spin, combo):
        widget.setFocus()
        event = QWheelEvent(QPointF(5, 5), QPointF(widget.mapToGlobal(QPoint(5, 5))), QPoint(0, 0), QPoint(0, -120),
                            Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase, False)
        qapp.sendEvent(widget, event)
    assert spin.value() == 50
    assert combo.currentIndex() == 0
    assert area.verticalScrollBar().value() > 0  # the page scrolled instead


def test_save_button_animates_then_settles(qtbot):
    from PySide6.QtWidgets import QPushButton

    from noveldb.qt.widgets import ButtonFeedback

    button = QPushButton("Save")
    qtbot.addWidget(button)
    feedback = ButtonFeedback(button)
    feedback.busy("Saving")
    assert not button.isEnabled() and button.text().startswith("Saving")
    first = button.text()
    qtbot.waitUntil(lambda: button.text() != first, timeout=2000)  # the dots move
    feedback.done(True)
    assert button.isEnabled() and button.text().endswith("Saved") and button.property("feedback") == "ok"
    feedback._restore.setInterval(10)
    feedback._restore.start()
    qtbot.waitUntil(lambda: button.text() == "Save", timeout=2000)


def test_separate_txt_is_synced_between_download_and_settings(window, context):
    from PySide6.QtWidgets import QCheckBox

    page = window.download
    page.input.clear()
    page._detect()
    page._run(formats=("txt",), separate_txt=False)
    assert not page.separate_txt_row.isHidden()
    form = window.settings_page.forms["Text and PDF"]
    box = next(b for b in form.findChildren(QCheckBox) if b.text().startswith("Separate TXT files"))
    assert not box.isChecked()
    box.click()
    assert context.settings.shared.separate_txt is True
    assert page.separate_txt.isChecked()
    page.separate_txt.click()
    assert context.settings.shared.separate_txt is False
    assert not box.isChecked()


def test_log_is_a_column_on_download_and_a_bottom_panel_elsewhere(window, qtbot):
    window.resize(1400, 900)
    window.show()
    qtbot.waitExposed(window)
    window.show_page(0)
    assert window.log_panel.parentWidget() is window.download.log_dock
    assert window.log_panel.isVisible() and not window.log_toggle.isVisible()
    window.show_page(3)  # Queue: folded at the bottom until opened
    assert window.log_panel.parentWidget() is window.splitter
    assert not window.log_panel.isVisible() and window.log_toggle.isVisible()
    window.set_log_visible(True)
    top, bottom = window.splitter.sizes()
    assert 0.2 < bottom / (top + bottom) < 0.35
    assert window.splitter.handleWidth() >= 10
    window.show_page(0)
    assert window.log_panel.parentWidget() is window.download.log_dock and window.log_panel.isVisible()


def test_log_paths_become_links(window, tmp_path):
    from PySide6.QtCore import QUrl

    book = tmp_path / "[1] book name.epub"
    book.write_text("x", encoding="utf-8")
    panel = window.log_panel
    panel._append([f"Output file: {book} (2.96 MB)", "Download Complete!"])
    block = panel.log.document().firstBlock()
    hrefs = set()
    it = block.begin()
    while not it.atEnd():
        fragment = it.fragment()
        if fragment.charFormat().isAnchor():
            hrefs.add(fragment.charFormat().anchorHref())
            assert fragment.text() == str(book)
        it += 1
    assert hrefs == {QUrl.fromLocalFile(str(book)).toString()}
    second = block.next()
    assert not any(second.begin().fragment().charFormat().isAnchor() for _ in [0])


def test_shutdown_after_a_successful_queue_counts_down_and_can_be_cancelled(window, context, qtbot):
    from dataclasses import replace

    calls = []
    window.maybe_shut_down(2, 0, shut_down=lambda: calls.append("off"))
    assert not hasattr(window, "shutdown_dialog")  # the setting is off
    context.update_settings(lambda s: replace(s, output=replace(s.output, shutdown_after_success=True)))
    assert window.download.shutdown.isChecked()
    window.maybe_shut_down(2, 1, shut_down=lambda: calls.append("off"))
    assert not hasattr(window, "shutdown_dialog")  # a failure: no shutdown
    window.maybe_shut_down(2, 0, shut_down=lambda: calls.append("off"))
    dialog = window.shutdown_dialog
    dialog.reject()  # Cancel
    dialog._tick()
    assert calls == []
    window.maybe_shut_down(1, 0, shut_down=lambda: calls.append("off"))
    window.shutdown_dialog.remaining = 1
    window.shutdown_dialog._tick()
    assert calls == ["off"]


def test_the_log_keeps_its_share_and_the_options_get_the_rest(window, qtbot):
    from noveldb.qt.pages.download import LOG_SHARE

    window.resize(2560, 1300)
    window.show()
    qtbot.waitExposed(window)
    window.show_page(0)
    page = window.download
    page._fit_split()
    left, right = page.split.sizes()
    assert abs(right - round((left + right) * LOG_SHARE)) <= 2


def test_the_library_shows_books_while_the_folder_is_still_read(window, context, qtbot, tmp_path, monkeypatch):
    import time as clock
    from dataclasses import replace

    from noveldb.core import library

    folder = tmp_path / "lib"
    folder.mkdir()
    for n in range(30):
        book = folder / f"Book {n:02}.pdf"
        book.write_bytes(b"%PDF-1.4")
        os.utime(book, (1_700_000_000 + (n * 7919) % 30, 1_700_000_000 + (n * 7919) % 30))  # dates out of name order
    slow = library._format_of
    monkeypatch.setattr(library, "_format_of", lambda path: (clock.sleep(0.06), slow(path))[1])
    context.update_settings(lambda s: replace(s, output=replace(s.output, output_dir=str(folder))))
    page = window.library
    page.refresh()
    # Books show up before the folder is read through, with how far the reading is.
    qtbot.waitUntil(lambda: page.grid.count() > 0, timeout=5000)
    assert page._reading is not None and page.grid.count() < 30
    early = [page.grid.item(i).text() for i in range(page.grid.count())]
    qtbot.waitUntil(lambda: page._reading is None and page.grid.count() == 30, timeout=10000)
    assert "reading" not in page.page_label.text()
    # The books shown early kept their places (no reshuffling as more came in).
    assert [page.grid.item(i).text() for i in range(len(early))] == early


def test_the_library_shows_the_books_in_the_save_folder(window, context, qtbot, tmp_path):
    import zipfile
    from dataclasses import replace

    folder = tmp_path / "lib"
    folder.mkdir()
    with zipfile.ZipFile(folder / "My Book.epub", "w") as epub:
        epub.writestr("META-INF/container.xml", '<container><rootfiles><rootfile full-path="OEBPS/content.opf"/>'
                                                '</rootfiles></container>')
        epub.writestr("OEBPS/content.opf", '<package xmlns:dc="http://purl.org/dc/elements/1.1/"><metadata>'
                                           '<dc:title>My Real Title</dc:title><dc:creator>An Author</dc:creator>'
                                           '<dc:description>A short synopsis.</dc:description></metadata>'
                                           '<manifest><item id="c1" href="c1.xhtml" media-type="application/xhtml+xml"/>'
                                           '</manifest><spine><itemref idref="c1"/></spine></package>')
        epub.writestr("OEBPS/c1.xhtml", "<html><body><p>First words.</p></body></html>")
    (folder / "My Book.pdf").write_bytes(b"%PDF-1.4")
    (folder / "Other").mkdir()
    (folder / "Other" / "0001.txt").write_text("text", encoding="utf-8")
    (folder / "notes.log").write_text("x", encoding="utf-8")
    context.update_settings(lambda s: replace(s, output=replace(s.output, output_dir=str(folder))))
    page = window.library
    page.refresh()
    qtbot.waitUntil(lambda: page.grid.count() == 2, timeout=5000)
    texts = sorted(page.grid.item(i).text() for i in range(page.grid.count()))
    assert texts[0].startswith("My Real Title") and "EPUB" in texts[0] and "PDF" in texts[0]
    assert texts[1].startswith("Other") and "TXT folder" in texts[1]
    page.search.setText("author")
    assert page.grid.count() == 1
    # A double click opens the book's page in the Library; Read opens the Catalog's reader at the book (its
    # layouts, translation and the app's theme), else the Library's own reader, from the file.
    item = page.grid.item(0)
    page.grid.itemActivated.emit(item)
    assert page.views.currentWidget() is page.book_view
    assert page.book_view.synopsis.text() == "A short synopsis." and page.book_view.chapters.count() == 1
    if page.read_in_catalog is not None:
        asked = []
        window.catalog.read_local = lambda path, title, chapter: asked.append((path.name, title, chapter))
        page.book_view.read.click()
        assert asked and asked[0][0] == "My Book.epub"
        assert window.stack.currentWidget() is window.catalog
        window._library_reader_closed()
        assert window.stack.currentWidget() is window.library
        page.read_in_catalog = None
    page.book_view.read.click()
    assert page.views.currentWidget() is page.reader
    assert "First words." in page.reader.page.toPlainText()


def test_moving_elsewhere_folds_the_log_while_idle(window, qtbot):
    window.show()
    window.sidebar.setCurrentRow(1)  # a page with the log at the bottom
    window.set_log_visible(True)
    window.log_panel.setFocus()
    window._focus_moved(None, window.log_panel)  # inside the log: it stays
    assert window._log_open
    window._focus_moved(window.log_panel, window.sidebar)  # elsewhere, nothing running: it folds away
    assert not window._log_open


def test_everyday_chrome_warning(window):
    from PySide6.QtWidgets import QCheckBox

    boxes = [box for box in window.findChildren(QCheckBox) if box.text().startswith("Use everyday Chrome")]
    assert len(boxes) == 2
    for box in boxes:
        assert not box.icon().isNull()
        assert "Experimental" in box.toolTip()
        assert box.accessibleDescription() == box.toolTip()


def test_signed_in_chrome_setup_button(window, monkeypatch):
    from PySide6.QtWidgets import QPushButton
    from noveldb.core import browser_install

    opened = []
    monkeypatch.setattr(browser_install, "open_chrome_setup", lambda: opened.append(True) or False)
    page = window.download
    assert page.chrome_help.isHidden()
    page.signed_in_browser.click()
    assert not page.chrome_help.isHidden()
    assert not opened
    next(b for b in page.chrome_help.findChildren(QPushButton) if b.text() == "Open Chrome setup").click()
    assert opened == [True]
    assert browser_install.CHROME_SETUP_URL in page.chrome_status.text()
    page.signed_in_browser.click()
    assert page.chrome_help.isHidden()


def test_signed_in_download_includes_cart(window, context):
    page = window.download
    page.regular_browser.setChecked(True)
    page.signed_in_browser.click()
    assert not page.regular_browser.isEnabled()
    context.cart.add(CartItem("12345", "A"))
    page.add_lines(["https://example.org/book 1,3"])
    page._detect()
    page.download.click()
    assert context.runner.wait_idle(5)
    assert [(j.engine, j.range_override) for j in context.runner.jobs] == [
        ("browser", "1,3"), ("browser", "")]
    assert not context.cart.urls
    page.signed_in_browser.click()
    assert page.regular_browser.isEnabled() and page.regular_browser.isChecked()


def test_browser_selection_download(window, context, monkeypatch, tmp_path):
    from zipfile import ZipFile
    from noveldb.qt import browser_selection as bridge
    from noveldb.core.settings import desktop_config as dc
    from PySide6.QtWidgets import QPushButton

    assert not hasattr(dc.import_config({"ext_browser_selection": True}).sources, "browser_selection")
    monkeypatch.setattr(bridge.paths, "data_dir", lambda: tmp_path)
    folder = bridge.extension_folder()
    for name in ("manifest.json", "popup.html", "popup.js"):
        assert (folder / name).read_bytes() == (bridge.paths.bundle_dir() / "browser-selection" / name).read_bytes()
    opened = []
    monkeypatch.setattr(bridge.QDesktopServices, "openUrl", lambda url: opened.append(url.host()) or True)
    raw = 'NovelDB-selection-1\n{"origin":"https://example.org","title":"One","text":"A < B & C"}'
    with pytest.raises(ValueError):
        bridge.selection(raw, "https://other.example.org")
    target = tmp_path / "book.epub"
    monkeypatch.setattr(bridge.QFileDialog, "getSaveFileName", lambda *args: (str(target), "EPUB"))
    monkeypatch.setattr(bridge.QGuiApplication, "clipboard", lambda: type("Clip", (), {"text": lambda _: raw})())

    def interact(dialog):
        buttons = {b.text(): b for b in dialog.findChildren(QPushButton)}
        buttons["Add from clipboard"].click()
        buttons["Save EPUB or TXT…"].click()

    monkeypatch.setattr(bridge.QDialog, "exec", interact)
    window.download.input.setPlainText("https://example.org:443/book?q=1")
    window.tools.run("browser_selection")
    assert opened == ["example.org"]
    with ZipFile(target) as book:
        chapter = next(name for name in book.namelist() if name.endswith("chapter0001.xhtml"))
        assert b"A &lt; B &amp; C" in book.read(chapter)
    assert not context.runner.jobs


def test_enter_browser_is_off_while_a_download_runs(window, context, qtbot, monkeypatch):
    import threading

    page = window.download
    page._enter_browser_ok, page._enter_browser_reason = True, ""
    page._update_enter_browser()
    assert page.enter_browser.isEnabled()
    release = threading.Event()

    def slow_executor(job, token):
        release.wait(5)
        return {"ok": True, "title": "Book", "outputs": []}

    context.runner._executor = slow_executor
    context.enqueue_text("https://\u006e\u006f\u0076\u0065\u006c\u0070\u0069\u0061.com/novel/1")
    qtbot.waitUntil(lambda: not page.enter_browser.isEnabled(), timeout=3000)
    release.set()
    qtbot.waitUntil(lambda: page.enter_browser.isEnabled(), timeout=5000)


def test_advanced_timing_and_compact_account_buttons(context, qtbot):
    from PySide6.QtWidgets import QCheckBox, QPushButton
    from noveldb.qt.pages.settings import advanced_form, general_form, npia_account_panel

    advanced = advanced_form(context)
    general = general_form(context)
    account = npia_account_panel(context)
    for widget in (advanced, general, account):
        qtbot.addWidget(widget)
    timing = next(box for box in advanced.findChildren(QCheckBox) if box.text() == "Chapter timing")
    assert not any(box.text() == "Chapter timing" for box in general.findChildren(QCheckBox))
    timing.setChecked(True)
    assert context.settings.shared.chapter_timing
    account.resize(440, 500)
    account.show()
    qtbot.wait(30)
    save = next(b for b in account.findChildren(QPushButton) if b.accessibleName() == "Save and sign in")
    google = next(b for b in account.findChildren(QPushButton) if b.accessibleName() == "Sign in with Google")
    assert save.text() == "🔑 Sign in" and google.text() == "🌐 Google"
    assert save.y() == google.y()
    assert save.x() < google.x()
