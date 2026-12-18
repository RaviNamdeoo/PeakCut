"""Turns a time range into a vertical clip: 9:16 layout, bouncy word captions, hook title, cover."""
import colorsys
import re
import shutil
import subprocess
import tempfile
import traceback
from pathlib import Path

from . import cinematic_glow, config, framed_split, light_sweep, roman, sapphire_italic, split, templates, text_overlay, video_filters
from .media import NO_WINDOW, run

W, H = config.OUT_W, config.OUT_H

# ASS colours are &HBBGGRR. `size` is the ASS font size (line height); _Font turns it into real pixels.
STYLES = {
    "bounce": {"label": "Bounce", "font": "Poppins ExtraBold", "size": 132, "base": "FFFFFF", "active": "00F0FF",
               "strong": "FFFFFF", "outline": 7, "pop": 112, "upper": True, "per": 3},
    "hype": {"label": "Hype", "font": "Anton", "size": 152, "base": "FFFFFF", "active": "3C3CFF",
             "strong": "00D7FF", "outline": 7, "pop": 114, "upper": True, "per": 2},
    "clean": {"label": "Clean", "font": "Poppins ExtraBold", "size": 100, "base": "FFFFFF", "active": "6BD7FF",
              "strong": "FFFFFF", "outline": 5, "pop": 106, "upper": False, "per": 4},
}
HOOK = {"font": "Poppins ExtraBold", "size": 96, "ink": "14100E", "box": "FFFFFF", "pad_x": 36, "pad_y": 22, "radius": 26,
        "max_w": 900}
# Urdu and Hindi in their own script: drawn with these whatever the style's font (its letters are Latin only), a
# whole line at a time so the caption engine joins the letters and runs Urdu right to left
SCRIPT_FONTS = {"ur": ("Noto Nastaliq Urdu", "NotoNastaliqUrdu-Bold.ttf", 1.3), "hi": ("Noto Sans Devanagari", "NotoSansDevanagari-Bold.ttf", 1.05)}
FONT_FILES = {**templates.FONTS, **{n: f for n, f, _ in SCRIPT_FONTS.values()}}
CAP_MAX_W = 960   # captions never run wider than this, whatever is said


class _Font:
    """Measures text exactly as the renderer will draw it, so every word can be placed by hand: the highlighted
    word can grow without pushing its neighbours, and the heading box fits its text."""
    _cache: dict = {}

    def __init__(self, name):
        import struct
        templates.refresh_fonts()
        script_map = {n: f for n, f, _ in SCRIPT_FONTS.values()}
        path = templates.font_path(name)
        if not path and name in script_map:
            path = templates.font_file_path(script_map[name])
        if not path:
            path = templates.font_path("Poppins ExtraBold") or (Path(__file__).resolve().parent / "fonts" / "Poppins-ExtraBold.ttf")
        d = path.read_bytes()
        tables = {}
        for i in range(struct.unpack(">H", d[4:6])[0]):
            tag, _, off, tlen = struct.unpack(">4sIII", d[12 + 16 * i: 28 + 16 * i])
            tables[tag] = (off, tlen)
        head_off = tables[b"head"][0]
        self.upm = struct.unpack(">H", d[head_off + 18: head_off + 20])[0] or 1000
        asc = desc = cap = 0
        if b"OS/2" in tables:
            o, olen = tables[b"OS/2"]
            if olen >= 78 and o + 78 <= len(d):
                asc, desc = struct.unpack(">HH", d[o + 74: o + 78])      # what the renderer sizes the font by
            if olen >= 90 and o + 90 <= len(d):
                cap = struct.unpack(">h", d[o + 88: o + 90])[0]
        if (asc + desc) <= 0 and b"hhea" in tables:
            ho, hlen = tables[b"hhea"]
            if hlen >= 8 and ho + 8 <= len(d):
                ha, hd = struct.unpack(">hh", d[ho + 4: ho + 8])
                asc, desc = max(0, ha), max(0, -hd)
        if (asc + desc) <= 0:
            asc, desc = int(self.upm * 0.8), int(self.upm * 0.2)
        self.asc, self.desc = asc, desc
        self.cap = cap if cap > 0 else int(self.upm * 0.7)
        self.path = str(path)
        self._pil = {}

    @classmethod
    def get(cls, name):
        cur = cls._cache.get(name)
        want = templates.font_path(name)
        if cur is None or not Path(cur.path).is_file() or (want and str(want) != cur.path):
            cls._cache[name] = cls(name)
        return cls._cache[name]

    def em(self, size):
        return size * self.upm / (self.asc + self.desc)

    def width(self, text, size):
        """Pixels wide at this ASS size."""
        try:
            from PIL import ImageFont
            if "f" not in self._pil:
                self._pil["f"] = ImageFont.truetype(self.path, 200)
            return self._pil["f"].getlength(text) * self.em(size) / 200
        except Exception:  # noqa: BLE001 - no measuring library: a fair estimate keeps clips rendering
            return len(text) * self.em(size) * 0.62

    def width_spaced(self, text, size, fsp=0.0):
        """Pixels wide at this ASS size including letter-spacing (fsp px between characters)."""
        w = self.width(text, size)
        if fsp and len(text) > 1:
            w += fsp * (len(text) - 1)
        return w

    def cap_shift(self, size):
        """How far below the anchor the middle of a capital letter sits when text is centred on a point."""
        return ((self.asc - self.desc) / 2 - self.cap / 2) * size / (self.asc + self.desc)


# The heading may end with an emoji ("bro gave up on his own race 😭"). The caption renderer cannot draw colour emoji,
# so each one is drawn as a small picture from the system's emoji font and laid over the video where the text ends.
EMOJI = re.compile("[\U0001F000-\U0001FAFF\u2600-\u27BF]")
_EMOJI_EXTRA = re.compile("[\uFE0F\u200D\U0001F3FB-\U0001F3FF]")
EMOJI_FONTS = ("/usr/share/fonts/truetype/noto/NotoColorEmoji.ttf", r"C:\Windows\Fonts\seguiemj.ttf")


def emoji_font():
    """Something to draw emoji with: an emoji font on this machine, or the emoji folder."""
    font = next((f for f in EMOJI_FONTS if Path(f).is_file()), None)
    return font or (str(config.EMOJI_DIR) if _emoji_file("😭") else None)


def _emoji_file(ch: str):
    """This emoji's own picture from the emoji folder (PEAKCUT_EMOJI_DIR), named by its code points, like 1f62d.png."""
    if not config.EMOJI_DIR:
        return None
    f = Path(config.EMOJI_DIR) / ("-".join(f"{ord(c):x}" for c in ch if c not in "\ufe0f\u200d") + ".png")
    return f if f.is_file() else None


def split_hook(hook: str):
    """(the heading's words, its emoji: at most two, shown after the last word)"""
    text = _EMOJI_EXTRA.sub("", hook or "")
    return re.sub(r"\s{2,}", " ", EMOJI.sub("", text)).strip(), EMOJI.findall(text)[:2]


