import sys

import pytest

from noveldb.core import browser_install as bi


@pytest.fixture(autouse=True)
def _reset():
    bi.configure("")
    yield
    bi.configure("")


def _exe(tmp_path, name):
    path = tmp_path / name
    path.write_text("x")
    return str(path)


def test_order_custom_then_chrome_then_edge(tmp_path, monkeypatch):
    chrome, edge, custom = _exe(tmp_path, "chrome"), _exe(tmp_path, "edge"), _exe(tmp_path, "mine")
    monkeypatch.setattr(bi, "chrome_candidates", lambda: [str(tmp_path / "missing"), chrome])
    monkeypatch.setattr(bi, "edge_candidates", lambda: [edge])
    assert bi.installed_browser() == ("Chrome", chrome)
    bi.configure(custom)
    assert bi.launch_options() == {"executable_path": custom}
    bi.configure(str(tmp_path / "gone"))  # a custom path that no longer exists is skipped
    monkeypatch.setattr(bi, "chrome_candidates", lambda: [])
    assert bi.installed_browser() == ("Edge", edge)


def test_downloads_chromium_when_nothing_installed(tmp_path, monkeypatch):
    monkeypatch.setattr(bi, "chrome_candidates", lambda: [])
    monkeypatch.setattr(bi, "edge_candidates", lambda: [])
    monkeypatch.setenv(bi.ENV_PATH, str(tmp_path))
    monkeypatch.setattr(bi, "expected_revision", lambda: "1223")
    with pytest.raises(RuntimeError):
        bi.launch_options(allow_download=False)
    with pytest.raises(RuntimeError):
        bi.installed_options()
    (tmp_path / "chromium-1100").mkdir()  # an older download is removed afterwards
    script = tmp_path / "fake_installer.py"
    script.write_text(
        "import os, pathlib\n"
        "d = pathlib.Path(os.environ['PLAYWRIGHT_BROWSERS_PATH']) / 'chromium-1223'\n"
        "d.mkdir(parents=True, exist_ok=True)\n"
        "for p in (5, 15, 55, 100): print(f'|{\"#\" * (p // 10)}| {p}% of 170 MiB', flush=True)\n"
        "(d / 'INSTALLATION_COMPLETE').write_text('')\n")
    monkeypatch.setattr(bi, "_driver", lambda: (sys.executable, str(script), {}))
    seen = []
    # The installer's own arguments follow the script; the fake one ignores them.
    assert bi.launch_options(log=seen.append) == {"channel": "chromium"}
    assert bi.chromium_installed()
    assert not (tmp_path / "chromium-1100").exists()
    assert any("50%" in line for line in seen) and any("Chromium saved" in line for line in seen)
    assert "downloaded Chromium" in bi.describe()


def test_failed_download_raises(tmp_path, monkeypatch):
    monkeypatch.setenv(bi.ENV_PATH, str(tmp_path))
    monkeypatch.setattr(bi, "expected_revision", lambda: "1223")
    script = tmp_path / "fail.py"
    script.write_text("import sys; print('network error'); sys.exit(1)\n")
    monkeypatch.setattr(bi, "_driver", lambda: (sys.executable, str(script), {}))
    with pytest.raises(RuntimeError, match="network error"):
        bi.install_chromium()


def test_linux_missing_libraries_hint(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    error = ("Host system is missing dependencies to run browsers.\n"
             "Missing libraries:\n    libnss3.so\n    libgbm.so.1\n")
    text = bi.describe_launch_error(RuntimeError(error))
    assert "sudo apt install libgbm libnss3" in text
    monkeypatch.setattr(sys, "platform", "win32")
    assert bi.describe_launch_error(RuntimeError("boom")) == "boom"


def test_setting_round_trips_through_config():
    from noveldb.core.settings import desktop_config
    from noveldb.core.settings.model import AppSettings
    from dataclasses import replace

    settings = AppSettings()
    settings = replace(settings, sources=replace(settings.sources, browser_path="C:/Chrome/chrome.exe"))
    config = desktop_config.export_config(settings)
    assert config["ext_browser_path"] == "C:/Chrome/chrome.exe"
    assert desktop_config.import_config(config).sources.browser_path == "C:/Chrome/chrome.exe"


def test_settings_page_shows_browser_and_download_button(tmp_path, monkeypatch, qtbot):
    from PySide6.QtWidgets import QLabel, QPushButton
    from noveldb import features
    from noveldb.qt.context import AppContext
    from noveldb.qt.pages.settings import sources_form

    monkeypatch.setenv("NOVELDB_HOME", str(tmp_path))
    monkeypatch.setattr(features, "has_playwright", lambda: True)
    ctx = AppContext(start_workers=False)
    form = sources_form(ctx)
    qtbot.addWidget(form)
    assert any(b.text() == "Download Chromium now" for b in form.findChildren(QPushButton))
    assert any(label.text() == bi.describe() for label in form.findChildren(QLabel))

def test_profile_rule_never_hands_a_newer_profile_to_an_older_browser(tmp_path, monkeypatch):
    base = tmp_path / "browser_data"
    base.mkdir()
    monkeypatch.setattr(bi, "downloaded_version", lambda: "148.0.7778.96")
    chromium = {"channel": "chromium"}
    assert bi.profile_dir(base, chromium) == str(base)  # a new profile
    (base / "Last Version").write_text("148.0.7778.96")
    assert bi.profile_dir(base, chromium) == str(base)  # written by the same Chromium
    (base / "Last Version").write_text("158.0.8127.108")  # Chrome has opened it since
    sibling = bi.profile_dir(base, chromium)
    assert sibling == str(base) + "-chromium" and (tmp_path / "browser_data-chromium").is_dir()
    assert (base / "Last Version").read_text() == "158.0.8127.108"  # left as it was
    # Installed Chrome/Edge keep the base folder, which the other flows open with them too.
    chrome = _exe(tmp_path, "chrome.exe")
    assert bi.profile_dir(base, {"executable_path": chrome}) == str(base)
    # A program picked in Settings gets a folder of its own.
    bi.configure(chrome)
    assert bi.profile_dir(base, {"executable_path": chrome}) == str(base) + "-custom"