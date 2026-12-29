"""The merged settings model: one shared set for every source plus optional per-source overrides.

Field for field this mirrors the mobile apps' `AppSettings` (android `Settings.kt`, iOS
`AppSettings`), so a config moves between desktop and mobile. Defaults are the desktop's own
(4 threads and 0.5 s for external sources; npia keeps 1 thread through its override), and the
desktop-only groups (output folder, appearance, catalog, queue, credentials) sit alongside.
"""

from __future__ import annotations

from dataclasses import dataclass, field, fields, replace
from typing import Callable, Optional

OUTPUT_FORMATS = ("epub", "txt", "pdf", "cbz", "folder", "zip")
IMAGE_FORMATS = ("WEBP", "JPEG", "PNG", "AVIF")
# Widest a compressed chapter image may be, in pixels; 0 keeps the original width.
IMAGE_WIDTHS = (0, 1200, 1024, 840, 620)
NAMING_MODES = ("title", "id")
THEMES = ("system", "light", "dark", "amoled")
ACCENTS = ("halgakos_rose", "desktop_blue", "library_violet", "gold")
NPIA_ENGINES = ("native", "browser")

# Site engines, tried in the user's order until one returns chapters: the app's own scrapers, the
# rule sets of other projects (novel-downloader, WebToEpub, LNReader, lightnovel-crawler, FanFicFare,
# HaruNeko), then the generic fallback that reads any site's chapter list and text.
ENGINE_NATIVE = "native"
ENGINE_ND = "novel_downloader"
ENGINE_W2E = "webtoepub"
ENGINE_LNR = "lnreader"
ENGINE_LNC = "lncrawl"
ENGINE_FFF = "fanficfare"
ENGINE_HN = "haruneko"
ENGINE_MANGAPEAK = "mangapeak"
ENGINE_TAKO = "tako"
ENGINE_GDL = "gallerydl"
ENGINE_GENERIC = "generic"
# lightnovel-crawler before LNReader: its sources are the more reliable of the two.
SITE_ENGINES = (ENGINE_NATIVE, ENGINE_ND, ENGINE_W2E, ENGINE_LNC, ENGINE_LNR, ENGINE_FFF, ENGINE_MANGAPEAK, ENGINE_TAKO, ENGINE_HN,
                ENGINE_GDL, ENGINE_GENERIC)
ENGINE_LABELS = {
    ENGINE_NATIVE: "Built-in scrapers",
    ENGINE_ND: "novel-downloader rules",
    ENGINE_W2E: "WebToEpub parsers",
    ENGINE_LNR: "LNReader plugins",
    ENGINE_LNC: "lightnovel-crawler sources",
    ENGINE_FFF: "FanFicFare adapters",
    ENGINE_HN: "HaruNeko websites",
    ENGINE_MANGAPEAK: "Article Image Queue readers",
    ENGINE_TAKO: "Tako readers",
    ENGINE_GDL: "gallery-dl extractors",
    ENGINE_GENERIC: "Generic fallback",
}


def _custom_engines() -> tuple[str, ...]:
    """The custom engines added (``custom:<id>``; noveldb.core.engines.custom_engines)."""
    try:
        from noveldb.core.engines import custom_engines
        return custom_engines.names()
    except Exception:
        return ()


def _reads_everything(name: str) -> bool:
    try:
        from noveldb.core.engines import custom_engines
        return custom_engines.reads_everything(name)
    except Exception:
        return False


def engine_order(order, disabled=()) -> tuple[str, ...]:
    """Known engines in the given order (missing ones appended; a custom engine not placed yet goes just
    before the generic fallback, and a userscript that matches every site after it: it would read every
    link before the fallback otherwise), minus the switched-off ones."""
    custom = _custom_engines()
    known = set(SITE_ENGINES) | set(custom)
    seen = []
    for name in list(order or ()) + list(SITE_ENGINES):
        if name in known and name not in seen:
            seen.append(name)
    for engine in (ENGINE_MANGAPEAK, ENGINE_TAKO):
        if engine not in (order or ()):
            seen.remove(engine)
            seen.insert(seen.index(ENGINE_HN), engine)
    for name in custom:
        if name not in seen:
            seen.insert(seen.index(ENGINE_GENERIC) if ENGINE_GENERIC in seen and not _reads_everything(name) else len(seen), name)
    return tuple(name for name in seen if name not in set(disabled or ()))