def emoji_png(ch: str, path: Path, px: int) -> bool:
    """One emoji as a see-through picture, px wide: from the emoji folder when it has this one, else drawn from the
    emoji font. False when there is neither (the emoji is then left out)."""
    own = _emoji_file(ch)
    if own:
        try:
            from PIL import Image
            im = Image.open(own).convert("RGBA")
            box = im.getbbox()
            im = im.crop(box) if box else im
            side = max(im.size)
            sq = Image.new("RGBA", (side, side), (0, 0, 0, 0))
            sq.paste(im, ((side - im.width) // 2, (side - im.height) // 2))
            sq.resize((px, px), Image.LANCZOS).save(path)
            return True
        except Exception:  # noqa: BLE001 - a broken picture: the font draws it instead
            pass
    font = next((f for f in EMOJI_FONTS if Path(f).is_file()), None)
    if not font:
        return False
    try:
        from PIL import Image, ImageDraw, ImageFont
        im = Image.new("RGBA", (280, 280), (0, 0, 0, 0))
        ImageDraw.Draw(im).text((70, 60), ch, font=ImageFont.truetype(font, 109), embedded_color=True)
        box = im.getbbox()
        if not box:
            return False
        im = im.crop(box)
        side = max(im.size)
        sq = Image.new("RGBA", (side, side), (0, 0, 0, 0))
        sq.paste(im, ((side - im.width) // 2, (side - im.height) // 2))
        sq.resize((px, px), Image.LANCZOS).save(path)
        return True
    except Exception:  # noqa: BLE001 - a clip without its emoji is better than no clip
        return False


def _split_lines(words, n, widest):
    """The words on n lines, split where the widest line comes out narrowest."""
    best = [None, None]

    def go(start, left, acc):
        if left == 1:
            lines = acc + [" ".join(words[start:])]
            w = widest(lines)
            if best[0] is None or w < best[0]:
                best[0], best[1] = w, lines
            return
        for cut in range(start + 1, len(words) - left + 2):
            go(cut, left - 1, acc + [" ".join(words[start:cut])])
    go(0, n, [])
    return best[1]


CAPTION_LEAD = 0.0  # measured: word stamps are within 0.15 s of the voice, so no shift is needed
def install_fonts():
    """Copy the bundled caption fonts next to the data, so captions look the same on every machine and server."""
    src = Path(__file__).resolve().parent / "fonts"
    config.FONTS_DIR.mkdir(parents=True, exist_ok=True)
    for f in src.iterdir():
        if f.is_file() and f.suffix.lower() in (".ttf", ".otf"):
            dst = config.FONTS_DIR / f.name
            if not dst.exists():
                shutil.copyfile(f, dst)
    templates.refresh_fonts(force=True)


LAYOUTS = {"blur": "Full frame + blurred fill", "zoom": "Zoomed in + blurred fill", "crop": "Fill the screen (centre crop)",
           "left": "Fill the screen, keep the left side", "right": "Fill the screen, keep the right side",
           "fit": "Full frame on black", "split": "Split screen: left half on top, right half below (two people)",
           "gameplay": "Gameplay fills the screen, facecam in the corner",
           "podcast": "Podcast split screen: two people one above the other, one full screen, switching with the camera",
           "framed_split": "4:5 split bar: facecam and gameplay stacked 50/50 with a center divider and black bars",
           "free_frame": "Free Frame: adjustable video size, aspect ratio, zoom, and pan inside 9:16",
           "studio_blur": "Studio Blur Frame: desaturated cinematic blurred backdrop with top fade and feathered foreground"}
_FILLS = ("crop", "left", "right", "gameplay")      # layouts where the picture covers the whole frame


def _ts(t):
    t = max(0.0, t)
    h, m = int(t // 3600), int(t % 3600 // 60)
    return f"{h}:{m:02d}:{t % 60:05.2f}"


def _clean(text):
    return re.sub(r"[\x00-\x1f\x7f]+", " ", re.sub(r"[{}\\]", "", str(text))).strip()


def _key(word):
    return re.sub(r"[^a-z0-9']", "", word.lower())


def _groups(words, per, max_chars=16):
    out, cur = [], []
    for w in words:
        if cur and (len(cur) >= per or sum(len(x["w"]) for x in cur) + len(w["w"]) > max_chars
                    or w["s"] - cur[-1]["e"] > 0.45 or cur[-1]["w"][-1:] in ".?!"):
            out.append(cur)
            cur = []
        cur.append(w)
    if cur:
        out.append(cur)
    return out


def geometry(src_w, src_h, layout):
    """Where the video sits in the 1080x1920 frame, and where hook and captions go."""
    if src_h >= src_w and layout not in ("crop", "framed_split", "free_frame", "studio_blur"):
        layout = "crop"  # already vertical or square: nothing to gain from a blurred fill
    if layout not in LAYOUTS:
        layout = "blur"
    if layout == "framed_split":
        geo = framed_split.compute_framed_split_geometry(None)
        return layout, geo["container"]["h"], geo["hookY"], geo["capY"]
    if layout == "free_frame":
        geo = templates.compute_free_frame_geometry(None, src_w, src_h, W, H)
        return layout, geo["dstH"], geo["hookY"], geo["capY"]
    if layout == "studio_blur":
        geo = templates.compute_studio_blur_geometry(None, src_w, src_h, W, H)
        return layout, geo["fgH"], geo["hookY"], geo["capY"]
    if layout in ("blur", "fit"):
        fg_h = min(H, int(round(W * src_h / src_w / 2)) * 2)
    elif layout == "zoom":
        fg_h = 1000
    else:
        fg_h = H
    top = (H - fg_h) // 2
    if layout in _FILLS:
        return layout, fg_h, 300, 1380
    if layout == "split":
        return layout, fg_h, 230, H // 2        # captions sit on the line between the two people
    return layout, fg_h, max(230, top - 190), min(1640, top + fg_h + 180)


def hook_scale(font) -> float:
    """How much bigger or smaller a font is drawn in the heading so its capital letters stand as tall as the classic one."""
    base, f = _Font.get(HOOK["font"]), _Font.get(font)
    return (base.cap / (base.asc + base.desc)) / (f.cap / (f.asc + f.desc))


def _hook_events(hook, dur, y, info=None, look=None):
    """The heading: dark text in a white rounded box that fits it, on one or two balanced lines (never more: a longer
    heading is made smaller instead), with its emoji
    after the last word. `info` (when given) receives where each emoji goes and where the box ends.
    `look`: a style's heading (font, text colour, box on or off and its colour); without it, the classic white box."""
    if look:
        font, ink, boxc, boxed = look["font"], _bgr(look["color"]), _bgr(look["bgc"]), look["bg"]
    else:
        font, ink, boxc, boxed = HOOK["font"], HOOK["ink"], HOOK["box"], True
    f, size = _Font.get(font), int(round((look.get("size", HOOK["size"]) if look else HOOK["size"]) * hook_scale(font)))
    text, emoji = split_hook(hook)
    if look and look.get("upper"):
        text = text.upper()
    if info is None or not emoji_font():
        emoji = []
    words = text.split()
    if not words and not emoji:
        return []
    gap = lambda sz: sz * 0.16                                                       # noqa: E731
    e_w = lambda sz: f.em(sz) * 1.02                                                 # noqa: E731
    extra = lambda sz: len(emoji) * (e_w(sz) + gap(sz))                              # noqa: E731

    def widths(lines, sz):
        ws = [f.width(l, sz) for l in lines]
        ws[-1] += extra(sz)
        return ws
    lines = [" ".join(words)]
    for n in (1, 2):                    # one line, or two; past that the text is made smaller, never a third line
        if n > max(1, len(words)):
            break
        lines = _split_lines(words, n, lambda ls: max(widths(ls, size))) if words else [""]
        if max(widths(lines, size)) <= HOOK["max_w"]:
            break
    widest = max(widths(lines, size))
    if widest > HOOK["max_w"]:
        size = max(40, int(size * HOOK["max_w"] / widest))
        widest = max(widths(lines, size))
    line_h = f.em(size) * 1.16
    bw, bh = widest + 2 * HOOK["pad_x"], line_h * len(lines) + 2 * HOOK["pad_y"]
    x0, y0, r = (W - bw) / 2, y - bh / 2, min(HOOK["radius"], bh / 2)
    x1, y1 = x0 + bw, y0 + bh
    n = lambda v: f"{v:.0f}"                                                         # noqa: E731
    box = (f"m {n(x0 + r)} {n(y0)} l {n(x1 - r)} {n(y0)} b {n(x1)} {n(y0)} {n(x1)} {n(y0)} {n(x1)} {n(y0 + r)} "
           f"l {n(x1)} {n(y1 - r)} b {n(x1)} {n(y1)} {n(x1)} {n(y1)} {n(x1 - r)} {n(y1)} "
           f"l {n(x0 + r)} {n(y1)} b {n(x0)} {n(y1)} {n(x0)} {n(y1)} {n(x0)} {n(y1 - r)} "
           f"l {n(x0)} {n(y0 + r)} b {n(x0)} {n(y0)} {n(x0)} {n(y0)} {n(x0 + r)} {n(y0)}")
    span = f"{_ts(0)},{_ts(dur)}"
    ev = [f"Dialogue: 3,{span},Hook,,0,0,0,,{{\\an7\\pos(0,0)\\fad(160,0)\\c&H{boxc}&\\p1}}{box}{{\\p0}}"] if boxed else []
    edge = look.get("outline", 0 if boxed else 6) if look else 0          # a black edge round the letters
    txt = (f"\\fn{font}\\c&H{ink}&" + (f"\\bord{edge}\\3c&H000000&" if edge else "")) if look else ""
    for i, line in enumerate(lines):
        mid = y - line_h * (len(lines) - 1) / 2 + i * line_h
        cx = W / 2
        if emoji and i == len(lines) - 1:           # the last line is its words and the emoji together, centred as one
            tw = f.width(line, size)
            cx = W / 2 - extra(size) / 2
            x = W / 2 - (tw + extra(size)) / 2 + tw + gap(size)
            for ch in emoji:
                info["emoji"].append({"ch": ch, "x": int(round(x)), "y": int(round(mid - e_w(size) / 2)), "size": int(round(e_w(size)))})
                x += e_w(size) + gap(size)
        if line:
            ev.append(f"Dialogue: 4,{span},Hook,,0,0,0,,{{\\an5\\pos({cx:.0f},{mid - f.cap_shift(size):.0f})\\fad(160,0)\\fs{size}{txt}}}{line}")
    if info is not None:
        info["bottom"] = y1
    return ev


NEON_DEFAULT_HI = "7CFF2B"
NEON_PALETTE_RGB = ("7CFF2B", "2CF5FF", "FFE91F")
NEON_HUE_STOPS_RGB = ("C8FF00", "4BFF4B", "20FFD0", "1CF0FF")


def rgb_to_ass_bgr(rgb: str, with_tag: bool = False) -> str:
    h = str(rgb or "FFFFFF").strip().lstrip("#").upper()
    if len(h) != 6:
        h = "FFFFFF"
    bgr = h[4:6] + h[2:4] + h[0:2]
    return f"&H{bgr}&" if with_tag else bgr


_bgr = rgb_to_ass_bgr


def _shift_rgb_hue(rgb: str, deg: float) -> str:
    r, g, b = (int(rgb[i:i + 2], 16) / 255.0 for i in (0, 2, 4))
    h, l, s = colorsys.rgb_to_hls(r, g, b)
    r2, g2, b2 = colorsys.hls_to_rgb((h + deg / 360.0) % 1.0, l, s)
    return f"{int(round(r2 * 255)):02X}{int(round(g2 * 255)):02X}{int(round(b2 * 255)):02X}"


def _neon_hue_stops(hi_rgb: str) -> list:
    if hi_rgb.upper() == NEON_DEFAULT_HI:
        return [rgb_to_ass_bgr(c) for c in NEON_HUE_STOPS_RGB]
    return [rgb_to_ass_bgr(_shift_rgb_hue(hi_rgb, d)) for d in (0, 28, 56, 84)]


def _neon_hue_tags(stops_bgr: list, dur_ms: int) -> tuple:
    cycle = list(stops_bgr) + list(reversed(stops_bgr[1:-1]))
    step = min(500, max(160, dur_ms // 3)) if dur_ms < 1500 else 500
    tags, t, idx = [], 0, 1
    while t < dur_ms and len(tags) < 8:
        t2 = min(dur_ms, t + step)
        c = cycle[idx % len(cycle)]
        tags.append(f"\\t({t},{t2},\\1c&H{c}&\\3c&H{c}&)")
        t, idx = t2, idx + 1
    return stops_bgr[0], "".join(tags)


def _neon_split_lines(g, texts, f, size, two_tone):
    if not two_tone or len(texts) < 2:
        return [(g, texts, True)]
    best_cut, best_w = 1, None
    for cut in range(1, len(texts)):
        w = max(f.width(" ".join(texts[:cut]), size), f.width(" ".join(texts[cut:]), size))
        if best_w is None or w < best_w:
            best_w, best_cut = w, cut
    return [(g[:best_cut], texts[:best_cut], False), (g[best_cut:], texts[best_cut:], True)]


def _neon_word_stream(line_words, line_texts, start, g_start, dur_ms, target_alpha):
    parts = []
    for w, t in zip(line_words, line_texts):
        w0 = max(0, int(round((w["s"] - start - g_start) * 1000)))
        w1 = min(dur_ms, w0 + 160)
        if w1 <= w0:
            w1 = w0 + 80
        parts.append(f"{{\\alpha&HFF&\\t({w0},{w1},0.55,\\alpha{target_alpha})}}{t}")
    return " ".join(parts)


def _neon_group_events(g, texts, gi, start, g_start, g_end, cap_y, f, st) -> list:
    dur_ms = max(160, int(round((g_end - g_start) * 1000)))
    fad_out = min(140, max(40, dur_ms // 3))
    ts_s, ts_e = _ts(g_start), _ts(g_end)
    size = st["size"]
    lines = _neon_split_lines(g, texts, f, size, st["two_tone"])
    widest = max(f.width(" ".join(lt), size) for _, lt, _ in lines)
    max_w = CAP_MAX_W - (40 if st["italic"] else 0)
    if widest > max_w:
        size = max(36, int(size * max_w / widest))
    em = f.em(size)
    fsp = f"{-0.02 * em:.1f}"
    fax = "\\fax-0.18" if st["italic"] else ""
    line_h = em * 1.09
    glow_n = max(0.0, min(1.0, st["glow"] / 100.0))
    l2_bord, l2_blur = round(4.5 + 8.5 * glow_n, 1), round(12.0 + 16.0 * glow_n, 1)
    l2_alpha = f"&H{int(round((1.0 - (0.22 + 0.46 * glow_n)) * 255)):02X}&"
    l3_bord, l3_blur = round(1.0 + 1.8 * glow_n, 1), round(3.0 + 4.5 * glow_n, 1)
    l3_alpha = f"&H{int(round((1.0 - (0.65 + 0.25 * glow_n)) * 255)):02X}&"
    hi_rgb = st["hi_rgb"]
    active_rgb = NEON_PALETTE_RGB[gi % len(NEON_PALETTE_RGB)] if hi_rgb == NEON_DEFAULT_HI else hi_rgb
    neon_c0, hue_t = _neon_hue_tags(_neon_hue_stops(hi_rgb), dur_ms) if st["hue_shift"] else (rgb_to_ass_bgr(active_rgb), "")
    white_bgr = st["base"]
    ev = []
    if st["bg"]:
        widest_now = max(f.width(" ".join(lt), size) for _, lt, _ in lines)
        ch = f.cap * size / (f.asc + f.desc)
        bh = line_h * (len(lines) - 1) + ch
        px, py = size * 0.28, ch * 0.55
        box = _round_box((W - widest_now) / 2 - px, cap_y - bh / 2 - py, (W + widest_now) / 2 + px, cap_y + bh / 2 + py, min(size * 0.22, ch))
        ev.append(f"Dialogue: 0,{ts_s},{ts_e},Cap,,0,0,0,,{{\\an7\\pos(0,0)\\bord0\\shad0\\fad(0,{fad_out})\\c&H{st['bgc']}&\\p1}}{box}{{\\p0}}")
    for li, (lw, lt, is_neon) in enumerate(lines):
        mid_y = cap_y - line_h * (len(lines) - 1) / 2 + li * line_h
        cy, cx = mid_y - f.cap_shift(size), W / 2
        clip = ""
        if st["wipe"]:
            line_w = f.width(" ".join(lt), size)
            pad_x, pad_y = 64, int(em * 0.85)
            x0, x1 = int(max(0, cx - line_w / 2 - pad_x)), int(min(W, cx + line_w / 2 + pad_x))
            y0, y1 = int(max(0, mid_y - pad_y)), int(min(H, mid_y + pad_y))
            w_a = max(0, int(round((lw[0]["s"] - start - g_start) * 1000)))
            w_b = min(dur_ms, max(w_a + 180, int(round((lw[-1]["s"] - start - g_start) * 1000)) + 220))
            clip = f"\\clip({x0},{y0},{x0},{y1})\\t({w_a},{w_b},0.65,\\clip({x0},{y0},{x1},{y1}))"
        common = f"\\an5\\fs{size}\\fsp{fsp}{fax}\\fad(0,{fad_out}){clip}"
        ws = lambda a: _neon_word_stream(lw, lt, start, g_start, dur_ms, a)  # noqa: E731
        ev.append(f"Dialogue: 0,{ts_s},{ts_e},Cap,,0,0,0,,{{{common}\\pos({cx:.0f},{cy + 5:.0f})\\bord0\\shad0\\blur15\\1c&H000000&\\3c&H000000&}}{ws('&H28&')}")
        ev.append(f"Dialogue: 1,{ts_s},{ts_e},Cap,,0,0,0,,{{{common}\\pos({cx:.0f},{cy + 2:.0f})\\bord1.5\\shad0\\blur3.5\\1c&H000000&\\3c&H000000&}}{ws('&H15&')}")
        if is_neon:
            if glow_n > 0.02:
                ev.append(f"Dialogue: 2,{ts_s},{ts_e},Cap,,0,0,0,,{{{common}\\pos({cx:.0f},{cy:.0f})\\bord{l2_bord}\\shad0\\blur{l2_blur}\\1c&H{neon_c0}&\\3c&H{neon_c0}&{hue_t}}}{ws(l2_alpha)}")
                ev.append(f"Dialogue: 3,{ts_s},{ts_e},Cap,,0,0,0,,{{{common}\\pos({cx:.0f},{cy:.0f})\\bord{l3_bord}\\shad0\\blur{l3_blur}\\1c&H{neon_c0}&\\3c&H{neon_c0}&{hue_t}}}{ws(l3_alpha)}")
            ev.append(f"Dialogue: 3,{ts_s},{ts_e},Cap,,0,0,0,,{{{common}\\pos({cx:.0f},{cy:.0f})\\bord0\\shad0\\blur0.4\\1c&H{neon_c0}&\\3c&H{neon_c0}&{hue_t}}}{ws('&H00&')}")
        else:
            ev.append(f"Dialogue: 2,{ts_s},{ts_e},Cap,,0,0,0,,{{{common}\\pos({cx:.0f},{cy:.0f})\\bord2\\shad0\\blur10\\1c&H{white_bgr}&\\3c&H{white_bgr}&}}{ws('&HA6&')}")
            ev.append(f"Dialogue: 3,{ts_s},{ts_e},Cap,,0,0,0,,{{{common}\\pos({cx:.0f},{cy:.0f})\\bord0\\shad0\\blur0.4\\1c&H{white_bgr}&\\3c&H{white_bgr}&}}{ws('&H00&')}")
    return ev


def _cg_alpha_hex(opacity: float) -> str:
    """Convert 0..1 opacity into an ASS alpha override value (&H00& opaque .. &HFF& invisible)."""
    op = max(0.0, min(1.0, float(opacity)))
    return f"&H{int(round((1.0 - op) * 255)):02X}&"


def _cg_t(t0: int, t1: int, accel: float, body: str) -> str:
    """Safe ASS \\t(...) transform tag; skips zero/negative durations."""
    if t1 <= t0 or not body:
        return ""
    if abs(accel - 1.0) < 0.01:
        return f"\\t({t0},{t1},{body})"
    return f"\\t({t0},{t1},{accel:.2f},{body})"


def _cg_split_single_line_groups(groups, f, st, strong, play_w=W) -> list:
    """In Glow Wave single-line mode, split wide multi-word chunks by measured pixel width at exact cap.size
    instead of shrinking the font size down to squeeze long phrases onto one line."""
    cg = cinematic_glow.clean_config(st.get("cg"))
    scale_x = play_w / float(W)
    base_size = max(24, int(st["size"]))
    eff_fsp = cg["letterSpacing"] * scale_x
    space_w = max(4.0, (f.width("n n", base_size) - 2.0 * f.width("n", base_size)) + eff_fsp * 1.15)
    kw_scale = cg["keywordScaleBoost"] / 100.0
    kw_mult = kw_scale if (cg["keywordHighlight"] and kw_scale > 1.0) else 1.0
    out = []
    for g in groups:
        if len(g) <= 1:
            out.append(g)
            continue
        texts = []
        for x in g:
            t = re.sub(r"[.,;:]+$", "", x["w"])
            texts.append(t.upper() if st["upper"] else t)
        if not all(roman.drawable(t) for t in texts):
            out.append(g)
            continue
        is_italic = (cg["italicMode"] == "italic"
                     or (cg["italicMode"] == "auto" and cinematic_glow.should_auto_italic(g, strong)))
        max_w = (cinematic_glow.CAP_MAX_W_CG * scale_x) - (28.0 * scale_x if is_italic else 0.0)
        widths = [f.width_spaced(t, base_size, eff_fsp) * kw_mult for t in texts]
        cur = [g[0]]
        cur_w = widths[0]
        for idx in range(1, len(g)):
            nxt_w = cur_w + space_w + widths[idx]
            if nxt_w > max_w and cur:
                out.append(cur)
                cur = [g[idx]]
                cur_w = widths[idx]
            else:
                cur.append(g[idx])
                cur_w = nxt_w
        if cur:
            out.append(cur)
    return out


def _cg_group_events(g, texts, start, g_start, g_end, cap_y, f, st, strong, play_w=W, play_h=H) -> list:
    """Render one caption phrase with AE-style 3-layer Deep Glow + Word-Wave ASS events.

    Computes deterministic multi-line splits and pre-locked (x, y) word coordinates upfront so earlier words
    never shift as later words appear or dissolve.
    """
    cg = cinematic_glow.clean_config(st.get("cg"))
    scale_x = play_w / float(W)
    dur_ms = max(100, int(round((g_end - g_start) * 1000)))
    ts_s, ts_e = _ts(g_start), _ts(g_end)

    kw_indices = cinematic_glow.select_keywords(g, cg, strong)
    is_italic = (cg["italicMode"] == "italic"
                 or (cg["italicMode"] == "auto" and cinematic_glow.should_auto_italic(g, strong)))
    fax = "\\fax-0.16" if is_italic else ""

    base_size = max(24, int(st["size"]))
    size = base_size
    max_w = (cinematic_glow.CAP_MAX_W_CG * scale_x) - (28.0 * scale_x if is_italic else 0.0)
    kw_scale = cg["keywordScaleBoost"] / 100.0

    def _measure_all(sz):
        eff_fsp = cg["letterSpacing"] * scale_x * (sz / max(1.0, float(base_size)))
        sp_w = max(4.0, (f.width("n n", sz) - 2.0 * f.width("n", sz)) + eff_fsp * 1.15)
        ws = []
        for idx, t in enumerate(texts):
            w_px = f.width_spaced(t, sz, eff_fsp)
            if idx in kw_indices and kw_scale > 1.0:
                w_px *= kw_scale
            ws.append(w_px)
        return ws, sp_w, eff_fsp

    widths, space_w, eff_fsp = _measure_all(size)
    # Lock font size strictly to user-configured cap.size across all caption cues.
    # Emergency safety shrink ONLY if a single indivisible word alone exceeds max_w.
    max_word_w = max(widths) if widths else 0.0
    if max_word_w > max_w and max_word_w > 0:
        size = max(24, int(size * max_w / max_word_w))
        widths, space_w, eff_fsp = _measure_all(size)
    lines = cinematic_glow.split_lines(g, widths, space_w, max_w, cg["lineCount"], cg["lineSplitStyle"])

    line_h = f.em(size) * cg["lineHeight"]
    cap_shift = f.cap_shift(size)
    raw_x = st.get("x")
    anchor_x = float(round(play_w * (max(0.0, min(100.0, float(raw_x))) / 100.0))) if raw_x is not None else play_w / 2.0
    coords = {}
    widest_final = 0.0
    for li, ln in enumerate(lines):
        ln_w = sum(widths[i] for i in ln) + space_w * max(0, len(ln) - 1)
        widest_final = max(widest_final, ln_w)
        mid_y = cap_y - line_h * (len(lines) - 1) / 2.0 + li * line_h
        cy = mid_y - cap_shift
        cursor_x = anchor_x - ln_w / 2.0
        for wi in ln:
            coords[wi] = (cursor_x + widths[wi] / 2.0, cy)
            cursor_x += widths[wi] + space_w

    word_starts_ms = [max(0, int(round((w["s"] - start - g_start) * 1000))) for w in g]
    timings = cinematic_glow.word_timings(word_starts_ms, dur_ms, cg)

    easing = cg["easing"]
    if easing == "linear":
        acc_in, acc_out = 1.0, 1.0
    elif easing == "ease_out":
        acc_in, acc_out = 0.55, 0.55
    else:  # ease_in_out
        acc_in, acc_out = 0.70, 1.45

    sdx, sdy = cinematic_glow.shadow_offset(cg["shadowDistance"] * scale_x, cg["shadowAngle"])
    drift = cg["verticalDrift"] * scale_x
    shadow_bgr = rgb_to_ass_bgr(cg["shadowColor"])
    outline_bgr = rgb_to_ass_bgr(cg["outlineColor"])
    core_op = cg["coreOpacity"] / 100.0
    core_alpha_hex = _cg_alpha_hex(core_op)
    sh_op = cg["shadowOpacity"] / 100.0
    sh_alpha_hex = _cg_alpha_hex(sh_op)
    sh_blur = round(cg["shadowBlur"] * scale_x, 1)
    sh_wide_bord = round(max(4.5 * scale_x, sh_blur * 0.62), 1) if sh_blur > 0 else round(3.0 * scale_x, 1)
    sh_core_blur = round(max(2.0 * scale_x, sh_blur * 0.40), 1) if sh_blur > 0 else 0.0
    sh_core_bord = round(max(3.8 * scale_x, sh_blur * 0.42), 1) if sh_blur > 0 else round(2.5 * scale_x, 1)
    sh_tight_blur = round(max(1.5 * scale_x, sh_blur * 0.26), 1) if sh_blur > 0 else 0.0
    sh_tight_bord = round(max(3.2 * scale_x, sh_blur * 0.30), 1) if sh_blur > 0 else round(2.0 * scale_x, 1)
    sh_drop_y = (2.5 * scale_x) if cg["shadowDistance"] <= 0.01 else 0.0
    out_r = round(cg["outerBloomRadius"] * scale_x, 1)
    in_r = round(cg["innerGlowRadius"] * scale_x, 1)
    # Glow layers use \bord0 so libass Gaussian-blurs the true glyph silhouette (sigma = blur / sqrt(2)),
    # matching CSS preview .cg-o / .cg-i 1:1 without bloating into fog or overpainting the Layer 0 shadow.
    out_bord = 0.0
    in_bord = 0.0
    mb = round(cg["microBlur"] * scale_x, 1)
    out_px = round(cg["outline"] * scale_x, 1)
    bord_core = f"\\bord{out_px}\\3c&H{outline_bgr}&" if out_px > 0 else "\\bord0"
    init_blur = f"\\blur{mb}" if mb > 0 else "\\blur0"

    ev = []
    if st["bg"] and lines:
        ch = f.cap * size / (f.asc + f.desc)
        bh = line_h * (len(lines) - 1) + ch
        px, py = size * 0.35, ch * 0.55
        box = _round_box(anchor_x - widest_final / 2.0 - px, cap_y - bh / 2.0 - py,
                         anchor_x + widest_final / 2.0 + px, cap_y + bh / 2.0 + py, min(size * 0.22, ch))
        ev.append(f"Dialogue: 0,{ts_s},{ts_e},Cap,,0,0,0,,{{\\an7\\pos(0,0)\\bord0\\shad0\\fad(120,160)\\c&H{st['bgc']}&\\p1}}{box}{{\\p0}}")

    for i, t_txt in enumerate(texts):
        cx, cy = coords[i]
        tm = timings[i]
        is_kw = i in kw_indices

        sc0 = cg["keywordScaleBoost"] if is_kw else 100
        if cg["breathingScale"] and cg["breathingStrength"] > 0:
            sc1 = round(sc0 * (1.0 + cg["breathingStrength"] / 100.0), 1)
            scale_tags = f"\\fscx{sc0}\\fscy{sc0}\\t(0,{dur_ms},\\fscx{sc1}\\fscy{sc1})"
        elif sc0 != 100:
            scale_tags = f"\\fscx{sc0}\\fscy{sc0}"
        else:
            scale_tags = ""

        def _pos_tag(px, py):
            if abs(drift) >= 0.5:
                return f"\\move({px:.1f},{py + drift:.1f},{px:.1f},{py:.1f},{tm['a0']},{tm['a1']})"
            return f"\\pos({px:.1f},{py:.1f})"

        core_hex = cg["keywordColor"] if is_kw else st["color_rgb"]
        core_bgr = rgb_to_ass_bgr(core_hex)
        if is_kw:
            if cg["keywordMatchGlow"]:
                glow_hex = cg["keywordColor"]
            elif cg["keywordGlowMode"] == "custom":
                glow_hex = cg["keywordGlowColor"]
            else:
                glow_hex = cg["glowColor"]
        else:
            glow_hex = cg["glowColor"]
        glow_bgr = rgb_to_ass_bgr(glow_hex)

        master_glow = ((cg["glowIntensity"] / 100.0) * (cg["glowOpacity"] / 100.0)
                       * ((cg["keywordGlowBoost"] / 100.0) if is_kw else 1.0))
        outer_base = cg["outerBloomIntensity"] / 100.0
        inner_base = cg["innerGlowIntensity"] / 100.0
        outer_raw = outer_base * master_glow
        inner_raw = inner_base * master_glow

        common = f"\\an5\\fs{size}\\fsp{eff_fsp:.1f}{fax}{scale_tags}"

        # Layer 0: Multi-pass Dark Shadow (wide ambient + dense core + >55% reinforcement) so white/yellow Glow Wave
        # stays unmistakably readable over bright footage and 4:5 Split Bar without muddying glow layers above
        if sh_op > 0.005:
            sh_passes = [
                (sdx, sdy, sh_wide_bord, sh_blur, sh_alpha_hex),
                (sdx, sdy + sh_drop_y, sh_core_bord, sh_core_blur, sh_alpha_hex),
            ]
            if sh_op > 0.55:
                sh_boost = min(1.0, (sh_op - 0.55) / 0.45) * 0.92
                sh_passes.append((sdx, sdy + sh_drop_y, sh_tight_bord, sh_tight_blur, _cg_alpha_hex(sh_boost)))
            for pdx, pdy, pbord, pblur, palpha in sh_passes:
                sh_fades = _cg_t(tm["a0"], tm["a1"], acc_in, f"\\alpha{palpha}")
                if tm["has_exit"]:
                    sh_fades += _cg_t(tm["d0"], tm["d1"], acc_out, "\\alpha&HFF&")
                ev.append(
                    f"Dialogue: 0,{ts_s},{ts_e},Cap,,0,0,0,,{{{common}{_pos_tag(cx + pdx, cy + pdy)}"
                    f"\\bord{pbord}\\shad0\\blur{pblur}\\1c&H{shadow_bgr}&\\3c&H{shadow_bgr}&\\alpha&HFF&{sh_fades}}}{t_txt}"
                )

        # Helper to emit a thresholded glow layer (overflow second pass only when raw_strength exceeds 1.0)
        def _emit_glow(layer: int, base_ratio: float, raw_strength: float, radius: float, bord: float, boost_mult: float):
            if raw_strength <= 0.005 or base_ratio <= 0.005 or radius <= 0.0:
                return
            passes = [(min(1.0, raw_strength), radius)]
            if raw_strength > 1.005:
                boost_op = min(1.0, raw_strength - 1.0)
                if boost_op > 0.01:
                    passes.append((boost_op, round(radius * boost_mult, 1)))
            for p_op, p_r in passes:
                p_alpha = _cg_alpha_hex(p_op)
                g_fades = _cg_t(tm["ga0"], tm["ga1"], acc_in, f"\\alpha{p_alpha}")
                if tm["has_exit"]:
                    g_fades += _cg_t(tm["gd0"], tm["gd1"], acc_out, "\\alpha&HFF&")
                ev.append(
                    f"Dialogue: {layer},{ts_s},{ts_e},Cap,,0,0,0,,{{{common}{_pos_tag(cx, cy)}"
                    f"\\bord{bord:g}\\shad0\\blur{p_r}\\1c&H{glow_bgr}&\\3c&H{glow_bgr}&\\alpha&HFF&{g_fades}}}{t_txt}"
                )

        # Layer 1: Wide Atmospheric Outer Bloom
        _emit_glow(1, outer_base, outer_raw, out_r, out_bord, 1.15)
        # Layer 2: Tight Emissive Inner Glow
        _emit_glow(2, inner_base, inner_raw, in_r, in_bord, 1.25)

        # Layer 3: Crisp Core Text (with micro-blur pull -> sharp \blur0)
        in_body = f"\\alpha{core_alpha_hex}" + ("\\blur0" if mb > 0 else "")
        core_fades = _cg_t(tm["a0"], tm["a1"], acc_in, in_body)
        if tm["has_exit"]:
            out_body = "\\alpha&HFF&" + (f"\\blur{mb}" if mb > 0 else "")
            core_fades += _cg_t(tm["d0"], tm["d1"], acc_out, out_body)
        ev.append(
            f"Dialogue: 3,{ts_s},{ts_e},Cap,,0,0,0,,{{{common}{_pos_tag(cx, cy)}"
            f"{bord_core}\\shad0{init_blur}\\1c&H{core_bgr}&\\alpha&HFF&{core_fades}}}{t_txt}"
        )

    return ev


def _cg_whole_line_events(line_text, g_start, g_end, cap_y, size, f, st, play_w=W, play_h=H, wrap=False) -> list:
    """4-layer Cinematic Glow fallback for joined scripts (Hindi/Urdu) or non-Latin lines."""
    cg = cinematic_glow.clean_config(st.get("cg"))
    scale_x = play_w / float(W)
    dur_ms = max(100, int(round((g_end - g_start) * 1000)))
    ts_s, ts_e = _ts(g_start), _ts(g_end)
    tm = cinematic_glow.word_timings([0], dur_ms, cg)[0]
    raw_x = st.get("x")
    cx = float(round(play_w * (max(0.0, min(100.0, float(raw_x))) / 100.0))) if raw_x is not None else play_w / 2.0
    cy = cap_y - f.cap_shift(size)
    easing = cg["easing"]
    acc_in, acc_out = (1.0, 1.0) if easing == "linear" else (0.55, 0.55) if easing == "ease_out" else (0.70, 1.45)
    sdx, sdy = cinematic_glow.shadow_offset(cg["shadowDistance"] * scale_x, cg["shadowAngle"])
    shadow_bgr = rgb_to_ass_bgr(cg["shadowColor"])
    outline_bgr = rgb_to_ass_bgr(cg["outlineColor"])
    core_bgr = rgb_to_ass_bgr(st["color_rgb"])
    glow_bgr = rgb_to_ass_bgr(cg["glowColor"])
    core_alpha_hex = _cg_alpha_hex(cg["coreOpacity"] / 100.0)
    sh_op = cg["shadowOpacity"] / 100.0
    sh_alpha_hex = _cg_alpha_hex(sh_op)
    sh_blur = round(cg["shadowBlur"] * scale_x, 1)
    sh_wide_bord = round(max(4.5 * scale_x, sh_blur * 0.62), 1) if sh_blur > 0 else round(3.0 * scale_x, 1)
    sh_core_blur = round(max(2.0 * scale_x, sh_blur * 0.40), 1) if sh_blur > 0 else 0.0
    sh_core_bord = round(max(3.8 * scale_x, sh_blur * 0.42), 1) if sh_blur > 0 else round(2.5 * scale_x, 1)
    sh_tight_blur = round(max(1.5 * scale_x, sh_blur * 0.26), 1) if sh_blur > 0 else 0.0
    sh_tight_bord = round(max(3.2 * scale_x, sh_blur * 0.30), 1) if sh_blur > 0 else round(2.0 * scale_x, 1)
    sh_drop_y = (2.5 * scale_x) if cg["shadowDistance"] <= 0.01 else 0.0
    out_r = round(cg["outerBloomRadius"] * scale_x, 1)
    in_r = round(cg["innerGlowRadius"] * scale_x, 1)
    out_bord = 0.0
    in_bord = 0.0
    mb = round(cg["microBlur"] * scale_x, 1)
    out_px = round(cg["outline"] * scale_x, 1)
    bord_core = f"\\bord{out_px}\\3c&H{outline_bgr}&" if out_px > 0 else "\\bord0"
    init_blur = f"\\blur{mb}" if mb > 0 else "\\blur0"
    master_glow = (cg["glowIntensity"] / 100.0) * (cg["glowOpacity"] / 100.0)
    outer_base = cg["outerBloomIntensity"] / 100.0
    inner_base = cg["innerGlowIntensity"] / 100.0
    outer_raw = outer_base * master_glow
    inner_raw = inner_base * master_glow
    qtag = "\\q0" if wrap else ""
    mgn = "60,60,0" if wrap else "0,0,0"
    common = f"\\an5{qtag}\\fs{size}"
    ev = []
    if sh_op > 0.005:
        sh_passes = [
            (sdx, sdy, sh_wide_bord, sh_blur, sh_alpha_hex),
            (sdx, sdy + sh_drop_y, sh_core_bord, sh_core_blur, sh_alpha_hex),
        ]
        if sh_op > 0.55:
            sh_boost = min(1.0, (sh_op - 0.55) / 0.45) * 0.92
            sh_passes.append((sdx, sdy + sh_drop_y, sh_tight_bord, sh_tight_blur, _cg_alpha_hex(sh_boost)))
        for pdx, pdy, pbord, pblur, palpha in sh_passes:
            sh_fades = _cg_t(tm["a0"], tm["a1"], acc_in, f"\\alpha{palpha}")
            if tm["has_exit"]:
                sh_fades += _cg_t(tm["d0"], tm["d1"], acc_out, "\\alpha&HFF&")
            ev.append(
                f"Dialogue: 0,{ts_s},{ts_e},Cap,,{mgn},,{{"
                f"{common}\\pos({cx + pdx:.1f},{cy + pdy:.1f})\\bord{pbord}\\shad0\\blur{pblur}"
                f"\\1c&H{shadow_bgr}&\\3c&H{shadow_bgr}&\\alpha&HFF&{sh_fades}}}{line_text}"
            )
    for layer, base_ratio, raw_str, rad, bord, mult in (
        (1, outer_base, outer_raw, out_r, out_bord, 1.15),
        (2, inner_base, inner_raw, in_r, in_bord, 1.25),
    ):
        if raw_str <= 0.005 or base_ratio <= 0.005 or rad <= 0.0:
            continue
        passes = [(min(1.0, raw_str), rad)]
        if raw_str > 1.005:
            boost_op = min(1.0, raw_str - 1.0)
            if boost_op > 0.01:
                passes.append((boost_op, round(rad * mult, 1)))
        for p_op, p_r in passes:
            g_fades = _cg_t(tm["ga0"], tm["ga1"], acc_in, f"\\alpha{_cg_alpha_hex(p_op)}")
            if tm["has_exit"]:
                g_fades += _cg_t(tm["gd0"], tm["gd1"], acc_out, "\\alpha&HFF&")
            ev.append(
                f"Dialogue: {layer},{ts_s},{ts_e},Cap,,{mgn},,{{"
                f"{common}\\pos({cx:.1f},{cy:.1f})\\bord{bord:g}\\shad0\\blur{p_r}"
                f"\\1c&H{glow_bgr}&\\3c&H{glow_bgr}&\\alpha&HFF&{g_fades}}}{line_text}"
            )
    in_body = f"\\alpha{core_alpha_hex}" + ("\\blur0" if mb > 0 else "")
    core_fades = _cg_t(tm["a0"], tm["a1"], acc_in, in_body)
    if tm["has_exit"]:
        core_fades += _cg_t(tm["d0"], tm["d1"], acc_out, "\\alpha&HFF&" + (f"\\blur{mb}" if mb > 0 else ""))
    ev.append(
        f"Dialogue: 3,{ts_s},{ts_e},Cap,,{mgn},,{{"
        f"{common}\\pos({cx:.1f},{cy:.1f}){bord_core}\\shad0{init_blur}"
        f"\\1c&H{core_bgr}&\\alpha&HFF&{core_fades}}}{line_text}"
    )
    return ev


def _ls_measure_font(name: str, is_line2: bool = False):
    """Return a _Font instance safely for Light Sweep text layout without ever failing on system serif fonts."""
    if name in FONT_FILES:
        return _Font.get(name)
    return _Font.get("Poppins ExtraBold" if is_line2 else "Montserrat ExtraBold")


def _ls_ass_font_name(name: str, is_line2: bool = False) -> str:
    """Resolve an ASS font family name that libass can render cleanly."""
    if name in FONT_FILES:
        return name
    p = light_sweep.resolve_font_path(name, is_line2=is_line2)
    stem = p.stem.lower()
    if "cinzel" in stem:
        return "Cinzel"
    if "baskerville" in stem:
        return "Libre Baskerville"
    if "playfair" in stem:
        return "Playfair Display"
    if "georgia" in stem:
        return "Georgia"
    if "times" in stem:
        return "Times New Roman"
    if "dejavuserif" in stem:
        return "DejaVu Serif"
    if "liberationserif" in stem:
        return "Liberation Serif"
    return "Poppins ExtraBold" if is_line2 else "Montserrat ExtraBold"


def _ls_group_events(g, start, g_start, g_end, cap_y, st, play_w=W, play_h=H) -> list:
    """Multi-layer ASS fallback renderer for Crimson Light Sweep when Pillow/NumPy RGBA overlay isn't used.

    Preserves exact 2-line contrasting typography, pre-locked coordinates, 3-pass Deep Glow,
    Line 1 dynamic white Light Sweep + halo shift, toggleable Red/Cyan Chromatic Aberration,
    and unified soft black ambient shadow.
    """
    ls = light_sweep.clean_config(st.get("ls"))
    scale_x = play_w / float(W)
    dur_ms = max(120, int(round((g_end - g_start) * 1000)))
    ts_s, ts_e = _ts(g_start), _ts(g_end)

    master_op = ls["masterOpacity"] / 100.0
    if master_op <= 0.005:
        return []

    f1 = _ls_measure_font(ls["l1Font"], is_line2=False)
    f2 = _ls_measure_font(ls["l2Font"], is_line2=True)
    fn1 = _ls_ass_font_name(ls["l1Font"], is_line2=False)
    fn2 = _ls_ass_font_name(ls["l2Font"], is_line2=True)

    s1 = max(24, int(round(ls["l1Size"] * scale_x)))
    s2 = max(18, int(round(ls["l2Size"] * scale_x)))
    sp1 = ls["l1Spacing"] * scale_x
    sp2 = ls["l2Spacing"] * scale_x
    max_w = light_sweep.CAP_MAX_W_LS * scale_x

    raw_words = [w["w"] for w in g]
    l1_cand = [light_sweep.format_word(t, 0, ls) for t in raw_words]
    l2_cand = [light_sweep.format_word(t, 1, ls) for t in raw_words]

    def _meas(font_obj, texts_c, sz, sp):
        ws = [font_obj.width_spaced(t, sz, sp) for t in texts_c]
        gap = max(4.0, (font_obj.width("n n", sz) - 2.0 * font_obj.width("n", sz)) + sp * 1.1)
        return ws, gap

    w1s, gap1 = _meas(f1, l1_cand, s1, sp1)
    w2s, gap2 = _meas(f2, l2_cand, s2, sp2)
    lines = light_sweep.split_two_lines(g, w1s, w2s, gap1, gap2, max_w, ls["splitBalance"])

    def _ln_w(idxs, ws, gap):
        return sum(ws[i] for i in idxs) + gap * max(0, len(idxs) - 1) if idxs else 0.0

    widest1 = _ln_w(lines[0], w1s, gap1) if len(lines) >= 1 else 0.0
    widest2 = _ln_w(lines[1], w2s, gap2) if len(lines) >= 2 else 0.0
    widest = max(widest1, widest2)
    if widest > max_w and widest > 0:
        shrink = max_w / widest
        s1 = max(20, int(round(s1 * shrink)))
        s2 = max(16, int(round(s2 * shrink)))
        sp1 *= shrink
        sp2 *= shrink
        w1s, gap1 = _meas(f1, l1_cand, s1, sp1)
        w2s, gap2 = _meas(f2, l2_cand, s2, sp2)
        widest1 = _ln_w(lines[0], w1s, gap1) if len(lines) >= 1 else 0.0
        widest2 = _ln_w(lines[1], w2s, gap2) if len(lines) >= 2 else 0.0

    raw_x = st.get("x")
    anchor_x = float(round(play_w * (max(0.0, min(100.0, float(raw_x))) / 100.0))) if raw_x is not None else play_w / 2.0
    h1 = f1.em(s1) * 0.92
    h2 = f2.em(s2) * 0.92
    v_gap = ls["lineGap"] * scale_x
    total_h = h1 + (v_gap + h2 if len(lines) >= 2 else 0.0)
    top_y = cap_y - total_h / 2.0

    line_indices = [0] * len(g)
    coords = {}
    u_pos = {}
    for li, ln_idxs in enumerate(lines):
        is_l1 = (li == 0)
        ln_w = widest1 if is_l1 else widest2
        ws_use = w1s if is_l1 else w2s
        gap_use = gap1 if is_l1 else gap2
        mid_y = (top_y + h1 / 2.0) if is_l1 else (top_y + h1 + v_gap + h2 / 2.0)
        cy = mid_y - (f1.cap_shift(s1) if is_l1 else f2.cap_shift(s2))
        cursor_x = anchor_x - ln_w / 2.0
        for wi in ln_idxs:
            line_indices[wi] = li
            cx_w = cursor_x + ws_use[wi] / 2.0
            coords[wi] = (cx_w, cy)
            if is_l1:
                u_pos[wi] = (cx_w - (anchor_x - ln_w / 2.0)) / max(1.0, ln_w)
            cursor_x += ws_use[wi] + gap_use

    word_starts_ms = [max(0, int(round((w["s"] - start - g_start) * 1000))) for w in g]
    timings = light_sweep.word_timings(word_starts_ms, line_indices, dur_ms, ls)

    easing = ls["easing"]
    acc_in, acc_out = (1.0, 1.0) if easing == "linear" else (0.55, 0.55) if easing == "ease_out" else (0.70, 1.45)

    sdx, sdy = light_sweep.shadow_offset(ls["shadowDistance"] * scale_x, ls["shadowAngle"])
    sh_bgr = rgb_to_ass_bgr(ls["shadowColor"])
    sh_op = (ls["shadowOpacity"] / 100.0) * master_op
    sh_blur = round(ls["shadowBlur"] * scale_x, 1)
    sh_bord = round(max(3.0 * scale_x, sh_blur * 0.34), 1) if sh_blur > 0 else 0.0

    ca_on = bool(ls["caEnabled"]) and ls["caOpacity"] > 0 and ls["caDistance"] >= 0.4
    cdx, cdy = light_sweep.ca_offset(ls["caDistance"] * scale_x, ls["caAngle"]) if ca_on else (0.0, 0.0)
    if ca_on and abs(cdx) < 0.6 and abs(cdy) < 0.6:
        cdx = 1.5 * scale_x
    ca_alpha = _cg_alpha_hex((ls["caOpacity"] / 100.0) * master_op * 0.85)
    ca_red_bgr = rgb_to_ass_bgr("FF1E3C")
    ca_cyan_bgr = rgb_to_ass_bgr("00E5FF")

    l1_bgr = rgb_to_ass_bgr(ls["l1Color"])
    l2_bgr = rgb_to_ass_bgr(ls["l2Color"])
    l1_ghex = "FF1620" if (ls["l1GlowMatchColor"] and ls["l1Color"] == "E8141C") else (ls["l1Color"] if ls["l1GlowMatchColor"] else ls["l1GlowColor"])
    l2_ghex = "FFFFFF" if (ls["l2GlowMatchColor"] and ls["l2Color"] == "F2F2F2") else (ls["l2Color"] if ls["l2GlowMatchColor"] else ls["l2GlowColor"])
    l1_gbgr = rgb_to_ass_bgr(l1_ghex)
    l2_gbgr = rgb_to_ass_bgr(l2_ghex)
    sw_bgr = rgb_to_ass_bgr(ls["sweepColor"])
    rose_bgr = rgb_to_ass_bgr("FFF4F5")

    l1_op = (ls["l1Opacity"] / 100.0) * master_op
    l2_op = (ls["l2Opacity"] / 100.0) * master_op
    l1_gstr = (ls["l1GlowIntensity"] / 100.0) * (ls["l1GlowOpacity"] / 100.0) * l1_op
    l2_gstr = (ls["l2GlowIntensity"] / 100.0) * (ls["l2GlowOpacity"] / 100.0) * l2_op
    l1_r = ls["l1GlowRadius"] * scale_x
    l2_r = ls["l2GlowRadius"] * scale_x
    mb = round(ls["microBlur"] * scale_x, 1)

    sweep_on = bool(ls["sweepEnabled"]) and ls["sweepIntensity"] > 0
    sw_dur = max(300, int(ls["sweepDurationMs"]))
    l1_idxs = lines[0] if lines else []
    l1_starts = [word_starts_ms[i] for i in l1_idxs]
    l1_end_ms = max((timings[i]["a1"] for i in l1_idxs), default=dur_ms * 0.5)

    def _word_sweep_window(wi: int, tm: dict):
        if not sweep_on:
            return None
        uw = u_pos.get(wi, 0.5)
        if ls["sweepMode"] == "static":
            if abs(uw - 0.5) <= max(0.22, (ls["sweepWidth"] / 100.0) * 0.75):
                return (tm["a0"], max(tm["a1"], (tm["a0"] + tm["d0"]) // 2), tm["d0"])
            return None
        # Sample sweep_center_u to find when beam peaks on this word
        best_t, best_d = None, 99.0
        step = max(25, dur_ms // 28)
        t_cur = tm["a0"]
        t_lim = max(tm["a1"] + 60, tm["d0"])
        while t_cur <= t_lim:
            uc = light_sweep.sweep_center_u(t_cur, l1_starts, l1_end_ms, dur_ms, ls)
            d = abs(uc - uw)
            if d < best_d:
                best_d, best_t = d, t_cur
            t_cur += step
        if best_t is None or best_d > max(0.32, ls["sweepWidth"] / 100.0):
            return None
        half_ms = max(90, int(round(sw_dur * (ls["sweepWidth"] / 100.0) * 0.55)))
        w0 = max(tm["a0"], best_t - half_ms)
        w1 = min(dur_ms, best_t + half_ms)
        if w1 <= w0 + 20:
            w1 = min(dur_ms, w0 + 120)
        return (w0, max(w0 + 10, min(w1 - 10, best_t)), w1)

    ev = []
    for i in range(len(g)):
        is_l1 = (line_indices[i] == 0)
        t_txt = l1_cand[i] if is_l1 else l2_cand[i]
        cx, cy = coords[i]
        tm = timings[i]
        sz = s1 if is_l1 else s2
        sp = sp1 if is_l1 else sp2
        fn = fn1 if is_l1 else fn2
        bold_tag = "\\b1" if is_l1 else "\\b0"
        line_op = l1_op if is_l1 else l2_op
        if line_op <= 0.005:
            continue
        common = f"\\an5\\fn{fn}{bold_tag}\\fs{sz}\\fsp{sp:.1f}"

        # Layer 0: Soft Black Ambient Shadow
        if sh_op > 0.005:
            sh_a = _cg_alpha_hex(sh_op * (ls["l1Opacity"] if is_l1 else ls["l2Opacity"]) / 100.0)
            sh_f = _cg_t(tm["a0"], tm["a1"], acc_in, f"\\alpha{sh_a}")
            if tm["has_exit"]:
                sh_f += _cg_t(tm["d0"], tm["d1"], acc_out, "\\alpha&HFF&")
            ev.append(
                f"Dialogue: 0,{ts_s},{ts_e},Cap,,0,0,0,,{{{common}\\pos({cx + sdx:.1f},{cy + sdy:.1f})"
                f"\\bord{sh_bord}\\shad0\\blur{sh_blur}\\1c&H{sh_bgr}&\\3c&H{sh_bgr}&\\alpha&HFF&{sh_f}}}{t_txt}"
            )

        # Layer 1: Optional Chromatic Aberration (Glow & Edges / Sweep-Reactive)
        if ca_on and ls["caScope"] in ("glow_edges", "sweep_reactive"):
            ca_f = _cg_t(tm["a0"], tm["a1"], acc_in, f"\\alpha{ca_alpha}")
            if tm["has_exit"]:
                ca_f += _cg_t(tm["d0"], tm["d1"], acc_out, "\\alpha&HFF&")
            ca_blur = round(max(1.2 * scale_x, 2.5 * scale_x), 1)
            ev.append(
                f"Dialogue: 1,{ts_s},{ts_e},Cap,,0,0,0,,{{{common}\\pos({cx - cdx:.1f},{cy - cdy:.1f})"
                f"\\bord1.5\\shad0\\blur{ca_blur}\\1c&H{ca_red_bgr}&\\3c&H{ca_red_bgr}&\\alpha&HFF&{ca_f}}}{t_txt}"
            )
            ev.append(
                f"Dialogue: 1,{ts_s},{ts_e},Cap,,0,0,0,,{{{common}\\pos({cx + cdx:.1f},{cy + cdy:.1f})"
                f"\\bord1.5\\shad0\\blur{ca_blur}\\1c&H{ca_cyan_bgr}&\\3c&H{ca_cyan_bgr}&\\alpha&HFF&{ca_f}}}{t_txt}"
            )

        # Layers 2 & 3: 3-Pass Inverse-Square Deep Glow
        gstr = l1_gstr if is_l1 else l2_gstr
        grad = l1_r if is_l1 else l2_r
        gbgr = l1_gbgr if is_l1 else l2_gbgr
        sw_win = _word_sweep_window(i, tm) if is_l1 else None

        if gstr > 0.005 and grad > 0.2:
            passes = [
                (2, min(1.0, gstr * 0.42), round(grad * 1.15, 1), round(max(3.5 * scale_x, grad * 0.28), 1)),
                (2, min(1.0, gstr * 0.72), round(grad * 0.56, 1), round(max(2.2 * scale_x, grad * 0.20), 1)),
                (3, min(1.0, gstr * 0.95), round(max(2.0 * scale_x, grad * 0.18), 1), round(max(1.5 * scale_x, grad * 0.12), 1)),
            ] if is_l1 else [
                (2, min(1.0, gstr * 0.55), round(grad * 0.65, 1), round(max(1.8 * scale_x, grad * 0.18), 1)),
                (3, min(1.0, gstr * 0.85), round(max(1.5 * scale_x, grad * 0.22), 1), round(max(1.0 * scale_x, grad * 0.10), 1)),
            ]
            for layer_i, p_op, p_blur, p_bord in passes:
                gf = _cg_t(tm["ga0"], tm["ga1"], acc_in, f"\\alpha{_cg_alpha_hex(p_op)}")
                if tm["has_exit"]:
                    gf += _cg_t(tm["gd0"], tm["gd1"], acc_out, "\\alpha&HFF&")
                # Sweep-driven halo shift toward rose-white on Line 1 tight/mid glow
                if is_l1 and sw_win and ls["sweepGlowShift"] > 10 and layer_i == 3:
                    w0, wp, w1 = sw_win
                    gf += _cg_t(w0, wp, 0.7, f"\\1c&H{rose_bgr}&\\3c&H{rose_bgr}&")
                    if ls["sweepMode"] != "static":
                        gf += _cg_t(wp, w1, 1.3, f"\\1c&H{gbgr}&\\3c&H{gbgr}&")
                ev.append(
                    f"Dialogue: {layer_i},{ts_s},{ts_e},Cap,,0,0,0,,{{{common}\\pos({cx:.1f},{cy:.1f})"
                    f"\\bord{p_bord}\\shad0\\blur{p_blur}\\1c&H{gbgr}&\\3c&H{gbgr}&\\alpha&HFF&{gf}}}{t_txt}"
                )

        # Layer 4: Core Fill (Line 1 Crimson + Clipped Light Sweep lift; Line 2 crisp Off-White)
        core_bgr = l1_bgr if is_l1 else l2_bgr
        core_a = _cg_alpha_hex(line_op)
        init_b = f"\\blur{mb}" if (is_l1 and mb > 0) else "\\blur0"
        in_body = f"\\alpha{core_a}" + ("\\blur0" if (is_l1 and mb > 0) else "")
        cf = _cg_t(tm["a0"], tm["a1"], acc_in, in_body)
        if is_l1 and sw_win:
            w0, wp, w1 = sw_win
            cf += _cg_t(w0, wp, 0.65, f"\\1c&H{sw_bgr}&")
            if ls["sweepMode"] != "static":
                cf += _cg_t(wp, w1, 1.35, f"\\1c&H{core_bgr}&")
        if tm["has_exit"]:
            cf += _cg_t(tm["d0"], tm["d1"], acc_out, "\\alpha&HFF&")
        ev.append(
            f"Dialogue: 4,{ts_s},{ts_e},Cap,,0,0,0,,{{{common}\\pos({cx:.1f},{cy:.1f})"
            f"\\bord0\\shad0{init_b}\\1c&H{core_bgr}&\\alpha&HFF&{cf}}}{t_txt}"
        )

        # Layer 5: Optional Full-Text Chromatic Aberration
        if ca_on and ls["caScope"] == "full_text":
            ca_f = _cg_t(tm["a0"], tm["a1"], acc_in, f"\\alpha{ca_alpha}")
            if tm["has_exit"]:
                ca_f += _cg_t(tm["d0"], tm["d1"], acc_out, "\\alpha&HFF&")
            ev.append(
                f"Dialogue: 5,{ts_s},{ts_e},Cap,,0,0,0,,{{{common}\\pos({cx - cdx:.1f},{cy - cdy:.1f})"
                f"\\bord0\\shad0\\blur0.8\\1c&H{ca_red_bgr}&\\alpha&HFF&{ca_f}}}{t_txt}"
            )
            ev.append(
                f"Dialogue: 5,{ts_s},{ts_e},Cap,,0,0,0,,{{{common}\\pos({cx + cdx:.1f},{cy + cdy:.1f})"
                f"\\bord0\\shad0\\blur0.8\\1c&H{ca_cyan_bgr}&\\alpha&HFF&{ca_f}}}{t_txt}"
            )

    return ev


def _ls_whole_line_events(line_text, g_start, g_end, cap_y, size, f, st, play_w=W, play_h=H, wrap=False) -> list:
    """Joined-script (Hindi/Urdu/non-Latin) fallback for Crimson Light Sweep."""
    ls = light_sweep.clean_config(st.get("ls"))
    scale_x = play_w / float(W)
    dur_ms = max(120, int(round((g_end - g_start) * 1000)))
    ts_s, ts_e = _ts(g_start), _ts(g_end)
    tm = light_sweep.word_timings([0], [0], dur_ms, ls)[0]
    raw_x = st.get("x")
    cx = float(round(play_w * (max(0.0, min(100.0, float(raw_x))) / 100.0))) if raw_x is not None else play_w / 2.0
    cy = cap_y - f.cap_shift(size)
    master_op = ls["masterOpacity"] / 100.0
    l1_bgr = rgb_to_ass_bgr(ls["l1Color"])
    l1_gbgr = rgb_to_ass_bgr(ls["l1Color"] if ls["l1GlowMatchColor"] else ls["l1GlowColor"])
    sh_bgr = rgb_to_ass_bgr(ls["shadowColor"])
    sdx, sdy = light_sweep.shadow_offset(ls["shadowDistance"] * scale_x, ls["shadowAngle"])
    sh_blur = round(ls["shadowBlur"] * scale_x, 1)
    sh_bord = round(max(3.0 * scale_x, sh_blur * 0.34), 1) if sh_blur > 0 else 0.0
    qtag = "\\q0" if wrap else ""
    mgn = "60,60,0" if wrap else "0,0,0"
    common = f"\\an5{qtag}\\fs{size}"
    ev = []
    if ls["shadowOpacity"] > 0 and master_op > 0.005:
        sh_f = _cg_t(tm["a0"], tm["a1"], 0.55, f"\\alpha{_cg_alpha_hex((ls['shadowOpacity'] / 100.0) * master_op)}")
        if tm["has_exit"]:
            sh_f += _cg_t(tm["d0"], tm["d1"], 0.55, "\\alpha&HFF&")
        ev.append(
            f"Dialogue: 0,{ts_s},{ts_e},Cap,,{mgn},,{{"
            f"{common}\\pos({cx + sdx:.1f},{cy + sdy:.1f})\\bord{sh_bord}\\shad0\\blur{sh_blur}"
            f"\\1c&H{sh_bgr}&\\3c&H{sh_bgr}&\\alpha&HFF&{sh_f}}}{line_text}"
        )
    gstr = (ls["l1GlowIntensity"] / 100.0) * (ls["l1GlowOpacity"] / 100.0) * master_op
    if gstr > 0.005:
        gf = _cg_t(tm["ga0"], tm["ga1"], 0.55, f"\\alpha{_cg_alpha_hex(min(1.0, gstr * 0.85))}")
        if tm["has_exit"]:
            gf += _cg_t(tm["gd0"], tm["gd1"], 0.55, "\\alpha&HFF&")
        ev.append(
            f"Dialogue: 2,{ts_s},{ts_e},Cap,,{mgn},,{{"
            f"{common}\\pos({cx:.1f},{cy:.1f})\\bord4\\shad0\\blur{round(ls['l1GlowRadius'] * scale_x * 0.65, 1)}"
            f"\\1c&H{l1_gbgr}&\\3c&H{l1_gbgr}&\\alpha&HFF&{gf}}}{line_text}"
        )
    cf = _cg_t(tm["a0"], tm["a1"], 0.55, f"\\alpha{_cg_alpha_hex((ls['l1Opacity'] / 100.0) * master_op)}")
    if tm["has_exit"]:
        cf += _cg_t(tm["d0"], tm["d1"], 0.55, "\\alpha&HFF&")
    ev.append(
        f"Dialogue: 4,{ts_s},{ts_e},Cap,,{mgn},,{{"
        f"{common}\\pos({cx:.1f},{cy:.1f})\\bord0\\shad0\\blur0\\1c&H{l1_bgr}&\\alpha&HFF&{cf}}}{line_text}"
    )
    return ev


def _sap_ass_font_name(name: str, is_highlight: bool = False) -> str:
    """Resolve an ASS font family name for Sapphire Italic ASS fallback."""
    if name in templates.FONTS:
        return name
    p = sapphire_italic.resolve_font_path(name, is_highlight=is_highlight)
    meta = templates.read_font_metadata(p)
    for k in ("full_name", "family", "preferred_family"):
        if meta.get(k):
            return meta[k]
    return "C059 Roman" if is_highlight else "Poppins ExtraBold"


def _sap_group_events(g, start, g_start, g_end, cap_y, st, strong, play_w=W, play_h=H) -> list:
    """Clean ASS fallback renderer for Sapphire Italic + Soft Word Rise when RGBA overlay isn't used."""
    sap = sapphire_italic.clean_config(st.get("sap"))
    scale = play_w / float(sapphire_italic.DESIGN_W)
    f_body = _Font.get(sap["bodyFont"]) if sap["bodyFont"] in templates.FONTS else _Font.get("Poppins ExtraBold")
    f_hi = _Font.get(sap["highlightFont"]) if sap["highlightFont"] in templates.FONTS else _Font.get("C059 Roman")
    fn_body = _sap_ass_font_name(sap["bodyFont"], is_highlight=False)
    fn_hi = _sap_ass_font_name(sap["highlightFont"], is_highlight=True)

    base_sz = max(20, int(round(sap["fontSize"] * scale)))
    hi_sz = max(22, int(round(sap["fontSize"] * (sap["highlightSizeRatio"] / 100.0) * scale)))
    lsp = sap["letterSpacing"] * scale
    wgap = sap["wordSpacing"] * scale
    lgap = sap["lineSpacing"] * scale
    max_w = sapphire_italic.CAP_MAX_W_DESIGN * scale

    texts = [re.sub(r"[.,;:]+$", "", str(w["w"]).strip()) or str(w["w"]).strip() for w in g]
    kw_set = sapphire_italic.select_smart_keywords(g, sap, strong) if sap["highlightMode"] == "auto" else set()
    widths = [
        (f_hi.width(t, hi_sz) if (i in kw_set) else f_body.width(t, base_sz)) + max(0, len(t) - 1) * lsp
        for i, t in enumerate(texts)
    ]
    lines = sapphire_italic.split_lines_prelocked(widths, wgap, max_w, sap["maxLines"])

    hi_colors = sapphire_italic.effective_highlight_colors(sap)
    norm_bgr = rgb_to_ass_bgr(sap["normalColor"])
    hi_bgr = rgb_to_ass_bgr(sap["highlightColor"])
    glow_bgr = rgb_to_ass_bgr(hi_colors["glowHex"])

    cx = round(play_w * (float(st["x"]) / 100.0), 1) if st.get("x") is not None else play_w / 2.0
    cy = float(cap_y)
    step_y = sapphire_italic.compute_line_step(base_sz, sap["lineSpacing"], scale)
    total_h = step_y * max(0, len(lines) - 1)
    rise_px = sap["riseDistance"] * scale
    dur_ms = max(120, int(round((g_end - g_start) * 1000)))
    starts_ms, word_durs_ms = sapphire_italic.compute_cue_word_schedule(g, float(dur_ms), sap)
    ts_s, ts_e = _ts(g_start), _ts(g_end)
    g_int = sap["glowIntensity"] / 100.0
    g_spr = sap["glowSpread"] / 100.0
    fade_out = int(round(sapphire_italic.effective_exit_ms(dur_ms, sap)))
    ev = []

    for li, idxs in enumerate(lines):
        ln_w = sum(widths[i] for i in idxs) + wgap * max(0, len(idxs) - 1)
        x = cx - ln_w / 2.0
        # Baseline-aligned anchor (\an2) so body + larger italic highlight words share one baseline
        y = cy - total_h / 2.0 + base_sz * 0.45 + li * step_y
        for wi in idxs:
            txt = texts[wi]
            is_hi = wi in kw_set
            w_cx = x + widths[wi] / 2.0
            fn = fn_hi if is_hi else fn_body
            fs = hi_sz if is_hi else base_sz
            col = hi_bgr if is_hi else norm_bgr
            gcol = glow_bgr if is_hi else norm_bgr
            it_tag = "\\i1" if is_hi else "\\i0"
            a0 = int(round(starts_ms[wi]))
            w_mot = int(round(word_durs_ms[wi]))
            # Match fast-settling cubic-bezier feel (~35% accel) in ASS fallback
            a1 = min(dur_ms, a0 + max(90, int(round(w_mot * 0.42))))
            move_tag = f"\\move({w_cx:.1f},{y + rise_px:.1f},{w_cx:.1f},{y:.1f},{a0},{a1})" if rise_px > 0.5 else f"\\pos({w_cx:.1f},{y:.1f})"
            fade_tag = f"\\t({a0},{min(dur_ms, a0 + max(80, int(w_mot * 0.40)))},\\alpha&H00&)"
            if fade_out > 0:
                fade_tag += f"\\t({max(a1, dur_ms - fade_out)},{dur_ms},\\alpha&HFF&)"
            common = f"\\an2\\q2\\fn{fn}\\fs{fs}{it_tag}\\fsp{lsp:.1f}{move_tag}"
            if sap["backingEnabled"] and sap["backingOpacity"] > 0:
                bk_a = max(0, min(255, int(round((1.0 - (sap["backingOpacity"] / 100.0) * 0.65) * 255))))
                bk_b = max(6.0, 14.0 * scale * (0.3 + 0.7 * sap["backingSoftness"] / 100.0))
                ev.append(
                    f"Dialogue: 1,{ts_s},{ts_e},Cap,,0,0,0,,{{{common}\\bord{bk_b:.1f}\\shad0\\blur{bk_b * 1.4:.1f}"
                    f"\\1c&H1C1515&\\3c&H1C1515&\\alpha&HFF&\\t({a0},{min(dur_ms, a0 + max(80, int(w_mot * 0.45)))},\\alpha&H{bk_a:02X}&)}}{txt}"
                )
            if g_int > 0.02:
                ga = max(35, min(230, int(round((1.0 - min(0.75, 0.45 * g_int)) * 255))))
                gb = max(4.0, (12.0 if is_hi else 7.0) * max(0.15, g_spr) * scale)
                ev.append(
                    f"Dialogue: 2,{ts_s},{ts_e},Cap,,0,0,0,,{{{common}\\bord{gb * 0.55:.1f}\\shad0\\blur{gb:.1f}"
                    f"\\1c&H{gcol}&\\3c&H{gcol}&\\alpha&HFF&\\t({a0},{a1},\\alpha&H{ga:02X}&)}}{txt}"
                )
            ev.append(
                f"Dialogue: 4,{ts_s},{ts_e},Cap,,0,0,0,,{{{common}\\bord0\\shad0\\blur0\\1c&H{col}&\\alpha&HFF&{fade_tag}}}{txt}"
            )
            x += widths[wi] + wgap
    return ev


def _sap_whole_line_events(line_text, g_start, g_end, cap_y, size, f, st, play_w=W, play_h=H, wrap=False) -> list:
    sap = sapphire_italic.clean_config(st.get("sap"))
    cx = round(play_w * (float(st["x"]) / 100.0), 1) if st.get("x") is not None else play_w / 2.0
    cy = float(cap_y)
    col = rgb_to_ass_bgr(sap["normalColor"])
    q = "\\q0" if wrap else "\\q2"
    ts_s, ts_e = _ts(g_start), _ts(g_end)
    return [f"Dialogue: 4,{ts_s},{ts_e},Cap,,60,60,0,,{{\\an5{q}\\pos({cx:.1f},{cy:.1f})\\fs{size}\\bord0\\shad0\\1c&H{col}&}}{line_text}"]


def _cap_style(cap):
    """A template's caption settings (or an old style name) as what the caption drawing below needs."""
    if not isinstance(cap, dict):
        cap = templates.legacy(cap if cap in STYLES else "bounce")["cap"]
    cap = templates.clean_look({"cap": cap})["cap"]
    size = cap["size"]
    pop = cap["pop"] if cap["anim"] == "pop" else 100
    is_neon = cap["anim"] == "neon"
    is_cg = cap["anim"] == "cinematic_glow"
    is_ls = cap["anim"] == "light_sweep"
    is_sap = cap["anim"] == "soft_word_rise"
    no_base_edge = is_neon or is_cg or is_ls or is_sap
    return {"font": cap["font"], "size": size, "base": rgb_to_ass_bgr(cap["color"]), "active": rgb_to_ass_bgr(cap["hi"]),
            "strong": rgb_to_ass_bgr(cap["key"]), "hi_rgb": cap["hi"], "color_rgb": cap["color"],
            "outline": 0 if no_base_edge else cap["outline"], "shadow": 0 if no_base_edge else (4 if cap["shadow"] else 0),
            "pop": pop, "upper": cap["upper"], "per": cap["per"], "anim": cap["anim"], "bg": cap["bg"], "bgc": rgb_to_ass_bgr(cap["bgc"]),
            "hue_shift": cap["hue_shift"], "two_tone": cap["two_tone"], "glow": cap["glow"],
            "italic": cap["italic"], "wipe": cap["wipe"], "x": cap.get("x"), "y": cap.get("y"),
            "cg": cap.get("cinematicGlow") if is_cg else None,
            "ls": cap.get("lightSweep") if is_ls else None,
            "sap": cap.get("sapphireItalic") if is_sap else None}


def _round_box(x0, y0, x1, y1, r):
    n = lambda v: f"{v:.0f}"                                                         # noqa: E731
    return (f"m {n(x0 + r)} {n(y0)} l {n(x1 - r)} {n(y0)} b {n(x1)} {n(y0)} {n(x1)} {n(y0)} {n(x1)} {n(y0 + r)} "
            f"l {n(x1)} {n(y1 - r)} b {n(x1)} {n(y1)} {n(x1)} {n(y1)} {n(x1 - r)} {n(y1)} "
            f"l {n(x0 + r)} {n(y1)} b {n(x0)} {n(y1)} {n(x0)} {n(y1)} {n(x0)} {n(y1 - r)} "
            f"l {n(x0)} {n(y0 + r)} b {n(x0)} {n(y0)} {n(x0)} {n(y0)} {n(x0 + r)} {n(y0)}")


_SCRIPT_RANGES = {"ur": re.compile(r"[\u0600-\u06FF\u0750-\u077F\uFB50-\uFDFF\uFE70-\uFEFF]"), "hi": re.compile(r"[\u0900-\u097F]")}


def _in_script(text, script) -> bool:
    """Is this text written (mostly) in the given script's own letters (Urdu or Devanagari)?"""
    rx, letters = _SCRIPT_RANGES.get(script), [c for c in str(text or "") if c.isalpha()]
    return bool(rx and letters and sum(1 for c in letters if rx.match(c)) >= len(letters) / 2)


def _placed(groups, places, start):
    """Caption groups where the captions move with the layout (places: [(from, to, height)] in clip seconds): a group
    never runs across a change, and each comes with its height and the moment it must be gone."""
    def at(w):
        t = w["s"] - start
        return next((i for i, (a, b, _y) in enumerate(places) if t < b), len(places) - 1)
    out, spots = [], []
    for g in groups:
        cur, here = [], None
        for w in g:
            i = at(w)
            if cur and places[i][2] != places[here][2]:
                out.append(cur)
                spots.append((places[here][2], places[here][1]))
                cur = []
            cur.append(w)
            here = i
        out.append(cur)
        last = here                                   # gone at the next change of height
        while last + 1 < len(places) and places[last + 1][2] == places[here][2]:
            last += 1
        spots.append((places[here][2], places[last][1]))
    return out, spots


def build_ass(words, start, end, hook, style_name, highlight, hook_y, cap_y, note="", info=None, show_hook=True, hook_look=None,
              script="", places=None, play_w=W, play_h=H, skip_ls_ass=False, skip_sap_ass=False) -> str:
    """style_name: a template's caption settings (dict), or one of the old style names. script: "ur" or "hi" when the
    captions are in Urdu or Hindi script. places: where the captions go over time, when the layout changes."""
    st = _cap_style(style_name)
    cg_log = st.get("cg") or {}
    pos_x_pct = round(float(st["x"]), 1) if st.get("x") is not None else 50.0
    pos_y_pct = round(float(st["y"]), 1) if st.get("y") is not None else round(float(cap_y) / max(1, play_h) * 100.0, 1)
    if st["anim"] == "cinematic_glow":
        print(
            f"[PeakCut] Caption render: anim={st['anim']} lines={cg_log.get('lineCount', '2')} "
            f"kw_on={bool(cg_log.get('keywordHighlight', False))} kw_color=#{cg_log.get('keywordColor', '22C55E')} "
            f"glow={cg_log.get('glowIntensity', 100)}% shadow={cg_log.get('shadowOpacity', 52)}% "
            f"pos=({pos_x_pct}%,{pos_y_pct}%)",
            flush=True,
        )
    elif st["anim"] == "light_sweep":
        ls_log = st.get("ls") or {}
        print(
            f"[PeakCut] Caption render: anim=light_sweep l1=#{ls_log.get('l1Color', 'E8141C')} "
            f"l2=#{ls_log.get('l2Color', 'F2F2F2')} "
            f"sweep={'on' if ls_log.get('sweepEnabled', True) else 'off'} "
            f"ca={'on' if ls_log.get('caEnabled', False) else 'off'} "
            f"glow={ls_log.get('l1GlowIntensity', 100)}% shadow={ls_log.get('shadowOpacity', 74)}% "
            f"pos=({pos_x_pct}%,{pos_y_pct}%)",
            flush=True,
        )
    elif st["anim"] == "soft_word_rise":
        sap_log = st.get("sap") or {}
        print(
            f"[PeakCut] Caption render: anim=soft_word_rise body=#{sap_log.get('normalColor', 'FAFAFC')} "
            f"hi=#{sap_log.get('highlightColor', '407CEC')} match_glow={bool(sap_log.get('glowMatchHighlightColor', True))} "
            f"glow={sap_log.get('glowIntensity', 100)}% backing={sap_log.get('backingOpacity', 67)}% "
            f"mode={sap_log.get('highlightMode', 'auto')} pos=({pos_x_pct}%,{pos_y_pct}%)",
            flush=True,
        )
    else:
        print(
            f"[PeakCut] Caption render: anim={st['anim']} lines=1 kw_on=False "
            f"kw_color=#{st['color_rgb']} glow={st['glow']}% shadow={100 if st['shadow'] else 0}% "
            f"pos=({pos_x_pct}%,{pos_y_pct}%)",
            flush=True,
        )
    if script in SCRIPT_FONTS:
        name, _f, grow = SCRIPT_FONTS[script]
        st.update(font=name, size=int(st["size"] * grow), upper=False)
        # the heading keeps its own font and design: the script's font only when the heading itself is written in it
        if _in_script(hook, script):
            hook_look = dict(hook_look or templates.clean_look({})["hook"], font=name, upper=False)
    words = [dict(w, s=w["s"] - CAPTION_LEAD, e=w["e"] - CAPTION_LEAD) for w in words]
    strong = {_key(h) for h in highlight if _key(h)}
    head = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {play_w}
PlayResY: {play_h}
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Cap,{st['font']},{st['size']},&H00{st['base']},&H00{st['base']},&H00000000,&H70000000,0,0,0,0,100,100,0,0,1,{st['outline']},{st['shadow']},5,0,0,0,1
Style: Hook,{HOOK['font']},{HOOK['size']},&H00{HOOK['ink']},&H00{HOOK['ink']},&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,0,0,5,0,0,0,1
Style: Note,{HOOK['font']},46,&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,4,0,5,0,0,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    dur = end - start
    ev = _hook_events(_clean(hook), dur, hook_y, info, hook_look) if show_hook else []
    note = _clean(note)[:60]
    if note:                            # the campaign's fixed line (a tag, a link), small, just under the heading
        nf, ns = _Font.get(HOOK["font"]), 46
        if nf.width(note, ns) > 940:
            ns = max(26, int(ns * 940 / nf.width(note, ns)))
        ny = ((info or {}).get("bottom") or hook_y) + 50
        ev.append(f"Dialogue: 4,{_ts(0)},{_ts(dur)},Note,,0,0,0,,{{\\an5\\pos({W // 2},{ny:.0f})\\fs{ns}}}{note}")
    if (skip_ls_ass and st["anim"] == "light_sweep") or (skip_sap_ass and st["anim"] == "soft_word_rise"):
        return head + "\n".join(ev) + "\n"
    f = _ls_measure_font(st["font"]) if st["anim"] == "light_sweep" else _Font.get(st["font"])
    inside = [dict(w, w=_clean(w["w"])) for w in words if w["s"] >= start - 0.05 and w["s"] < end]
    inside = sorted((w for w in inside if w["w"]), key=lambda w: w["s"])
    for i, w in enumerate(inside[:-1]):
        w["e"] = max(w["s"], min(w["e"], inside[i + 1]["s"]))
    if st["anim"] == "cinematic_glow":
        cg_max_chars = max(48, st["per"] * 10)
    elif st["anim"] == "light_sweep":
        cg_max_chars = max(46, st["per"] * 10)
    elif st["anim"] == "soft_word_rise":
        cg_max_chars = 28 if (st.get("sap") or {}).get("maxLines", 2) == 1 else 44
    else:
        cg_max_chars = 28 if st["anim"] == "neon" and st["two_tone"] and st["per"] >= 2 else 16
    groups = _groups(inside, st["per"], max_chars=cg_max_chars)
    if st["anim"] == "cinematic_glow" and script not in SCRIPT_FONTS and st.get("cg", {}).get("lineCount") == "1":
        groups = _cg_split_single_line_groups(groups, f, st, strong, play_w)
    spots = None
    if places and groups:
        groups, spots = _placed(groups, places, start)
    if script in SCRIPT_FONTS:                           # a whole line at a time: the word being said in its colour
        for gi, g in enumerate(groups):
            g_start = max(0.0, g[0]["s"] - start)
            g_end = min(g[-1]["e"] + 0.25, groups[gi + 1][0]["s"] if gi + 1 < len(groups) else end) - start
            if spots:
                cap_y, until = spots[gi]
                g_end = min(g_end, max(until, g_start + 0.1))
            if g_end - g_start < 0.02:
                continue
            texts = [re.sub(r"[.,;:]+$", "", x["w"]) for x in g]
            size = st["size"]
            wide = f.width(" ".join(texts), size)
            if wide > CAP_MAX_W:
                size = max(36, int(size * CAP_MAX_W / wide))
            pos = f"\\an5\\pos({W // 2},{cap_y - f.cap_shift(size):.0f})\\fs{size}"
            base = [st["strong"] if _key(x["w"]) in strong else st["base"] for x in g]

            def line(on):
                parts = []
                for i, t in enumerate(texts):
                    lit = st["anim"] != "none" and (i == on or (st["anim"] == "fill" and 0 <= i < on))
                    parts.append(f"{{\\c&H{st['active'] if lit else base[i]}&}}{t}")
                return " ".join(parts)
            if st["anim"] == "cinematic_glow":
                cg_size = st["size"]
                max_tok_w = max((f.width(t, cg_size) for t in texts), default=0.0)
                if max_tok_w > CAP_MAX_W and max_tok_w > 0:
                    cg_size = max(36, int(cg_size * CAP_MAX_W / max_tok_w))
                ev.extend(_cg_whole_line_events(" ".join(texts), g_start, g_end, cap_y, cg_size, f, st, play_w, play_h, wrap=True))
                continue
            if st["anim"] == "light_sweep":
                ev.extend(_ls_whole_line_events(" ".join(texts), g_start, g_end, cap_y, size, f, st, play_w, play_h))
                continue
            if st["anim"] == "soft_word_rise":
                ev.extend(_sap_whole_line_events(" ".join(texts), g_start, g_end, cap_y, size, f, st, play_w, play_h))
                continue
            marks = [max(g_start, x["s"] - start) for x in g] + [g_end]
            if st["anim"] == "none":
                ev.append(f"Dialogue: 1,{_ts(g_start)},{_ts(g_end)},Cap,,0,0,0,,{{{pos}}}{line(-1)}")
                continue
            if marks[0] - g_start >= 0.02:
                ev.append(f"Dialogue: 1,{_ts(g_start)},{_ts(marks[0])},Cap,,0,0,0,,{{{pos}}}{line(-1)}")
            for i in range(len(g)):
                a, b = marks[i], marks[i + 1]
                if b - a >= 0.02:
                    ev.append(f"Dialogue: 1,{_ts(a)},{_ts(b)},Cap,,0,0,0,,{{{pos}}}{line(i)}")
        return head + "\n".join(ev) + "\n"
    for gi, g in enumerate(groups):
        g_start = max(0.0, g[0]["s"] - start)
        if st["anim"] == "cinematic_glow" and st.get("cg"):
            tail = max(0.25, st["cg"]["disappearMs"] / 1000.0)
        elif st["anim"] == "light_sweep" and st.get("ls"):
            tail = max(0.18, st["ls"]["exitMs"] / 1000.0 + 0.12)
        elif st["anim"] == "soft_word_rise" and st.get("sap"):
            tail = 0.24 if st["sap"].get("exitStyle") == "soft_fade" else 0.14
        else:
            tail = 0.25
        g_end = min(g[-1]["e"] + tail, groups[gi + 1][0]["s"] if gi + 1 < len(groups) else end, end) - start
        if spots:
            cap_y, until = spots[gi]
            g_end = min(g_end, max(until, g_start + 0.1))
        if g_end - g_start < 0.02:
            continue
        texts = []
        for x in g:
            t = re.sub(r"[.,;:]+$", "", x["w"])
            texts.append(t.upper() if st["upper"] else t)
        if not all(roman.drawable(t) for t in texts):
            # A script the caption font cannot draw (Japanese, Thai, Chinese...): its words cannot be measured, so
            # they are not placed one by one. The line is drawn whole and centred, in a font the system has for it.
            line = " ".join(texts)
            fs = max(44, min(int(st["size"] * 0.7), int(1500 / max(1, len(line)) * 1.6)))
            if st["anim"] == "cinematic_glow":
                ev.extend(_cg_whole_line_events(line, g_start, g_end, cap_y, fs, f, st, play_w, play_h, wrap=True))
            elif st["anim"] == "light_sweep":
                ev.extend(_ls_whole_line_events(line, g_start, g_end, cap_y, fs, f, st, play_w, play_h, wrap=True))
            elif st["anim"] == "soft_word_rise":
                ev.extend(_sap_whole_line_events(line, g_start, g_end, cap_y, fs, f, st, play_w, play_h, wrap=True))
            else:
                ev.append(f"Dialogue: 1,{_ts(g_start)},{_ts(g_end)},Cap,,60,60,0,,{{\\an5\\pos({W // 2},{cap_y:.0f})\\q0\\fs{fs}}}{line}")
            continue
        if st["anim"] == "neon":
            ev.extend(_neon_group_events(g, texts, gi, start, g_start, g_end, cap_y, f, st))
            continue
        if st["anim"] == "cinematic_glow":
            ev.extend(_cg_group_events(g, texts, start, g_start, g_end, cap_y, f, st, strong, play_w, play_h))
            continue
        if st["anim"] == "light_sweep":
            ev.extend(_ls_group_events(g, start, g_start, g_end, cap_y, st, play_w, play_h))
            continue
        if st["anim"] == "soft_word_rise":
            ev.extend(_sap_group_events(g, start, g_start, g_end, cap_y, st, strong, play_w, play_h))
            continue
        size = st["size"]
        gap = f.width("n n", size) - 2 * f.width("n", size) + (2 * st["outline"] + 6) * size / st["size"] + (size * 0.2 if st["anim"] == "box" else 0)   # a space, plus room for both outlines
        total = sum(f.width(t, size) for t in texts) + gap * (len(texts) - 1)
        if total > CAP_MAX_W:                                  # a long phrase: shrink it to fit, never run off the frame
            size = max(36, int(size * CAP_MAX_W / total))
            gap = f.width("n n", size) - 2 * f.width("n", size) + (2 * st["outline"] + 6) * size / st["size"] + (size * 0.2 if st["anim"] == "box" else 0)   # a space, plus room for both outlines
            total = sum(f.width(t, size) for t in texts) + gap * (len(texts) - 1)
        cy = cap_y - f.cap_shift(size)
        x = (W - total) / 2
        if st["bg"]:                                       # a rounded box behind the whole line
            ch = f.cap * size / (f.asc + f.desc)
            px, py = size * 0.28, ch * 0.55
            box = _round_box(x - px, cap_y - ch / 2 - py, x + total + px, cap_y + ch / 2 + py, min(size * 0.22, ch))
            ev.append(f"Dialogue: 0,{_ts(g_start)},{_ts(g_end)},Cap,,0,0,0,,{{\\an7\\pos(0,0)\\bord0\\shad0\\c&H{st['bgc']}&\\p1}}{box}{{\\p0}}")
        p = st["pop"]
        for i, (w, t) in enumerate(zip(g, texts)):
            wd = f.width(t, size)
            p = max(104, min(st["pop"], 100 + int(2200 / max(wd, 1)))) if st["pop"] > 100 else 100   # long words grow less, so they never touch their neighbours
            pos = f"\\an5\\pos({x + wd / 2:.0f},{cy:.0f})\\fs{size}"
            x += wd + gap
            a = max(g_start, w["s"] - start)
            b = (g[i + 1]["s"] - start) if i + 1 < len(g) else g_end
            base = st["strong"] if _key(w["w"]) in strong else st["base"]
            anim = st["anim"]
            if anim == "none":                                                        # plain: the words just sit there
                ev.append(f"Dialogue: 1,{_ts(g_start)},{_ts(g_end)},Cap,,0,0,0,,{{{pos}\\c&H{base}&}}{t}")
                continue
            if a - g_start >= 0.02:                                                   # waiting to be said
                ev.append(f"Dialogue: 1,{_ts(g_start)},{_ts(a)},Cap,,0,0,0,,{{{pos}\\c&H{base}&}}{t}")
            if b - a >= 0.02:                                                         # being said
                if anim == "pop":                                                     # its colour and a quick pop, in front
                    ev.append(f"Dialogue: 2,{_ts(a)},{_ts(b)},Cap,,0,0,0,,{{{pos}\\c&H{st['active']}&\\fscx94\\fscy94"
                              f"\\t(0,90,\\fscx{p}\\fscy{p})\\t(90,200,\\fscx{p - 5}\\fscy{p - 5})}}{t}")
                elif anim == "box":                                                   # in a rounded box of its colour
                    cx, mid = x - gap - wd / 2, cap_y
                    ch = f.cap * size / (f.asc + f.desc)
                    px, py = size * 0.16, ch * 0.42
                    box = _round_box(cx - wd / 2 - px, mid - ch / 2 - py, cx + wd / 2 + px, mid + ch / 2 + py, min(size * 0.16, ch))
                    ev.append(f"Dialogue: 0,{_ts(a)},{_ts(b)},Cap,,0,0,0,,{{\\an7\\pos(0,0)\\bord0\\shad0\\c&H{st['active']}&\\p1}}{box}{{\\p0}}")
                    ev.append(f"Dialogue: 2,{_ts(a)},{_ts(b)},Cap,,0,0,0,,{{{pos}\\bord0\\shad0\\c&H{base}&}}{t}")
                else:                                                                 # fill: said words keep the colour
                    ev.append(f"Dialogue: 2,{_ts(a)},{_ts(b)},Cap,,0,0,0,,{{{pos}\\c&H{st['active']}&}}{t}")
            if g_end - b >= 0.02:                                                     # said
                if anim == "pop":
                    ev.append(f"Dialogue: 1,{_ts(b)},{_ts(g_end)},Cap,,0,0,0,,{{{pos}\\c&H{base}&\\fscx{p - 5}\\fscy{p - 5}"
                              f"\\t(0,90,\\fscx100\\fscy100)}}{t}")
                else:
                    ev.append(f"Dialogue: 1,{_ts(b)},{_ts(g_end)},Cap,,0,0,0,,{{{pos}\\c&H{st['active'] if anim == 'fill' else base}&}}{t}")
    return head + "\n".join(ev) + "\n"


PIP_W = 380            # how wide the facecam is in the 1080-wide frame
PIP_MARGIN = 26


PIP_W = 380            # how wide the facecam is in the 1080-wide frame (the gameplay layout)
PIP_MARGIN = 26
# The sound takes the same step as the picture (see _filter): after a seek both streams can still carry a
# timestamp from the file, and moving only one of them would open a gap between sound and picture.
AUDIO = "asetpts=PTS-STARTPTS,loudnorm=I=-14:TP=-1.5:LRA=11"


def _filter(layout, fg_h, facecam=None):
    # Every layout starts from the same two steps. setpts puts the first frame at the beginning: after a seek,
    # ffmpeg hands over its first frame still carrying the timestamp it had in the file (a keyframe can be a
    # second or two before the moment asked for), and fps would then fill the gap from zero by repeating that
    # frame. That is a still picture at the start of the clip, and more frames than the clip has seconds.
    head = f"[0:v]setpts=PTS-STARTPTS,fps={config.OUT_FPS},format=yuv420p"
    if layout == "gameplay" and facecam:
        # The game fills the screen, and the webcam sits in the top corner of it, so a viewer sees
        # the play and the face at the same time.
        fx, fy, fw, fh = (int(v) for v in facecam)
        if fw > 8 and fh > 8:
            pip_h = max(2, int(round(PIP_W * fh / fw)))
            return (f"{head},split=2[base][fc];"
                    f"[base]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},setsar=1[b];"
                    f"[fc]crop={fw}:{fh}:{fx}:{fy},scale={PIP_W}:{pip_h},setsar=1[p];"
                    f"[b][p]overlay={W - PIP_W - PIP_MARGIN}:{PIP_MARGIN}[v0];")
    fill = f"{head},scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H}"
    if layout == "crop" or (layout == "gameplay" and not facecam):
        return fill + ",setsar=1[v0];"
    if layout == "left":
        return fill + ":0:0,setsar=1[v0];"
    if layout == "right":
        return fill + ":in_w-out_w:0,setsar=1[v0];"
    if layout == "fit":
        return f"{head},scale={W}:{fg_h},pad={W}:{H}:0:(oh-ih)/2:black,setsar=1[v0];"
    if layout == "split":
        half = f"scale={W}:{H // 2}:force_original_aspect_ratio=increase,crop={W}:{H // 2}"
        return (f"{head},split=2[l][r];[l]crop=iw/2:ih:0:0,{half}[t];"
                f"[r]crop=iw/2:ih:iw/2:0,{half}[u];[t][u]vstack,setsar=1[v0];")
    fg_even = min(H, max(2, _even(fg_h)))
    return (f"{head},split=2[a][b];"
            f"[a]format=yuv420p,scale=272:480:force_original_aspect_ratio=increase:flags=bilinear,crop=272:480,"
            f"gblur=sigma=8,scale={W}:{H}:flags=bicubic,eq=brightness=-0.14:saturation=1.15,format=yuv420p,setsar=1[bg];"
            f"[b]format=yuv420p,scale={W}:{fg_even}:force_original_aspect_ratio=increase,crop={W}:{fg_even},setsar=1[fg];"
            f"[bg][fg]overlay=0:(H-h)/2:format=auto,format=yuv420p,setsar=1[v0];")


def _hook_y(layout, hook_y, facecam=None):
    """Where the heading goes. In the gameplay layout the webcam sits in the top corner, so a heading
    across the top would run under it: it goes just below the picture instead."""
    if layout == "gameplay" and facecam and len(facecam) == 4 and facecam[2] > 8:
        return PIP_MARGIN + int(round(PIP_W * facecam[3] / facecam[2])) + 32
    return hook_y


def _even(v):
    return max(2, int(round(v / 2)) * 2)


def cam_plan(dst, src_box, src_w, src_h):
    """Where the streamer's cam comes from (src_box: shares of the source frame) and where it goes (dst: a style's
    box, shares of the 9:16 frame, 0-100). None without both. A cam the full width of the frame at its top or
    bottom is stacked: the game fills the rest of the frame instead of sitting behind it."""
    if not dst or not src_box:
        return None
    bx, by, bw, bh = (_even(W * dst["x"] / 100) if dst["x"] else 0), (_even(H * dst["y"] / 100) if dst["y"] else 0), _even(W * dst["w"] / 100), _even(H * dst["h"] / 100)
    bw, bh = min(bw, W - bx), min(bh, H - by)
    stack = bw >= W - 4 and (by <= 4 or by + bh >= H - 4)
    if stack:
        bx, bw = 0, W
        by = 0 if by <= 4 else H - bh
    sx, sy = _even(src_w * src_box["x"]) if src_box["x"] else 0, _even(src_h * src_box["y"]) if src_box["y"] else 0
    sw, sh = min(_even(src_w * src_box["w"]), src_w - sx), min(_even(src_h * src_box["h"]), src_h - sy)
    return {"bx": bx, "by": by, "bw": bw, "bh": bh, "sx": sx, "sy": sy, "sw": sw, "sh": sh, "stack": stack,
            "seam": by + bh if by == 0 else by}


QUALITIES = (1080, 1440, 2160)
SLACK = 1.4          # how much a part may be enlarged and still look sharp


def needed_height(look, cam_src=None, aspect=16 / 9) -> int:
    """The video quality (its height) a style needs so nothing in its clips is blown up more than SLACK: 1080 for a
    full frame, more when the style zooms in (Fill the screen, Zoomed in, a part of the video, the streamer's cam).
    The highest the video has is fetched, up to this."""
    look = templates.clean_look(look) if isinstance(look, dict) else templates.legacy()
    gs = look.get("game_src") or {"x": 0, "y": 0, "w": 1.0, "h": 1.0}
    cam = cam_plan(look.get("cam"), cam_src or {"x": 0, "y": 0, "w": 0.22, "h": 0.22}, 1920, 1080) if look.get("cam") else None

    def want(rw, rh, dw, dh):        # the source height at which this part (shares rw x rh) fills dw x dh sharply
        return max(dw / (rw * aspect), dh / rh) / SLACK
    if look["layout"] == "framed_split":
        geo = framed_split.compute_framed_split_geometry(look.get("framedSplitConfig"))
        g_zoom = geo["game"]["framing"]["zoom"] / 100.0
        c_zoom = geo["cam"]["framing"]["zoom"] / 100.0
        need = want(gs["w"], gs["h"], geo["game"]["w"] * g_zoom, geo["game"]["h"] * g_zoom)
        cbox = cam_src or look.get("cam_src") or {"w": 0.22, "h": 0.22}
        need = max(need, want(cbox["w"], cbox["h"], geo["cam"]["w"] * c_zoom, geo["cam"]["h"] * c_zoom))
        return next((q for q in QUALITIES if q >= need), QUALITIES[-1])
    if look["layout"] == "free_frame":
        geo = templates.compute_free_frame_geometry(look.get("free_frame"), 1920, 1080, W, H)
        z = geo["config"]["zoom"] / 100.0
        need = want(gs["w"], gs["h"], geo["dstW"] * z, geo["dstH"] * z)
        return next((q for q in QUALITIES if q >= need), QUALITIES[-1])
    if look["layout"] == "studio_blur":
        geo = templates.compute_studio_blur_geometry(look.get("studio_blur"), 1920, 1080, W, H)
        z = geo["config"]["zoom"] / 100.0
        need = want(gs["w"], gs["h"], geo["fgW"] * z, geo["fgH"] * z)
        return next((q for q in QUALITIES if q >= need), QUALITIES[-1])
    if cam and cam["stack"]:
        dw, dh = W, H - cam["bh"]
    elif look["layout"] in _FILLS or look["layout"] == "podcast":    # a podcast split enlarges narrow parts
        dw, dh = W, H
    elif look["layout"] == "zoom":
        dw, dh = W, 1000
    elif look["layout"] == "split":          # each half of the video fills half the frame
        dw, dh = W * 2, H / 2
    else:                            # the blurred fill: the whole width, as tall as the part is
        dw, dh = W, W * gs["h"] / (gs["w"] * aspect)
    need = want(gs["w"], gs["h"], dw, dh)
    if cam:
        box = cam_src or {"w": 0.22, "h": 0.22}
        need = max(need, want(box["w"], box["h"], cam["bw"], cam["bh"]))
    return next((q for q in QUALITIES if q >= need), QUALITIES[-1])


def cam_frame(cam, look_style, out_dir: Path, name: str) -> dict:
    """The pictures that give the cam its rounded corners and border, made for this box: {"mask": the shape (white
    where the cam shows), "border": the outline on a clear background}; empty when the style has neither."""
    st = look_style or {}
    r, bw, out = int(st.get("r") or 0), int(st.get("bw") or 0), {}
    if not (r or bw):
        return out
    from PIL import Image, ImageDraw
    w, h = cam["bw"], cam["bh"]
    r = int(min(w, h) * min(r, 50) / 100)            # % of the shorter side: 50 is fully round (a circle in a square box)
    k = 3                                                  # drawn 3x larger and shrunk: smooth curved edges
    if r:
        m = Image.new("L", (w * k, h * k), 0)
        ImageDraw.Draw(m).rounded_rectangle((0, 0, w * k - 1, h * k - 1), radius=r * k, fill=255)
        out["mask"] = out_dir / f"{name}.cammask.png"
        m.resize((w, h), Image.LANCZOS).save(out["mask"])
    if bw:
        rgb = tuple(int(str(st.get("bc") or "FFFFFF")[i:i + 2], 16) for i in (0, 2, 4))
        b = Image.new("RGBA", (w * k, h * k), (0, 0, 0, 0))
        half = bw * k / 2
        ImageDraw.Draw(b).rounded_rectangle((half, half, w * k - 1 - half, h * k - 1 - half), radius=max(0, (r - bw / 2)) * k,
                                            outline=rgb + (255,), width=bw * k)
        out["border"] = out_dir / f"{name}.camborder.png"
        b.resize((w, h), Image.LANCZOS).save(out["border"])
    return out


def cam_filter(cam, layout, fg_h, crop="", frame=None):
    """The video with the streamer's cam: the game as the layout has it (or filling the rest of the frame when the
    cam is stacked), and the cam cut from the source, filling its box. `frame`: {"mask": input index, "border":
    input index} of the pictures that round its corners and draw its border."""
    frame = frame or {}
    fps = config.OUT_FPS
    if cam["stack"]:
        gy, gh = (cam["bh"], H - cam["bh"]) if cam["by"] == 0 else (0, cam["by"])
        game = (f"[s0]{crop}setpts=PTS-STARTPTS,fps={fps},format=yuv420p,scale={W}:{gh}:force_original_aspect_ratio=increase,crop={W}:{gh},"
                f"pad={W}:{H}:0:{gy}:black,setsar=1[vg];")
    else:
        game = _filter(layout, fg_h).replace("[0:v]", "[s0]" + crop, 1).replace("[v0];", "[vg];")
    return ("[0:v]split=2[s0][s1];" + game +
            f"[s1]setpts=PTS-STARTPTS,fps={fps},format=yuv420p,crop={cam['sw']}:{cam['sh']}:{cam['sx']}:{cam['sy']},"
            f"scale={cam['bw']}:{cam['bh']}:force_original_aspect_ratio=increase,crop={cam['bw']}:{cam['bh']},setsar=1"
            + (f",format=rgba[cr];[{frame['mask']}:v]format=gray,scale={cam['bw']}:{cam['bh']}[cmk];[cr][cmk]alphamerge[cm];"
               if "mask" in frame else "[cm];")
            + (f"[vg][cm]overlay={cam['bx']}:{cam['by']}:shortest=1[vc];[vc][{frame['border']}:v]overlay={cam['bx']}:{cam['by']}:shortest=1[v0];"
               if "border" in frame else f"[vg][cm]overlay={cam['bx']}:{cam['by']}:shortest=1[v0];"))


def _hex_rgb(code: str) -> tuple:
    h = str(code or "FFFFFF").strip().lstrip("#").upper()
    if len(h) != 6:
        h = "FFFFFF"
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))


def _panel_frame_assets(panel: dict, out_dir: Path, prefix: str) -> dict:
    """Create rounded-corner mask and/or outer-border PNG overlays for one framed_split panel."""
    r, bw = int(panel.get("radius") or 0), int(panel.get("borderWidth") or 0)
    if not (r or bw):
        return {}
    try:
        from PIL import Image, ImageDraw
    except ImportError:
        return {}
    w, h = int(panel["w"]), int(panel["h"])
    r = max(0, min(r, min(w, h) // 2))
    k = 3
    out = {}
    if r > 0:
        m = Image.new("L", (w * k, h * k), 0)
        ImageDraw.Draw(m).rounded_rectangle((0, 0, w * k - 1, h * k - 1), radius=r * k, fill=255)
        p = out_dir / f"{prefix}.mask.png"
        m.resize((w, h), Image.LANCZOS).save(p)
        out["mask"] = p
    if bw > 0:
        rgb = _hex_rgb(panel.get("borderColor") or "FFFFFF")
        b = Image.new("RGBA", (w * k, h * k), (0, 0, 0, 0))
        half = bw * k / 2.0
        ImageDraw.Draw(b).rounded_rectangle((half, half, w * k - 1 - half, h * k - 1 - half),
                                            radius=max(0, (r - bw / 2.0)) * k, outline=rgb + (255,), width=bw * k)
        p = out_dir / f"{prefix}.border.png"
        b.resize((w, h), Image.LANCZOS).save(p)
        out["border"] = p
    return out


def framed_split_assets(geo: dict, out_dir: Path, name: str) -> dict:
    """Create any PNG mask/border/separator overlays needed by a framed_split clip."""
    assets = {}
    for role in ("cam", "game"):
        got = _panel_frame_assets(geo[role], out_dir, f"{name}.fs_{role}")
        for k, path in got.items():
            assets[f"{role}_{k}"] = {"path": path}
    sep = geo["separator"]
    if sep["show"] and (sep["radius"] > 0 or sep["style"] in ("glow", "shadow")):
        try:
            from PIL import Image, ImageDraw, ImageFilter
            pad = 44 if sep["style"] in ("glow", "shadow") else 0
            bx0 = max(0, sep["x"] - pad)
            by0 = max(0, sep["y"] - pad)
            bx1 = min(geo["outW"], sep["x"] + sep["w"] + pad)
            by1 = min(geo["outH"], sep["y"] + sep["h"] + pad)
            bw, bh = max(2, bx1 - bx0), max(2, by1 - by0)
            rx0, ry0 = sep["x"] - bx0, sep["y"] - by0
            rx1, ry1 = rx0 + sep["w"] - 1, ry0 + sep["h"] - 1
            rgb = _hex_rgb(sep["color"])
            alpha = max(0, min(255, int(round(255 * sep["opacity"]))))
            canvas = Image.new("RGBA", (bw, bh), (0, 0, 0, 0))
            if sep["style"] == "glow" and sep["glowIntensity"] > 0:
                gi = sep["glowIntensity"] / 100.0
                g_alpha = max(1, min(255, int(round(alpha * (0.35 + 0.65 * gi)))))
                gl = Image.new("RGBA", (bw, bh), (0, 0, 0, 0))
                ImageDraw.Draw(gl).rounded_rectangle((rx0, ry0, rx1, ry1), radius=sep["radius"], fill=rgb + (g_alpha,))
                gl = gl.filter(ImageFilter.GaussianBlur(radius=max(2.0, 4.0 + 18.0 * gi)))
                canvas = Image.alpha_composite(canvas, gl)
            elif sep["style"] == "shadow":
                s_alpha = max(1, min(255, int(round(135 * sep["opacity"]))))
                sh = Image.new("RGBA", (bw, bh), (0, 0, 0, 0))
                ImageDraw.Draw(sh).rounded_rectangle((rx0, ry0 + 3, rx1, ry1 + 3), radius=sep["radius"], fill=(0, 0, 0, s_alpha))
                sh = sh.filter(ImageFilter.GaussianBlur(radius=6.0))
                canvas = Image.alpha_composite(canvas, sh)
            k = 3
            core = Image.new("RGBA", (bw * k, bh * k), (0, 0, 0, 0))
            ImageDraw.Draw(core).rounded_rectangle((rx0 * k, ry0 * k, (rx1 + 1) * k - 1, (ry1 + 1) * k - 1),
                                                   radius=sep["radius"] * k, fill=rgb + (alpha,))
            canvas = Image.alpha_composite(canvas, core.resize((bw, bh), Image.LANCZOS))
            p = out_dir / f"{name}.fs_sep.png"
            canvas.save(p)
            assets["sep"] = {"path": p, "x": bx0, "y": by0}
        except ImportError:
            pass
    return assets


def _norm_crop_box(box, src_w: int, src_h: int) -> tuple:
    """Convert a normalized {x, y, w, h} source crop box to clamped pixel coordinates."""
    if not isinstance(box, dict):
        return 0, 0, src_w, src_h
    try:
        sx = max(0, min(src_w - 2, int(round(src_w * float(box["x"])))))
        sy = max(0, min(src_h - 2, int(round(src_h * float(box["y"])))))
        sw = max(2, min(src_w - sx, int(round(src_w * float(box["w"])))))
        sh = max(2, min(src_h - sy, int(round(src_h * float(box["h"])))))
        return sx, sy, sw, sh
    except (KeyError, TypeError, ValueError):
        return 0, 0, src_w, src_h


def framed_split_filter(geo: dict, src_w: int, src_h: int, cam_src=None, game_src=None, assets: dict = None) -> str:
    """Build the FFmpeg filtergraph for the 4:5 Split Bar (framed_split) layout.

    Uses RGBA compositing for pixel-exact panel rects and converts the final even-dimensioned
    canvas to yuv420p so libx264/h264_qsv never fail with odd-dimension errors.
    """
    assets = assets or {}
    cfg = geo["config"]
    out_w, out_h = geo["outW"], geo["outH"]
    fps = config.OUT_FPS
    parts = []

    if cfg["barBgType"] == "blur":
        parts.append(f"[0:v]fps={fps},format=yuv420p,split=3[fs_bg0][fs_cam0][fs_game0]")
        pw = max(64, int(round(out_w / 16.0)) * 4)
        ph = max(64, int(round(out_h / 16.0)) * 4)
        sigma = max(1.0, cfg["barBlurStrength"] * 0.45)
        parts.append(
            f"[fs_bg0]format=yuv420p,scale={pw}:{ph}:force_original_aspect_ratio=increase:flags=bilinear,crop={pw}:{ph},"
            f"gblur=sigma={sigma:.2f},scale={out_w}:{out_h}:flags=bicubic,eq=brightness=-0.12:saturation=1.1,setsar=1,format=rgba[fs_bg]"
        )
    else:
        parts.append(f"[0:v]fps={fps},split=2[fs_cam0][fs_game0]")
        parts.append(f"color=c=0x{cfg['barBgColor']}:s={out_w}x{out_h}:r={fps},format=rgba[fs_bg]")

    def _panel_chain(in_lbl: str, out_lbl: str, panel: dict, src_box, role: str):
        sx, sy, sw, sh = _norm_crop_box(src_box, src_w, src_h)
        sc = framed_split.compute_panel_scale_crop(sw, sh, panel["w"], panel["h"], panel["framing"])
        crop_pre = f"crop={sw}:{sh}:{sx}:{sy}," if (sx, sy, sw, sh) != (0, 0, src_w, src_h) else ""
        chain = (f"[{in_lbl}]{crop_pre}format=rgba,"
                 f"scale={sc['scaledW']}:{sc['scaledH']}:flags=lanczos,"
                 f"crop={sc['dstW']}:{sc['dstH']}:{sc['cropX']}:{sc['cropY']},setsar=1")
        mk = assets.get(f"{role}_mask")
        if mk and "idx" in mk:
            parts.append(f"{chain}[{out_lbl}_raw]")
            parts.append(f"[{mk['idx']}:v]format=gray,scale={panel['w']}:{panel['h']}[{out_lbl}_mk]")
            parts.append(f"[{out_lbl}_raw][{out_lbl}_mk]alphamerge=shortest=1[{out_lbl}]")
        else:
            parts.append(f"{chain}[{out_lbl}]")

    _panel_chain("fs_cam0", "fs_cam", geo["cam"], cam_src, "cam")
    _panel_chain("fs_game0", "fs_game", geo["game"], game_src, "game")

    cur = "fs_bg"
    step = 0
    for role, lbl in (("cam", "fs_cam"), ("game", "fs_game")):
        p = geo[role]
        nxt = f"fs_c{step}"
        step += 1
        parts.append(f"[{cur}][{lbl}]overlay={p['x']}:{p['y']}:shortest=1:format=rgb[{nxt}]")
        cur = nxt
        bd = assets.get(f"{role}_border")
        if bd and "idx" in bd:
            nxt2 = f"fs_c{step}"
            step += 1
            parts.append(f"[{cur}][{bd['idx']}:v]overlay={p['x']}:{p['y']}:shortest=1:format=rgb[{nxt2}]")
            cur = nxt2
        elif p["borderWidth"] > 0:
            nxt2 = f"fs_c{step}"
            step += 1
            parts.append(
                f"[{cur}]drawbox=x={p['x']}:y={p['y']}:w={p['w']}:h={p['h']}:"
                f"color=0x{p['borderColor']}@1.0:t={p['borderWidth']}[{nxt2}]"
            )
            cur = nxt2

    sep = geo["separator"]
    if sep["show"]:
        sep_asset = assets.get("sep")
        if sep_asset and "idx" in sep_asset:
            nxt = f"fs_c{step}"
            step += 1
            parts.append(f"[{cur}][{sep_asset['idx']}:v]overlay={sep_asset['x']}:{sep_asset['y']}:shortest=1:format=rgb[{nxt}]")
            cur = nxt
        else:
            if sep["style"] == "shadow":
                nxt_s = f"fs_c{step}"
                step += 1
                sy_s = min(out_h - 1, sep["y"] + 3)
                parts.append(
                    f"[{cur}]drawbox=x={sep['x']}:y={sy_s}:w={sep['w']}:h={sep['h']}:"
                    f"color=0x000000@{sep['opacity'] * 0.45:.3f}:t=fill[{nxt_s}]"
                )
                cur = nxt_s
            nxt = f"fs_c{step}"
            step += 1
            parts.append(
                f"[{cur}]drawbox=x={sep['x']}:y={sep['y']}:w={sep['w']}:h={sep['h']}:"
                f"color=0x{sep['color']}@{sep['opacity']:.3f}:t=fill[{nxt}]"
            )
            cur = nxt

    parts.append(f"[{cur}]format=yuv420p,setsar=1[v0]")
    return ";".join(parts) + ";"


def _write_1d_png(path: Path, rows: list, color_type: int) -> Path:
    """Write a fast, zero-dependency 1xH PNG (color_type=6 RGBA or 0 Grayscale) using stdlib zlib."""
    import struct
    import zlib
    h = len(rows)

    def _chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", 1, h, 8, color_type, 0, 0, 0)
    raw = b"".join(b"\x00" + r for r in rows)
    idat = zlib.compress(raw, 1)
    png = b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", idat) + _chunk(b"IEND", b"")
    path.write_bytes(png)
    return path


def _write_bg_fade_png(cfg: dict, oh: int, out_dir: Path, filename: str):
    """Generate a 1px-wide vertical top/bottom black fade RGBA PNG when custom_blur fades are active."""
    if cfg.get("bgMode") != "custom_blur":
        return None
    top_f = cfg.get("topFade", 0) / 100.0
    bot_f = cfg.get("bottomFade", 0) / 100.0
    if top_f <= 0.005 and bot_f <= 0.005:
        return None
    top_span = max(1, int(round(oh * 0.28)))
    bot_span = max(1, int(round(oh * 0.22)))
    rows = []
    for y in range(oh):
        a = 0.0
        if top_f > 0.005 and y < top_span:
            t = 1.0 - (y / float(top_span))
            a = max(a, top_f * (t * t * (3.0 - 2.0 * t)))
        if bot_f > 0.005 and y >= oh - bot_span:
            t = (y - (oh - bot_span)) / float(bot_span)
            a = max(a, bot_f * (t * t * (3.0 - 2.0 * t)))
        av = max(0, min(255, int(round(a * 255.0))))
        rows.append(bytes((0, 0, 0, av)))
    return _write_1d_png(out_dir / filename, rows, 6)


def _append_canvas_bg_parts(parts: list, bg_in: str, cfg: dict, bc: dict, ow: int, oh: int, fade_a, pfx: str) -> str:
    """Append safe yuv420p downsampled gblur + optional custom grading & fade stages; returns output pad label."""
    sigma = cfg["blur"] * 0.45
    blur_seg = f"gblur=sigma={sigma:.2f}," if sigma > 0.15 else ""
    if cfg["bgMode"] == "custom_blur":
        ev = float(cfg["exposure"])
        br = max(-0.65, min(0.45, ev * 0.20))
        gam = max(0.25, min(3.0, 2.0 ** (ev * 0.45)))
        ct = max(0.5, min(1.5, cfg["contrast"] / 100.0))
        sat = max(0.0, min(2.0, cfg["saturation"] / 100.0))
        eq_seg = f"eq=brightness={br:.3f}:contrast={ct:.3f}:saturation={sat:.3f}:gamma={gam:.3f},"
    else:
        eq_seg = ""
    parts.append(
        f"[{bg_in}]format=yuv420p,crop={bc['cropW']}:{bc['cropH']}:{bc['cropX']}:{bc['cropY']},"
        f"scale=272:480:flags=bilinear,{blur_seg}scale={ow}:{oh}:flags=bicubic,"
        f"{eq_seg}format=yuv420p,setsar=1[{pfx}_bg1]"
    )
    bg_lbl = f"{pfx}_bg1"
    if cfg["bgMode"] == "custom_blur" and fade_a and "idx" in fade_a:
        parts.append(f"[{fade_a['idx']}:v]scale={ow}:{oh}:flags=bilinear,format=rgba[{pfx}_fd]")
        parts.append(f"[{bg_lbl}][{pfx}_fd]overlay=0:0:shortest=1:format=auto,format=yuv420p[{pfx}_bg2]")
        bg_lbl = f"{pfx}_bg2"
    return bg_lbl


def free_frame_assets(geo: dict, out_dir: Path, name: str) -> dict:
    """Generate optional 1px-wide vertical fade PNG mask for Free Frame when Custom Blur fades are enabled."""
    cfg = geo["config"]
    ow, oh = geo["outW"], geo["outH"]
    assets = {}
    if geo["dstW"] < ow or geo["dstH"] < oh:
        p = _write_bg_fade_png(cfg, oh, out_dir, f"{name}.ff_fade.png")
        if p:
            assets["fade"] = {"path": p}
    return assets


def free_frame_filter(geo: dict, crop: str = "", assets: dict = None) -> str:
    """Build the 1080x1920 FFmpeg filtergraph for the Free Frame layout (black, blur, or custom_blur canvas)."""
    assets = assets or {}
    cfg = geo["config"]
    ow, oh = geo["outW"], geo["outH"]
    fps = config.OUT_FPS
    head = f"[0:v]{crop}setpts=PTS-STARTPTS,fps={fps},format=yuv420p"
    fg_chain = (
        f"crop={geo['cropW']}:{geo['cropH']}:{geo['cropX']}:{geo['cropY']},"
        f"scale={geo['dstW']}:{geo['dstH']}:flags=lanczos,setsar=1"
    )
    if geo["dstW"] == ow and geo["dstH"] == oh and geo["dstX"] == 0 and geo["dstY"] == 0:
        return f"{head},{fg_chain},format=yuv420p[v0];"
    if cfg["bgMode"] in ("blur", "custom_blur"):
        bc = geo.get("bgCrop") or templates._compute_cover_crop(geo["cropW"], geo["cropH"], ow, oh, cfg["bgZoom"], 0, 0)
        parts = [f"{head},split=2[ff_bg0][ff_fg0]"]
        bg_lbl = _append_canvas_bg_parts(parts, "ff_bg0", cfg, bc, ow, oh, assets.get("fade"), "ff")
        parts.append(f"[ff_fg0]format=yuv420p,{fg_chain}[ff_fg]")
        parts.append(f"[{bg_lbl}][ff_fg]overlay={geo['dstX']}:{geo['dstY']}:format=auto,format=yuv420p,setsar=1[v0]")
        return ";".join(parts) + ";"
    return f"{head},{fg_chain},pad={ow}:{oh}:{geo['dstX']}:{geo['dstY']}:black,format=yuv420p,setsar=1[v0];"


def studio_blur_assets(geo: dict, out_dir: Path, name: str) -> dict:
    """Generate tiny 1px-wide vertical fade & feather PNG masks for Studio Blur Frame (zero PIL dependency)."""
    cfg = geo["config"]
    oh = geo["outH"]
    assets = {}
    p_fade = _write_bg_fade_png(cfg, oh, out_dir, f"{name}.sb_fade.png")
    if p_fade:
        assets["fade"] = {"path": p_fade}
    feather = int(cfg["feather"])
    fg_h = geo["fgH"]
    if feather > 0 and fg_h > 4:
        f_px = min(feather, fg_h // 2)
        rows = []
        for y in range(fg_h):
            if y < f_px:
                t = (y + 0.5) / float(f_px)
                a = t * t * (3.0 - 2.0 * t)
            elif y >= fg_h - f_px:
                t = (fg_h - y - 0.5) / float(f_px)
                a = t * t * (3.0 - 2.0 * t)
            else:
                a = 1.0
            rows.append(bytes((max(0, min(255, int(round(a * 255.0)))),)))
        p = _write_1d_png(out_dir / f"{name}.sb_feather.png", rows, 0)
        assets["feather"] = {"path": p}
    return assets


def studio_blur_filter(geo: dict, crop: str = "", assets: dict = None) -> str:
    """Build the 1080x1920 FFmpeg filtergraph for the Studio Blur Frame layout (black, blur, or custom_blur canvas)."""
    assets = assets or {}
    cfg = geo["config"]
    ow, oh = geo["outW"], geo["outH"]
    fps = config.OUT_FPS
    bc, fc_box = geo["bgCrop"], geo["fgCrop"]
    head = f"[0:v]{crop}setpts=PTS-STARTPTS,fps={fps},format=yuv420p"
    fg_core = (
        f"crop={fc_box['cropW']}:{fc_box['cropH']}:{fc_box['cropX']}:{fc_box['cropY']},"
        f"scale={geo['fgW']}:{geo['fgH']}:flags=lanczos,setsar=1"
    )
    feath_a = assets.get("feather")

    if cfg["bgMode"] == "black":
        if not (feath_a and "idx" in feath_a):
            if geo["fgW"] == ow and geo["fgH"] == oh and geo["fgX"] == 0 and geo["fgY"] == 0:
                return f"{head},{fg_core},format=yuv420p[v0];"
            return f"{head},{fg_core},pad={ow}:{oh}:{geo['fgX']}:{geo['fgY']}:black,format=yuv420p,setsar=1[v0];"
        parts = [
            f"color=c=black:s={ow}x{oh}:r={fps},format=yuv420p[sb_bg]",
            f"{head},{fg_core},format=rgba[sb_fg_raw]",
            f"[{feath_a['idx']}:v]scale={geo['fgW']}:{geo['fgH']}:flags=bilinear,format=gray[sb_fmk]",
            "[sb_fg_raw][sb_fmk]alphamerge=shortest=1[sb_fg]",
            f"[sb_bg][sb_fg]overlay={geo['fgX']}:{geo['fgY']}:shortest=1:eof_action=endall:format=auto,format=yuv420p,setsar=1[v0]",
        ]
        return ";".join(parts) + ";"

    parts = [f"{head},split=2[sb_bg0][sb_fg0]"]
    bg_lbl = _append_canvas_bg_parts(parts, "sb_bg0", cfg, bc, ow, oh, assets.get("fade"), "sb")
    fg_chain = f"[sb_fg0]format=yuv420p,{fg_core}"
    if feath_a and "idx" in feath_a:
        parts.append(f"{fg_chain},format=rgba[sb_fg_raw]")
        parts.append(f"[{feath_a['idx']}:v]scale={geo['fgW']}:{geo['fgH']}:flags=bilinear,format=gray[sb_fmk]")
        parts.append("[sb_fg_raw][sb_fmk]alphamerge=shortest=1[sb_fg]")
        parts.append(f"[{bg_lbl}][sb_fg]overlay={geo['fgX']}:{geo['fgY']}:shortest=1:format=auto,format=yuv420p,setsar=1[v0]")
    else:
        parts.append(f"{fg_chain}[sb_fg]")
        parts.append(f"[{bg_lbl}][sb_fg]overlay={geo['fgX']}:{geo['fgY']}:format=auto,format=yuv420p,setsar=1[v0]")
    return ";".join(parts) + ";"


LOGO_BOX = {"s": (220, 70), "m": (320, 100), "l": (420, 130)}          # the most room a logo gets, by size
LOGO_AT = {"tl": "44:56", "tc": "(W-w)/2:56", "tr": "W-w-44:56", "bl": "44:H-h-300", "bc": "(W-w)/2:H-h-300", "br": "W-w-44:H-h-300"}
LOGO_STILL, LOGO_MOVING = (".png", ".jpg", ".jpeg", ".webp"), (".gif", ".mp4", ".mov", ".webm")


def _logo(logo, n, out_w=W, out_h=H):
    """ffmpeg inputs and the filter that scales this logo for input n. A full-frame one (a 1080x1920 template with the
    logo already in place) covers the whole clip; any other sits in a corner, clear of the heading and the captions."""
    path = Path(logo["path"])
    ext = path.suffix.lower()
    args = ["-ignore_loop", "0"] if ext == ".gif" else ["-stream_loop", "-1"] if ext in LOGO_MOVING else ["-loop", "1"]
    if logo.get("pos") == "full":
        return args + ["-i", str(path)], f"[{n}:v]scale={out_w}:{out_h},format=rgba[lg]", "0:0"
    bw, bh = LOGO_BOX.get(logo.get("size"), LOGO_BOX["m"])
    return (args + ["-i", str(path)], f"[{n}:v]scale=w={bw}:h={bh}:force_original_aspect_ratio=decrease,format=rgba[lg]",
            LOGO_AT.get(logo.get("pos"), LOGO_AT["tl"]))


_nvenc_ok = None
_qsv_ok = None
RENDER_SECONDS = 600      # one clip's video encode; far beyond normal, so a frozen encoder is stopped, not waited on

_NVENC_ARGS = ["yuv420p", "-c:v", "h264_nvenc", "-preset", "p4", "-rc", "vbr", "-cq", "21", "-b:v", "0"]
_QSV_ARGS = ["nv12", "-c:v", "h264_qsv", "-global_quality", "23", "-preset", "fast"]
_X264_ARGS = ["yuv420p", "-c:v", "libx264", "-crf", "21", "-preset", "veryfast"]


def _is_no_nvenc_err(stderr: str) -> bool:
    low = (stderr or "").lower()
    return any(tok in low for tok in (
        "unknown encoder", "no nvenc", "cannot load nvcuda", "cannot load libcuda",
        "libcuda.so", "nvcuda.dll", "driver does not support", "cuda_error_no_device",
        "no cuda-capable device", "device creation failed",
    ))


def _build_render_attempts(allow_cuda_decode: bool = True) -> list:
    """Return ordered list of (label, hwaccel_pre_args, pix_fmt_and_encoder_args)."""
    attempts = []
    if _nvenc_ok is not False:
        if allow_cuda_decode:
            attempts.append(("nvenc_cuda", ["-hwaccel", "cuda"], list(_NVENC_ARGS)))
        attempts.append(("nvenc", [], list(_NVENC_ARGS)))
    if _qsv_ok is not False:
        attempts.append(("qsv", [], list(_QSV_ARGS)))
    attempts.append(("x264", [], list(_X264_ARGS)))
    return attempts


def encode_sample(inp: list, out_path: Path, allow_cuda_decode: bool = True) -> bool:
    """Encode a 10s style preview sample using CUDA decode + NVENC when available, else CPU/libx264."""
    global _nvenc_ok
    vf = "scale=640:360:force_original_aspect_ratio=increase,crop=640:360,fps=24"
    attempts = []
    if _nvenc_ok is not False:
        if allow_cuda_decode:
            attempts.append(("nvenc_cuda", ["-hwaccel", "cuda"], ["-c:v", "h264_nvenc", "-preset", "p4", "-rc", "vbr", "-cq", "26", "-b:v", "0"]))
        attempts.append(("nvenc", [], ["-c:v", "h264_nvenc", "-preset", "p4", "-rc", "vbr", "-cq", "26", "-b:v", "0"]))
    attempts.append(("x264", [], ["-c:v", "libx264", "-preset", "veryfast", "-crf", "28"]))

    skip_nvenc = False
    for label, pre, enc in attempts:
        if skip_nvenc and label == "nvenc":
            continue
        cmd = ["ffmpeg", "-y", "-v", "error", *pre, *inp, "-an", "-vf", vf,
               *enc, "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(out_path)]
        p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=120, creationflags=NO_WINDOW)
        if p.returncode == 0 and out_path.is_file() and out_path.stat().st_size > 20000:
            if label in ("nvenc_cuda", "nvenc"):
                _nvenc_ok = True
            return True
        if label == "nvenc_cuda" and _is_no_nvenc_err(p.stderr):
            _nvenc_ok = False
            skip_nvenc = True
        elif label == "nvenc":
            _nvenc_ok = False
    return out_path.is_file() and out_path.stat().st_size > 20000


def render_clip(src: Path, out_dir: Path, name: str, clip: dict, words: list, src_w: int, src_h: int, extras: dict = None) -> dict:
    """Writes <name>.mp4, <name>.jpg and <name>.ass into out_dir. Returns file names.
    extras: what the creator's campaign puts on every clip: {"logo": {"path", "pos", "size"}, "note": "a fixed line",
    "cam": where the streamer's cam was found in the source (shares of its frame)}."""
    extras = extras or {}
    start, end = float(clip["start"]), float(clip["end"])
    if start < 0:
        start = 0.0
    if end <= start:
        raise ValueError(f"Invalid clip timestamps: start ({start:.2f}s) must be before end ({end:.2f}s).")
    out_dir.mkdir(parents=True, exist_ok=True)
    look = templates.clean_look(clip["look"]) if isinstance(clip.get("look"), dict) else templates.legacy(clip.get("style", "bounce"), clip.get("layout", "blur"))
    gs, crop = look.get("game_src"), ""
    if gs:                                # only this part of the video is shown (a zoomed-in stream, say)
        gx, gy = _even(src_w * gs["x"]) if gs["x"] else 0, _even(src_h * gs["y"]) if gs["y"] else 0
        gw, gh = min(_even(src_w * gs["w"]), src_w - gx), min(_even(src_h * gs["h"]), src_h - gy)
        crop = f"crop={gw}:{gh}:{gx}:{gy},"
    seen_w, seen_h = (gw, gh) if gs else (src_w, src_h)
    want, podcast, fs_geo, ff_geo, sb_geo = look["layout"], None, None, None, None
    out_w, out_h = W, H
    if want == "framed_split":
        fs_geo = framed_split.compute_framed_split_geometry(look.get("framedSplitConfig"), W, H)
        layout = "framed_split"
        fg_h = fs_geo["container"]["h"]
        hook_y, cap_y = fs_geo["hookY"], fs_geo["capY"]
        out_w, out_h = fs_geo["outW"], fs_geo["outH"]
        cam, face = None, None
    elif want == "free_frame":
        ff_geo = templates.compute_free_frame_geometry(look.get("free_frame"), seen_w, seen_h, W, H)
        layout = "free_frame"
        fg_h = ff_geo["dstH"]
        hook_y, cap_y = ff_geo["hookY"], ff_geo["capY"]
        cam, face = None, None
    elif want == "studio_blur":
        sb_geo = templates.compute_studio_blur_geometry(look.get("studio_blur"), seen_w, seen_h, W, H)
        layout = "studio_blur"
        fg_h = sb_geo["fgH"]
        hook_y, cap_y = sb_geo["hookY"], sb_geo["capY"]
        cam, face = None, None
    else:
        if want == "podcast":                 # who is on screen, shot by shot (studio/split.py)
            try:
                podcast = split.plan(src, start, end, seen_w, seen_h, crop)
            except Exception:  # noqa: BLE001 - the clip is still made, whole over a blurred fill
                traceback.print_exc()
            if not podcast:
                want = "blur"
        layout, fg_h, hook_y, cap_y = geometry(seen_w, seen_h, want)
        if podcast:
            layout, hook_y, cap_y = "podcast", 200, H // 2
        cam = None if podcast else cam_plan(look.get("cam"), look.get("cam_src") or extras.get("cam"), src_w, src_h)   # drawn on the style, else found
        # The gameplay layout: the webcam (found in pixels of the source, clip["facecam"]) in the top corner of the game,
        # and the heading just below it. With a style's own cam box, that box is used instead.
        face = clip.get("facecam") if layout == "gameplay" and not cam and not gs else None
        if layout == "gameplay" and not (face and len(face) == 4):
            layout, face = "crop", None       # no webcam found: the game fills the screen, which is still the right shape
        hook_y = _hook_y(layout, hook_y, face)
        if cam and cam["stack"]:              # cam above or below the game: captions on the line between, heading in the game
            cap_y = cam["seam"]
            hook_y = H - 380 if cam["by"] == 0 else 300
    places = split.cap_places(podcast) if podcast and look["cap"]["y"] is None else None
    if look["cap"]["y"] is not None:                     # the template puts the captions somewhere of its own
        cap_y = round(out_h * look["cap"]["y"] / 100)
    if look["hook"]["y"] is not None:
        hook_y = int(out_h * look["hook"]["y"] / 100)
    info = {"emoji": []}
    show_caps = look["cap"]["show"] and clip.get("captions", True) is not False     # the style, and the captions switch
    # The clip is made in a short work folder and moved into place afterwards. The caption step of ffmpeg cannot
    # open files whose full path is longer than 260 characters on Windows, which a data folder deep inside other
    # folders easily reaches. Inside the work folder every name is short and relative (a drive colon would also
    # break the filter syntax).
    work = Path(tempfile.mkdtemp(prefix="pk"))
    try:
        ls_overlay = None
        if show_caps and look["cap"]["anim"] == "light_sweep" and not (clip.get("script") or "") and light_sweep.has_rgba_renderer():
            try:
                ls_overlay = light_sweep.render_overlay_video(
                    words, start, end, look["cap"], out_w, out_h, cap_y,
                    work / f"{name}.ls.mov", fps=config.OUT_FPS, creationflags=NO_WINDOW,
                )
            except Exception:  # noqa: BLE001 - fall back to multi-layer ASS if overlay pipe ever fails
                traceback.print_exc()
                ls_overlay = None
        sap_overlay = None
        if show_caps and look["cap"]["anim"] == "soft_word_rise" and not (clip.get("script") or "") and sapphire_italic.has_rgba_renderer():
            try:
                sap_overlay = sapphire_italic.render_overlay_video(
                    words, start, end, look["cap"], out_w, out_h, cap_y,
                    work / f"{name}.sap.mov", fps=config.OUT_FPS, creationflags=NO_WINDOW,
                    highlight_words=clip.get("highlight_words", []),
                )
            except Exception:  # noqa: BLE001 - fall back to ASS if overlay pipe ever fails
                traceback.print_exc()
                sap_overlay = None
        txt_overlay = None
        raw_txt = look.get("textOverlay")
        if isinstance(raw_txt, dict) and raw_txt.get("show") and str(raw_txt.get("text") or "").strip():
            txt_cfg = text_overlay.clean_config(raw_txt)
            txt_overlay = text_overlay.render_overlay_png(
                txt_cfg, out_w, out_h, work / f"{name}.txt.png", creationflags=NO_WINDOW,
            )
            if txt_overlay:
                print(text_overlay.format_log_line(txt_cfg, out_w, out_h))
        hdg_overlay = None
        raw_hdg = look.get("headingOverlay")
        if isinstance(raw_hdg, dict) and raw_hdg.get("show") and str(raw_hdg.get("text") or "").strip():
            hdg_cfg = text_overlay.clean_heading_config(raw_hdg)
            hdg_overlay = text_overlay.render_heading_overlay_png(
                hdg_cfg, out_w, out_h, work / f"{name}.hdg.png", creationflags=NO_WINDOW,
            )
            if hdg_overlay:
                print(text_overlay.format_heading_log_line(hdg_cfg, out_w, out_h))
        ass = build_ass(words if show_caps else [], start, end, clip.get("hook", ""), look["cap"], clip.get("highlight_words", []),
                        hook_y, cap_y, note=extras.get("note", ""), info=info, show_hook=look["hook"]["show"],
                        hook_look=look["hook"], script=clip.get("script") or "", places=places, play_w=out_w, play_h=out_h,
                        skip_ls_ass=bool(ls_overlay), skip_sap_ass=bool(sap_overlay))
        # The title and description are also written into the file itself, for any place that reads them from it.
        meta = {"title": clip.get("title") or "", "description": clip.get("description") or "", "comment": clip.get("description") or ""}
        got = _render_in(work, src, out_dir, name, start, end, layout, fg_h, ass, look, cam, crop, face, info, extras, meta,
                         picture=split.graph(podcast, crop) if podcast else "",
                         fs_geo=fs_geo, ff_geo=ff_geo, sb_geo=sb_geo, src_size=(src_w, src_h),
                         ls_overlay=ls_overlay, sap_overlay=sap_overlay, txt_overlay=txt_overlay, hdg_overlay=hdg_overlay)
        return dict(got, layout=layout)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _render_in(work: Path, src: Path, out_dir: Path, name: str, start, end, layout, fg_h, ass: str, look, cam, crop, face,
               info, extras, meta, picture="", fs_geo=None, ff_geo=None, sb_geo=None, src_size=(1920, 1080),
               ls_overlay=None, sap_overlay=None, txt_overlay=None, hdg_overlay=None) -> dict:
    global _nvenc_ok, _qsv_ok
    (work / f"{name}.ass").write_text(ass, encoding="utf-8")
    (work / "f").mkdir()
    for fdir in (config.FONTS_DIR, Path(__file__).resolve().parent / "fonts"):
        if not fdir.is_dir():
            continue
        for f in fdir.iterdir():
            if f.is_file() and f.suffix.lower() in (".ttf", ".otf") and not (work / "f" / f.name).exists():
                shutil.copyfile(f, work / "f" / f.name)
    if look.get("cap", {}).get("anim") == "light_sweep" and not ls_overlay:
        ls_cfg = light_sweep.clean_config(look["cap"].get("lightSweep"))
        for fname, is_l2 in ((ls_cfg["l1Font"], False), (ls_cfg["l2Font"], True)):
            fp = light_sweep.resolve_font_path(fname, is_line2=is_l2)
            if fp.is_file() and not (work / "f" / fp.name).exists():
                shutil.copyfile(fp, work / "f" / fp.name)
    if look.get("cap", {}).get("anim") == "soft_word_rise" and not sap_overlay:
        sap_cfg = sapphire_italic.clean_config(look["cap"].get("sapphireItalic"))
        for fname, is_hi in ((sap_cfg["bodyFont"], False), (sap_cfg["highlightFont"], True)):
            fp = sapphire_italic.resolve_font_path(fname, is_highlight=is_hi)
            if fp.is_file() and not (work / "f" / fp.name).exists():
                shutil.copyfile(fp, work / "f" / fp.name)
    more, last, n, frame = [], "v1", 1, {}
    out_w, out_h = (fs_geo["outW"], fs_geo["outH"]) if fs_geo else (W, H)
    if fs_geo:
        fs_assets = framed_split_assets(fs_geo, work, name)
        for k, meta_a in fs_assets.items():
            more += ["-loop", "1", "-i", meta_a["path"].name]
            meta_a["idx"] = n
            n += 1
        fc = framed_split_filter(fs_geo, src_size[0], src_size[1],
                                 cam_src=look.get("cam_src") or extras.get("cam"),
                                 game_src=look.get("game_src"), assets=fs_assets)
    elif ff_geo:
        ff_assets = free_frame_assets(ff_geo, work, name)
        for k, meta_a in ff_assets.items():
            more += ["-loop", "1", "-i", meta_a["path"].name]
            meta_a["idx"] = n
            n += 1
        fc = free_frame_filter(ff_geo, crop, assets=ff_assets)
    elif sb_geo:
        sb_assets = studio_blur_assets(sb_geo, work, name)
        for k, meta_a in sb_assets.items():
            more += ["-loop", "1", "-i", meta_a["path"].name]
            meta_a["idx"] = n
            n += 1
        fc = studio_blur_filter(sb_geo, crop, assets=sb_assets)
    else:
        if cam:                                              # the cam's rounded corners and border: pictures, as inputs
            for k, f in cam_frame(cam, look.get("cam_style"), work, name).items():
                more += ["-loop", "1", "-i", f.name]
                frame[k] = n
                n += 1
        if picture:                                           # the podcast split's own graph
            fc = picture
        elif cam:
            fc = cam_filter(cam, layout, fg_h, crop, frame)
        else:
            fc = _filter(layout, fg_h, face).replace("[0:v]", "[0:v]" + crop, 1)
    # Apply video filter strictly AFTER layout/facecam compositing ([v0]) and BEFORE logos, captions, heading & Text.
    sub_in = "v0"
    raw_vf = (look.get("videoFilter") if isinstance(look.get("videoFilter"), dict)
              else look.get("video_filter") if isinstance(look.get("video_filter"), dict)
              else None)
    vf_seg = video_filters.build_ffmpeg_filter(raw_vf, sub_in, "vf0", out_w, out_h)
    if vf_seg:
        if fc and not fc.endswith(";"):
            fc += ";"
        fc += vf_seg
        sub_in = "vf0"
        print(video_filters.format_log_line(raw_vf), flush=True)
    # Apply logo BEFORE subtitles so captions ALWAYS render as the topmost layer strictly above 4:5 Split Bar & logos.
    logo = extras.get("logo")
    if logo and Path(logo.get("path", "")).is_file():
        args, scale, at = _logo(logo, n, out_w, out_h)
        more += args
        fc += f"{scale};[{sub_in}][lg]overlay={at}:shortest=1[vl];"
        sub_in, n = "vl", n + 1
    fc += f"[{sub_in}]ass=filename={name}.ass:fontsdir=f[v1]"
    last = "v1"
    for i, e in enumerate(info["emoji"]):
        png = work / f"{name}.e{i}.png"
        if emoji_png(e["ch"], png, e["size"]):
            more += ["-loop", "1", "-i", png.name]
            fc += (f";[{n}:v]format=rgba,fade=t=in:st=0:d=0.16:alpha=1[e{i}];"
                   f"[{last}][e{i}]overlay={e['x']}:{e['y']}:shortest=1[ve{i}]")
            last, n = f"ve{i}", n + 1
    if ls_overlay and Path(ls_overlay["path"]).is_file():
        more += ["-i", ls_overlay["path"].name]
        fc += f";[{last}][{n}:v]overlay={ls_overlay['x']}:{ls_overlay['y']}:shortest=1:format=auto[vls]"
        last, n = "vls", n + 1
    if sap_overlay and Path(sap_overlay["path"]).is_file():
        more += ["-i", sap_overlay["path"].name]
        # Composite straight-RGBA Sapphire overlay in full-chroma RGB so red/blue italic strokes & Deep Glow
        # never suffer yuva420p chroma subsampling blur; encoder converts to yuv420p once at output.
        fc += f";[{last}][{n}:v]overlay={sap_overlay['x']}:{sap_overlay['y']}:shortest=1:format=rgb[vsap]"
        last, n = "vsap", n + 1
    if txt_overlay and Path(txt_overlay["path"]).is_file():
        more += ["-i", txt_overlay["path"].name]
        fc += f";[{last}][{n}:v]overlay={txt_overlay['x']}:{txt_overlay['y']}:eof_action=repeat:repeatlast=1:shortest=0:eval=init:format=auto[vtxt]"
        last, n = "vtxt", n + 1
    if hdg_overlay and Path(hdg_overlay["path"]).is_file():
        more += ["-loop", "1", "-i", hdg_overlay["path"].name]
        fc += f";[{last}][{n}:v]overlay={hdg_overlay['x']}:{hdg_overlay['y']}:shortest=1:format=auto[vhdg]"
        last, n = "vhdg", n + 1
    tail = ["-ss", f"{start:.2f}", "-t", f"{end - start:.2f}", "-i", str(src), *more,
            "-filter_complex", fc, "-map", f"[{last}]", "-map", "0:a:0", "-af", AUDIO,
            "-c:a", "aac", "-b:a", "160k", "-ar", "48000"]
    for k, v in (meta or {}).items():
        if v:
            tail += ["-metadata", f"{k}={v}"]
    tail += ["-movflags", "+faststart", "-pix_fmt"]
    attempts = _build_render_attempts(allow_cuda_decode=True)
    err, ok, skip_nvenc = None, False, False
    for label, pre, enc in attempts:
        if skip_nvenc and label == "nvenc":
            continue
        cmd = ["ffmpeg", "-y", "-v", "error", *pre, *tail, *enc, f"{name}.mp4"]
        p = subprocess.run(cmd, cwd=work, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", creationflags=NO_WINDOW, timeout=RENDER_SECONDS)
        if p.returncode == 0:
            if label in ("nvenc_cuda", "nvenc"):
                _nvenc_ok = True
            elif label == "qsv":
                _qsv_ok = True
            ok = True
            break
        err = p.stderr[-1200:]
        if label == "nvenc_cuda" and _is_no_nvenc_err(err):
            _nvenc_ok = False
            skip_nvenc = True
        elif label == "nvenc":
            _nvenc_ok = False
        elif label == "qsv":
            _qsv_ok = False
    if not ok:
        raise RuntimeError(f"Render failed: {err}")
    cover_t = min(1.2, (end - start) / 2)
    run(["ffmpeg", "-y", "-v", "error", "-ss", f"{cover_t:.2f}", "-i", f"{name}.mp4", "-frames:v", "1",
         "-q:v", "3", f"{name}.jpg"], cwd=work)
    for ext in ("mp4", "jpg", "ass"):
        shutil.move(str(work / f"{name}.{ext}"), str(out_dir / f"{name}.{ext}"))
    return {"file": f"{name}.mp4", "cover": f"{name}.jpg"}