"""Read a map picture challenge and find the requested place labels."""

from difflib import SequenceMatcher
from io import BytesIO
from pathlib import Path
import re
from math import cos, sin, tau

import numpy as np
from PIL import Image

from noveldb.core import ocr_models


_reader = None
_ko_reader = None


def _korean_ocr(detect=True):
    global _ko_reader
    if _ko_reader is None:
        from rapidocr_onnxruntime import RapidOCR

        folder = Path(__file__).resolve().parents[3] / 'assets' / 'ocr'
        # Detection and angle models are the Chinese set, downloaded on first use.
        models = dict(ocr_models.ensure_models(),
                      rec_model_path=str(folder / 'ko_rec.onnx'),
                      rec_keys_path=str(folder / 'ko_dict.txt'))
        _ko_reader = (
            RapidOCR(**models),
            RapidOCR(use_det=False, **models),
        )
    return _ko_reader[0 if detect else 1]


def _ko_clean(value):
    return re.sub(r'[^0-9A-Za-z\uac00-\ud7a3]', '', value).lower()


def _ko_score(wanted, seen):
    if min(len(wanted), len(seen)) >= 4 and (
            wanted.startswith(seen) or seen.startswith(wanted) or wanted.endswith(seen)):
        return .95 if wanted != seen else 1.0
    return SequenceMatcher(None, wanted, seen).ratio()


