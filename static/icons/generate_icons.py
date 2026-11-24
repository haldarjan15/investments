"""One-off script that renders the PWA icon set from the nav bar's ₹ mark.

Regenerate after a brand/color change:
    py static/icons/generate_icons.py
Requires Pillow (dev-only; not a runtime dependency of the app).
"""
from __future__ import annotations

import os

from PIL import Image, ImageDraw, ImageFont

ACCENT = (79, 70, 229)          # --accent, indigo-600
ACCENT_STRONG = (67, 56, 202)   # --accent-strong, indigo-700
WHITE = (255, 255, 255)

HERE = os.path.dirname(os.path.abspath(__file__))


def _font(size: int) -> ImageFont.FreeTypeFont:
    candidates = [
        r"C:\Windows\Fonts\segoeuib.ttf",
        r"C:\Windows\Fonts\arialbd.ttf",
        r"C:\Windows\Fonts\arial.ttf",
    ]
    for path in candidates:
        if os.path.exists(path):
            return ImageFont.truetype(path, size)
    return ImageFont.load_default()


def render(size: int, *, pad_frac: float = 0.0, corner_frac: float = 0.22) -> Image.Image:
    """Render the ₹ glyph on a rounded indigo square. pad_frac shrinks the
    glyph+square inward, leaving transparent margin (used for maskable icons
    so Android's circular crop doesn't clip the mark)."""
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    inset = int(size * pad_frac)
    box = [inset, inset, size - inset, size - inset]
    radius = int((box[2] - box[0]) * corner_frac)

    for y in range(box[1], box[3]):
        t = (y - box[1]) / max(1, (box[3] - box[1]))
        r = int(ACCENT[0] + (ACCENT_STRONG[0] - ACCENT[0]) * t)
        g = int(ACCENT[1] + (ACCENT_STRONG[1] - ACCENT[1]) * t)
        b = int(ACCENT[2] + (ACCENT_STRONG[2] - ACCENT[2]) * t)
        draw.line([(box[0], y), (box[2], y)], fill=(r, g, b, 255))

    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).rounded_rectangle(box, radius=radius, fill=255)
    out = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    out.paste(img, (0, 0), mask)

    glyph_size = int((box[2] - box[0]) * 0.56)
    font = _font(glyph_size)
    draw = ImageDraw.Draw(out)
    text = "\u20b9"
    bbox = draw.textbbox((0, 0), text, font=font)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    cx, cy = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
    draw.text((cx - tw / 2 - bbox[0], cy - th / 2 - bbox[1]), text, font=font, fill=WHITE)
    return out


def main() -> None:
    plain_sizes = [16, 32, 180, 192, 512]
    for size in plain_sizes:
        render(size, pad_frac=0.0).save(os.path.join(HERE, f"icon-{size}.png"))

    # Maskable variant: keep the glyph inside Android's safe zone (~80% circle).
    render(512, pad_frac=0.12).save(os.path.join(HERE, "icon-512-maskable.png"))

    print("Wrote icons to", HERE)


if __name__ == "__main__":
    main()
