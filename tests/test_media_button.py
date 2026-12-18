from io import BytesIO
from random import Random

import pytest
from PIL import Image, ImageDraw

from freefall.server.media_button import locate_media_button


def _button(frame, kind, x=120, y=100, d=32, square=False):
    draw = ImageDraw.Draw(frame)
    r = d // 2
    shape = draw.rectangle if square else draw.ellipse
    shape((x - r, y - r, x + r - 1, y + r - 1), fill="white")
    half = round(d * 3 / 16)
    gap = round(d / 16)
    if kind == "pause":
        draw.rectangle((x - half, y - half, x - gap - 1, y + half - 1), fill="black")
        draw.rectangle((x + gap, y - half, x + half - 1, y + half - 1), fill="black")
    elif kind in ("play", "back"):
        side = 1 if kind == "play" else -1
        base = x - side * (half - 1)
        draw.polygon([(base, y - half), (base, y + half - 1), (x + side * half, y)], fill="black")
    elif kind == "stop":
        draw.rectangle((x - half, y - half, x + half - 1, y + half - 1), fill="black")
    elif kind == "plus":
        draw.line((x - half, y, x + half, y), fill="black", width=3)
        draw.line((x, y - half, x, y + half), fill="black", width=3)


def _jpeg(frame):
    buffer = BytesIO()
    frame.save(buffer, "JPEG", quality=70)
    return buffer.getvalue()


@pytest.mark.parametrize("kind", ["pause", "play"])
@pytest.mark.parametrize("d,dx,dy", [(16, 0, 0), (24, 6, 8), (32, -11, -17), (32, -29, -17), (56, 20, 45)])
def test_corrects_near_miss(kind, d, dx, dy):
    frame = Image.new("RGB", (240, 200), "#181818")
    _button(frame, kind, d=d)
    assert locate_media_button(_jpeg(frame), 120 + dx, 100 + dy) == (kind, 120, 100)


@pytest.mark.parametrize("kind", ["back", "stop", "plus", "blank", "pause"])
def test_rejects_other_controls(kind):
    frame = Image.new("RGB", (240, 200))
    _button(frame, kind, square=kind == "pause")
    assert locate_media_button(_jpeg(frame), 120, 100) is None


def test_rejects_ambiguous():
    frame = Image.new("RGB", (240, 200))
    _button(frame, "pause", x=100)
    _button(frame, "play", x=140)
    assert locate_media_button(_jpeg(frame), 120, 100) is None


def test_rejects_noise_and_distant_button():
    frame = Image.frombytes("L", (240, 200), Random(42).randbytes(240 * 200))
    assert locate_media_button(_jpeg(frame), 120, 100) is None
    frame = frame.point(lambda p: p // 3)
    _button(frame, "pause")
    assert locate_media_button(_jpeg(frame), 160, 100) is None
    assert locate_media_button(_jpeg(frame), 120, 100) == ("pause", 120, 100)


def test_rejects_edge_and_invalid_input():
    frame = Image.new("RGB", (240, 200))
    _button(frame, "pause", x=16)
    assert locate_media_button(_jpeg(frame), 16, 100) is None
    assert locate_media_button(_jpeg(frame), -1, 100) is None
    assert locate_media_button(b"bad jpeg", 16, 100) is None


@pytest.mark.parametrize("kind", ["pause", "play"])
def test_antialiased_icon(kind):
    frame = Image.new("RGB", (960, 800))
    _button(frame, kind, x=480, y=400, d=128)
    frame = frame.resize((240, 200), Image.Resampling.LANCZOS)
    assert locate_media_button(_jpeg(frame), 120, 100) == (kind, 120, 100)
