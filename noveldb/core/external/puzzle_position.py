"""Locate a movable outlined piece and its dark destination in a reader image."""

from collections import deque
from io import BytesIO

from PIL import Image


def displacement(png):
    """Return the horizontal CSS-pixel move, or None if the image is ambiguous."""
    image = Image.open(BytesIO(png)).convert('RGB')
    width, height = image.size
    if not (200 <= width <= 1200 and 100 <= height <= 800):
        return None
    pixels = image.load()

    def dark(x, y):
        r, g, b = pixels[x, y]
        return r < 58 and g < 58 and b < 67 and max(r, g, b) - min(r, g, b) < 40

    def outline(x, y):
        r, g, b = pixels[x, y]
        return min(r, g, b) > 175 and max(r, g, b) - min(r, g, b) < 65

    # The bright outlines survive changes in background color better than the
    # dark fill. Find the two matching contours, then identify the dark one.
    edge_seen = set()
    contours = []
    for y in range(4, height - 4):
        for x in range(4, width - 4):
            if (x, y) in edge_seen or not outline(x, y):
                continue
            queue = deque([(x, y)])
            edge_seen.add((x, y))
            count = 0
            left = right = x
            top = bottom = y
            while queue:
                cx, cy = queue.popleft()
                count += 1
                left, right = min(left, cx), max(right, cx)
                top, bottom = min(top, cy), max(bottom, cy)
                for nx in (cx - 1, cx, cx + 1):
                    for ny in (cy - 1, cy, cy + 1):
                        if (nx, ny) not in edge_seen and 4 <= nx < width - 4 and 4 <= ny < height - 4 and outline(nx, ny):
                            edge_seen.add((nx, ny))
                            queue.append((nx, ny))
            box_width, box_height = right - left + 1, bottom - top + 1
            if count >= 150 and 25 <= box_width <= 100 and 25 <= box_height <= 100:
                inset = [(ix, iy) for iy in range(top + 4, bottom - 3)
                         for ix in range(left + 4, right - 3)]
                fraction = sum(dark(ix, iy) for ix, iy in inset) / max(1, len(inset))
                contours.append((left, top, right, bottom, fraction))
    pairs = []
    for first_index, first in enumerate(contours):
        for second in contours[first_index + 1:]:
            if (abs((first[2] - first[0]) - (second[2] - second[0])) > 5
                    or abs(first[1] - second[1]) > 5
                    or abs(first[3] - second[3]) > 5):
                continue
            piece, hole = sorted((first, second), key=lambda row: row[4])
            if piece[4] < .2 and hole[4] > piece[4] + .25:
                pairs.append(round((hole[0] + hole[2] - piece[0] - piece[2]) / 2))
    if len(pairs) == 1:
        return pairs[0]

    seen = set()
    candidates = []
    for y in range(4, height - 4):
        for x in range(4, width - 4):
            if (x, y) in seen or not dark(x, y):
                continue
            queue = deque([(x, y)])
            seen.add((x, y))
            count = 0
            left = right = x
            top = bottom = y
            while queue:
                cx, cy = queue.popleft()
                count += 1
                left, right = min(left, cx), max(right, cx)
                top, bottom = min(top, cy), max(bottom, cy)
                for nx, ny in ((cx - 1, cy), (cx + 1, cy), (cx, cy - 1), (cx, cy + 1)):
                    if 4 <= nx < width - 4 and 4 <= ny < height - 4 and (nx, ny) not in seen and dark(nx, ny):
                        seen.add((nx, ny))
                        queue.append((nx, ny))
            box_width, box_height = right - left + 1, bottom - top + 1
            if 25 <= box_width <= 100 and 25 <= box_height <= 100 and count >= 300:
                fill = count / (box_width * box_height)
                if .35 <= fill <= 1:
                    candidates.append((count, left, top, right, bottom))
    if len(candidates) != 1:
        return None
    _, left, top, right, bottom = candidates[0]
    left, top = max(0, left - 4), max(0, top - 4)
    right, bottom = min(width - 1, right + 4), min(height - 1, bottom + 4)
    edge = [(x, y) for y in range(top, bottom + 1) for x in range(left, right + 1) if outline(x, y)]
    if len(edge) < 100:
        return None
    matches = []
    for shift in range(4 - left, width - right - 4):
        if abs(shift) <= right - left + 8 or left + shift < 4 or right + shift >= width - 4:
            continue
        score = sum(outline(x + shift, y) for x, y in edge)
        if score < .75 * len(edge):
            continue
        area = (right - left + 1) * (bottom - top + 1)
        white = sum(outline(x + shift, y) for y in range(top, bottom + 1)
                    for x in range(left, right + 1))
        if white < .35 * area:
            matches.append((score, shift))
    matches.sort(reverse=True)
    if not matches:
        return None
    best_score, best_shift = matches[0]
    # Antialiasing makes neighboring pixel offsets score almost as highly.
    # Only a separate outlined piece makes the destination ambiguous.
    if any(best_score - score < .15 * len(edge) and abs(shift - best_shift) > 8
           for score, shift in matches[1:]):
        return None
    return -best_shift
