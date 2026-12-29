"""User-confirmed browser selections. No browser profile or network access."""
import html
import json
import re
from pathlib import Path

from PySide6.QtCore import QSaveFile, QIODevice, QUrl
from PySide6.QtGui import QDesktopServices, QGuiApplication
from PySide6.QtWidgets import (QDialog, QFileDialog, QLabel, QListWidget, QMessageBox,
                               QPushButton, QVBoxLayout)

from noveldb.core import paths
from noveldb.core.sources import input_url_and_range


def extension_folder():
    source = paths.bundle_dir() / "browser-selection"
    folder = paths.data_dir() / "browser-selection"
    folder.mkdir(parents=True, exist_ok=True)
    for name in ("manifest.json", "popup.html", "popup.js"):
        data = (source / name).read_bytes()
        output = QSaveFile(str(folder / name))
        if not output.open(QIODevice.WriteOnly) or output.write(data) != len(data) or not output.commit():
            raise OSError(output.errorString())
    return folder


def extension_button():
    button = QPushButton("Open bundled extension folder")

    def show_folder():
        try:
            folder = extension_folder()
            if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder))):
                QMessageBox.information(button, "Extension folder", str(folder))
        except OSError as exc:
            QMessageBox.warning(button, "Cannot prepare extension", str(exc))

    button.clicked.connect(show_folder)
    return button


def selection(raw, origin):
    prefix = "NovelDB-selection-1\n"
    if not raw.startswith(prefix) or len(raw) > 2_000_000:
        raise ValueError("Copy a selection with NovelDB Selection first (up to 2 MB).")
    try:
        data = json.loads(raw[len(prefix):])
    except (ValueError, RecursionError):
        raise ValueError("Invalid clipboard selection.") from None
    if not isinstance(data, dict) or data.get("origin") != origin:
        raise ValueError("Copy text from the same site as the download link.")
    fields = []
    for key in ("title", "text"):
        value = data.get(key)
        if not isinstance(value, str):
            raise ValueError("Invalid clipboard selection.")
        fields.append(re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]", "", value).strip())
    if not fields[1]:
        raise ValueError("Select chapter text first.")
    return fields[0][:300] or "Chapter", fields[1]


def save_chapters(target, chapters):
    import tempfile
    from epub_generator import EpubGenerator

    if target.suffix.lower() == ".txt":
        payload = "\n\n".join(f"{title}\n\n{text}" for title, text in chapters).encode()
    else:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "selection.epub"
            book = EpubGenerator({"title": target.stem, "author": "", "language": "und"}, str(path), "")
            for title, text in chapters:
                book.add_chapter(title, "".join(f"<p>{html.escape(line)}</p>" for line in text.splitlines()))
            book.generate()
            payload = path.read_bytes()
    output = QSaveFile(str(target))
    if not output.open(QIODevice.WriteOnly) or output.write(payload) != len(payload) or not output.commit():
        raise OSError(output.errorString())


def collect(parent, lines, settings):
    if len(lines) != 1:
        QMessageBox.information(parent, "Browser selection", "Start with one web link and an empty link cart, "
                                "or one cart link. Add chapters individually from that site.")
        return
    link, chapter_range = input_url_and_range(lines[0])
    url = QUrl(link)
    if (chapter_range or not url.isValid() or url.scheme() not in ("https", "http")
            or not url.host() or url.userInfo()):
        QMessageBox.information(parent, "Browser selection", "Enter one web link without a chapter range.")
        return
    if url.port() == (443 if url.scheme() == "https" else 80):
        url.setPort(-1)
    origin = f"{url.scheme()}://{url.authority(QUrl.FullyEncoded)}"
    dialog = QDialog(parent)
    dialog.setWindowTitle("Import browser selections")
    layout = QVBoxLayout(dialog)
    layout.addWidget(QLabel("Open NovelDB Selection 1.1 on a chapter, review the detected text and click Copy chapter.\n"
                            "Add it here, then repeat for more chapters on the same site."))
    layout.addWidget(extension_button())
    items = QListWidget()
    layout.addWidget(items)
    chapters = []
    add = QPushButton("Add from clipboard")
    remove = QPushButton("Remove selected chapter")
    save = QPushButton("Save EPUB or TXT…")
    for button in (add, remove, save):
        layout.addWidget(button)
    save.setEnabled(False)
    remove.setEnabled(False)

    def append():
        try:
            chapter = selection(QGuiApplication.clipboard().text(), origin)
        except ValueError as exc:
            QMessageBox.warning(dialog, "Browser selection", str(exc))
            return
        if chapter in chapters:
            QMessageBox.information(dialog, "Browser selection", "Already added this selection.")
            return
        chapters.append(chapter)
        items.addItem(f"{chapter[0]} ({len(chapter[1])} characters)")
        items.setCurrentRow(len(chapters) - 1)
        save.setEnabled(True)
        remove.setEnabled(True)

    def discard():
        row = items.currentRow()
        if row >= 0:
            chapters.pop(row)
            items.takeItem(row)
        save.setEnabled(bool(chapters))
        remove.setEnabled(bool(chapters))

    def export():
        folder = settings.output.output_dir or str(paths.default_output_dir())
        filename, kind = QFileDialog.getSaveFileName(dialog, "Save chapters", str(Path(folder) / "Chapters"),
                                                      "EPUB (*.epub);;Text (*.txt)")
        if not filename:
            return
        target = Path(filename)
        if target.suffix.lower() not in (".txt", ".epub"):
            target = Path(filename + (".txt" if "txt" in kind else ".epub"))
            if target.exists() and QMessageBox.question(dialog, "Replace file?", str(target)) != QMessageBox.Yes:
                return
        try:
            save_chapters(target, chapters)
        except Exception as exc:
            QMessageBox.warning(dialog, "Could not save chapters", str(exc))
            return
        parent.context.hub.message.emit(f"Saved {len(chapters)} chapters to {target}")
        dialog.accept()

    add.clicked.connect(append)
    remove.clicked.connect(discard)
    save.clicked.connect(export)
    if not QDesktopServices.openUrl(url):
        QMessageBox.warning(parent, "Browser selection", "Could not open your default browser.")
        return
    dialog.exec()
