#!/usr/bin/env python3
"""SMIB 'How to mine SMIB' explainer video: renders frames with Pillow and pipes them to ffmpeg."""
import math
import os
import subprocess
import sys

from PIL import Image, ImageDraw, ImageFilter, ImageFont

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = sys.argv[1] if len(sys.argv) > 1 else os.path.join(HERE, "smib-how-to-mine.mp4")
PREVIEW = os.environ.get("PREVIEW")  # e.g. "3,15,30": save PNGs at these seconds instead of a video

W, H, FPS = 1920, 1080, 30
BG, BG2, PANEL, NAVY2 = (15, 30, 56), (20, 40, 73), (24, 48, 90), (44, 83, 149)
GOLD, GOLD2, TEXT, MUTED = (201, 162, 39), (227, 200, 102), (232, 236, 244), (169, 182, 206)
GREEN = (74, 222, 128)

FD = "/usr/share/fonts/opentype/inter/"
def font(name, size):
    return ImageFont.truetype(FD + name, size)
def mono(size, bold=False):
    return ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSansMono%s.ttf" % ("-Bold" if bold else ""), size)

F_TITLE = font("Inter-Bold.otf", 96)
F_H1 = font("Inter-Bold.otf", 64)
F_H2 = font("Inter-SemiBold.otf", 44)
F_BODY = font("Inter-Regular.otf", 38)
F_SMALL = font("Inter-Regular.otf", 30)
F_TAG = font("Inter-SemiBold.otf", 28)
F_MONO = mono(36)
F_MONO_B = mono(40, True)

LOGO = Image.open(os.path.expanduser("~/nexa/website/img/logo-512.png")).convert("RGBA")
POOL = Image.open(os.path.join(HERE, "pool.png")).convert("RGBA")


def ease(x):
    x = max(0.0, min(1.0, x))
    return 1 - (1 - x) ** 3


# ---------- background (precomputed) ----------
def make_bg():
    bg = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(bg)
    for y in range(H):  # soft vertical gradient
        k = y / H
        c = tuple(int(BG[i] * (1 - k) + BG2[i] * k) for i in range(3))
        d.line([(0, y), (W, y)], fill=c)
    glow = Image.new("L", (W, H), 0)
    ImageDraw.Draw(glow).ellipse([W - 900, -500, W + 300, 500], fill=60)
    glow = glow.filter(ImageFilter.GaussianBlur(160))
    bg.paste(Image.new("RGB", (W, H), NAVY2), (0, 0), glow)
    return bg.convert("RGBA")


BGIMG = make_bg()


