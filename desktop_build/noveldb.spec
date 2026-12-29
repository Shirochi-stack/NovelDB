# -*- mode: python ; coding: utf-8 -*-
# One spec for every desktop build. scripts/build_desktop.py sets:
#   NOVELDB_VARIANT       full | lite | turbolite
#   NOVELDB_MODE          onefile (Windows exe) | onedir (zip folder, macOS .app, Linux AppImage)
#   NOVELDB_PW_BROWSERS   isolated Playwright browser folder (Full only; exactly one revision)
#   NOVELDB_TARGET_ARCH   macOS only: arm64 | x86_64

import glob
import os
import subprocess
import sys

ROOT = os.path.abspath(os.path.join(SPECPATH, os.pardir))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import app_version
from desktop_build.variants import OPENCV_UNUSED, VARIANTS, WEBENGINE_DROP, WEBENGINE_LOCALES, qt_unused

VARIANT = VARIANTS[os.environ.get("NOVELDB_VARIANT", "full")]
MODE = os.environ.get("NOVELDB_MODE", "onefile" if sys.platform == "win32" else "onedir")
NAME = app_version.app_name(VARIANT.name)
IS_WIN, IS_MAC = sys.platform == "win32", sys.platform == "darwin"
IS_LINUX = not IS_WIN and not IS_MAC


def here(*parts):
    return os.path.join(ROOT, *parts)


# -- data files -------------------------------------------------------------------------------
datas = [(here("icon.ico"), "."), (here("dpi_setup.py"), "."), (here("assets", "app-icon.png"), "assets"),
         (here("assets", "cart-icon.png"), "assets"), (here("assets", "download-icon.png"), "assets"),
         (here("assets", "halgakos-cover.png"), "assets"), (here("assets", "mining-icon.png"), "assets")]
for name in ("manifest.json", "popup.html", "popup.js"):
    datas.append((here("browser-selection", name), "browser-selection"))
if VARIANT.webengine:  # the Catalog page's bridge script (shared with the mobile apps), the generic search page
    datas.append((here("noveldb", "qt", "catalog", "catalog-bridge.js"), os.path.join("noveldb", "qt", "catalog")))
    for name in ("index.html", "generic.js", "top-start.js", "instant-boot.js", "instant.js", "halgakos-loading.webp", "icon-cart.webp", "icon-mining.webp"):
        datas.append((here("noveldb", "qt", "catalog", "generic", name), os.path.join("noveldb", "qt", "catalog", "generic")))
datas.append((here("noveldb", "core", "catalog", "generic_sites.json"), os.path.join("noveldb", "core", "catalog")))
datas.append((here("noveldb", "core", "catalog", "search_profile.json"), os.path.join("noveldb", "core", "catalog")))
for name in ("gm_stubs.js", "bridge.js", "rules-lib.js"):
    datas.append((here(name), "."))
datas.append((here("noveldb", "core", "engines", "comix-reader.js"), os.path.join("noveldb", "core", "engines")))
datas.append((here("noveldb", "core", "engines", "userscript-host.js"), os.path.join("noveldb", "core", "engines")))
for name in ("webtoepub-lib.js", "manifest.json", "LICENSE.md"):  # the WebToEpub engine
    datas.append((here("webtoepub", name), "webtoepub"))
for folder, names in (("lnreader", ("lnreader-lib.js", "manifest.json", "LICENSE.md")),  # the other rule sets
                      ("lncrawl", ("lncrawl-sources.zip", "manifest.json", "LICENSE")),
                      ("haruneko", ("haruneko-lib.js", "manifest.json", "LICENSE")),
                      ("fanficfare", ("fanficfare.zip", "manifest.json", "LICENSE")),
                      ("gallerydl", ("gallerydl.zip", "manifest.json", "LICENSE"))):
    for name in names:
        datas.append((here(folder, name), folder))


def _lncrawl_imports():
    """Modules lightnovel-crawler's sources import (they load from a zip the analysis cannot see)."""
    import ast
    import zipfile

    found = set()
    with zipfile.ZipFile(here("lncrawl", "lncrawl-sources.zip")) as archive:
        for name in archive.namelist():
            if not name.endswith(".py"):
                continue
            try:
                tree = ast.parse(archive.read(name))
            except SyntaxError:
                continue
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    found.update(alias.name for alias in node.names)
                elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
                    found.add(node.module)
    own = ("lncrawl", "scraper", "sources")
    return sorted(m for m in found if m.split(".")[0] not in own)


