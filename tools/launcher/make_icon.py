"""Draw the VoiceForge icon (needs pillow; a build-time tool, not used by the package).

    py -X utf8 tools/launcher/make_icon.py

Writes voiceforge/gui/assets/voiceforge.ico (16-256 px, each size drawn separately so the small ones
stay crisp) and voiceforge_32.png / voiceforge_64.png / voiceforge_256.png for the Tk window.
The design: a rounded blue-to-violet square with five white "voice" bars of a sound wave and a small
orange spark (the forge).
"""
from __future__ import annotations

import os
import sys

from PIL import Image, ImageDraw, ImageFilter

HERE = os.path.dirname(os.path.abspath(__file__))
ASSETS = os.path.join(os.path.dirname(os.path.dirname(HERE)), 'voiceforge', 'gui', 'assets')
SIZES = [16, 20, 24, 32, 40, 48, 64, 128, 256]


def _gradient(n: int) -> Image.Image:
    top, bottom = (37, 99, 235), (124, 58, 237)
    g = Image.new('RGB', (n, n))
    px = g.load()
    for y in range(n):
        for x in range(n):
            t = (x + y) / (2.0 * (n - 1))
            px[x, y] = tuple(int(round(a + (b - a) * t)) for a, b in zip(top, bottom))
    return g


def draw(size: int) -> Image.Image:
    ss = 4 if size >= 64 else 8
    n = size * ss
    img = Image.new('RGBA', (n, n), (0, 0, 0, 0))
    # background: rounded square with a gradient
    mask = Image.new('L', (n, n), 0)
    margin = n * (0.04 if size >= 32 else 0.0)
    radius = n * 0.22
    ImageDraw.Draw(mask).rounded_rectangle([margin, margin, n - 1 - margin, n - 1 - margin], radius=radius, fill=255)
    img.paste(_gradient(n), (0, 0), mask)
    d = ImageDraw.Draw(img)
    # sound bars
    heights = [0.30, 0.55, 0.78, 0.55, 0.30] if size >= 24 else [0.40, 0.75, 0.40]
    count = len(heights)
    inner = n - 2 * margin
    bar_w = inner * (0.10 if count == 5 else 0.17)
    gap = inner * (0.055 if count == 5 else 0.09)
    total = count * bar_w + (count - 1) * gap
    x0 = (n - total) / 2.0 - (inner * 0.03 if size >= 32 else 0)
    cy = n * 0.53
    for i, h in enumerate(heights):
        hh = inner * h
        x = x0 + i * (bar_w + gap)
        d.rounded_rectangle([x, cy - hh / 2, x + bar_w, cy + hh / 2], radius=bar_w / 2, fill=(255, 255, 255, 255))
    # spark (only where it can be seen)
    if size >= 32:
        sx, sy, r = n * 0.78, n * 0.22, n * 0.085
        pts = [(sx, sy - r), (sx + r * 0.32, sy - r * 0.32), (sx + r, sy), (sx + r * 0.32, sy + r * 0.32),
               (sx, sy + r), (sx - r * 0.32, sy + r * 0.32), (sx - r, sy), (sx - r * 0.32, sy - r * 0.32)]
        glow = Image.new('RGBA', (n, n), (0, 0, 0, 0))
        ImageDraw.Draw(glow).polygon(pts, fill=(255, 196, 64, 200))
        img = Image.alpha_composite(img, glow.filter(ImageFilter.GaussianBlur(n * 0.015)))
        ImageDraw.Draw(img).polygon(pts, fill=(255, 176, 32, 255))
    return img.resize((size, size), Image.LANCZOS)


def main() -> int:
    os.makedirs(ASSETS, exist_ok=True)
    images = {s: draw(s) for s in SIZES}
    ico = os.path.join(ASSETS, 'voiceforge.ico')
    images[256].save(ico, format='ICO', sizes=[(s, s) for s in SIZES], append_images=[images[s] for s in SIZES[:-1]])
    for s in (32, 64, 256):
        images[s].save(os.path.join(ASSETS, 'voiceforge_%d.png' % s))
    print('wrote %s (%d sizes) and 3 PNGs' % (ico, len(SIZES)))
    return 0


if __name__ == '__main__':
    sys.exit(main())