def engine_label(name: str) -> str:
    """An engine's name in lists and logs (a custom engine's own label)."""
    if name in ENGINE_LABELS:
        return ENGINE_LABELS[name]
    try:
        from noveldb.core.engines import custom_engines
        return custom_engines.label(name)
    except Exception:
        return name

NOVELDB_CATALOG_URL = "https://shirochi-stack.github.io/NovelDB/"
# The desktop Catalog's generic search page (noveldb/qt/catalog/generic), shown instead of a site.
GENERIC_CATALOG_URL = "noveldb://generic/"
# The Catalog a new install starts on: Generic search (TurboLite, without a web view, opens NovelDB).
DEFAULT_CATALOG_URL = GENERIC_CATALOG_URL

# Source whose run settings live in its override by default (mobile `editRunSettings`).
NPIA = "npia"


def clamp_interval_range(low: float, high: float) -> tuple[float, float]:
    """`_normalize_interval_range`: each end clamped to 0..300 s, swapped when max < min."""
    low = min(max(float(low), 0.0), 300.0)
    high = min(max(float(high), 0.0), 300.0)
    return (high, low) if high < low else (low, high)


@dataclass(frozen=True)
class SharedSettings:
    """Settings both desktop downloaders had, under one name."""

    threads: int = 4
    interval_min: float = 3.0
    interval_max: float = 7.0
    max_retries: int = 5
    # Minimum waits in whole seconds (10-600): for a server's answer, and for a page to load or
    # show its content. A source with a longer fixed wait of its own keeps it (noveldb.core.net_timeouts).
    request_timeout: int = 60
    page_load_timeout: int = 60
    formats: tuple[str, ...] = ("epub",)
    range_from: Optional[int] = None
    range_to: Optional[int] = None
    use_cache: bool = True
    cache_images: bool = False
    number_chapters: bool = False
    separate_txt: bool = False
    skip_paid: bool = False
    image_workers: int = 8
    generate_on_stop: bool = False
    chapter_timing: bool = True
    naming_mode: str = "title"
    append_range: bool = False
    # Auto purchase: paid chapters inside this range are unlocked with the account's free tickets
    # (a gift, a wait-for-free ticket) before they are downloaded. Never spends cash; no range, nothing bought.
    auto_purchase: bool = False
    purchase_from: Optional[int] = None
    purchase_to: Optional[int] = None
    # A comma list typed in a range field ("4,7", "1-3,9"), kept beside the range it spans
    # (range_from..range_to, purchase_from..purchase_to); "" for a plain range. See chapter_range.
    range_list: str = ""
    purchase_list: str = ""

    @property
    def interval_range(self) -> tuple[float, float]:
        return clamp_interval_range(self.interval_min, self.interval_max)


# Fields a source may override. `range_override` (desktop only) makes the override's range apply
# even when it is "off" (both ends None); mobile treats a None range as "use the shared one".
OVERRIDABLE = (
    "threads", "interval_min", "interval_max", "formats", "range_from", "range_to",
    "use_cache", "cache_images", "number_chapters", "separate_txt",
)


@dataclass(frozen=True)
class SharedOverrides:
    threads: Optional[int] = None
    interval_min: Optional[float] = None
    interval_max: Optional[float] = None
    formats: Optional[tuple[str, ...]] = None
    range_from: Optional[int] = None
    range_to: Optional[int] = None
    use_cache: Optional[bool] = None
    cache_images: Optional[bool] = None
    number_chapters: Optional[bool] = None
    separate_txt: Optional[bool] = None
    range_override: bool = False

    @property
    def is_empty(self) -> bool:
        return self == SharedOverrides()

    @property
    def has_range(self) -> bool:
        return self.range_override or self.range_from is not None or self.range_to is not None

    def overridden(self) -> list[str]:
        """Names of the fields this override replaces (range counts once, as "range")."""
        names = [name for name in OVERRIDABLE if not name.startswith("range_") and getattr(self, name) is not None]
        if self.has_range:
            names.append("range")
        return names

    def apply_to(self, base: SharedSettings) -> SharedSettings:
        changes = {
            name: getattr(self, name)
            for name in OVERRIDABLE
            if not name.startswith("range_") and getattr(self, name) is not None
        }
        if self.range_override:
            changes.update(range_from=self.range_from, range_to=self.range_to)
        else:
            if self.range_from is not None:
                changes["range_from"] = self.range_from
            if self.range_to is not None:
                changes["range_to"] = self.range_to
        return replace(base, **changes)


