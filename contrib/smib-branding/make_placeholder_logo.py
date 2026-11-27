#!/usr/bin/env python3
"""
Make the PLACEHOLDER SMIB logo, app icons and wallet splash screen (replaces Nexa's logo, which is theirs).
Replace with the real SMIB logo before release: put a square PNG (>= 1024 px) at contrib/smib-branding/logo.png
and run this script with --from logo.png to regenerate every size from it.

Writes: src/qt/res/icons/nexa.png (256 px app icon), src/qt/res/icons/nexa.ico (Windows, 16-256 px),
        src/qt/res/images/splashscreen.png (same size as before), and for the Windows installer and Linux
        desktop: share/pixmaps/nexa.ico, nsis-header.bmp (154x57), nsis-wizard.bmp (164x314), bitcoin16..512.png.
Needs python3-pil and fonts-dejavu-core.
"""
import argparse
import os

from PIL import Image, ImageDraw, ImageFont

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
RES = os.path.join(ROOT, "src", "qt", "res")
FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
SERIF = "/usr/share/fonts/truetype/dejavu/DejaVuSerif-Bold.ttf"
# Owner's choice 2026-11-27: "perfect ashlar" mark, Blue Lodge navy + gold. SMIB = "So mote it be".
BG = (15, 30, 56)          # deep navy (splash/installer background)
NAVY = (31, 58, 107)       # #1F3A6B, cube left face
NAVY_LIGHT = (44, 83, 149) # #2C5395, cube right face
ACCENT = (201, 162, 39)    # #C9A227, gold
WHITE = (245, 247, 250)
TAGLINE = "So mote it be"


def ashlar_logo(size=1024):
    """The perfect ashlar: an isometric cube (gold top, navy sides) with a gold serif S cut into the left face."""
    k = size / 1024
    P = lambda x, y: (x * k, y * k)
    T, R, C, L = P(512, 112), P(872, 302), P(512, 492), P(152, 302)
    Rb, Cb, Lb = P(872, 712), P(512, 902), P(152, 712)
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.polygon([L, C, Cb, Lb], fill=NAVY)
    d.polygon([C, R, Rb, Cb], fill=NAVY_LIGHT)
    d.polygon([T, R, C, L], fill=ACCENT)
    edge = max(2, int(6 * k))  # fine gold edges, like a dressed stone's arrises
    for a, b in ((L, C), (C, R), (C, Cb), (L, Lb), (R, Rb), (Lb, Cb), (Cb, Rb)):
        d.line([a, b], fill=ACCENT, width=edge)
    # S drawn flat, then sheared onto the left face (face spans dx=360, rises 190 over that, height 410)
    fw, fh = int(360 * k), int(410 * k)
    s_img = Image.new("RGBA", (fw, fh), (0, 0, 0, 0))
    sd = ImageDraw.Draw(s_img)
    try:
        font = ImageFont.truetype(SERIF, int(fh * 0.78))
    except OSError:
        font = ImageFont.truetype(FONT, int(fh * 0.78))
    box = sd.textbbox((0, 0), "S", font=font)
    sd.text(((fw - (box[2] - box[0])) / 2 - box[0], (fh - (box[3] - box[1])) / 2 - box[1]), "S", font=font, fill=ACCENT)
    slope = (C[1] - L[1]) / (C[0] - L[0])
    # output (x, y) -> source (u, v): u = x - Lx, v = y - Ly - slope * (x - Lx)
    sheared = s_img.transform((size, size), Image.AFFINE,
                              (1, 0, -L[0], -slope, 1, -L[1] + slope * L[0]), resample=Image.BICUBIC)
    return Image.alpha_composite(img, sheared)


def placeholder_logo(size=1024):
    """The first placeholder (dark rounded square, white S, ring). Kept for --style ring."""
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
    s = TAGLINE
    box = d.textbbox((0, 0), s, font=sub)
    d.text(((w - (box[2] - box[0])) / 2, int(h * 0.14) + ls + h // 25 + h // 9), s, font=sub, fill=ACCENT)
    return img


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--from", dest="src", help="real logo PNG (square) to use instead of the placeholder")
    p.add_argument("--style", choices=["ashlar", "ring"], default="ashlar", help="placeholder design (default ashlar)")
    a = p.parse_args()
    if a.src:
        logo = Image.open(a.src).convert("RGBA").resize((1024, 1024), Image.LANCZOS)
    else:
        logo = ashlar_logo() if a.style == "ashlar" else placeholder_logo()
    logo.save(os.path.join(os.path.dirname(os.path.abspath(__file__)), "logo-1024.png"))

    icon_png = os.path.join(RES, "icons", "nexa.png")
    old = Image.open(icon_png).size
    logo.resize(old, Image.LANCZOS).save(icon_png)
    logo.save(os.path.join(RES, "icons", "nexa.ico"),
              sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    sp = os.path.join(RES, "images", "splashscreen.png")
    splash(logo, Image.open(sp).size).save(sp)
    print("wrote", icon_png, old, "nexa.ico, splashscreen.png", Image.open(sp).size)

    # Windows installer (share/setup.nsi.in) icon and banners, and the Linux desktop icons
    pix = os.path.join(ROOT, "share", "pixmaps")
    logo.save(os.path.join(pix, "nexa.ico"),
              sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    installer_banner(logo, (154, 57)).save(os.path.join(pix, "nsis-header.bmp"))
    installer_side(logo, (164, 314)).save(os.path.join(pix, "nsis-wizard.bmp"))
    for s in (16, 24, 32, 64, 128, 256, 512):
        logo.resize((s, s), Image.LANCZOS).save(os.path.join(pix, f"bitcoin{s}.png"))
    print("wrote share/pixmaps: nexa.ico, nsis-header.bmp (154x57), nsis-wizard.bmp (164x314), bitcoin16..512.png")


def installer_banner(logo, size):
    """NSIS header (top right of the installer pages): white, logo + name. 24-bit BMP."""
    w, h = size
    img = Image.new("RGB", (w, h), (255, 255, 255))
    ls = h - 12
    img.paste(logo.resize((ls, ls), Image.LANCZOS), (w - ls - 8, 6), logo.resize((ls, ls), Image.LANCZOS))
    d = ImageDraw.Draw(img)
    font = ImageFont.truetype(FONT, 20)
    d.text((8, (h - 24) // 2), "SMIB", font=font, fill=BG)
    return img


def installer_side(logo, size):
    """NSIS welcome/finish side image: dark, logo + name. 24-bit BMP."""
    w, h = size
    img = Image.new("RGB", (w, h), BG)
    ls = int(w * 0.7)
    img.paste(logo.resize((ls, ls), Image.LANCZOS), ((w - ls) // 2, 40), logo.resize((ls, ls), Image.LANCZOS))
    d = ImageDraw.Draw(img)
    font = ImageFont.truetype(FONT, 26)
    box = d.textbbox((0, 0), "SMIB", font=font)
    d.text(((w - (box[2] - box[0])) / 2, 40 + ls + 20), "SMIB", font=font, fill=WHITE)
    sub = ImageFont.truetype(FONT.replace("-Bold", ""), 12)
    box = d.textbbox((0, 0), TAGLINE, font=sub)
    d.text(((w - (box[2] - box[0])) / 2, 40 + ls + 56), TAGLINE, font=sub, fill=ACCENT)
    return img


if __name__ == "__main__":
    main()
