"""Visual recognition for the reader's illustrated symbol checks.

The model and reference vectors are bundled with the application. No challenge
image is uploaded and an uncertain answer is left for a fresh picture.
"""

from __future__ import annotations

from functools import lru_cache
from io import BytesIO
from itertools import permutations
from pathlib import Path
import re
import sys

import numpy as np
from PIL import Image


_WORDS = {
    "book": ("book", "books", "\ucc45"),
    "car": ("car", "cars", "\uc790\ub3d9\ucc28"),
    "cat": ("cat", "cats", "\uace0\uc591\uc774"),
    "cup": ("cup", "cups", "\ucef5"),
    "fish": ("fish", "\ubb3c\uace0\uae30"),
    "flower": ("flower", "flowers", "\uaf43"),
    "house": ("house", "houses", "\uc9d1"),
    "key": ("key", "keys", "\uc5f4\uc1e0"),
    "moon": ("moon", "moons", "\ub2ec"),
    "star": ("star", "stars", "\ubcc4"),
    "tree": ("tree", "trees", "\ub098\ubb34"),
    "umbrella": ("umbrella", "umbrellas", "\uc6b0\uc0b0"),
}


def _asset(name):
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[3]))
    return base / "assets" / name


@lru_cache(maxsize=1)
def _resources():
    import onnxruntime as ort

    vectors = np.load(_asset("reader_symbols.npz"), allow_pickle=False)
    session = ort.InferenceSession(str(_asset("reader_symbols.onnx")),
                                   providers=["CPUExecutionProvider"])
    return session, list(vectors["names"]), vectors["text"], vectors["centers"]


def _word(value):
    value = value.strip().lower()
    for name, aliases in _WORDS.items():
        if value in aliases:
            return name
        if any(value.startswith(alias) and re.fullmatch(r"[\uac00-\ud7a3]+", alias)
               for alias in aliases):
            return name
    return None


def _request(question):
    """Return (kind, requested names), or None for unknown instructions."""
    parts = re.split(r"\s*(?:\u2192|->|\u27a1)\s*", question)
    if len(parts) > 1:
        names = []
        for index, part in enumerate(parts):
            tokens = re.findall(r"[A-Za-z]+|[\uac00-\ud7a3]+", part)
            options = [_word(token) for token in tokens]
            options = [option for option in options if option]
            if not options:
                return None
            names.append(options[-1] if index == 0 else options[0])
        if 2 <= len(names) <= 5:
            return "order", names
    if re.search(r"\uce78|squares?|tiles?|cells?", question, re.I):
        tokens = re.findall(r"[A-Za-z]+|[\uac00-\ud7a3]+", question)
        options = [_word(token) for token in tokens]
        options = [option for option in options if option]
        if len(options) == 1:
            return "grid", options
    return None


def _regions(image, kind):
    width, height = image.size
    if kind == "grid":
        cols = 3
        rows = round(height / (width / cols))
        if rows not in (2, 3):
            return []
        cell_w, cell_h = width / cols, height / rows
        return [(int((col + .5) * cell_w), int((row + .5) * cell_h),
                 min(cell_w, cell_h) * .8)
                for row in range(rows) for col in range(cols)]
    import cv2

    rgb = np.asarray(image.convert("RGB"))
    low = rgb.min(axis=2)
    mask = np.uint8((low < 112) | ((rgb.max(axis=2) - low) > 85)) * 255
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((2, 2), np.uint8))
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((7, 7), np.uint8))
    count, _, stats, centers = cv2.connectedComponentsWithStats(mask)
    found = []
    for index in range(1, count):
        x, y, w, h, area = map(int, stats[index])
        if (18 <= w <= 110 and 15 <= h <= 110 and 150 <= area <= 6000
                and x > 1 and y > 1 and x + w < width - 1 and y + h < height - 1):
            found.append((int(round(centers[index][0])),
                          int(round(centers[index][1])),
                          max(80, min(112, round(max(w, h) * 1.1)))))
    return found if 3 <= len(found) <= 7 else []


def _scores(image, regions):
    session, names, text, centers = _resources()
    crops = []
    for x, y, size in regions:
        half = size / 2
        crop = image.crop((x - half, y - half, x + half, y + half)).convert("RGB")
        crop = crop.resize((224, 224), Image.Resampling.BICUBIC)
        crops.append(np.asarray(crop, dtype=np.float32))
    pixel = np.stack(crops).transpose(0, 3, 1, 2) / 255
    mean = np.asarray((.48145466, .4578275, .40821073), dtype=np.float32)[None, :, None, None]
    std = np.asarray((.26862954, .26130258, .27577711), dtype=np.float32)[None, :, None, None]
    encoded = session.run(["image_embeds"], {"pixel_values": (pixel - mean) / std})[0]
    encoded /= np.linalg.norm(encoded, axis=1, keepdims=True)
    return names, .6 * (encoded @ text.T) + .4 * (encoded @ centers.T)


def solve(image_bytes, question):
    """Return {'kind', 'points'} in native image coordinates, or None."""
    request = _request(question)
    if request is None:
        return None
    kind, wanted = request
    original = Image.open(BytesIO(image_bytes)).convert("RGB")
    # The same four symbols are served at several pixel sizes. Detect and score
    # at one width, then return taps in the image's original coordinates.
    image = (original.resize((480, max(1, round(original.height * 480 / original.width))),
                             Image.Resampling.BICUBIC)
             if kind == "order" and original.width != 480 else original)
    regions = _regions(image, kind)
    if not regions:
        return None
    names, scores = _scores(image, regions)
    if kind == "order":
        if len(regions) < len(wanted):
            return None
        try:
            columns = [names.index(name) for name in wanted]
        except ValueError:
            return None
        # A symbol that scores highly for the requested name can still be a
        # different, more confidently recognized icon in the same picture.
        best = max(permutations(range(len(regions)), len(columns)),
                   key=lambda picks: sum(scores[pick, col] - .7 *
                       (np.max(scores[pick]) - scores[pick, col])
                       for pick, col in zip(picks, columns)))
        for pick, col in zip(best, columns):
            adjusted = scores[:, col] - .7 * (scores.max(axis=1) - scores[:, col])
            alternatives = [adjusted[i] for i in range(len(regions)) if i != pick]
            if alternatives and adjusted[pick] - max(alternatives) < .004:
                return None
        points = [(regions[index][0], regions[index][1]) for index in best]
    else:
        try:
            col = names.index(wanted[0])
        except ValueError:
            return None
        margin = scores[:, col] - np.max(np.delete(scores, col, axis=1), axis=1)
        threshold = -.01 if wanted[0] == "tree" else .003
        selected = np.flatnonzero(margin > threshold)
        if not 1 <= len(selected) <= len(regions) // 2:
            return None
        points = [(regions[i][0], regions[i][1]) for i in selected]
    if image.size != original.size:
        points = [(round(x * original.width / image.width),
                   round(y * original.height / image.height)) for x, y in points]
    return {"kind": kind, "points": points, "width": original.width, "height": original.height}