@dataclass(frozen=True)
class ImageSettings:
    webtoon_export: bool = False
    stitch_images: bool = True
    stitch_height: int = 16_000  # 0 means one unlimited strip per chapter.
    stitch_chapter_folders: bool = False
    compress: bool = True
    quality: int = 50
    format: str = "WEBP"
    max_width: int = 0  # One of IMAGE_WIDTHS; wider chapter images are scaled down when compressed.
    convert_gifs: bool = False
    static_only: bool = False
    recompress_target_enable: bool = False
    recompress_target_mb: float = 20.0
    compress_cover: bool = False
    cover_quality: int = 90
    cover_format: str = "JPEG"
    compression_workers: int = 1
    skip_chapter_images: bool = False
    skip_images_all_sites: bool = False
    save_image_urls_only: bool = False


@dataclass(frozen=True)
class TextSettings:
    strip_leading_spaces: bool = False
    remove_newlines: bool = False
    blank_paragraph_lines: bool = False
    save_html: bool = False
    pdf_toc: bool = False
    pdf_page_numbers: bool = False
    pdf_counter_layout: bool = False


@dataclass(frozen=True)
class NpiaSettings:
    auto_login: bool = True
    include_notices: bool = True
    use_browser_fallback: bool = False
    engine: str = "native"
    mapping_path: str = ""
    tag_age_filter: str = ""
    tag_selected_tags: tuple[str, ...] = ()
    tag_custom_tags: str = ""
    tag_scrape_all: bool = False
    tag_query_groups: tuple[tuple[str, ...], ...] = ()
    scrape_max_queries: int = 165


@dataclass(frozen=True)
class KpageSettings:
    skip_last_page: bool = False
    keep_filler: bool = False
    dedupe_images: bool = True
    dedupe_leading_images: int = 2
    # Novels served as page images: read their text pages with OCR (kpage_ocr.py). The model is
    # one of kpage_ocr.MODELS; a Hugging Face id in ocr_custom_model is used instead when set.
    ocr_pages: bool = False
    ocr_model: str = "qota"
    ocr_custom_model: str = ""
    # Remove the title card each OCR chapter opens with ("<novel> 002화"); its title takes its place.
    ocr_title_card: bool = True


@dataclass(frozen=True)
class SourceOptions:
    kpage: KpageSettings = field(default_factory=KpageSettings)
    ntk_npia_cover: bool = False
    nweb_store_cover: bool = False
    kobo_horizontal_layout: bool = True
    # twkan.com serves Traditional Chinese; "simplified" converts its downloads (chinese_script.py).
    twkan_script: str = "traditional"
    regular_browser: bool = False
    signed_in_browser: bool = False
    # Full build: the program the hidden browser runs ("" = installed Chrome, then Edge, then the
    # one-time Chromium download; noveldb/core/browser_install.py).
    browser_path: str = ""
    # Enter Browser profiles: how many there are, and the one in use. Each has its own sign-in
    # sessions; downloads use the selected one.
    browser_profiles: int = 1
    browser_profile: int = 1
    # Auto purchase normally gives each locked chapter to the next profile in turn; on, it only
    # ever uses the selected profile.
    disable_profile_rotation: bool = False
    # Webtoons "Emulator Download": drive a rooted Android emulator running the WEBTOON app to fetch
    # paid/fast-pass episodes. Off by default -- experimental, not properly tested, and high ban risk
    # (WEBTOON appears to auto-ban accounts used on a rooted emulator). `..._warned` records that the
    # one-time risk warning has been acknowledged, so it is shown only once.
    webtoons_emulator_download: bool = False
    webtoons_emulator_warned: bool = False


