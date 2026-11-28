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


def coin_logo(size=1024, stroke=0.022, icon=False):
    """Owner's choice 2026-11-28 (concept "A1, carved serif"): the ashlar on a navy coin with a gold rim; the cube
    is gold (light top, mid left, dark right) with a navy serif S carved into the left face in perspective.
    Drawn at 4x and scaled down for smooth edges."""
    big = size * 4
    k = big / 1024
    P = lambda x, y: (x * k, y * k)
    img = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.ellipse([P(12, 12), P(1012, 1012)], fill=BG)                                   # coin
    d.ellipse([P(30, 30), P(994, 994)], outline=ACCENT, width=int((60 if icon else 34) * k))  # gold rim
    if not icon:
        d.ellipse([P(96, 96), P(928, 928)], outline=ACCENT, width=int(6 * k))        # fine inner ring
    # tiny icons: no inner ring and a bigger block, so the S gets more pixels
    g = 1.22 if icon else 1.0
    Q = lambda x, y: P(512 + (x - 512) * g, 502 + (y - 502) * g)
    T, R, C, L = Q(512, 182), Q(800, 336), Q(512, 490), Q(224, 336)
    Rb, Cb, Lb = Q(800, 668), Q(512, 822), Q(224, 668)
    d.polygon([L, C, Cb, Lb], fill=(201, 162, 39))       # left face  #C9A227
    d.polygon([C, R, Rb, Cb], fill=(156, 125, 22))       # right face #9C7D16
    d.polygon([T, R, C, L], fill=(227, 200, 102))        # top        #E3C866
    # S drawn flat, then sheared onto the left face (same method as the ashlar placeholder)
    fw, fh = int(C[0] - L[0]), int(Lb[1] - L[1])
    s_img = Image.new("RGBA", (fw, fh), (0, 0, 0, 0))
    sd = ImageDraw.Draw(s_img)
    try:
        font = ImageFont.truetype(SERIF.replace("-Bold", ""), int(fh * 0.74))
    except OSError:
        font = ImageFont.truetype(SERIF, int(fh * 0.74))
    sw = max(1, int(fh * stroke))  # thickens the classic serif S (owner: "slightly bolder"); more for tiny icons
    box = sd.textbbox((0, 0), "S", font=font, stroke_width=sw)
    sd.text(((fw - (box[2] - box[0])) / 2 - box[0], (fh - (box[3] - box[1])) / 2 - box[1]), "S", font=font, fill=BG,
            stroke_width=sw, stroke_fill=BG)
    slope = (C[1] - L[1]) / (C[0] - L[0])
    sheared = s_img.transform((big, big), Image.AFFINE,
                              (1, 0, -L[0], -slope, 1, -L[1] + slope * L[0]), resample=Image.BICUBIC)
    img = Image.alpha_composite(img, sheared)
    return img.resize((size, size), Image.LANCZOS)


SMALL = 48  # icons this size and smaller use the heavier S


def sized(logo, small, s):
    """The logo at s x s px: the heavier-S version for tiny icons."""
    return (small if s <= SMALL else logo).resize((s, s), Image.LANCZOS)


def save_ico(logo, small, path, sizes=(16, 24, 32, 48, 64, 128, 256)):
    imgs = [sized(logo, small, s) for s in sizes]
    imgs[-1].save(path, format="ICO", sizes=[(s, s) for s in sizes], append_images=imgs[:-1])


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
    p.add_argument("--style", choices=["coin", "ashlar", "ring"], default="coin",
                   help="design (default coin = the chosen SMIB logo; ashlar/ring = old placeholders)")
    p.add_argument("--preview", metavar="PNG", help="only write the 1024 px logo to this file (changes nothing else)")
    a = p.parse_args()
    if a.src:
        logo = Image.open(a.src).convert("RGBA").resize((1024, 1024), Image.LANCZOS)
    else:
        logo = {"coin": coin_logo, "ashlar": ashlar_logo, "ring": placeholder_logo}[a.style]()
    small = coin_logo(stroke=0.04, icon=True) if (a.style == "coin" and not a.src) else logo
    if a.preview:
        logo.save(a.preview)
        # also a strip of the small icon sizes, enlarged 4x so they can be judged by eye
        strip = Image.new("RGBA", (4 * (16 + 24 + 32 + 48) + 50, 4 * 48 + 20), (255, 255, 255, 255))
        x = 10
        for s in (16, 24, 32, 48):
            im = sized(logo, small, s).resize((4 * s, 4 * s), Image.NEAREST)
            strip.paste(im, (x, 10), im)
            x += 4 * s + 10
        strip.save(a.preview.replace(".png", "-small-icons.png"))
        print("preview written:", a.preview, "and the small-icon strip")
        return
    logo.save(os.path.join(os.path.dirname(os.path.abspath(__file__)), "logo-1024.png"))

    icon_png = os.path.join(RES, "icons", "nexa.png")
    old = Image.open(icon_png).size
    sized(logo, small, old[0]).save(icon_png)
    save_ico(logo, small, os.path.join(RES, "icons", "nexa.ico"))
    sp = os.path.join(RES, "images", "splashscreen.png")
    splash(logo, Image.open(sp).size).save(sp)
    print("wrote", icon_png, old, "nexa.ico, splashscreen.png", Image.open(sp).size)

    # Windows installer (share/setup.nsi.in) icon and banners, and the Linux desktop icons
    pix = os.path.join(ROOT, "share", "pixmaps")
    save_ico(logo, small, os.path.join(pix, "nexa.ico"))
    installer_banner(small, (154, 57)).save(os.path.join(pix, "nsis-header.bmp"))
    installer_side(logo, (164, 314)).save(os.path.join(pix, "nsis-wizard.bmp"))
    for s in (16, 24, 32, 64, 128, 256, 512):
        sized(logo, small, s).save(os.path.join(pix, f"bitcoin{s}.png"))
    print("wrote share/pixmaps: nexa.ico, nsis-header.bmp (154x57), nsis-wizard.bmp (164x314), bitcoin16..512.png")

    # website and pool site
    web = os.path.join(ROOT, "website")
    sized(logo, small, 512).save(os.path.join(web, "img", "logo-512.png"))
    sized(logo, small, 180).save(os.path.join(web, "img", "apple-touch-icon.png"))
    imgs = [sized(logo, small, s) for s in (16, 32, 48)]
    imgs[-1].save(os.path.join(web, "favicon.ico"), format="ICO", sizes=[(16, 16), (32, 32), (48, 48)],
                  append_images=imgs[:-1])
    pool_logo = os.path.join(ROOT, "contrib", "smib-bridge", "web", "logo.png")
    ps = Image.open(pool_logo).size[0] if os.path.exists(pool_logo) else 256
    sized(logo, small, ps).save(pool_logo)
    print(f"wrote website/img/logo-512.png, apple-touch-icon.png (180), favicon.ico, pool web/logo.png ({ps})")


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
