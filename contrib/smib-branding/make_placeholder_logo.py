#!/usr/bin/env python3
"""
Make the PLACEHOLDER SMIB logo, app icons and wallet splash screen (replaces Nexa's logo, which is theirs).
Replace with the real SMIB logo before release: put a square PNG (>= 1024 px) at contrib/smib-branding/logo.png
and run this script with --from logo.png to regenerate every size from it.

Writes: src/qt/res/icons/nexa.png (256 px app icon), src/qt/res/icons/nexa.ico (Windows, 16-256 px),
        src/qt/res/images/splashscreen.png (same size as before).
Needs python3-pil and fonts-dejavu-core.
"""
import argparse
import os

from PIL import Image, ImageDraw, ImageFont

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
RES = os.path.join(ROOT, "src", "qt", "res")
FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
BG = (16, 24, 32)        # near-black blue
ACCENT = (24, 196, 132)  # green
WHITE = (245, 247, 250)


def placeholder_logo(size=1024):
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    r = size // 5
    d.rounded_rectangle([0, 0, size - 1, size - 1], radius=r, fill=BG)
    w = size // 24  # accent ring
    m = size // 9
    d.ellipse([m, m, size - 1 - m, size - 1 - m], outline=ACCENT, width=w)
    font = ImageFont.truetype(FONT, int(size * 0.56))
    box = d.textbbox((0, 0), "S", font=font)
    tw, th = box[2] - box[0], box[3] - box[1]
    d.text(((size - tw) / 2 - box[0], (size - th) / 2 - box[1]), "S", font=font, fill=WHITE)
    return img


def splash(logo, size):
    w, h = size
    img = Image.new("RGB", (w, h), BG)
    d = ImageDraw.Draw(img)
    ls = int(min(w, h) * 0.42)
    img.paste(logo.resize((ls, ls), Image.LANCZOS), ((w - ls) // 2, int(h * 0.14)), logo.resize((ls, ls), Image.LANCZOS))
    font = ImageFont.truetype(FONT, max(18, h // 12))
    box = d.textbbox((0, 0), "SMIB", font=font)
    d.text(((w - (box[2] - box[0])) / 2, int(h * 0.14) + ls + h // 25), "SMIB", font=font, fill=WHITE)
    sub = ImageFont.truetype(FONT.replace("-Bold", ""), max(10, h // 30))
    s = "original NexaPow"
    box = d.textbbox((0, 0), s, font=sub)
    d.text(((w - (box[2] - box[0])) / 2, int(h * 0.14) + ls + h // 25 + h // 9), s, font=sub, fill=ACCENT)
    return img


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--from", dest="src", help="real logo PNG (square) to use instead of the placeholder")
    a = p.parse_args()
    logo = Image.open(a.src).convert("RGBA").resize((1024, 1024), Image.LANCZOS) if a.src else placeholder_logo()

    icon_png = os.path.join(RES, "icons", "nexa.png")
    old = Image.open(icon_png).size
    logo.resize(old, Image.LANCZOS).save(icon_png)
    logo.save(os.path.join(RES, "icons", "nexa.ico"),
              sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    sp = os.path.join(RES, "images", "splashscreen.png")
    splash(logo, Image.open(sp).size).save(sp)
    print("wrote", icon_png, old, "nexa.ico, splashscreen.png", Image.open(sp).size)


if __name__ == "__main__":
    main()
