"""Recognize a single nearby play or pause control in an existing frame."""

from io import BytesIO
from math import hypot

from PIL import Image, ImageChops, ImageDraw


def _bright_boxes(gray: Image.Image):
    """Bound each connected bright region in the small search window."""
    width = gray.width
    pixels = {(i % width, i // width) for i, value in enumerate(gray.tobytes()) if value >= 190}
    while pixels:
        seed = pixels.pop()
        region = [seed]
        for x, y in region:
            for neighbor in ((x - 1, y), (x + 1, y), (x, y - 1), (x, y + 1)):
                if neighbor in pixels:
                    pixels.remove(neighbor)
                    region.append(neighbor)
        if len(region) >= 120:
            xs, ys = zip(*region)
            yield min(xs), min(ys), max(xs) + 1, max(ys) + 1


def _symbol(tile: Image.Image) -> str | None:
    d = tile.width
    # Compare the outer portion with a filled disk, leaving room for the glyph.
    disk = Image.new("L", tile.size)
    ImageDraw.Draw(disk).ellipse((0, 0, d - 1, tile.height - 1), fill=255)
    bright = tile.point(lambda p: 255 if p >= 170 else 0)
    error = ImageChops.difference(bright, disk)
    inset = round(d * 0.21)
    middle = (inset, inset, d - inset, tile.height - inset)
    error.paste(0, middle)
    if error.histogram()[255] > 0.05 * d * d:
        return None

    ink = tile.crop(middle).point(lambda p: 255 if p < 120 else 0)
    bounds = ink.getbbox()
    if not bounds:
        return None
    left, top, right, bottom = bounds
    if abs(left + right - ink.width) > 0.2 * d or abs(top + bottom - ink.height) > 0.12 * d:
        return None
    glyph = ink.crop(bounds)
    w, h = glyph.size
    if not (0.24 * d <= w <= 0.53 * d and 0.30 * d <= h <= 0.55 * d):
        return None

    # Fit the gap between two full-height bars, or a right-facing triangle.
    template = Image.new("L", glyph.size)
    draw = ImageDraw.Draw(template)
    columns = glyph.getprojection()[0]
    if 0 in columns:
        a, b = columns.index(0), w - columns[::-1].index(0)
        if not (0.18 * w <= a <= 0.43 * w and abs(a - (w - b)) <= 1 and 0.14 * w <= b - a <= 0.55 * w):
            return None
        draw.rectangle((0, 0, a - 1, h - 1), fill=255)
        draw.rectangle((b, 0, w - 1, h - 1), fill=255)
        kind = "pause"
    else:
        draw.polygon([(0, 0), (0, h - 1), (w - 1, h // 2)], fill=255)
        kind = "play"
    if ImageChops.difference(template, glyph).histogram()[255] <= 0.16 * w * h:
        return kind
    return None


def locate_media_button(jpeg: bytes, x: int, y: int) -> tuple[str, int, int] | None:
    """Return the sole recognizable control within about one diameter of (x, y)."""
    try:
        with Image.open(BytesIO(jpeg), formats=["JPEG"]) as frame:
            if not (0 <= x < frame.width and 0 <= y < frame.height):
                return None
            x0, y0 = max(0, x - 96), max(0, y - 96)
            gray = frame.crop((x0, y0, min(frame.width, x + 96), min(frame.height, y + 96))).convert("L")
    except (OSError, ValueError, Image.DecompressionBombError):
        return None

    match = None
    for left, top, right, bottom in _bright_boxes(gray):
        if left == 0 or top == 0 or right == gray.width or bottom == gray.height:
            continue
        d = right - left
        if not 16 <= d <= 56 or abs(d - (bottom - top)) > 1:
            continue
        cx, cy = x0 + (left + right) // 2, y0 + (top + bottom) // 2
        if hypot(cx - x, cy - y) > 1.1 * d:
            continue
        kind = _symbol(gray.crop((left, top, right, bottom)))
        if kind:
            if match:
                return None
            match = kind, cx, cy
    return match
