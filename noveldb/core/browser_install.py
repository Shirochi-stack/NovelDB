"""Which Chromium-family browser Playwright starts, and the one-time Chromium download.

Full builds no longer bundle Chromium. A browser is chosen in this order:

1. The program set in Settings > Source options > Browser ("Browser program").
2. Installed Google Chrome.
3. Installed Microsoft Edge (every Windows 10/11 PC has it).
4. Playwright's own Chromium, downloaded once with Playwright's installer into `browsers/` in the
   app's data folder (about 170 MB). Settings has a button to fetch it ahead of time.

On Linux the downloaded Chromium needs the usual desktop libraries (NSS, GTK, libgbm and so on);
when some are missing, the launch error names them and `describe_launch_error` adds the command
that installs them.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
from pathlib import Path

ENV_PATH = "PLAYWRIGHT_BROWSERS_PATH"
_lock = threading.Lock()
_custom_path = ""


# -- settings -----------------------------------------------------------------------------------

def configure(path: str = "") -> None:
    global _custom_path
    _custom_path = (path or "").strip().strip('"')


def configure_from(settings) -> None:
    sources = getattr(settings, "sources", settings)
    configure(getattr(sources, "browser_path", "") or "")


def custom_path() -> str:
    return _custom_path


# -- installed browsers -------------------------------------------------------------------------

def _windows_candidates(*parts: str) -> list:
    drive = (os.environ.get("SystemDrive") or "C:") + os.sep
    roots = [os.environ.get("LOCALAPPDATA"), os.environ.get("PROGRAMFILES"),
             os.environ.get("PROGRAMFILES(X86)"), os.path.join(drive, "Program Files"),
             os.path.join(drive, "Program Files (x86)"),
             os.path.join(os.path.expanduser("~"), "AppData", "Local")]
    return [os.path.join(root, *parts) for root in roots if root]


def chrome_candidates() -> list:
    if sys.platform == "win32":
        return _windows_candidates("Google", "Chrome", "Application", "chrome.exe")
    if sys.platform == "darwin":
        return ["/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                os.path.expanduser("~/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")]
    return ["/opt/google/chrome/chrome", shutil.which("google-chrome-stable") or "",
            shutil.which("google-chrome") or ""]


def edge_candidates() -> list:
    if sys.platform == "win32":
        return _windows_candidates("Microsoft", "Edge", "Application", "msedge.exe")
    if sys.platform == "darwin":
        return ["/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
                os.path.expanduser("~/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge")]
    return ["/opt/microsoft/msedge/msedge", shutil.which("microsoft-edge-stable") or "",
            shutil.which("microsoft-edge") or ""]


def _first(paths) -> str:
    for path in paths:
        if path and os.path.isfile(path):
            return path
    return ""


def installed_browser() -> tuple:
    """(name, executable) of the custom program, Chrome or Edge; ("", "") when none is found."""
    if _custom_path and os.path.isfile(_custom_path):
        return "custom", _custom_path
    chrome = _first(chrome_candidates())
    if chrome:
        return "Chrome", chrome
    edge = _first(edge_candidates())
    if edge:
        return "Edge", edge
    return "", ""


# -- the downloaded Chromium --------------------------------------------------------------------

def _default_playwright_dir() -> Path:
    if sys.platform == "win32":
        return Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "ms-playwright"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Caches" / "ms-playwright"
    return Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "ms-playwright"


def browsers_dir() -> Path:
    """Where Playwright keeps (and the installer puts) its Chromium."""
    if os.environ.get(ENV_PATH):
        return Path(os.environ[ENV_PATH])
    return _default_playwright_dir()


def use_data_folder() -> None:
    """Frozen builds: keep Playwright's Chromium under the app's data folder (`browsers/`).

    Must run before Playwright starts, since its driver reads the variable once.
    """
    if os.environ.get(ENV_PATH):
        return
    from noveldb.core import paths

    folder = paths.data_dir() / "browsers"
    folder.mkdir(parents=True, exist_ok=True)
    os.environ[ENV_PATH] = str(folder)


def prepare() -> None:
    """Point a frozen build at its data folder's `browsers/` (no-op from source)."""
    if getattr(sys, "frozen", False):
        use_data_folder()


def _driver() -> tuple:
    from playwright._impl._driver import compute_driver_executable, get_driver_env

    node, cli = compute_driver_executable()
    return node, cli, get_driver_env()


def expected_revision() -> str:
    """The Chromium revision this Playwright release drives (from its browsers.json)."""
    try:
        import playwright

        table = Path(playwright.__file__).resolve().parent / "driver" / "package" / "browsers.json"
        for entry in json.loads(table.read_text(encoding="utf-8"))["browsers"]:
            if entry.get("name") == "chromium":
                return str(entry.get("revision") or "")
    except Exception:
        pass
    return ""


def chromium_installed() -> bool:
    revision = expected_revision()
    folder = browsers_dir()
    if not revision:
        return any(folder.glob("chromium-*/INSTALLATION_COMPLETE")) if folder.is_dir() else False
    return (folder / f"chromium-{revision}" / "INSTALLATION_COMPLETE").is_file()


def _remove_old(folder: Path) -> None:
    revision = expected_revision()
    if not revision or not folder.is_dir():
        return
    for entry in folder.iterdir():
        stale = entry.name.startswith(("chromium-", "chromium_headless_shell-")) and \
            entry.name not in (f"chromium-{revision}",)
        if entry.is_dir() and stale:
            shutil.rmtree(entry, ignore_errors=True)