@dataclass(frozen=True)
class OutputSettings:
    """Where files go. `ask_each_time` is the inverse of the old "Quick Download" switch; off by default,
    so downloads go straight to the Library (`output_dir`, or paths.default_output_dir)."""

    ask_each_time: bool = False
    output_dir: str = ""
    shutdown_after_success: bool = False


@dataclass(frozen=True)
class UiSettings:
    theme: str = "system"
    accent: str = "halgakos_rose"
    auto_dpi_scale: bool = True
    gui_scale_factor: float = 1.0
    window_geometry: str = ""
    scale_with_window: bool = True  # grow text and controls when the window is bigger than 1700 x 960


@dataclass(frozen=True)
class CatalogSettings:
    url: str = DEFAULT_CATALOG_URL
    cart_links: bool = True
    zoom: float = 1.0  # desktop: the Catalog page's zoom (0.25-3.0, in browser steps)
    offline_cache_mb: int = 300  # Generic search's offline cache of book details and covers (0: off)
    fill_width: bool = True  # desktop: widen sites that keep their page in a narrow column


@dataclass(frozen=True)
class EngineSettings:
    """Which site engines run, in what order, and which rule engines update themselves (on by default)."""

    order: tuple[str, ...] = SITE_ENGINES
    disabled: tuple[str, ...] = ()
    # Dynamic priority: a link only tries the engines that list its site (noveldb.core.engines.site_index),
    # in the order above, then the generic fallback; off, every engine is tried in turn.
    dynamic_priority: bool = True
    nd_auto_update: bool = True
    webtoepub_auto_update: bool = True
    lnreader_auto_update: bool = True
    lncrawl_auto_update: bool = True
    haruneko_auto_update: bool = True
    fanficfare_auto_update: bool = True
    gallerydl_auto_update: bool = True

    def auto_update(self, engine: str) -> bool:
        return {ENGINE_ND: self.nd_auto_update, ENGINE_W2E: self.webtoepub_auto_update,
                ENGINE_LNR: self.lnreader_auto_update, ENGINE_LNC: self.lncrawl_auto_update,
                ENGINE_HN: self.haruneko_auto_update, ENGINE_FFF: self.fanficfare_auto_update,
                ENGINE_GDL: self.gallerydl_auto_update}.get(engine, False)

    def enabled(self) -> tuple[str, ...]:
        return engine_order(self.order, self.disabled)

    def full_order(self) -> tuple[str, ...]:
        return engine_order(self.order)


@dataclass(frozen=True)
class UpdateSettings:
    """Updates of the app itself (noveldb.core.app_update)."""

    check_automatically: bool = True


@dataclass(frozen=True)
class QueueSettings:
    max_concurrent_jobs: int = 1


# Largest ZIP an upload may bundle several files into, in MB (1 MB = 1,048,576 bytes).
UPLOAD_ZIP_MB_DEFAULT = 1024
UPLOAD_ZIP_MB_MIN = 50
UPLOAD_ZIP_MB_MAX = 4096


@dataclass(frozen=True)
class UploadSettings:
    """Cloud uploads, same hosts and order semantics as the mobile apps."""

    auto_upload: bool = False
    google_drive_folder_id: str = ""
    hosts: tuple[str, ...] = ("tempsh", "gofile")
    copy_link: bool = True
    # Two or more files go up as a few ZIPs of at most `zip_max_mb`, one link each.
    zip_bundle: bool = True
    zip_max_mb: int = UPLOAD_ZIP_MB_DEFAULT
    # Asked once, the first time the user creates a share link.
    agreement_accepted: bool = False


@dataclass(frozen=True)
class Secrets:
    """Credentials. Desktop keeps them in config.json as before; settings exports leave them out."""

    email: str = ""
    password: str = ""
    loginkey: str = ""
    sfc_cookie: str = ""
    sfc_user: str = ""
    sfc_pass: str = ""
    pixeldrain_key: str = ""
    gofile_token: str = ""
    catbox_userhash: str = ""
    google_drive_refresh_token: str = ""


@dataclass(frozen=True)
class LastInput:
    novel_id: str = ""
    ext_url: str = ""