# ---------- element helpers ----------
def text_img(txt, f, color, maxw=None, spacing=12):
    """Render (wrapped) text to a transparent image."""
    lines = []
    for para in txt.split("\n"):
        if maxw is None:
            lines.append(para)
            continue
        words, cur = para.split(" "), ""
        for w in words:
            t = (cur + " " + w).strip()
            if f.getlength(t) <= maxw or not cur:
                cur = t
            else:
                lines.append(cur)
                cur = w
        lines.append(cur)
    asc, desc = f.getmetrics()
    lh = asc + desc + spacing
    wid = int(max(f.getlength(l) for l in lines)) + 4
    img = Image.new("RGBA", (wid, lh * len(lines)), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    for i, l in enumerate(lines):
        d.text((0, i * lh), l, font=f, fill=color)
    return img


def with_alpha(img, a):
    if a >= 1:
        return img
    r, g, b, al = img.split()
    al = al.point(lambda v: int(v * a))
    return Image.merge("RGBA", (r, g, b, al))


def put(frame, img, x, y, t, t_in, dur=0.6, dy=28, alpha_mult=1.0):
    """Fade + slide an element in at time t_in (seconds, scene-relative)."""
    k = ease((t - t_in) / dur)
    if k <= 0:
        return
    frame.alpha_composite(with_alpha(img, k * alpha_mult), (int(x), int(y + (1 - k) * dy)))


def rrect(size, r, fill, outline=None, width=2):
    img = Image.new("RGBA", size, (0, 0, 0, 0))
    ImageDraw.Draw(img).rounded_rectangle([0, 0, size[0] - 1, size[1] - 1], r, fill=fill, outline=outline, width=width)
    return img


def step_badge(n, label):
    pill = rrect((300, 64), 32, GOLD + (255,))
    d = ImageDraw.Draw(pill)
    t = "STEP %d" % n if n else label
    d.text((150, 32), t, font=F_TAG, fill=BG, anchor="mm")
    return pill


def header(frame, t, n, title, sub=None):
    put(frame, step_badge(n, "") if n else rrect((1, 1), 0, (0, 0, 0, 0)), 140, 110, t, 0.1)
    put(frame, text_img(title, F_H1, TEXT), 140, 200, t, 0.25)
    if sub:
        put(frame, text_img(sub, F_BODY, MUTED, maxw=1500), 140, 295, t, 0.45)


def footer(frame):
    small = LOGO.resize((54, 54), Image.LANCZOS)
    frame.alpha_composite(small, (W - 140 - 54 - 230, H - 100))
    ImageDraw.Draw(frame).text((W - 140 - 220, H - 73), "smibcoin.com", font=F_SMALL, fill=MUTED, anchor="lm")


def bullet_list(frame, t, items, x, y, t0, gap=92, icon="dot", f=F_BODY, maxw=1450):
    for i, it in enumerate(items):
        ti = t0 + i * 0.35
        if icon == "check":
            ic = rrect((46, 46), 12, GOLD + (255,))
            ImageDraw.Draw(ic).line([(11, 24), (20, 33), (36, 14)], fill=BG, width=6, joint="curve")
            put(frame, ic, x, y + i * gap + 2, t, ti)
        else:
            ic = Image.new("RGBA", (22, 22), (0, 0, 0, 0))
            ImageDraw.Draw(ic).ellipse([0, 0, 21, 21], fill=GOLD)
            put(frame, ic, x + 10, y + i * gap + 14, t, ti)
        put(frame, text_img(it, f, TEXT, maxw=maxw), x + 74, y + i * gap, t, ti)


# ---------- scenes: (duration seconds, draw(frame, t)) ----------
def s_intro(fr, t):
    k = ease(t / 0.9)
    size = int(300 * (0.85 + 0.15 * k))
    lg = LOGO.resize((size, size), Image.LANCZOS)
    fr.alpha_composite(with_alpha(lg, k), ((W - size) // 2, 150 + (300 - size) // 2))
    ti = text_img("How to mine SMIB", F_TITLE, TEXT)
    put(fr, ti, (W - ti.width) // 2, 500, t, 0.5)
    su = text_img("Matchbox  ·  INIBOX  ·  DragonBall A21  ·  GPU", F_H2, GOLD2)
    put(fr, su, (W - su.width) // 2, 640, t, 0.9)
    s2 = text_img("Set up in about 5 minutes", F_BODY, MUTED)
    put(fr, s2, (W - s2.width) // 2, 730, t, 1.3)


def s_need(fr, t):
    header(fr, t, 0, "What you need")
    bullet_list(fr, t, [
        "A NexaPow miner: Matchbox, INIBOX, DragonBall A21, or a GPU rig",
        "A SMIB address to receive your coins",
        "Your miner connected to the internet",
    ], 150, 340, 0.6, gap=110, icon="check")
    footer(fr)


def s_address(fr, t):
    header(fr, t, 1, "Get a SMIB address",
           "Download the SMIB wallet from smibcoin.com (released on launch day, Jan 9) and copy a receiving address.")
    box = rrect((1640, 150), 22, PANEL + (255,), outline=NAVY2 + (255,))
    put(fr, box, 140, 470, t, 1.0)
    put(fr, text_img("Your address looks like this:", F_SMALL, MUTED), 180, 488, t, 1.1)
    addr = "smib:nqtsq5g5...your-address...x7k2"
    n = int(max(0, (t - 1.5) * 22))
    ImageDraw.Draw(fr).text((180, 545), addr[:n], font=F_MONO_B, fill=GOLD2) if t > 1.5 else None
    warn = rrect((1640, 110), 22, (60, 40, 20, 255), outline=GOLD + (255,))
    d = ImageDraw.Draw(warn)
    d.text((40, 55), "Keep your seed phrase secret. SMIB will never ask for it.", font=F_BODY, fill=GOLD2, anchor="lm")
    put(fr, warn, 140, 680, t, 3.2)
    footer(fr)


def s_open(fr, t):
    header(fr, t, 2, "Open your miner's settings",
           "Type your miner's IP address into a web browser and log in. Find the IP in your router or the miner's app.")
    bar = rrect((1640, 90), 45, (255, 255, 255, 235))
    d = ImageDraw.Draw(bar)
    d.text((50, 45), "http://192.168.1.50", font=F_MONO, fill=(40, 40, 40), anchor="lm")
    put(fr, bar, 140, 480, t, 1.0)
    path = text_img("Then open:  Settings  ›  Pools  (or Miner Configuration)", F_H2, TEXT)
    put(fr, path, 140, 640, t, 1.8)
    note = text_img("The menu names differ a little between models.", F_SMALL, MUTED)
    put(fr, note, 140, 720, t, 2.4)
    footer(fr)


FIELDS = [
    ("Pool URL", "stratum+tcp://pool.smibcoin.com:7350"),
    ("Worker", "smib:nqtsq5g5...your-address.rig1"),
    ("Password", "x"),
]


def s_pool(fr, t):
    header(fr, t, 3, "Enter the SMIB pool", None)
    card = rrect((1640, 560), 26, PANEL + (255,), outline=NAVY2 + (255,))
    put(fr, card, 140, 310, t, 0.4)
    if t < 0.6:
        return
    d = ImageDraw.Draw(fr)
    start = 1.0
    for i, (label, val) in enumerate(FIELDS):
        y = 350 + i * 165
        d.text((190, y), label, font=F_TAG, fill=MUTED)
        t_i = start + i * 2.4
        active = t_i <= t < t_i + 2.4
        box_col = GOLD if active else NAVY2
        d.rounded_rectangle([190, y + 45, 1730, y + 125], 14, fill=(11, 22, 42), outline=box_col, width=3)
        n = int(max(0, (t - t_i) * 26))
        shown = val[:n]
        d.text((220, y + 85), shown, font=F_MONO, fill=TEXT, anchor="lm")
        if active and int(t * 2) % 2 == 0:
            cx = 220 + F_MONO.getlength(shown) + 4
            d.line([(cx, y + 65), (cx, y + 105)], fill=GOLD2, width=3)
    tip = text_img("Worker = your SMIB address + a dot + any rig name.  Password can be anything (use x).",
                   F_SMALL, GOLD2, maxw=1640)
    put(fr, tip, 140, 900, t, start + 3 * 2.4)
    footer(fr)


def s_check(fr, t):
    header(fr, t, 4, "Save, then check the pool",
           "Open pool.smibcoin.com and paste your address under \"Check my miner\".")
    # pool screenshot in a framed card with a slow zoom
    k = ease((t - 0.8) / 0.8)
    if k > 0:
        z = 1.0 + 0.05 * min(1, max(0, t - 0.8) / 8)
        sw, sh = int(1240 * z), int(775 * z)
        shot = POOL.resize((sw, sh), Image.LANCZOS).crop((0, 0, 1240, 640))
        frame_img = Image.new("RGBA", (1260, 660), GOLD + (255,))
        frame_img.paste(shot, (10, 10))
        mask = Image.new("L", frame_img.size, 0)
        ImageDraw.Draw(mask).rounded_rectangle([0, 0, 1259, 659], 20, fill=255)
        frame_img.putalpha(mask)
        fr.alpha_composite(with_alpha(frame_img, k), (140, int(375 + (1 - k) * 30)))
    put(fr, text_img("What you'll see", F_TAG, GOLD2), 1450, 395, t, 1.6)
    bullet_list(fr, t, ["Hashrate in a few minutes", "Your rigs by name", "Blocks you helped find"],
                1440, 460, 2.0, gap=80, f=F_SMALL, maxw=400)
    footer(fr)


def s_pay(fr, t):
    header(fr, t, 0, "How you get paid")
    bullet_list(fr, t, [
        "PPLNS: rewards are shared by the work you actually did",
        "Pool fee 2%. Paid automatically to your SMIB address",
        "New coins mature after 180 blocks (about 6 hours)",
        "Minimum payout: 1,000 SMIB",
    ], 150, 330, 0.5, gap=105, icon="check")
    footer(fr)


def s_outro(fr, t):
    k = ease(t / 0.8)
    lg = LOGO.resize((200, 200), Image.LANCZOS)
    fr.alpha_composite(with_alpha(lg, k), ((W - 200) // 2, 110))
    a = text_img("Mainnet launch: January 9, 2027 · 17:00 UTC", F_H1, TEXT)
    put(fr, a, (W - a.width) // 2, 350, t, 0.4)
    b = text_img("Fair launch · No premine · No dev fee · Original NexaPow", F_H2, GOLD2)
    put(fr, b, (W - b.width) // 2, 450, t, 0.8)
    links = [("Website", "smibcoin.com"), ("Pool", "pool.smibcoin.com"),
             ("Discord", "discord.gg/4juM23BZm"), ("Telegram", "t.me/smibcoin")]
    for i, (lab, url) in enumerate(links):
        x, y = 620, 560 + i * 72
        put(fr, text_img(lab, F_TAG, MUTED), x, y + 8, t, 1.2 + i * 0.2)
        put(fr, text_img(url, F_H2, TEXT), x + 200, y, t, 1.2 + i * 0.2)
    m = text_img("So mote it be.", font("Inter-SemiBold.otf", 52), GOLD)
    put(fr, m, (W - m.width) // 2, 900, t, 2.4)


SCENES = [(5.0, s_intro), (6.5, s_need), (8.5, s_address), (8.0, s_open), (11.5, s_pool),
          (10.0, s_check), (8.0, s_pay), (8.0, s_outro)]
FADE = 0.45


def render(t_global):
    acc = 0.0
    for dur, fn in SCENES:
        if t_global < acc + dur or fn is SCENES[-1][1]:
            t = t_global - acc
            fr = BGIMG.copy()
            fn(fr, t)
            # fade from/to background at scene edges (not at the very start)
            a = 1.0
            if acc > 0 and t < FADE:
                a = t / FADE
            if t > dur - FADE and fn is not SCENES[-1][1]:
                a = min(a, (dur - t) / FADE)
            if t > dur - 0.8 and fn is SCENES[-1][1]:
                a = min(a, max(0.0, (dur - t) / 0.8))
            if a < 1:
                fr = Image.blend(BGIMG, fr, max(0.0, a))
            return fr.convert("RGB")
        acc += dur


TOTAL = sum(d for d, _ in SCENES)

if PREVIEW:
    for s in PREVIEW.split(","):
        render(float(s)).save(os.path.join(HERE, "preview_%05.1f.png" % float(s)))
    print("previews saved")
    sys.exit(0)

cmd = ["ffmpeg", "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", "%dx%d" % (W, H),
       "-r", str(FPS), "-i", "-", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo", "-shortest",
       "-c:v", "libx264", "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p",
       "-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart", OUT]
p = subprocess.Popen(cmd, stdin=subprocess.PIPE)
n = int(TOTAL * FPS)
for i in range(n):
    p.stdin.write(render(i / FPS).tobytes())
    if i % 300 == 0:
        print("frame %d/%d" % (i, n), flush=True)
p.stdin.close()
p.wait()
print("done", OUT, "%.1fs" % TOTAL)