def korean_matches(map_jpg, names, frame_png=None, legend_bounds=None):
    """Match Korean place names to map markers, optionally reading numbered icons.

    Marker coordinates are in the image's native pixels. A numbered challenge
    also needs a screenshot of the iframe and the vertical bounds of its legend.
    """
    import cv2

    image = np.asarray(Image.open(BytesIO(map_jpg)).convert('RGB'))
    height, width = image.shape[:2]
    gray = cv2.cvtColor(image, cv2.COLOR_RGB2GRAY)
    found = cv2.HoughCircles(gray, cv2.HOUGH_GRADIENT, dp=1, minDist=20,
                             param1=100, param2=18, minRadius=8, maxRadius=17)
    if found is None:
        return None
    circles = []
    for x, y, radius in found[0][:40]:
        x, y, radius = round(x), round(y), round(radius)
        if x < 20 or x + 20 > width or y < 20 or y + 32 > height:
            continue
        # The actual markers have a white disk. Text strokes and map detail
        # often form circles too, but are not uniformly bright inside.
        inside = [gray[round(y + sin(angle) * 8), round(x + cos(angle) * 8)]
                  for angle in np.arange(0, tau, .2)]
        if np.mean(inside) < 210 or any(abs(x - px) < 12 and abs(y - py) < 12
                                             for px, py, _ in circles):
            continue
        circles.append((x, y, radius))

    candidates = []
    rows, _ = _korean_ocr()(image)
    for box, label, confidence in rows or []:
        if confidence < .55:
            continue
        x = sum(point[0] for point in box) / 4
        y = sum(point[1] for point in box) / 4
        near = [(abs(x - cx) + abs(y - cy - 25), cx, cy)
                for cx, cy, _ in circles if abs(x - cx) < 28 and 16 < y - cy < 60]
        if near:
            _, cx, cy = min(near)
            candidates.append((_ko_clean(label), cx, cy))

    # A marker can cover enough of the first letters to make whole-image OCR
    # miss a name. Recognize a narrow strip directly below each marker too.
    recognizer = _korean_ocr(False)
    for cx, cy, _ in circles:
        left, right = max(0, cx - 80), min(width, cx + 80)
        crop = image[cy + 13:cy + 36, left:right]
        if crop.shape[0] < 12:
            continue
        crop = cv2.resize(crop, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
        recognized, _ = recognizer(crop)
        if recognized and recognized[0][1] >= .72:
            candidates.append((_ko_clean(recognized[0][0]), cx, cy))

    matched = []
    for name in names:
        wanted = _ko_clean(name)
        by_marker = {}
        for label, cx, cy in candidates:
            if len(label) < 3:
                continue
            score = _ko_score(wanted, label)
            by_marker[(cx, cy)] = max(score, by_marker.get((cx, cy), 0))
        ranked = sorted(((score, marker) for marker, score in by_marker.items()), reverse=True)
        if not ranked or ranked[0][0] < .72 or (len(ranked) > 1 and ranked[1][0] > ranked[0][0] - .12):
            return None
        marker = ranked[0][1]
        if marker in matched:
            return None
        matched.append(marker)

    if frame_png is None:
        return matched, None
    if not legend_bounds:
        return None
    frame = np.asarray(Image.open(BytesIO(frame_png)).convert('L'))
    top, bottom = map(round, legend_bounds)
    if bottom - top < 15 or top < 0 or bottom > frame.shape[0]:
        return None
    legend = cv2.HoughCircles(frame[top:bottom], cv2.HOUGH_GRADIENT, dp=1,
                              minDist=30, param1=100, param2=15,
                              minRadius=8, maxRadius=15)
    if legend is None:
        return None
    icons = sorted((round(x), round(y + top)) for x, y, _ in legend[0]
                   if 15 < x < frame.shape[1] - 15)
    if len(icons) != 4:
        return None
    answer = []
    for cx, cy in matched:
        ranked = []
        for number, (lx, ly) in enumerate(icons, 1):
            best = float('inf')
            for map_radius in (9, 10, 11, 12):
                map_crop = cv2.resize(gray[cy-map_radius:cy+map_radius+1,
                                           cx-map_radius:cx+map_radius+1], (32, 32))
                for legend_radius in (9, 10, 11, 12):
                    for dx in (-2, -1, 0, 1, 2):
                        for dy in (-2, -1, 0, 1, 2):
                            sample = frame[ly+dy-legend_radius:ly+dy+legend_radius+1,
                                           lx+dx-legend_radius:lx+dx+legend_radius+1]
                            if sample.shape != (legend_radius*2+1, legend_radius*2+1):
                                continue
                            legend_crop = cv2.resize(sample, (32, 32))
                            best = min(best, float(np.mean((map_crop.astype(float) -
                                                             legend_crop.astype(float)) ** 2)))
            ranked.append((best, number))
        ranked.sort()
        if ranked[0][0] > 4500 or ranked[1][0] < ranked[0][0] * 1.3:
            return None
        answer.append(str(ranked[0][1]))
    return matched, ''.join(answer)


def _ocr():
    global _reader
    if _reader is None:
        from rapidocr_onnxruntime import RapidOCR

        _reader = RapidOCR(**ocr_models.ensure_models())
    return _reader


def _clean(value):
    return re.sub(r'[^a-z0-9]', '', value.lower())


def positions(png):
    """Return (ordered map clicks, submit click), or None if matching is uncertain."""
    image = Image.open(BytesIO(png)).convert('RGB')
    rows, _ = _ocr()(np.asarray(image))
    if not rows:
        return None
    words = []
    for box, label, confidence in rows:
        if confidence < .55:
            continue
        x = sum(point[0] for point in box) / 4
        y = sum(point[1] for point in box) / 4
        words.append((x, y, str(label), _clean(str(label))))
    prompts = [row for row in words if all(token in row[3] for token in ('place', 'map', 'order'))]
    submits = [row for row in words if row[3] == 'submit']
    if len(prompts) != 1 or len(submits) != 1:
        return None
    prompt, submit = prompts[0], submits[0]
    if not prompt[1] < submit[1]:
        return None
    requested = sorted((row for row in words if prompt[1] + 12 < row[1] < min(prompt[1] + 80, submit[1] - 20)
                        and len(row[3]) >= 2), key=lambda row: row[0])
    if not 1 <= len(requested) <= 5:
        return None
    map_words = [row for row in words if prompt[1] - 250 <= row[1] < prompt[1] - 25
                 and len(row[3]) >= 2]
    choices = [(row[3], row[0], row[1]) for row in map_words]
    for first in map_words:
        for second in map_words:
            if 9 <= second[1] - first[1] <= 30 and abs(second[0] - first[0]) <= 35:
                choices.append((first[3] + second[3], first[0], first[1]))
    taps = []
    for item in requested:
        ranked = sorted(((SequenceMatcher(None, item[3], label).ratio(), x, y)
                         for label, x, y in choices), reverse=True)
        if not ranked or ranked[0][0] < .76:
            return None
        score, x, y = ranked[0]
        if any(other_score > score - .10 and abs(other_x - x) > 35
               for other_score, other_x, _ in ranked[1:]):
            return None
        if any(abs(x - prior_x) < 35 and abs(y - prior_y) < 35 for prior_x, prior_y in taps):
            return None
        taps.append((x, max(0, y - 17)))
    return taps, (submit[0], submit[1])


def icon_answer(png):
    """Return (icon numbers, input point, submit point) for a numbered-icon map."""
    image = Image.open(BytesIO(png)).convert('RGB')
    rows, _ = _ocr()(np.asarray(image))
    if not rows:
        return None
    words = []
    for box, label, confidence in rows:
        if confidence >= .55:
            x = sum(point[0] for point in box) / 4
            y = sum(point[1] for point in box) / 4
            words.append((x, y, str(label), _clean(str(label)), min(point[0] for point in box)))
    prompts = [row for row in words if 'findthefollowingplaces' in row[3]]
    inputs = [row for row in words if 'entertheanswer' in row[3]]
    submits = [row for row in words if row[3] == 'submit']
    if len(prompts) != 1 or len(inputs) != 1 or len(submits) != 1:
        return None
    prompt, answer_input, submit = prompts[0], inputs[0], submits[0]
    requested = sorted((row for row in words if prompt[1] + 45 < row[1] < answer_input[1] - 60
                        and len(row[3]) >= 3), key=lambda row: row[0])
    if not 1 <= len(requested) <= 4:
        return None
    map_words = [row for row in words if prompt[1] - 250 <= row[1] < prompt[1] - 35
                 and len(row[3]) >= 3]
    choices = [(row[3], row[0], row[1]) for row in map_words]
    for first in map_words:
        for second in map_words:
            if 12 <= second[1] - first[1] <= 35 and abs(second[0] - first[0]) <= 35:
                choices.append((first[3] + second[3], first[0], first[1]))
    scale = image.width / 1957
    legend_y = (requested[0][1] + answer_input[1]) / 2
    legend_x = min(row[4] for row in requested) + 24 * scale
    legend = [(legend_x + number * 110 * scale, legend_y) for number in range(4)]

    def crop_icon(x, y, radius):
        box = (round(x - radius), round(y - radius), round(x + radius), round(y + radius))
        if box[0] < 0 or box[1] < 0 or box[2] > image.width or box[3] > image.height:
            return None
        return np.asarray(image.crop(box).resize((32, 32)).convert('L'), dtype=np.float32)

    legend_images = [[crop_icon(x + horizontal * scale, y + vertical * scale, 19 * scale)
                      for horizontal in (-8, -4, 0, 4, 8)
                      for vertical in (-3, -1, 1, 3)] for x, y in legend]
    if any(icon is None for group in legend_images for icon in group):
        return None
    answer = []
    for item in requested:
        ranked = sorted(((SequenceMatcher(None, item[3], label).ratio(), x, y)
                         for label, x, y in choices), reverse=True)
        if not ranked or ranked[0][0] < .78:
            return None
        _, x, y = ranked[0]
        map_icons = [crop_icon(x + dx * scale, y - 28 * scale + dy * scale, 16 * scale)
                     for dx in (-4, -2, 0, 2, 4) for dy in (-4, -2, 0, 2, 4)]
        if any(icon is None for icon in map_icons):
            return None
        distances = sorted((min(float(np.mean((map_icon - legend_icon) ** 2))
                                for map_icon in map_icons for legend_icon in group), index + 1)
                           for index, group in enumerate(legend_images))
        if distances[1][0] < distances[0][0] * 1.10:
            return None
        answer.append(str(distances[0][1]))
    return ''.join(answer), (answer_input[0], answer_input[1]), (submit[0], submit[1])
