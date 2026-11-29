#!/usr/bin/env python3
"""Generate a Kindle cover (1600x2560 JPEG) from a title and an optional image.

Usage:
  python3 -I make_cover.py --title "..." [--subtitle "author · site"] [--image img.jpg|URL] -o cover.jpg

Layout: image fills the top ~55% (center-cropped), title + subtitle below on white.
Designed for e-ink: high contrast, large serif type, works in grayscale.
Requires Pillow. Needs a TTF font with Vietnamese glyphs (DejaVu/Noto/Times/Arial are searched).
"""
import argparse
import io
import os
import subprocess
import sys

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

W, H = 1600, 2560
MARGIN = 120

FONT_CANDIDATES = {
    "bold": [
        "/usr/share/fonts/truetype/dejavu/DejaVuSerif-Bold.ttf",
        "/usr/share/fonts/truetype/noto/NotoSerif-Bold.ttf",
        "/usr/share/fonts/opentype/noto/NotoSerif-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSerif-Bold.ttf",
        "/System/Library/Fonts/Supplemental/Times New Roman Bold.ttf",
        "/Library/Fonts/Times New Roman Bold.ttf",
        "C:/Windows/Fonts/timesbd.ttf",
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    ],
    "regular": [
        "/usr/share/fonts/truetype/dejavu/DejaVuSerif.ttf",
        "/usr/share/fonts/truetype/noto/NotoSerif-Regular.ttf",
        "/usr/share/fonts/opentype/noto/NotoSerif-Regular.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSerif-Regular.ttf",
        "/System/Library/Fonts/Supplemental/Times New Roman.ttf",
        "/Library/Fonts/Times New Roman.ttf",
        "C:/Windows/Fonts/times.ttf",
        "/System/Library/Fonts/Supplemental/Arial.ttf",
    ],
}


def font(kind, size):
    for p in FONT_CANDIDATES[kind]:
        if os.path.exists(p):
            return ImageFont.truetype(p, size)
    return ImageFont.load_default(size)


def load_image(src):
    if not src:
        return None
    try:
        if src.startswith("http"):
            data = subprocess.run(["curl", "-sSL", "--max-time", "30", src],
                                  capture_output=True, check=True).stdout
            return Image.open(io.BytesIO(data)).convert("RGB")
        return Image.open(src).convert("RGB")
    except Exception:  # noqa: BLE001
        return None


def fit_box(img, bw, bh):
    """Fill a bw x bh box. Images much wider than the box are shown whole (not cropped)
    over a blurred, darkened copy of themselves, so text inside screenshots is not cut off."""
    if img.width / img.height <= bw / bh * 1.15:
        return ImageOps.fit(img, (bw, bh), Image.LANCZOS)
    bg = ImageOps.fit(img, (bw, bh), Image.LANCZOS).filter(ImageFilter.GaussianBlur(40))
    bg = Image.blend(bg, Image.new("RGB", bg.size, "black"), 0.45)
    fg = img.resize((bw, round(img.height * bw / img.width)), Image.LANCZOS)
    bg.paste(fg, (0, (bh - fg.height) // 2))
    return bg


def wrap(draw, text, fnt, max_w):
    words, lines, cur = text.split(), [], ""
    for w in words:
        t = f"{cur} {w}".strip()
        if draw.textlength(t, font=fnt) <= max_w:
            cur = t
        else:
            if cur:
                lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    return lines


def fit_title(draw, text, max_w, max_h):
    """Largest font size whose wrapped title fits in the box."""
    for size in range(150, 50, -6):
        f = font("bold", size)
        lines = wrap(draw, text, f, max_w)
        lh = int(size * 1.25)
        if len(lines) * lh <= max_h:
            return f, lines, lh
    f = font("bold", 56)
    lines = wrap(draw, text, f, max_w)
    lh = 70
    max_lines = max_h // lh
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        lines[-1] = lines[-1].rstrip(" .,") + "…"
    return f, lines, lh


def make_cover(title, subtitle="", image=None, out="cover.jpg"):
    canvas = Image.new("RGB", (W, H), "white")
    draw = ImageDraw.Draw(canvas)
    img = load_image(image)

    if img:
        img_h = int(H * 0.55)
        canvas.paste(fit_box(img, W, img_h), (0, 0))
        text_top = img_h + 110
    else:
        draw.rectangle([0, 0, W, 60], fill="black")  # simple top band when there is no image
        text_top = int(H * 0.28)

    sub_f = font("regular", 58)
    sub_h = 90 if subtitle else 0
    box_h = H - text_top - MARGIN - sub_h - 60
    f, lines, lh = fit_title(draw, title, W - 2 * MARGIN, box_h)

    y = text_top
    for line in lines:
        draw.text((MARGIN, y), line, font=f, fill="black")
        y += lh

    y += 40
    draw.line([MARGIN, y, MARGIN + 240, y], fill="black", width=6)
    if subtitle:
        sub = subtitle
        while draw.textlength(sub, font=sub_f) > W - 2 * MARGIN and len(sub) > 4:
            sub = sub[:-2]
        if sub != subtitle:
            sub = sub.rstrip() + "…"
        draw.text((MARGIN, y + 40), sub, font=sub_f, fill="#333333")

    canvas.save(out, "JPEG", quality=88, optimize=True)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--title", required=True)
    ap.add_argument("--subtitle", default="")
    ap.add_argument("--image", default="")
    ap.add_argument("-o", "--out", default="cover.jpg")
    a = ap.parse_args()
    print(make_cover(a.title, a.subtitle, a.image, a.out))


if __name__ == "__main__":
    sys.exit(main())