def install_chromium(log=None, force: bool = False) -> Path:
    """Download Playwright's Chromium once (no headless shell). Returns the browsers folder."""
    say = log or (lambda _text: None)
    with _lock:
        folder = browsers_dir()
        if chromium_installed() and not force:
            return folder
        folder.mkdir(parents=True, exist_ok=True)
        say("No Chrome or Edge found: downloading Chromium for the hidden browser "
            "(about 170 MB, first time only)...")
        node, cli, env = _driver()
        env[ENV_PATH] = str(folder)
        kwargs = {}
        if sys.platform == "win32":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        process = subprocess.Popen([node, cli, "install", "--no-shell", "chromium"], env=env,
                                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                   text=True, encoding="utf-8", errors="replace", **kwargs)
        last = ""
        lines = []
        for raw in process.stdout:
            line = re.sub(r"\x1b\[[0-9;]*m", "", raw).strip()
            lines.append(line)
            # Progress lines repeat often; pass on every 10 % step and the other messages.
            match = re.search(r"(\d+)%", line)
            step = f"{int(match.group(1)) // 10 * 10}%" if match else line
            if line and step != last:
                say(f"[Browser] {line}" if not match else f"[Browser] ... {step}")
                last = step
        code = process.wait()
        if code != 0 or not chromium_installed():
            tail = "\n".join(lines[-8:])
            raise RuntimeError(f"Chromium could not be downloaded (code {code}).\n{tail}".strip())
        _remove_old(folder)
        say(f"Chromium saved to {folder}")
        return folder


# -- what Playwright launches -------------------------------------------------------------------

def _webengine_only() -> bool:
    """No Playwright: the hidden browser is QtWebEngine, which takes no browser program."""
    from noveldb import features

    return not features.has_playwright()


def launch_options(log=None, allow_download: bool = True) -> dict:
    """Keyword arguments for `chromium.launch(...)` / `launch_persistent_context(...)`."""
    if _webengine_only():
        return {}
    name, path = installed_browser()
    if path:
        return {"executable_path": path}
    if chromium_installed() or (allow_download and install_chromium(log)):
        return {"channel": "chromium"}
    raise RuntimeError("No Chrome or Edge was found, and Chromium is not downloaded yet.")


def installed_options() -> dict:
    """Options for the custom program, Chrome or Edge; raises when none is installed."""
    if _webengine_only():
        return {}
    _name, path = installed_browser()
    if not path:
        raise RuntimeError("No installed Chrome or Edge was found.")
    return {"executable_path": path}


def downloaded_options(log=None) -> dict:
    """Options for Playwright's own Chromium, downloading it first if needed (fallback launches)."""
    if _webengine_only():
        return {}
    install_chromium(log)
    return {"channel": "chromium"}


def downloaded_version() -> str:
    """The version of the Chromium this Playwright release downloads (e.g. "148.0.7778.96")."""
    try:
        import playwright

        table = Path(playwright.__file__).resolve().parent / "driver" / "package" / "browsers.json"
        for entry in json.loads(table.read_text(encoding="utf-8"))["browsers"]:
            if entry.get("name") == "chromium":
                return str(entry.get("browserVersion") or "")
    except Exception:
        pass
    return ""


def _major(version: str) -> int:
    match = re.match(r"\s*(\d+)", version or "")
    return int(match.group(1)) if match else 0


def profile_last_version(folder) -> str:
    """The browser version that last opened a profile folder ("" for a new folder)."""
    try:
        return (Path(folder) / "Last Version").read_text(encoding="utf-8", errors="ignore").strip()
    except OSError:
        return ""


def profile_dir(base, options: dict) -> str:
    """The profile folder a launch with `options` may open, so no profile is ever damaged.

    The base folder belongs to the installed Chrome/Edge, which the app's other flows already open
    it with. Two launches get a folder of their own next to it instead (`<base>-chromium`,
    `<base>-custom`): a program set in Settings, and the downloaded Chromium when a newer browser
    already wrote to the base folder (an older Chromium can damage a newer profile, and on Windows
    cannot read Chrome's newer cookie encryption). The base folder is never changed for them; their
    sign-ins come from the app's saved login backup, which every launch restores.
    """
    base = str(base)
    sibling = None
    if options.get("channel") == "chromium":
        last, mine = _major(profile_last_version(base)), _major(downloaded_version())
        if last and mine and last > mine:
            sibling = base.rstrip("\\/") + "-chromium"
    elif options.get("executable_path") and _custom_path and \
            os.path.normcase(os.path.abspath(options["executable_path"])) == \
            os.path.normcase(os.path.abspath(_custom_path)):
        sibling = base.rstrip("\\/") + "-custom"
    if sibling is None:
        return base
    os.makedirs(sibling, exist_ok=True)
    return sibling


def describe() -> str:
    """One line for Settings: which browser the hidden browser uses."""
    name, path = installed_browser()
    if name == "custom":
        return f"Using the browser program set above: {path}"
    if path:
        return f"Using installed {name}: {path}"
    if chromium_installed():
        return f"Using downloaded Chromium in {browsers_dir()}"
    return "No Chrome or Edge found. Chromium downloads the first time a source needs the browser."


def describe_launch_error(error) -> str:
    """The launch error, plus what to do about missing Linux libraries."""
    text = str(error)
    if sys.platform.startswith("linux") and "missing dependencies" in text.lower():
        packages = sorted({re.sub(r"\.so[\d.]*$", "", name) for name in re.findall(r"\b(lib[\w.+-]+)", text)})
        hint = ("Chromium needs some system libraries that are not installed. Install Google Chrome, "
                "or install the libraries with your package manager")
        if packages:
            hint += ", for example:\n    sudo apt install " + " ".join(packages[:20])
        return f"{hint}\n\n{text}"
    return text