from PyInstaller.utils.hooks import collect_data_files, collect_submodules  # noqa: E402

datas += collect_data_files("fanficfare")  # defaults.ini and the adapters' data
if VARIANT.playwright:
    # rapidocr's config only: its Chinese models download on first use (noveldb/core/ocr_models.py).
    datas += collect_data_files("rapidocr_onnxruntime", excludes=["**/*.onnx"])
    for name in ("manifest.json", "background.js", "content.js"):
        datas.append((here("noveldb", "core", "external", "bkr_extension", name),
                      os.path.join("noveldb", "core", "external", "bkr_extension")))
    for name in ("reader_symbols.onnx", "reader_symbols.npz", "reader_symbols.LICENSE"):
        datas.append((here("assets", name), "assets"))
    for name in ("ko_rec.onnx", "ko_dict.txt", "NOTICE.md"):
        datas.append((here("assets", "ocr", name), os.path.join("assets", "ocr")))
# gallery-dl loads its extractors by name: all of them (and the standard modules they use) go in.
ENGINE_HIDDEN = collect_submodules("fanficfare") + collect_submodules("gallery_dl") + _lncrawl_imports() + ["lxml", "lxml.etree", "lxml.html"]
datas += [
    (here("data", "fonts"), os.path.join("data", "fonts")),
    (here("data", "zh_char_frequency.txt"), "data"),
    (here("data", "qdn_verified_maps.json"), "data"),
    (here("data", "qdn_outline_table.json"), "data"),
]
if IS_WIN:  # floo VIP image reader renders reference glyphs with Windows GDI+
    datas.append((here("data", "floo_glyph_atlas.ps1"), "data"))
icns = here("icon.icns")
if IS_MAC and os.path.exists(icns):
    datas.append((icns, "."))

# -- native libraries for WeasyPrint (PDF) ----------------------------------------------------
binaries = []
if IS_WIN:
    gtk = os.environ.get("GTK_FOLDER", "")
    for candidate in (os.path.join(gtk, "bin") if gtk else "", r"C:\msys64\ucrt64\bin", r"C:\msys64\mingw64\bin"):
        # The first folder holding a coherent Pango set (as downloader_core looks it up at runtime).
        if candidate and all(os.path.isfile(os.path.join(candidate, dll))
                             for dll in ("libpango-1.0-0.dll", "libharfbuzz-0.dll", "libgobject-2.0-0.dll")):
            # Only what WeasyPrint loads and the DLLs those need (about 15 MB, not the whole folder).
            from PyInstaller.depend import bindepend

            found, todo = {}, ["libgobject-2.0-0.dll", "libpango-1.0-0.dll", "libpangoft2-1.0-0.dll",
                               "libharfbuzz-0.dll", "libharfbuzz-subset-0.dll", "libfontconfig-1.dll"]
            while todo:
                name = todo.pop()
                path = os.path.join(candidate, name)
                if name.lower() in found or not os.path.isfile(path):
                    continue  # already taken, or a Windows system DLL
                found[name.lower()] = path
                todo.extend(os.path.basename(dep[0]) for dep in bindepend.get_imports(path))
            binaries += [(path, ".") for path in found.values()]
            break
    else:
        raise SystemExit("No Pango DLLs found for PDF output: install MSYS2 pango or set GTK_FOLDER.")
elif IS_MAC:
    try:
        prefix = subprocess.check_output(["brew", "--prefix"], text=True).strip()
    except Exception:
        prefix = "/opt/homebrew" if os.path.exists("/opt/homebrew") else "/usr/local"
    for pattern in ("libpango*", "libcairo*", "libgobject*", "libglib*", "libgio*", "libgmodule*",
                    "libgdk_pixbuf*", "libffi*", "libharfbuzz*", "libfontconfig*", "libfreetype*",
                    "libpng*", "libintl*", "librsvg*", "libxml2*", "libfribidi*", "libpixman*",
                    "libgraphite2*", "libpcre2*", "libjpeg*", "libtiff*", "libzstd*", "liblzma*"):
        for lib in glob.glob(os.path.join(prefix, "lib", pattern + ".dylib")):
            if os.path.isfile(lib) and not os.path.islink(lib):
                binaries.append((lib, "."))
