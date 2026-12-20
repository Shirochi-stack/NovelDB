"""OCR for kpage novels whose chapters are served as page images (prose typeset into pictures).

Some kpage web novels have no text file at all: the viewer gets only page images (`readType`
"Both", page-turning) with the prose drawn on them. With OCR on, such a chapter's text pages are
read into paragraphs; pages that are illustrations stay pictures, in their place. Webtoon
chapters (`readType` "Scroll") are never read.

Models are downloaded on first use into the app's data folder (`ocr-models/`), never bundled:

- Qota-OCR (default) and PP-OCRv5 Korean: line recognizers (ONNX) run with RapidOCR's
  recognizer. The page is cut into text lines by its ink rows, so no detector model is needed
  (the detectors split justified lines into words and drop words between wide spaces).
- PaddleOCR-VL 1.8: a 0.9B vision-language model (GGUF) run by a llama.cpp server that is
  downloaded alongside it (CPU build).
- A custom Hugging Face model id: a repository with a CTC line recognizer (ONNX plus its
  dictionary, or a `preprocessor_config.json` character list) or a GGUF model with its mmproj.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import platform
import re
import shutil
import socket
import subprocess
import tarfile
import tempfile
import threading
import time
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

HF_FILE = "https://huggingface.co/{repo}/resolve/{revision}/{path}"
HF_TREE = "https://huggingface.co/api/models/{repo}/revision/{revision}?blobs=true"

DEFAULT_MODEL = "qota"

# Key -> (label, kind, repo, files). The dropdown offers these three only.
MODELS = {
    "qota": ("Qota-OCR (Korean + CJK, about 27 MB)", "rec", "atonlee/Qota-OCR",
             {"model": "onnx/model.onnx", "characters": "preprocessor_config.json"}),
    "ppocrv5": ("PP-OCRv5 Korean (about 13 MB)", "rec", "monkt/paddleocr-onnx",
                {"model": "languages/korean/rec.onnx", "dict": "languages/korean/dict.txt"}),
    "paddleocr-vl": ("PaddleOCR-VL 1.8 (most capable, about 1.8 GB, slow without a GPU)", "vl",
                     "PaddlePaddle/PaddleOCR-VL-1.8-GGUF",
                     {"model": "PaddleOCR-VL-1.8-GGUF.gguf", "mmproj": "PaddleOCR-VL-1.8-GGUF-mmproj.gguf"}),
}

# llama.cpp CPU builds that run the GGUF models (pinned, checked against GitHub's digests).
LLAMA_BUILD = "b13526"
LLAMA_URL = "https://github.com/ggml-org/llama.cpp/releases/download/{build}/{name}"
LLAMA_ASSETS = {
    ("Windows", "x64"): ("llama-b13526-bin-win-cpu-x64.zip", 27726376,
                         "143ba3c139075cff930f65b2a8a042e4fdfbb1494df7d594e785d2d8a5477be2"),
    ("Darwin", "arm64"): ("llama-b13526-bin-macos-arm64.tar.gz", 17859127,
                          "4e5908c1dcbea76e7465485be630e2799a56dab5015f1fbed447546a7f7c40d5"),
    ("Linux", "x64"): ("llama-b13526-bin-ubuntu-x64.tar.gz", 24795142,
                       "517848f4ca9a4cee721bbfda48c410cc899716a2832d7dfb4edb7f57fdddde96"),
    ("Linux", "arm64"): ("llama-b13526-bin-ubuntu-arm64.tar.gz", 20202897,
                         "1c2bbfd50c50816ebc8e88f0639c0c8e45bf71399c29a9ffbb97a41476ef0bbb"),
}

_lock = threading.Lock()
_engines: dict = {}


class OcrUnavailable(RuntimeError):
    """The chosen model cannot run here (missing runtime, no build for this machine, bad id)."""


# -- page kinds ---------------------------------------------------------------------------------


def _rgb(image_bytes):
    from PIL import Image

    with Image.open(io.BytesIO(image_bytes)) as image:
        image.load()
        return np.asarray(image.convert("RGB"))


def _small(rgb, width=425):
    """`rgb` scaled to about `width` pixels across (nearest pixel: no new colours are made)."""
    step = max(1, rgb.shape[1] // width)
    return rgb[::step, ::step]


def _erode(mask, size):
    """Pixels whose whole `size` x `size` square is set: thin strokes vanish, filled areas stay."""
    if size <= 1:
        return mask
    rows = np.ones_like(mask)
    for dy in range(size):
        rows &= np.roll(mask, dy - size // 2, axis=0)
    out = np.ones_like(mask)
    for dx in range(size):
        out &= np.roll(rows, dx - size // 2, axis=1)
    return out


def _white(rgb):
    """Paper: bright and without a tint (a cream or grey page is a picture, not paper)."""
    rgb = rgb.astype(np.int16)
    return (rgb.min(axis=2) >= 215) & (rgb.max(axis=2) - rgb.min(axis=2) <= 24)


def is_text_page(rgb) -> bool:
    """True for a page of prose: dark or coloured lettering on a white background.

    Lettering is thin strokes, so text in another colour, underlines and strikethroughs still
    count. Anything with filled areas of colour or grey (an illustration, a comic panel, a
    tinted background) or a drawing taller than a line of text is a picture page.
    """
    small = _small(rgb)
    height, width = small.shape[:2]
    if height < 50 or width < 50:
        return False
    white = _white(small)
    if white.mean() < 0.70:
        return False
    ink = ~white
    if not ink.any():
        return False  # a blank page: nothing to read
    # Strokes of body text are about 1% of the page width at most: wider areas are paint.
    solid = _erode(ink, max(3, round(width / 60)))
    if solid.sum() > 0.004 * ink.size:
        return False
    # Text lies in rows of letters; a drawing is a tall block of ink.
    for top, bottom in _bands(ink.any(axis=1)):
        if bottom - top > 0.10 * height:
            return False
    return True


def _bands(rows):
    """(top, bottom) runs of True in `rows`."""
    out, start = [], None
    for y, on in enumerate(list(rows) + [False]):
        if on and start is None:
            start = y
        elif not on and start is not None:
            out.append((start, y))
            start = None
    return out


@dataclass
class Line:
    left: int
    top: int
    right: int
    bottom: int
    crop: np.ndarray = field(repr=False)
    text: str = ""
    score: float = 0.0


def cut_lines(rgb) -> list[Line]:
    """The page's lines of text, top to bottom, each cropped with a margin."""
    ink = ~_white(rgb)
    bands = _bands(ink.any(axis=1))
    heights = sorted(b - a for a, b in bands)
    typical = heights[len(heights) // 2] if heights else 0
    merged = []
    for top, bottom in bands:
        # Dots, ellipses and diacritics a little apart from their line belong to it.
        if merged and top - merged[-1][1] < typical / 3:
            merged[-1] = (merged[-1][0], bottom)
        else:
            merged.append((top, bottom))
    lines = []
    for top, bottom in merged:
        if bottom - top < 4:
            continue  # specks, rules
        columns = np.where(ink[top:bottom].any(axis=0))[0]
        pad = max(4, (bottom - top) // 4)
        left, right = max(0, columns[0] - pad), min(rgb.shape[1], columns[-1] + pad + 1)
        upper, lower = max(0, top - pad), min(rgb.shape[0], bottom + pad)
        lines.append(Line(left, upper, right, lower, np.ascontiguousarray(rgb[upper:lower, left:right])))
    return lines


_HANGUL = re.compile(r"[가-힣]")
# The last syllables of a complete Korean word: particles and verb endings.
_WORD_ENDS = set("의을를은는이가에와과로도만고며서다요죠네니까야지게면데듯한할된될인운른던간들")


def _join(before: str, after: str) -> str:
    """Two wrapped lines as one: with a space when the line broke between words.

    These pages wrap Korean anywhere, mid-word too ("최" / "강의"). A line that ends in a
    punctuation mark or a whole word (a particle or verb ending, at least two syllables) broke
    between words; one that ends in a lone syllable or mid-word did not.
    """
    before, after = before.rstrip(), after.lstrip()
    if not before or not after:
        return before + after
    last = before.split()[-1]
    if not _HANGUL.match(last[-1]) or not _HANGUL.match(after[0]):
        return f"{before} {after}"
    # A lone syllable closing a sentence on the new line is the end of the last word ("테니" / "까.").
    if re.match(r"^[가-힣][.?!…~,\"”’'」』)\]]", after.split()[0]):
        return before + after
    syllables = len(_HANGUL.findall(last))
    if syllables >= 2 and last[-1] in _WORD_ENDS:
        return f"{before} {after}"
    return before + after


# Sentence ends: a line ending one of these and short of the right margin ends its paragraph.
_ENDS = tuple('.?!…~"”’\')]」』>》')


_OPENERS = "\"“‘'[「『(<《"


@dataclass
class PageText:
    paragraphs: list[str]
    # False when the page's first line carries on the previous page's last paragraph.
    opens_paragraph: bool = True


def join_pages(pages: list[PageText]) -> list[str]:
    """The paragraphs of consecutive text pages, a paragraph broken across two pages made whole."""
    out: list[str] = []
    for page in pages:
        items = list(page.paragraphs)
        if out and items and not page.opens_paragraph and not out[-1].rstrip().endswith(_ENDS):
            out[-1] = _join(out[-1], items.pop(0))
        out.extend(items)
    return out


LAYOUT = 5  # raised when OCR chapters are laid out differently: cached ones are read again


def read_stamp(model: str, custom_id: str = "", title_card: bool = True) -> str:
    """What a cached OCR chapter records: the model that read it and the layout it was made with
    (a chapter made with the title-card setting the other way is read again too)."""
    return f"{resolve(model, custom_id).key}#layout{LAYOUT}" + ("" if title_card else "#card")


def page_print(image_bytes: bytes) -> str:
    """A fingerprint of what a page shows: the same picture saved again (another file, another
    compression) gets the same one. Used to spot the cover page every episode starts with."""
    from PIL import Image

    image = Image.open(io.BytesIO(image_bytes)).convert("L").resize((16, 16))
    pixels = list(image.getdata())
    mean = sum(pixels) / len(pixels)
    return "".join("1" if value > mean else "0" for value in pixels)


def same_print(a: str, b: str, slack: int = 12) -> bool:
    return len(a) == len(b) and sum(x != y for x, y in zip(a, b)) <= slack


def _title_key(text: str) -> str:
    return re.sub(r"[\s\W_]+", "", text or "").lower()


def is_title(paragraph: str, title: str) -> bool:
    """True when a chapter's first OCR line is its title (as the table of contents names it),
    allowing for a misread character or two."""
    a, b = _title_key(paragraph), _title_key(title)
    if not a or not b or len(a) > len(b) * 1.5 + 2:
        return False
    import difflib

    return a == b or difflib.SequenceMatcher(None, a, b).ratio() >= 0.85


# An episode marker: "002", "3화", "제3화", "(3)", "#3", "EP.3", "1권 5화", "- 1권 5화".
# A bracket OCR misses ("드루이드 3)") still counts.
_MARK = r"(?:ep\.?\s*|#\s*)?\(?\s*(?:제\s*)?\d+\s*(?:권|화|회|장|부|편)?\s*\)?"
_MARKS = rf"{_MARK}(?:[\s,·]*{_MARK})*"
_NUMBER_LINE = re.compile(rf"^[\s\-–—~·:]*{_MARKS}[\s.]*$", re.I)
_NUMBER_TAIL = re.compile(rf"^(.*?)[\s\-–—~·:]*({_MARKS})[\s.]*$", re.I)


def is_number_line(text: str) -> bool:
    """True for a line that is only an episode marker ("002화", "(3)", "- 1권 5화")."""
    return bool(_NUMBER_LINE.match(text or ""))


def _title_with_number(text: str, titles: list[str]) -> bool:
    match = _NUMBER_TAIL.match(text or "")
    return bool(match and match.group(1).strip()) and any(is_title(match.group(1), title) for title in titles)


def title_card(paragraphs: list[str], novel_title: str, chapter_titles=()) -> int:
    """How many of a chapter's first lines are the title card each episode starts with (0 to 4).

    Authors open every episode with the novel's title, numbered on the same line ("나 빼고 다 뉴비
    002화", "사상 최강의 드루이드 (3)") or on a line of its own ("SSS급 뽑기 플레이어" / "- 1권
    5화"), or with a bare number ("002"). A long title may be set over two or three lines
    ("빙의한 망나니가" / "알고 보니 무림 흑막" / "2화"). The chapter already has its title, so these
    go. Up to the first four lines are looked at: the card runs from the line(s) naming the novel to
    the last of the next two that is an episode marker. A novel title with no marker after it is kept, and so is the
    author's own chapter name under the card ("1. 마나소드 오프라인!").
    """
    head = [text for text in paragraphs[:4]]
    if not head:
        return 0
    if is_number_line(head[0]):
        return 1
    chapter_titles = [title for title in chapter_titles if title]
    named_titles = [novel_title, *chapter_titles] if novel_title else chapter_titles
    # A long title is often set over two or three lines ("빙의한 망나니가" / "알고 보니 무림 흑막"
    # / "2화"): the card's name is the first one, two or three lines read together.
    for size in (1, 2, 3):
        if size > len(head):
            break
        first = " ".join(head[:size])
        numbered = any(is_title(first, title) for title in chapter_titles) or \
            _title_with_number(first, named_titles)
        if not numbered and not (novel_title and is_title(first, novel_title)):
            continue
        last = size - 1 if numbered else -1
        for index in (size, size + 1):
            if index < len(head) and is_number_line(head[index]):
                last = index
        return last + 1
    return 0


def chapter_subtitle(text: str) -> str:
    """The chapter's own name when the line under the title card is one ("게임이 과연 돈이 될까 (1)",
    "프롤로그", "1. 마나소드 오프라인!"), else "": a short line that isn't speech or a sentence."""
    text = (text or "").strip()
    if not text or len(text) > 40 or text[0] in _OPENERS and not is_number_line(text):
        return ""
    if text.endswith(('.', '?', '…', '"', '”', '’', "'", '。', ',')):
        return ""
    return text


def paragraphs(lines: list[Line]) -> list[str]:
    """Lines joined into paragraphs (see `page_text`)."""
    return page_text(lines).paragraphs


def page_text(lines: list[Line]) -> PageText:
    """Lines joined into paragraphs.

    A paragraph starts indented (or after a blank gap) and its last line stops short of the right
    margin. Wrapped lines are joined by `_join`.
    """
    lines = [line for line in lines if line.text.strip()]
    if not lines:
        return PageText([])
    lefts = sorted(line.left for line in lines)
    margin = lefts[len(lefts) // 4]  # the left edge most lines share (wrapped lines)
    right = max(line.right for line in lines)
    height = sorted(line.bottom - line.top for line in lines)[len(lines) // 2]
    out, current, previous = [], "", None
    for line in lines:
        indented = line.left - margin > height * 0.35
        gap = previous is not None and line.top - previous.bottom > height * 1.2
        # A line well short of the right margin that ends a sentence ends its paragraph.
        closed = previous is not None and previous.text.rstrip().endswith(_ENDS)
        ended = closed and (right - previous.right > height * 1.5 or line.text.lstrip()[:1] in _OPENERS)
        if current and (indented or gap or ended):
            out.append(current)
            current = ""
        current = _join(current, line.text.strip()) if current else line.text.strip()
        previous = line
    if current:
        out.append(current)
    first = lines[0]
    opens = first.left - margin > height * 0.35 or first.text.lstrip()[:1] in _OPENERS
    return PageText([re.sub(r"\s{2,}", " ", text) for text in out], opens)


# -- downloads ----------------------------------------------------------------------------------


def models_root(base=None) -> Path:
    from noveldb.core import paths

    return paths.data_dir(base) / "ocr-models"


def _safe(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", name).strip("._") or "model"


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _fetch(url: str, target: Path, log=None, size=None, sha256=None, label=""):
    """Download `url` to `target` (atomically), checked against `size`/`sha256` when known."""
    import requests

    if target.is_file() and (size is None or target.stat().st_size == size):
        return target
    target.parent.mkdir(parents=True, exist_ok=True)
    if log:
        mb = f" ({size / 1048576:.0f} MB)" if size else ""
        log(f"  Downloading OCR model file {label or target.name}{mb} (first use only)...")
    handle, temp = tempfile.mkstemp(dir=target.parent, suffix=".part")
    digest = hashlib.sha256()
    try:
        with os.fdopen(handle, "wb") as out, requests.get(url, stream=True, timeout=60) as response:
            response.raise_for_status()
            last = time.time()
            done = 0
            for block in response.iter_content(1 << 20):
                out.write(block)
                digest.update(block)
                done += len(block)
                if log and size and time.time() - last > 10:
                    last = time.time()
                    log(f"    {label or target.name}: {done * 100 // size}%")
        if size is not None and os.path.getsize(temp) != size:
            raise OcrUnavailable(f"{label or target.name} did not download completely.")
        if sha256 and digest.hexdigest() != sha256:
            raise OcrUnavailable(f"{label or target.name} did not match the expected file.")
        os.replace(temp, target)
    finally:
        if os.path.exists(temp):
            os.remove(temp)
    return target


def _hf_files(repo: str, revision="main") -> dict:
    """path -> (size, sha256 or None) for a Hugging Face model repository."""
    import requests

    response = requests.get(HF_TREE.format(repo=repo, revision=revision), timeout=30)
    if response.status_code in (401, 403, 404):
        raise OcrUnavailable(f"Hugging Face model {repo!r} was not found (or is private).")
    response.raise_for_status()
    files = {}
    for entry in response.json().get("siblings") or []:
        lfs = entry.get("lfs") or {}
        files[entry["rfilename"]] = (lfs.get("size", entry.get("size")), lfs.get("sha256"))
    return files


def _hf_download(repo, path, folder: Path, listing, log=None):
    size, sha = listing.get(path, (None, None))
    return _fetch(HF_FILE.format(repo=repo, revision="main", path=path), folder / _safe(path),
                  log=log, size=size, sha256=sha, label=f"{repo}/{path}")


@dataclass
class ModelSpec:
    key: str
    kind: str  # "rec" or "vl"
    repo: str
    files: dict


def resolve(model: str, custom_id: str = "") -> ModelSpec:
    """The model to use: the custom id when one is given, else the dropdown's choice."""
    custom = (custom_id or "").strip().strip("/")
    if custom:
        custom = re.sub(r"^https?://huggingface\.co/", "", custom)
        parts = custom.split("/")
        if len(parts) < 2:
            raise OcrUnavailable("A custom OCR model id looks like owner/name (optionally owner/name/folder).")
        repo, folder = "/".join(parts[:2]), "/".join(parts[2:])
        return ModelSpec("custom-" + _safe(custom), "custom", repo, {"folder": folder})
    key = model if model in MODELS else DEFAULT_MODEL
    _label, kind, repo, files = MODELS[key]
    return ModelSpec(key, kind, repo, dict(files))


def _custom_files(spec: ModelSpec, listing: dict) -> ModelSpec:
    """Picks a custom repository's model files: a GGUF pair, or an ONNX recognizer and its characters."""
    folder = spec.files.get("folder", "")
    inside = [path for path in listing if not folder or path.startswith(folder.rstrip("/") + "/")]
    ggufs = [path for path in inside if path.lower().endswith(".gguf")]
    projectors = [path for path in ggufs if "mmproj" in path.lower()]
    weights = [path for path in ggufs if "mmproj" not in path.lower()]
    if projectors and weights:
        # The largest weights file that is not a quantization the user did not ask for: just the largest.
        weights.sort(key=lambda path: listing[path][0] or 0, reverse=True)
        return ModelSpec(spec.key, "vl", spec.repo, {"model": weights[0], "mmproj": projectors[0]})
    onnx = [path for path in inside if path.lower().endswith(".onnx")]
    preferred = [path for path in onnx if re.search(r"(^|/)(model|rec|inference)\.onnx$", path)] or onnx
    dicts = [path for path in inside if re.search(r"(dict|keys)[^/]*\.txt$", path, re.I)]
    characters = [path for path in inside if path.endswith("preprocessor_config.json")]
    if preferred and (dicts or characters):
        files = {"model": preferred[0]}
        files.update({"dict": dicts[0]} if dicts else {"characters": characters[0]})
        return ModelSpec(spec.key, "rec", spec.repo, files)
    raise OcrUnavailable(
        f"{spec.repo} has neither a GGUF model with its mmproj nor an ONNX line recognizer with its "
        "character list, so it cannot be used for OCR.")


# -- engines ------------------------------------------------------------------------------------


class RecEngine:
    """A CTC line recognizer (PaddleOCR family) run with RapidOCR's recognizer."""

    def __init__(self, model_path: Path, keys_path: Path):
        try:
            from rapidocr_onnxruntime.ch_ppocr_rec import TextRecognizer
        except ImportError as exc:  # TurboLite and Lite builds
            raise OcrUnavailable("OCR needs the Full build (its RapidOCR runtime).") from exc
        self._recognize = TextRecognizer({
            "model_path": str(model_path), "rec_keys_path": str(keys_path),
            "use_cuda": False, "use_dml": False, "intra_op_num_threads": -1, "inter_op_num_threads": -1,
            "rec_img_shape": [3, 48, 320], "rec_batch_num": 6,
        })
        self._lock = threading.Lock()

    def read(self, lines: list[Line]) -> None:
        if not lines:
            return
        with self._lock:
            results, _ = self._recognize([line.crop[:, :, ::-1] for line in lines])  # BGR
        for line, (text, score) in zip(lines, results):
            line.text, line.score = text, float(score)

    def close(self):
        pass


class VlEngine:
    """A GGUF vision-language OCR model served by a local llama.cpp server."""

    PROMPT = "OCR:"

    def __init__(self, server: Path, model: Path, mmproj: Path, log=None):
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self._port = probe.getsockname()[1]
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        self._process = subprocess.Popen(
            [str(server), "--model", str(model), "--mmproj", str(mmproj), "--host", "127.0.0.1",
             "--port", str(self._port), "--ctx-size", "4096", "--parallel", "1", "--temp", "0"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=flags)
        self._lock = threading.Lock()
        if log:
            log("  Starting the PaddleOCR-VL server...")
        import requests

        deadline = time.time() + 300
        while time.time() < deadline:
            if self._process.poll() is not None:
                raise OcrUnavailable("The PaddleOCR-VL server stopped while starting.")
            try:
                if requests.get(f"http://127.0.0.1:{self._port}/health", timeout=2).status_code == 200:
                    return
            except requests.RequestException:
                pass
            time.sleep(1)
        self.close()
        raise OcrUnavailable("The PaddleOCR-VL server did not start within five minutes.")

    def _one(self, crop) -> tuple[str, float]:
        import base64

        import requests
        from PIL import Image

        buffer = io.BytesIO()
        Image.fromarray(crop).save(buffer, "PNG")
        image = "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")
        response = requests.post(f"http://127.0.0.1:{self._port}/v1/chat/completions", timeout=600, json={
            "messages": [{"role": "user", "content": [
                {"type": "image_url", "image_url": {"url": image}},
                {"type": "text", "text": self.PROMPT}]}],
            "temperature": 0, "max_tokens": 512,
        })
        response.raise_for_status()
        text = response.json()["choices"][0]["message"]["content"] or ""
        return " ".join(text.split()), 1.0

    def read(self, lines: list[Line]) -> None:
        with self._lock:
            for line in lines:
                line.text, line.score = self._one(line.crop)

    def close(self):
        process, self._process = getattr(self, "_process", None), None
        if process and process.poll() is None:
            process.terminate()
            try:
                process.wait(10)
            except subprocess.TimeoutExpired:
                process.kill()


def _machine():
    system = platform.system()
    arch = platform.machine().lower()
    arch = "arm64" if arch in ("arm64", "aarch64") else "x64" if arch in ("amd64", "x86_64") else arch
    return system, arch


def _llama_server(root: Path, log=None) -> Path:
    asset = LLAMA_ASSETS.get(_machine())
    if asset is None:
        raise OcrUnavailable("PaddleOCR-VL needs llama.cpp, which has no CPU build for this machine "
                             "(Intel Macs). Choose Qota-OCR or PP-OCRv5 Korean instead.")
    name, size, sha = asset
    folder = root / f"llama.cpp-{LLAMA_BUILD}"
    exe = "llama-server.exe" if os.name == "nt" else "llama-server"
    found = next(folder.rglob(exe), None) if folder.is_dir() else None
    if found:
        return found
    archive = _fetch(LLAMA_URL.format(build=LLAMA_BUILD, name=name), root / name, log=log,
                     size=size, sha256=sha, label="llama.cpp")
    unpack = Path(tempfile.mkdtemp(dir=root, prefix="llama-"))
    try:
        if name.endswith(".zip"):
            with zipfile.ZipFile(archive) as bundle:
                bundle.extractall(unpack)
        else:
            with tarfile.open(archive) as bundle:
                bundle.extractall(unpack, filter="data")
        if folder.exists():
            shutil.rmtree(folder)
        os.replace(unpack, folder)
    finally:
        if unpack.exists():
            shutil.rmtree(unpack, ignore_errors=True)
    archive.unlink(missing_ok=True)
    found = next(folder.rglob(exe), None)
    if found is None:
        raise OcrUnavailable("The llama.cpp download has no llama-server.")
    if os.name != "nt":
        found.chmod(0o755)
    return found


def _rec_keys(spec: ModelSpec, folder: Path, listing: dict, log=None) -> Path:
    if "dict" in spec.files:
        return _hf_download(spec.repo, spec.files["dict"], folder, listing, log)
    config = _hf_download(spec.repo, spec.files["characters"], folder, listing, log)
    keys = folder / "characters.txt"
    if not keys.is_file():
        characters = json.loads(config.read_text(encoding="utf-8")).get("character_list") or []
        if len(characters) < 3:
            raise OcrUnavailable(f"{spec.repo} has no character list.")
        # RapidOCR adds the CTC blank in front and the space at the end itself.
        body = characters[1:-1] if characters[-1] == " " else characters[1:]
        keys.write_text("\n".join(body) + "\n", encoding="utf-8")
    return keys


def engine(model: str, custom_id: str = "", log=None, base=None):
    """The OCR engine for these settings, downloading its files on first use (shared per process)."""
    spec = resolve(model, custom_id)
    with _lock:
        if spec.key in _engines:
            return _engines[spec.key]
        root = models_root(base)
        folder = root / spec.key
        listing = _hf_files(spec.repo) if not (folder / "ready.json").is_file() else \
            json.loads((folder / "ready.json").read_text(encoding="utf-8"))["listing"]
        if spec.kind == "custom":
            spec = _custom_files(spec, listing)
        if spec.kind == "rec":
            model_path = _hf_download(spec.repo, spec.files["model"], folder, listing, log)
            result = RecEngine(model_path, _rec_keys(spec, folder, listing, log))
        else:
            server = _llama_server(root, log)
            model_path = _hf_download(spec.repo, spec.files["model"], folder, listing, log)
            mmproj = _hf_download(spec.repo, spec.files["mmproj"], folder, listing, log)
            result = VlEngine(server, model_path, mmproj, log)
        (folder / "ready.json").write_text(json.dumps({"repo": spec.repo, "files": spec.files,
                                                       "listing": listing}), encoding="utf-8")
        _engines[spec.key] = result
        return result


def close_engines():
    with _lock:
        engines = list(_engines.values())
        _engines.clear()
    for item in engines:
        item.close()


# -- chapters -----------------------------------------------------------------------------------


# A text page whose lines read this unsure is kept as a picture (it was probably not prose).
MIN_SCORE = 0.6


def read_page(ocr, image_bytes) -> PageText | None:
    """The text of a text page, or None for a picture page (kept as an image)."""
    rgb = _rgb(image_bytes)
    if not is_text_page(rgb):
        return None
    lines = cut_lines(rgb)
    if not lines:
        return None
    ocr.read(lines)
    scored = [line.score for line in lines if line.text.strip()]
    if not scored or sum(scored) / len(scored) < MIN_SCORE:
        return None
    return page_text(lines)