@dataclass(frozen=True)
class AppSettings:
    shared: SharedSettings = field(default_factory=SharedSettings)
    # Keyed by source codename; empty until the user overrides something.
    overrides: dict = field(default_factory=dict)
    images: ImageSettings = field(default_factory=ImageSettings)
    text: TextSettings = field(default_factory=TextSettings)
    npia: NpiaSettings = field(default_factory=NpiaSettings)
    sources: SourceOptions = field(default_factory=SourceOptions)
    output: OutputSettings = field(default_factory=OutputSettings)
    ui: UiSettings = field(default_factory=UiSettings)
    catalog: CatalogSettings = field(default_factory=CatalogSettings)
    engines: EngineSettings = field(default_factory=EngineSettings)
    updates: UpdateSettings = field(default_factory=UpdateSettings)
    queue: QueueSettings = field(default_factory=QueueSettings)
    upload: UploadSettings = field(default_factory=UploadSettings)
    secrets: Secrets = field(default_factory=Secrets)
    last_input: LastInput = field(default_factory=LastInput)

    def override(self, source: Optional[str]) -> SharedOverrides:
        return self.overrides.get(source, SharedOverrides()) if source else SharedOverrides()

    def effective(self, source: Optional[str]) -> SharedSettings:
        """The run settings a download from `source` uses (None: the shared set)."""
        if not source or source not in self.overrides:
            return self.shared
        return self.overrides[source].apply_to(self.shared)

    def with_override(self, source: str, value: SharedOverrides) -> "AppSettings":
        overrides = dict(self.overrides)
        if value.is_empty:
            overrides.pop(source, None)
        else:
            overrides[source] = value
        return replace(self, overrides=overrides)

    def edit_run_settings(
        self, source: Optional[str], change: Callable[[SharedSettings], SharedSettings]
    ) -> "AppSettings":
        """Apply an edit made on the Download page, routed like the mobile `editRunSettings`.

        npia edits always go to its override (it keeps its own values, as the desktop main window
        did). For other sources an edit goes to the override only when that field is already
        overridden; otherwise it changes the shared set. Skip paid, image workers and generate on
        stop are always shared.
        """
        current = self.effective(source)
        nxt = change(current)
        if nxt == current:
            return self
        existing = self.override(source)

        def to_override(has: bool) -> bool:
            return source is not None and (source == NPIA or has)

        base = replace(
            self.shared,
            skip_paid=nxt.skip_paid,
            image_workers=nxt.image_workers,
            generate_on_stop=nxt.generate_on_stop,
            max_retries=nxt.max_retries,
            naming_mode=nxt.naming_mode,
            append_range=nxt.append_range,
            auto_purchase=nxt.auto_purchase,
            purchase_from=nxt.purchase_from,
            purchase_to=nxt.purchase_to,
            range_list=nxt.range_list,
            purchase_list=nxt.purchase_list,
        )
        o = existing
        for name in OVERRIDABLE:
            if name.startswith("range_"):
                continue
            if getattr(nxt, name) == getattr(current, name):
                continue
            if to_override(getattr(existing, name) is not None):
                o = replace(o, **{name: getattr(nxt, name)})
            else:
                base = replace(base, **{name: getattr(nxt, name)})
        if (nxt.range_from, nxt.range_to) != (current.range_from, current.range_to):
            if to_override(existing.has_range):
                o = replace(o, range_from=nxt.range_from, range_to=nxt.range_to, range_override=True)
            else:
                base = replace(base, range_from=nxt.range_from, range_to=nxt.range_to)
        result = replace(self, shared=base)
        return result.with_override(source, o) if source else result


def dataclass_to_dict(value) -> dict:
    """Plain dict of a settings dataclass (tuples become lists), for logging and tests."""
    out = {}
    for item in fields(value):
        v = getattr(value, item.name)
        if hasattr(v, "__dataclass_fields__"):
            v = dataclass_to_dict(v)
        elif isinstance(v, tuple):
            v = [list(x) if isinstance(x, tuple) else x for x in v]
        elif isinstance(v, dict):
            v = {k: dataclass_to_dict(x) if hasattr(x, "__dataclass_fields__") else x for k, x in v.items()}
        out[item.name] = v
    return out
