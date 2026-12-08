"""Distorted-text captcha image."""
from __future__ import annotations

import io
import secrets

from PIL import Image, ImageDraw, ImageFilter, ImageFont

# no look-alikes: O/0, I/1/L, S/5, B/8, Z/2, U/V, G/6
ALPHABET = "ACDEFHJKMNPQRTWXY3479"
_rng = secrets.SystemRandom()


def _font(size: int) -> ImageFont.ImageFont:
    for name in ("arialbd.ttf", "arial.ttf", "DejaVuSans-Bold.ttf", "DejaVuSans.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default(size=size)


def make(length: int = 5) -> tuple[str, io.BytesIO]:
    code = "".join(_rng.choice(ALPHABET) for _ in range(length))
    w, h = 64 * length + 48, 120
    bg = _rng.randint(225, 245)
    img = Image.new("RGB", (w, h), (bg, bg, bg + 5 if bg < 250 else bg))
    d = ImageDraw.Draw(img)
    for _ in range(w * h // 40):
        d.point((_rng.randrange(w), _rng.randrange(h)), fill=tuple(_rng.randint(90, 200) for _ in range(3)))
    for _ in range(4):
        x0, y0 = _rng.randrange(w), _rng.randrange(h)
        d.arc([x0 - 80, y0 - 40, x0 + 80, y0 + 40], _rng.randint(0, 180), _rng.randint(180, 360),
              fill=tuple(_rng.randint(120, 190) for _ in range(3)), width=2)
    font = _font(68)
    for i, ch in enumerate(code):
        tile = Image.new("RGBA", (90, 100), (0, 0, 0, 0))
        ImageDraw.Draw(tile).text((14, 6), ch, font=font, fill=tuple(_rng.randint(10, 100) for _ in range(3)))
        tile = tile.rotate(_rng.uniform(-28, 28), resample=Image.BICUBIC)
        img.paste(tile, (20 + i * 64 + _rng.randint(-6, 6), _rng.randint(0, 20)), tile)
    for _ in range(3):
        pts = [(x, h // 2 + _rng.randint(-35, 35)) for x in range(0, w + 40, 40)]
        d.line(pts, fill=tuple(_rng.randint(40, 130) for _ in range(3)), width=_rng.randint(2, 3))
    img = img.filter(ImageFilter.SMOOTH)
    buf = io.BytesIO()
    img.save(buf, "PNG")
    buf.seek(0)
    return code, buf


def matches(answer: str, code: str) -> bool:
    return "".join(answer.split()).upper() == code
