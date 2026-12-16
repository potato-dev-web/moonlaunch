"""Free coin art: 512x512 PNG drawn with Pillow. Bold background + burst rays + a badge shape + ticker text.
Fully procedural: no copyrighted images, no photos of real people. Deterministic per ticker."""
import hashlib
import math
import os
import random
import time

from PIL import Image, ImageDraw, ImageFont

SIZE = 512
OUT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "art_out")
FONT_DIRS = [os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts"), "/usr/share/fonts/truetype/dejavu"]
FONT_NAMES = ["impact.ttf", "ariblk.ttf", "arialbd.ttf", "DejaVuSans-Bold.ttf"]
PALETTES = [  # (background, rays, badge, text, outline)
    ("#ff3b6b", "#ff7a99", "#ffe600", "#ffffff", "#1a1a1a"),
    ("#00c2ff", "#66dcff", "#ff4d00", "#ffffff", "#0b1d2a"),
    ("#7a2cff", "#a46bff", "#00ff9d", "#ffffff", "#150a2e"),
    ("#ff9500", "#ffbf5e", "#2b2bff", "#ffffff", "#2a1500"),
    ("#00d26a", "#5ff0a3", "#ff2e63", "#ffffff", "#062b17"),
    ("#ffd400", "#ffe766", "#e6007a", "#ffffff", "#2a2400"),
]


def _font(size: int):
    for d in FONT_DIRS:
        for n in FONT_NAMES:
            p = os.path.join(d, n)
            if os.path.exists(p):
                return ImageFont.truetype(p, size)
    return ImageFont.load_default()


def _star(cx, cy, r_out, r_in, points, rot=0.0):
    pts = []
    for i in range(points * 2):
        r = r_out if i % 2 == 0 else r_in
        a = rot + math.pi * i / points
        pts.append((cx + r * math.cos(a), cy + r * math.sin(a)))
    return pts


EMOJI_FONT = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts", "seguiemj.ttf")


def _emoji_font(size: int):
    try:
        return ImageFont.truetype(EMOJI_FONT, size)
    except OSError:
        return None


def _clean_emoji(e) -> str | None:
    """One short non-ASCII symbol from the scorer (e.g. a gorilla emoji), else None."""
    e = str(e or "").replace("\ufe0f", "").replace("\ufe0e", "").strip()   # variation selectors shift the glyph
    return e if e and len(e) <= 8 and not any(ch.isascii() for ch in e) else None


def _short(s: str, n: int) -> str:
    """Cut at a word boundary, never mid-word."""
    if len(s) <= n:
        return s
    cut = s[:n].rsplit(" ", 1)[0]
    return cut if cut else s[:n]


def _fit(d, text: str, max_w: int, start: int, low: int = 18):
    size = start
    while size > low:
        f = _font(size)
        if d.textlength(text, font=f) <= max_w:
            return f
        size -= 2
    return _font(low)


def make(ticker: str, name: str = "", seed_extra: str = "", emoji: str | None = None) -> str:
    """Render the image and return its file path. With an emoji (the mascot picked by the scorer) the mascot is the
    hero of the picture and the ticker sits under it; without one, the ticker fills the badge."""
    ticker = (ticker or "MEME").upper()[:6]
    h = int(hashlib.sha256((ticker + seed_extra).encode()).hexdigest(), 16)
    rnd = random.Random(h)
    bg, rays, badge, fg, outline = PALETTES[h % len(PALETTES)]
    img = Image.new("RGB", (SIZE, SIZE), bg)
    d = ImageDraw.Draw(img)
    cx = cy = SIZE // 2

    n = rnd.choice([12, 16, 20])          # burst rays
    off = rnd.random() * math.pi
    for i in range(n):
        if i % 2:
            continue
        a0 = off + 2 * math.pi * i / n
        a1 = off + 2 * math.pi * (i + 1) / n
        d.polygon([(cx, cy), (cx + 600 * math.cos(a0), cy + 600 * math.sin(a0)),
                   (cx + 600 * math.cos(a1), cy + 600 * math.sin(a1))], fill=rays)

    shape = rnd.choice(["circle", "star", "burst", "diamond"])   # badge behind the text
    r = 215
    if shape == "circle":
        d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=badge, outline=outline, width=14)
    elif shape == "star":
        d.polygon(_star(cx, cy, r + 25, r - 70, 5, -math.pi / 2), fill=badge, outline=outline, width=12)
    elif shape == "burst":
        d.polygon(_star(cx, cy, r + 30, r - 25, 14, rnd.random()), fill=badge, outline=outline, width=12)
    else:
        d.polygon([(cx, cy - r - 20), (cx + r + 20, cy), (cx, cy + r + 20), (cx - r - 20, cy)],
                  fill=badge, outline=outline, width=14)

    emoji = _clean_emoji(emoji)
    ef = _emoji_font(230) if emoji else None
    if ef is not None:
        # mascot: big color emoji on the badge, ticker in a bold band underneath
        layer = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))   # transparent layer: emoji alpha blends correctly
        ImageDraw.Draw(layer).text((cx, cy - 60), emoji, font=ef, embedded_color=True, anchor="mm", fill="#3a3a3a")
        img.paste(layer, (0, 0), layer)
        d = ImageDraw.Draw(img)
        label = f"${ticker}"
        f = _fit(d, label, 400, 104, 50)
        d.text((cx, cy + 122), label, font=f, fill=fg, anchor="mm", stroke_width=9, stroke_fill=outline)
        if name:
            nm = _short(name.upper(), 34)
            sf = _fit(d, nm, SIZE - 30, 34)
            d.rectangle([0, SIZE - 52, SIZE, SIZE], fill=outline)
            d.text((cx, SIZE - 26), nm, font=sf, fill=badge, anchor="mm")
        os.makedirs(OUT_DIR, exist_ok=True)
        path = os.path.join(OUT_DIR, f"{ticker}_{h % 10_000:04d}.png")
        img.save(path, "PNG")
        return path

    # ticker text, auto-fitted to the badge width, with a heavy outline
    size = 230
    while size > 40:
        f = _font(size)
        w = d.textlength(f"${ticker}" if len(ticker) <= 4 else ticker, font=f)
        if w <= 360:
            break
        size -= 6
    label = f"${ticker}" if len(ticker) <= 4 else ticker
    d.text((cx, cy), label, font=f, fill=fg, anchor="mm", stroke_width=max(6, size // 14), stroke_fill=outline)

    # small name strip at the bottom
    if name:
        nm = _short(name.upper(), 34)
        sf = _fit(d, nm, SIZE - 30, 34)
        d.rectangle([0, SIZE - 64, SIZE, SIZE], fill=outline)
        d.text((cx, SIZE - 32), nm, font=sf, fill=badge, anchor="mm")

    os.makedirs(OUT_DIR, exist_ok=True)
    path = os.path.join(OUT_DIR, f"{ticker}_{h % 10_000:04d}.png")
    img.save(path, "PNG")
    return path


def from_post(src: str, ticker: str) -> str | None:
    """Coin picture = the post's own image (scorer said it IS the meme and has no real person/logo/character):
    center-cropped to a square, 512x512, no text on it."""
    try:
        im = Image.open(src).convert("RGB")
    except Exception:
        return None
    w, h = im.size
    if max(w, h) / min(w, h) <= 1.15:          # already about square: simple crop
        side = min(w, h)
        im = im.crop(((w - side) // 2, (h - side) // 2, (w - side) // 2 + side, (h - side) // 2 + side)).resize((SIZE, SIZE))
    else:                                       # wide/tall: keep the WHOLE picture (the joke is often at an edge)
        from PIL import ImageFilter, ImageEnhance
        k = SIZE / max(w, h)
        fg = im.resize((max(1, int(w * k)), max(1, int(h * k))))
        k2 = SIZE / min(w, h)
        bg = im.resize((int(w * k2) + 1, int(h * k2) + 1))
        bx, by = (bg.width - SIZE) // 2, (bg.height - SIZE) // 2
        bg = bg.crop((bx, by, bx + SIZE, by + SIZE)).filter(ImageFilter.GaussianBlur(18))
        bg = ImageEnhance.Brightness(bg).enhance(0.6)
        bg.paste(fg, ((SIZE - fg.width) // 2, (SIZE - fg.height) // 2))
        im = bg
    os.makedirs(OUT_DIR, exist_ok=True)
    path = os.path.join(OUT_DIR, f"{(ticker or 'MEME').upper()[:6]}_post_{int(time.time())}.png")
    im.save(path, "PNG")
    return path


SOFT_BG = ["#ffe8a3", "#bfe6ff", "#ffd1dc", "#c8f7c5", "#e3d4ff", "#ffd8b1", "#d6f5f2", "#f2f2f2"]


def make_clean(ticker: str, emoji: str) -> str | None:
    """Fallback coin picture in the trenches' style: one soft background colour, the mascot big and centred, no text
    (the platform already shows name and ticker beside the picture). None if the emoji can't be drawn."""
    e, ef = _clean_emoji(emoji), _emoji_font(330)
    if not e or ef is None:
        return None
    h = int(hashlib.sha256(((ticker or "") + e).encode()).hexdigest(), 16)
    img = Image.new("RGB", (SIZE, SIZE), SOFT_BG[h % len(SOFT_BG)])
    shadow = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
    ImageDraw.Draw(shadow).ellipse([116, 400, 396, 440], fill=(0, 0, 0, 40))     # soft ground shadow
    img.paste(shadow, (0, 0), shadow)
    layer = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
    ImageDraw.Draw(layer).text((SIZE // 2, SIZE // 2 - 10), e, font=ef, embedded_color=True, anchor="mm", fill="#3a3a3a")
    img.paste(layer, (0, 0), layer)
    os.makedirs(OUT_DIR, exist_ok=True)
    path = os.path.join(OUT_DIR, f"{(ticker or 'MEME').upper()[:6]}_clean_{h % 10_000:04d}.png")
    img.save(path, "PNG")
    return path


def coin_image(sc: dict) -> str:
    """The picture a launch would use: the post image when the scorer approved it, else generated mascot art
    labelled with the literal caption (what it is), not a joke."""
    pi = sc.get("post_image")
    if pi and os.path.exists(pi):
        return pi
    return (make_clean(sc.get("ticker"), sc.get("emoji"))
            or make(sc.get("ticker"), sc.get("caption") or sc.get("name"), emoji=sc.get("emoji")))