else:
    # Pango and friends are loaded by name with dlopen, so PyInstaller cannot see them. GL, NSS
    # and libstdc++ stay with the system.
    wanted = ("libpango-1.0.so.0", "libpangoft2-1.0.so.0", "libharfbuzz.so.0", "libharfbuzz-subset.so.0",
              "libfontconfig.so.1", "libfribidi.so.0", "libthai.so.0", "libdatrie.so.1", "libgraphite2.so.3",
              "libxcb-cursor.so.0")
    for directory in ("/usr/lib/x86_64-linux-gnu", "/usr/lib/aarch64-linux-gnu", "/usr/lib64", "/usr/lib"):
        for name in wanted:
            path = os.path.join(directory, name)
            if os.path.exists(path) and not any(os.path.basename(b[0]) == name for b in binaries):
                binaries.append((os.path.realpath(path), "."))
    # Qt WebEngine links libwayland-server, which newer systems (Ubuntu 24.04) may lack; without it
    # the Catalog's web view does not load. The loader asks for the soname, so the copy carries it
    # (the real file is libwayland-server.so.0.<version>).
    import shutil
    import tempfile
    sonames = os.path.join(globals().get("workpath") or tempfile.mkdtemp(), "sonames")
    os.makedirs(sonames, exist_ok=True)
    for directory in ("/usr/lib/x86_64-linux-gnu", "/usr/lib/aarch64-linux-gnu", "/usr/lib64", "/usr/lib"):
        path = os.path.join(directory, "libwayland-server.so.0")
        if os.path.exists(path):
            shutil.copy2(os.path.realpath(path), os.path.join(sonames, "libwayland-server.so.0"))
            binaries.append((os.path.join(sonames, "libwayland-server.so.0"), "."))
            break

# -- Playwright driver and Chromium (Full) ------------------------------------------------------
browser_datas = []
if VARIANT.playwright:
    import playwright

    pw_dir = os.path.dirname(playwright.__file__)
    for root, _dirs, files in os.walk(os.path.join(pw_dir, "driver")):
        for name in files:
            browser_datas.append((os.path.join(root, name), os.path.join("playwright", os.path.relpath(root, pw_dir))))
    # Chromium itself is not bundled: the app uses installed Chrome/Edge, or Playwright's
    # Chromium downloaded once into its data folder (noveldb/core/browser_install.py). A
    # NOVELDB_PW_BROWSERS folder, when set, is still bundled (local experiments).
    browsers = os.environ.get("NOVELDB_PW_BROWSERS", "")
    revisions = [entry for entry in os.listdir(browsers) if entry.startswith("chromium-")] \
        if browsers and os.path.isdir(browsers) else []
    for entry in revisions:
        for root, _dirs, files in os.walk(os.path.join(browsers, entry)):
            for name in files:
                browser_datas.append((os.path.join(root, name), os.path.join("ms-playwright", os.path.relpath(root, browsers))))

a = Analysis(
    [here("noveldb_app.py")],
    pathex=[ROOT],
    binaries=binaries,
    datas=datas,
    hiddenimports=list(VARIANT.all_hidden) + ENGINE_HIDDEN + ["_build_info",
                   "fontTools.ttLib.woff2", "brotli"],  # Qdn outline table
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[here("desktop_build", "pyi_rth_noveldb.py")],
    # cloudscraper: FanFicFare imports it for a setting NovelDB keeps off (it gets a stand-in instead).
    excludes=list(VARIANT.all_excludes) + ["cloudscraper"],
    noarchive=False,
)

# Libraries the system's graphics driver shares with the app, so they must be the system's own.
# The Ubuntu 22.04 copies PyInstaller picked up broke newer Mesa (Ubuntu 24.04): its GLX driver
# could not load next to the old libstdc++, and Qt aborted ("Could not initialize GLX") when the
# Catalog opened. Every supported system (Ubuntu 22.04 or later) has the same or newer ones.
LINUX_SYSTEM_LIBS = {"libstdc++.so.6", "libgcc_s.so.1", "libgbm.so.1"}


# Drop QtWebEngine debugging resources and locales nobody reads.
def _keep(entry):
    dest = entry[0].replace("\\", "/")
    if IS_LINUX and os.path.basename(dest) in LINUX_SYSTEM_LIBS:
        return False
    if any(token in dest for token in WEBENGINE_DROP):
        return False
    if "pyside6/" in dest.lower() and qt_unused(dest):  # 3D, Charts, Quick Controls, ...
        return False
    if os.path.basename(dest).lower().startswith(OPENCV_UNUSED):
        return False
    if "qtwebengine_locales/" in dest:
        return os.path.splitext(os.path.basename(dest))[0] in WEBENGINE_LOCALES
    if "/qml/" in dest.lower():  # QML modules: the widgets-based web view never loads them
        return False
    if "pyside6/translations/" in dest.lower():  # Qt's own strings: keep the app's languages
        stem = os.path.splitext(os.path.basename(dest))[0].lower()
        return stem.endswith(("_en", "_ko", "_ja", "_zh_cn", "_zh_tw"))
    return True


if not VARIANT.webengine:
    # Without QtWebEngine nothing needs Qt Quick/QML (pulled in by the virtual keyboard plugin) or
    # the software OpenGL fallback.
    _webengine_only = ("qt6quick", "qt6qml", "qt6virtualkeyboard", "qtvirtualkeyboard", "opengl32sw",
                       "qt6webengine", "qtwebengine", "qt6pdf", "qt6opengl", "qt6positioning", "qt6webchannel")
    _base_keep = _keep

    def _keep(entry):
        name = os.path.basename(entry[0]).lower()
        return _base_keep(entry) and not name.startswith(_webengine_only) and "/qml/" not in entry[0].replace("\\", "/").lower()


a.datas = [entry for entry in a.datas if _keep(entry)]
a.binaries = [entry for entry in a.binaries if _keep(entry)]
# The Playwright hook may list the driver's node binary as a binary; copy it untouched instead.
_driver = [entry for entry in a.binaries if "playwright/driver" in entry[0].replace("\\", "/")]
a.binaries = [entry for entry in a.binaries if entry not in _driver]
a.datas += [(dest, src, "DATA") for dest, src, _kind in _driver]
# Browser files are copied as they are: install_name_tool and codesign choke on Chromium.
a.datas += [(os.path.join(dest_dir, os.path.basename(src)), src, "DATA") for src, dest_dir in browser_datas]

pyz = PYZ(a.pure, a.zipped_data)
common = dict(
    name=NAME,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=os.environ.get("NOVELDB_TARGET_ARCH") or None,
    codesign_identity=None,
    entitlements_file=None,
    icon=here("icon.ico") if IS_WIN else (icns if IS_MAC and os.path.exists(icns) else None),
)

if MODE == "onefile":
    exe = EXE(pyz, a.scripts, a.binaries, a.zipfiles, a.datas, [], runtime_tmpdir=None, **common)
else:
    exe = EXE(pyz, a.scripts, [], exclude_binaries=True, **common)
    coll = COLLECT(exe, a.binaries, a.zipfiles, a.datas, strip=False, upx=False, name=NAME)
    if IS_MAC:
        app = BUNDLE(
            coll,
            name=f"{NAME}.app",
            icon=icns if os.path.exists(icns) else None,
            bundle_identifier=app_version.bundle_id(VARIANT.name),
            version=app_version.BUNDLE_VERSION,
            info_plist={
                "CFBundleName": app_version.display_name(VARIANT.name),
                "CFBundleDisplayName": app_version.display_name(VARIANT.name),
                "CFBundleShortVersionString": app_version.BUNDLE_VERSION,
                "CFBundleVersion": app_version.BUNDLE_VERSION,
                "NSHighResolutionCapable": True,
                "NSRequiresAquaSystemAppearance": False,
                "LSMinimumSystemVersion": "13.0",  # PySide6 6.11 wheels need macOS 13
            },
        )
