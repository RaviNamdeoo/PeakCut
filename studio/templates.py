"""Templates: how a clip looks. One template holds one choice of each thing: the caption style, font, colours, size
and place, whether the heading shows and where, and the video layout.

Ready-made templates (BUILTIN) can't be changed, only copied. Each account keeps its own list next to them, in
users/<user>/templates.json, plus which template is its default. A clip keeps a copy of its template's look (`look`),
so changing or deleting a template later never changes clips already made."""
import copy
import json
import math
import re
import secrets
import struct
import threading
from pathlib import Path

from . import cinematic_glow, config, ctx, framed_split, light_sweep, sapphire_italic, text_overlay, video_filters

# The fonts a caption can use: the name the renderer knows it by -> the file in studio/fonts
_BASE_FONTS = {"Poppins ExtraBold": "Poppins-ExtraBold.ttf", "Poppins Black": "Poppins-Black.ttf", "Anton": "Anton-Regular.ttf",
               "Archivo Black": "ArchivoBlack-Regular.ttf", "Bebas Neue": "BebasNeue-Regular.ttf", "Bangers": "Bangers-Regular.ttf",
               "Luckiest Guy": "LuckiestGuy-Regular.ttf", "Lilita One": "LilitaOne-Regular.ttf", "Titan One": "TitanOne-Regular.ttf",
               "Permanent Marker": "PermanentMarker-Regular.ttf", "Righteous": "Righteous-Regular.ttf",
               "Akira Expanded Super Bold": "Akira-Expanded-Demo.ttf",
               "Authentica": "Authentica.ttf",
               "Autography": "Autography.ttf",
               "Bebas Kai": "BebasKai.ttf",
               "C059 Bold": "C059-Bold.ttf",
               "C059 Roman": "C059-Roman.ttf",
               "Clust": "clust.ttf",
               "Cluts PERSONAL USED": "ClutsPersonalUsed-mL7lj.ttf",
               "Handwind": "Handwind.ttf",
               "Sharpen": "Sharpen.ttf",
               "Sign Style DEMO": "Sign Style DEMO.ttf"}
FONTS = dict(_BASE_FONTS)
_BUNDLED_FONTS_DIR = Path(__file__).resolve().parent / "fonts"
_FONT_EXTS = frozenset({".ttf", ".otf"})
_SCRIPT_FONT_FILES = frozenset({"notonastaliqurdu-bold.ttf", "notosansdevanagari-bold.ttf"})
_fonts_lock = threading.RLock()
_fonts_sig = None
_font_paths: dict[str, Path] = {}


def _font_dirs() -> list[Path]:
    """Directories scanned for caption fonts: studio/fonts first, then config.FONTS_DIR."""
    out = []
    seen = set()
    for d in (_BUNDLED_FONTS_DIR, getattr(config, "FONTS_DIR", None)):
        if not d:
            continue
        p = Path(d)
        try:
            key = str(p.resolve())
        except OSError:
            key = str(p)
        if key not in seen:
            seen.add(key)
            out.append(p)
    return out


def _clean_font_label(val: str) -> str:
    """Clean an internal OpenType name string so it is safe for ASS Style lines and UI labels."""
    s = re.sub(r"[\x00-\x1f\x7f,]+", " ", str(val or ""))
    return re.sub(r"\s+", " ", s).strip()


def read_font_metadata(path: Path) -> dict:
    """Read OpenType/TrueType `name` table fields using pure Python stdlib (`struct`).

    Returns dict with keys: family (ID 1), subfamily (ID 2), full_name (ID 4),
    preferred_family (ID 16), preferred_subfamily (ID 17), weight (OS/2 usWeightClass or None).
    Supports .ttf, .otf (CFF/OTTO), and .ttc (first face), Windows UTF-16BE (platformID=3),
    Unicode UTF-16BE (platformID=0), and Mac Roman (platformID=1).
    """
    out = {"family": "", "subfamily": "", "full_name": "", "preferred_family": "", "preferred_subfamily": "", "weight": None}
    try:
        data = Path(path).read_bytes()
    except OSError:
        return out
    if len(data) < 12:
        return out
    sfnt_off = 0
    if data[:4] == b"ttcf":
        if len(data) < 16:
            return out
        num_fonts = struct.unpack(">I", data[8:12])[0]
        if num_fonts < 1:
            return out
        sfnt_off = struct.unpack(">I", data[12:16])[0]
    if sfnt_off + 12 > len(data):
        return out
    tag_hdr = data[sfnt_off:sfnt_off + 4]
    if tag_hdr not in (b"\x00\x01\x00\x00", b"OTTO", b"true", b"typ1"):
        return out
    num_tables = struct.unpack(">H", data[sfnt_off + 4:sfnt_off + 6])[0]
    name_off = name_len = 0
    os2_off = os2_len = 0
    dir_base = sfnt_off + 12
    for i in range(num_tables):
        rec_off = dir_base + 16 * i
        if rec_off + 16 > len(data):
            break
        ttag, _, toff, tlen = struct.unpack(">4sIII", data[rec_off:rec_off + 16])
        if ttag == b"name":
            name_off, name_len = toff, tlen
        elif ttag == b"OS/2":
            os2_off, os2_len = toff, tlen
    if os2_off and os2_len >= 6 and os2_off + 6 <= len(data):
        out["weight"] = struct.unpack(">H", data[os2_off + 4:os2_off + 6])[0]
    if not name_off or name_off + 6 > len(data):
        return out
    _, count, str_off = struct.unpack(">HHH", data[name_off:name_off + 6])
    str_base = name_off + str_off
    name_end = min(len(data), name_off + name_len) if name_len else len(data)
    buckets: dict[int, list[tuple[int, str]]] = {}
    for i in range(count):
        ro = name_off + 6 + 12 * i
        if ro + 12 > name_end:
            break
        pid, _eid, lid, nid, length, offset = struct.unpack(">HHHHHH", data[ro:ro + 12])
        if nid not in (1, 2, 4, 16, 17) or length <= 0:
            continue
        s0 = str_base + offset
        s1 = s0 + length
        if s0 < str_base or s1 > len(data):
            continue
        raw = data[s0:s1]
        if pid == 3:
            text = raw.decode("utf-16-be", errors="ignore")
            prio = 0 if lid == 0x0409 else 1
        elif pid == 0:
            text = raw.decode("utf-16-be", errors="ignore")
            prio = 2
        elif pid == 1:
            text = raw.decode("mac_roman", errors="ignore")
            prio = 3 if lid == 0 else 4
        else:
            continue
        cleaned = _clean_font_label(text)
        if cleaned:
            buckets.setdefault(nid, []).append((prio, cleaned))
    for nid, key in ((1, "family"), (2, "subfamily"), (4, "full_name"), (16, "preferred_family"), (17, "preferred_subfamily")):
        items = buckets.get(nid)
        if items:
            items.sort(key=lambda x: x[0])
            out[key] = items[0][1]
    return out


def _pick_ass_font_name(meta: dict, path: Path, taken_lower: set[str]) -> str:
    """Pick the best libass-compatible font name present in the OpenType `name` table.

    libass matches ASS Style Fontname against Name ID 1 (Family), ID 4 (Full Name), and ID 16
    (Preferred Family). Preferring exact name-table strings guarantees FFmpeg/libass loads the
    exact .ttf/.otf in work/f/ instead of silently falling back to Arial/NotoSans, while still
    preserving distinct weight names like 'Chopin Light' and 'Nexa Heavy'.
    """
    id1 = _clean_font_label(meta.get("family", ""))
    id2 = _clean_font_label(meta.get("subfamily", ""))
    id4 = _clean_font_label(meta.get("full_name", ""))
    id16 = _clean_font_label(meta.get("preferred_family", ""))
    id17 = _clean_font_label(meta.get("preferred_subfamily", ""))
    stem = _clean_font_label(re.sub(r"[-_]+", " ", Path(path).stem))
    reg = {"", "regular", "normal", "book"}
    cands: list[str] = []
    if id1 and id2.lower() not in reg:
        # Weight/style sits in Subfamily (e.g. C059 / Bold -> Full Name 'C059 Bold', Chopin / Light -> 'Chopin Light')
        cands.extend([id4, id1, id16])
    elif id1 and id17 and id17.lower() not in reg and id17.lower() not in id1.lower() and id4 and id4.lower() != f"{id1.lower()} regular":
        cands.extend([id4, id1, id16])
    else:
        # Standard Windows OpenType layout where weight is already in ID1 (e.g. 'Chopin Light', 'Nexa Heavy', 'Poppins ExtraBold')
        cands.extend([id1, id4, id16])
    cands.extend([id4, id1, id16, stem])
    for cand in cands:
        if cand and cand.lower() not in taken_lower:
            return cand
    base = stem or id1 or id4 or "Custom Font"
    cand = base
    n = 2
    while cand.lower() in taken_lower:
        cand = f"{base} {n}"
        n += 1
    return cand


def _fonts_dir_signature(dirs: list[Path]) -> tuple:
    sig = []
    for d in dirs:
        entries = []
        if d.is_dir():
            try:
                for p in d.iterdir():
                    if p.suffix.lower() in _FONT_EXTS and p.is_file():
                        st = p.stat()
                        entries.append((p.name, st.st_size, st.st_mtime_ns))
            except OSError:
                pass
        entries.sort()
        sig.append((str(d), tuple(entries)))
    return tuple(sig)


def refresh_fonts(force: bool = False) -> dict:
    """Scan studio/fonts/ and config.FONTS_DIR for any additional .ttf/.otf fonts.

    Preserves all 22 base FONTS entries in their exact original order first, then appends any
    newly discovered fonts sorted cleanly by name. Mutates FONTS in-place so existing imports
    always see the live mapping.
    """
    global _fonts_sig
    with _fonts_lock:
        dirs = _font_dirs()
        sig = _fonts_dir_signature(dirs)
        if not force and sig == _fonts_sig and _font_paths:
            return FONTS
        new_fonts: dict[str, str] = {}
        new_paths: dict[str, Path] = {}
        taken_names: set[str] = set()
        mapped_files: set[str] = set(_SCRIPT_FONT_FILES)
        # 1. Preserve all 22 base fonts in their exact original order
        for name, fname in _BASE_FONTS.items():
            new_fonts[name] = fname
            taken_names.add(name.lower())
            mapped_files.add(fname.lower())
            for d in dirs:
                p = d / fname
                if p.is_file():
                    new_paths[name] = p
                    break
            else:
                new_paths[name] = _BUNDLED_FONTS_DIR / fname
        # 2. Auto-discover any extra .ttf/.otf files across studio/fonts/ and config.FONTS_DIR
        extra_files: dict[str, Path] = {}
        for d in dirs:
            if not d.is_dir():
                continue
            try:
                for p in sorted(d.iterdir(), key=lambda x: x.name.lower()):
                    if p.suffix.lower() not in _FONT_EXTS or not p.is_file():
                        continue
                    low = p.name.lower()
                    if low in mapped_files or low in extra_files:
                        continue
                    extra_files[low] = p
            except OSError:
                continue
        discovered: list[tuple[str, str, Path]] = []
        for low in sorted(extra_files):
            p = extra_files[low]
            meta = read_font_metadata(p)
            disp = _pick_ass_font_name(meta, p, taken_names)
            taken_names.add(disp.lower())
            discovered.append((disp, p.name, p))
        discovered.sort(key=lambda item: (item[0].lower(), item[1].lower()))
        for disp, fname, p in discovered:
            new_fonts[disp] = fname
            new_paths[disp] = p
        FONTS.clear()
        FONTS.update(new_fonts)
        _font_paths.clear()
        _font_paths.update(new_paths)
        _fonts_sig = sig
        return FONTS


def font_path(name: str) -> Path | None:
    """Resolve a registered font name to its actual .ttf/.otf Path in studio/fonts/ or config.FONTS_DIR."""
    refresh_fonts()
    with _fonts_lock:
        p = _font_paths.get(name)
        if p and p.is_file():
            return p
        fname = FONTS.get(name)
    if fname:
        return font_file_path(fname)
    return None


def font_file_path(filename: str) -> Path | None:
    """Safely resolve a .ttf/.otf font filename in studio/fonts/ or config.FONTS_DIR (rejecting path traversal)."""
    fn = str(filename or "")
    if not fn or "/" in fn or "\\" in fn or ".." in fn or "\x00" in fn:
        return None
    if Path(fn).suffix.lower() not in _FONT_EXTS:
        return None
    for d in _font_dirs():
        if not d.is_dir():
            continue
        p = d / fn
        try:
            if p.is_file() and p.resolve().parent == d.resolve():
                return p
        except OSError:
            continue
    return None


refresh_fonts(force=True)
# how the word being said stands out: grows in its colour, sits in a box of that colour, the said words fill with it, or nothing
ANIMS = {"pop": "Pop", "box": "Box", "fill": "Fill", "none": "Plain", "neon": "Neon Glow", "cinematic_glow": "Glow Wave", "light_sweep": "Light Sweep", "soft_word_rise": "Soft Word Rise"}
LAYOUTS = ("blur", "zoom", "crop", "left", "right", "fit", "split", "gameplay", "podcast", "framed_split", "free_frame", "studio_blur")
MAX_OWN = 30

_CAP = {"show": True, "anim": "pop", "font": "Poppins ExtraBold", "color": "FFFFFF", "hi": "FFF000", "key": "FFFFFF", "outline": 7,
        "shadow": False, "size": 132, "per": 3, "upper": True, "pop": 112, "y": None, "bg": False, "bgc": "000000",
        "hue_shift": False, "two_tone": False, "glow": 65, "italic": False, "wipe": False}
# the heading: its font, text colour, and the rounded box behind it (on or off, and its colour)
_HOOK = {"show": True, "y": None, "font": "Poppins ExtraBold", "color": "0E1014", "bg": True, "bgc": "FFFFFF"}


def _look(cap=None, layout="blur", hook=None, cam=None, framed_split_cfg=None):
    out = {"cap": {**_CAP, **(cap or {})}, "hook": {**_HOOK, **(hook or {})}, "layout": layout, "cam": cam,
           "cam_src": None, "game_src": None}
    if layout == "framed_split" or framed_split_cfg is not None:
        out["framedSplitConfig"] = framed_split.clean_config(framed_split_cfg)
    return out


# the three caption styles from before templates, exactly as they were drawn (render.STYLES had them)
LEGACY = {"bounce": {},
          "hype": {"font": "Anton", "size": 152, "hi": "FF3C3C", "key": "FFD700", "per": 2, "pop": 114},
          "clean": {"size": 100, "hi": "FFD76B", "outline": 5, "upper": False, "per": 4, "pop": 106}}
LEGACY_NAMES = {"bounce": "Bounce", "hype": "Hype", "clean": "Clean"}
LAYOUT_NAMES = {"blur": "Full + blur", "zoom": "Zoomed in", "crop": "Fill the screen", "left": "Fill, keep the left side",
                "right": "Fill, keep the right side", "fit": "Full frame on black", "split": "Split screen (two people)",
                "gameplay": "Gameplay + facecam in the corner", "podcast": "Podcast split (follows the camera)",
                "framed_split": "4:5 Split Bar", "free_frame": "Free Frame", "studio_blur": "Studio Blur Frame"}

BUILTIN = [
    {"id": "b-bounce", "name": "Bounce", "look": _look(LEGACY["bounce"])},
    {"id": "b-hype", "name": "Hype", "look": _look(LEGACY["hype"])},
    {"id": "b-clean", "name": "Clean", "look": _look(LEGACY["clean"])},
    {"id": "b-neon", "name": "Neon Bloom", "look": _look({"anim": "neon", "font": "Poppins Black", "color": "FFFFFF", "hi": "7CFF2B", "key": "2CF5FF", "outline": 0, "shadow": True, "size": 124, "per": 4, "upper": True, "pop": 100, "y": 50.0, "bg": False, "bgc": "000000", "hue_shift": True, "two_tone": True, "glow": 70, "italic": False, "wipe": False}, layout="crop")},
    {"id": "b-cinematic-glow", "name": "Cinematic Glow", "look": _look(cinematic_glow.default_cap(), layout="crop")},
    {"id": "b-light-sweep", "name": "Crimson Light Sweep", "look": _look(light_sweep.default_cap(), layout="crop")},
    {"id": "b-sapphire-italic", "name": "Sapphire Italic", "look": _look(sapphire_italic.default_cap(), layout="crop")},
    {"id": "b-box", "name": "Box", "look": _look({"anim": "box", "font": "Poppins Black", "size": 118, "hi": "FF2E63",
                                                  "outline": 0, "shadow": True, "per": 3})},
    {"id": "b-fill", "name": "Fill", "look": _look({"anim": "fill", "font": "Titan One", "size": 112, "hi": "4ADE80",
                                                    "outline": 8, "upper": False, "per": 4})},
    {"id": "b-word", "name": "One word", "look": _look({"font": "Luckiest Guy", "size": 172, "hi": "FFE600", "outline": 9, "per": 1, "pop": 108})},
    {"id": "b-minimal", "name": "Minimal", "look": _look({"anim": "none", "size": 80, "outline": 0, "shadow": True,
                                                          "upper": False, "per": 5, "y": 76}, hook={"show": False})},
    {"id": "b-full", "name": "Full screen", "look": _look(LEGACY["hype"], layout="crop")},
    {"id": "b-podcast", "name": "Podcast split", "look": _look(LEGACY["bounce"], layout="podcast")},
    {"id": "b-cam", "name": "Cam on top", "look": _look(LEGACY["bounce"], layout="crop", cam={"x": 0, "y": 0, "w": 100, "h": 40})},
    {"id": "b-framed-split", "name": "4:5 Split Bar", "look": _look(LEGACY["bounce"], layout="framed_split")},
]
DEFAULT_ID = "b-bounce"
_BY_ID = {t["id"]: t for t in BUILTIN}

_lock = threading.RLock()
_mem: dict = {}


def _hex(v, d):
    v = str(v or "").strip().lstrip("#").upper()
    return v if re.fullmatch(r"[0-9A-F]{6}", v) else d


def _num(v, lo, hi, d):
    try:
        return max(lo, min(hi, int(round(float(v)))))
    except (TypeError, ValueError):
        return d


def _pct(v):
    """A place on the screen, as a share of its height (5 to 95), or None for the layout's own place."""
    if v in (None, "", "auto"):
        return None
    try:
        return max(5.0, min(95.0, round(float(v), 1)))
    except (TypeError, ValueError):
        return None


def _pct_full(v):
    """A place on the screen across the full 0..100% range (including black bars/edges), or None."""
    if v in (None, "", "auto"):
        return None
    try:
        return max(0.0, min(100.0, round(float(v), 3)))
    except (TypeError, ValueError):
        return None


def clean_look(raw) -> dict:
    """A look, tidied: every value known and in range. Anything missing or broken takes the Bounce value."""
    refresh_fonts()
    raw = raw if isinstance(raw, dict) else {}
    c = raw.get("cap") if isinstance(raw.get("cap"), dict) else {}
    h = raw.get("hook") if isinstance(raw.get("hook"), dict) else {}
    raw_anim = sapphire_italic.normalize_anim(light_sweep.normalize_anim(cinematic_glow.normalize_anim(c.get("anim"), c), c), c)
    anim = raw_anim if raw_anim in ANIMS else _CAP["anim"]
    is_cg = anim == "cinematic_glow"
    is_ls = anim == "light_sweep"
    is_sap = anim == "soft_word_rise"
    raw_cg = (c.get("cinematicGlow") if isinstance(c.get("cinematicGlow"), dict)
              else c.get("cinematic_glow") if isinstance(c.get("cinematic_glow"), dict)
              else None)
    raw_ls = (c.get("lightSweep") if isinstance(c.get("lightSweep"), dict)
              else c.get("light_sweep") if isinstance(c.get("light_sweep"), dict)
              else None)
    raw_sap = (c.get("sapphireItalic") if isinstance(c.get("sapphireItalic"), dict)
               else c.get("sapphire_italic") if isinstance(c.get("sapphire_italic"), dict)
               else None)
    cg_clean = cinematic_glow.clean_config(raw_cg) if (is_cg or (raw_cg is not None and not is_ls and not is_sap)) else None
    ls_clean = light_sweep.clean_config(raw_ls) if (is_ls or (raw_ls is not None and not is_cg and not is_sap)) else None
    sap_clean = sapphire_italic.clean_config(raw_sap) if (is_sap or (raw_sap is not None and not is_cg and not is_ls)) else None
    if is_cg:
        size_val = _num(c.get("size"), 32, 200, 62)
        if raw_cg is not None and ("maxWords" in raw_cg or "max_words" in raw_cg):
            per_val = cg_clean["maxWords"]
        else:
            per_val = _num(c.get("per"), 2, 10, cg_clean["maxWords"])
            cg_clean["maxWords"] = per_val
        if raw_cg is not None and "outline" in raw_cg:
            outline_val = _num(cg_clean["outline"], 0, 6, 0)
        else:
            outline_val = _num(c.get("outline"), 0, 6, 0)
            cg_clean["outline"] = float(outline_val)
    elif is_ls:
        size_val = _num(c.get("size"), 36, 130, ls_clean["l1Size"])
        if raw_ls is not None and ("l1Size" in raw_ls or "l1_size" in raw_ls):
            size_val = ls_clean["l1Size"]
        else:
            ls_clean["l1Size"] = size_val
        if raw_ls is not None and ("maxWords" in raw_ls or "max_words" in raw_ls):
            per_val = ls_clean["maxWords"]
        else:
            per_val = _num(c.get("per"), 3, 10, ls_clean["maxWords"])
            ls_clean["maxWords"] = per_val
        outline_val = 0
    elif is_sap:
        if raw_sap is not None and ("fontSize" in raw_sap or "font_size" in raw_sap):
            size_val = sap_clean["fontSize"]
        else:
            size_val = _num(c.get("size"), 16, 140, sap_clean["fontSize"])
            sap_clean["fontSize"] = size_val
        per_val = 4 if sap_clean["maxLines"] == 1 else 6
        outline_val = 0
    else:
        size_val = _num(c.get("size"), 60, 200, _CAP["size"])
        per_val = _num(c.get("per"), 1, 5, _CAP["per"])
        outline_val = _num(c.get("outline"), 0, 14, _CAP["outline"])
    raw_x = c.get("x") if c.get("x") is not None else (c.get("posX") if c.get("posX") is not None else c.get("pos_x"))
    raw_y = c.get("y") if c.get("y") is not None else (c.get("posY") if c.get("posY") is not None else c.get("pos_y"))
    full_xy = is_cg or is_ls or is_sap
    y_val = _pct_full(raw_y) if full_xy else _pct(raw_y)
    if is_ls and y_val is None:
        y_val = 61.0
    elif is_sap and y_val is None:
        y_val = 62.0
    cap = {"show": bool(c.get("show", True)), "anim": anim,
           "font": c.get("font") if c.get("font") in FONTS else _CAP["font"],
           "color": _hex(c.get("color"), sap_clean["normalColor"] if is_sap else ls_clean["l1Color"] if is_ls else _CAP["color"]),
           "hi": _hex(c.get("hi"), sap_clean["highlightColor"] if is_sap else ls_clean["sweepColor"] if is_ls else _CAP["hi"]),
           "key": _hex(c.get("key"), sap_clean["highlightColor"] if is_sap else ls_clean["l2Color"] if is_ls else _hex(c.get("color"), _CAP["key"])),
           "outline": outline_val, "shadow": bool(c.get("shadow")),
           "size": size_val, "per": per_val,
           "upper": False if is_sap else bool(c.get("upper", (ls_clean["l1Case"] == "upper") if is_ls else _CAP["upper"])),
           "pop": _num(c.get("pop"), 100, 120, _CAP["pop"]), "y": y_val,
           "bg": bool(c.get("bg")), "bgc": _hex(c.get("bgc"), _CAP["bgc"]),
           "hue_shift": bool(c.get("hue_shift", _CAP["hue_shift"])), "two_tone": bool(c.get("two_tone", _CAP["two_tone"])),
           "glow": _num(c.get("glow"), 0, 100, _CAP["glow"]), "italic": bool(c.get("italic", _CAP["italic"])),
           "wipe": bool(c.get("wipe", _CAP["wipe"]))}
    if full_xy:
        x_val = _pct_full(raw_x)
        cap["x"] = 50.0 if x_val is None else x_val
    elif raw_x is not None:
        x_val = _pct_full(raw_x)
        if x_val is not None:
            cap["x"] = x_val
    if cg_clean is not None:
        cap["cinematicGlow"] = cg_clean
    if ls_clean is not None:
        cap["lightSweep"] = ls_clean
    if sap_clean is not None:
        cap["sapphireItalic"] = sap_clean
    hook = {"show": bool(h.get("show", True)), "y": _pct(h.get("y")),
            "font": h.get("font") if h.get("font") in FONTS else _HOOK["font"], "color": _hex(h.get("color"), _HOOK["color"]),
            "bg": bool(h.get("bg", True)), "bgc": _hex(h.get("bgc"), _HOOK["bgc"])}
    hook["outline"] = _num(h.get("outline"), 0, 14, 0 if hook["bg"] else 6)     # a black edge round the letters
    hook["size"] = _num(h.get("size"), 60, 160, 96)                                # 96: the classic heading's size
    hook["upper"] = bool(h.get("upper"))
    from . import facecam
    # drawn by hand on the video (shares of its frame): where the cam is in the stream (None: found by AI), and the
    # part of the video to show (None: all of it)
    cs = raw.get("cam_style") if isinstance(raw.get("cam_style"), dict) else {}
    # the cam's look: rounded corners (radius as % of the box's shorter side: 50 is fully round), and a border
    cam_style = {"r": _num(cs.get("r"), 0, 50, 0), "bw": _num(cs.get("bw"), 0, 24, 0), "bc": _hex(cs.get("bc"), "FFFFFF")}
    layout = raw.get("layout") if raw.get("layout") in LAYOUTS else "blur"
    cam = None if layout in ("podcast", "framed_split", "free_frame", "studio_blur") else _cam(raw.get("cam"))
    out = {"cap": cap, "hook": hook, "cam": cam, "cam_style": cam_style, "cam_src": facecam.clean(raw.get("cam_src")),
           "game_src": facecam.clean(raw.get("game_src")),
           "layout": layout}
    if layout == "framed_split" or isinstance(raw.get("framedSplitConfig"), dict):
        out["framedSplitConfig"] = framed_split.clean_config(raw.get("framedSplitConfig"))
    raw_ff = (raw.get("free_frame") if isinstance(raw.get("free_frame"), dict)
              else raw.get("freeFrame") if isinstance(raw.get("freeFrame"), dict)
              else None)
    if layout == "free_frame" or raw_ff is not None:
        out["free_frame"] = clean_free_frame(raw_ff)
    raw_sb = (raw.get("studio_blur") if isinstance(raw.get("studio_blur"), dict)
              else raw.get("studioBlur") if isinstance(raw.get("studioBlur"), dict)
              else None)
    if layout == "studio_blur" or raw_sb is not None:
        out["studio_blur"] = clean_studio_blur(raw_sb)
    raw_txt = (raw.get("textOverlay") if isinstance(raw.get("textOverlay"), dict)
               else raw.get("text_overlay") if isinstance(raw.get("text_overlay"), dict)
               else None)
    if raw_txt is not None:
        cleaned_txt = text_overlay.clean_config(raw_txt)
        if cleaned_txt["show"] or cleaned_txt["text"] or cleaned_txt != text_overlay.default_config():
            out["textOverlay"] = cleaned_txt
    raw_hdg = (raw.get("headingOverlay") if isinstance(raw.get("headingOverlay"), dict)
               else raw.get("heading_overlay") if isinstance(raw.get("heading_overlay"), dict)
               else None)
    if raw_hdg is not None:
        cleaned_hdg = text_overlay.clean_heading_config(raw_hdg)
        if cleaned_hdg["show"] or cleaned_hdg["text"] or cleaned_hdg != text_overlay.default_heading_config():
            out["headingOverlay"] = cleaned_hdg
    raw_vf = (raw.get("videoFilter") if isinstance(raw.get("videoFilter"), dict)
              else raw.get("video_filter") if isinstance(raw.get("video_filter"), dict)
              else None)
    if raw_vf is not None:
        cleaned_vf = video_filters.clean_config(raw_vf)
        if not video_filters.is_default_config(cleaned_vf):
            out["videoFilter"] = cleaned_vf
    return out


def _flt(v, lo: float, hi: float, default: float) -> float:
    try:
        n = float(v)
        if not math.isfinite(n):
            return default
        return max(lo, min(hi, n))
    except (TypeError, ValueError):
        return default


FREE_FRAME_RATIOS = {
    "16:9": (100.0, 31.67),
    "4:3": (100.0, 42.19),
    "1:1": (100.0, 56.25),
    "4:5": (100.0, 70.31),
    "9:16": (100.0, 100.0),
}


def _norm_canvas_bg_mode(raw_val, default: str) -> str:
    v = str(raw_val or "").strip().lower().replace("-", "_").replace(" ", "_")
    if v in ("black", "black_bars", "solid", "none"):
        return "black"
    if v in ("blur", "subtle_blur", "natural_blur"):
        return "blur"
    if v in ("custom_blur", "custom", "studio_blur", "graded_blur"):
        return "custom_blur"
    return default


def default_free_frame() -> dict:
    return {
        "ratio": "16:9",
        "widthPct": 100.0,
        "heightPct": 31.67,
        "posY": 50.0,
        "zoom": 100,
        "panX": 0,
        "panY": 0,
        "bgMode": "black",
        "blur": 24,
        "exposure": -0.45,
        "saturation": 15,
        "contrast": 105,
        "bgZoom": 115,
        "topFade": 85,
        "bottomFade": 20,
    }


def _detect_ff_ratio(w_pct: float, h_pct: float) -> str:
    for key, (rw, rh) in FREE_FRAME_RATIOS.items():
        if abs(w_pct - rw) <= 0.6 and abs(h_pct - rh) <= 0.6:
            return key
    return "custom"


def clean_free_frame(raw) -> dict:
    base = default_free_frame()
    if not isinstance(raw, dict):
        return dict(base)
    w_pct = _flt(raw.get("widthPct", raw.get("width_pct")), 40.0, 100.0, base["widthPct"])
    h_pct = _flt(raw.get("heightPct", raw.get("height_pct")), 30.0, 100.0, base["heightPct"])
    ratio_raw = str(raw.get("ratio") or "").strip()
    if raw.get("widthPct") is None and raw.get("width_pct") is None and raw.get("heightPct") is None and raw.get("height_pct") is None and ratio_raw in FREE_FRAME_RATIOS:
        w_pct, h_pct = FREE_FRAME_RATIOS[ratio_raw]
    ratio = _detect_ff_ratio(w_pct, h_pct)
    bg_mode = _norm_canvas_bg_mode(raw.get("bgMode", raw.get("bg_mode", raw.get("bg", base["bgMode"]))), base["bgMode"])
    blur_def = 28 if bg_mode == "custom_blur" else 24
    return {
        "ratio": ratio,
        "widthPct": round(w_pct, 2),
        "heightPct": round(h_pct, 2),
        "posY": round(_flt(raw.get("posY", raw.get("pos_y")), 0.0, 100.0, base["posY"]), 2),
        "zoom": _num(raw.get("zoom"), 100, 300, base["zoom"]),
        "panX": _num(raw.get("panX", raw.get("pan_x")), -100, 100, base["panX"]),
        "panY": _num(raw.get("panY", raw.get("pan_y")), -100, 100, base["panY"]),
        "bgMode": bg_mode,
        "blur": _num(raw.get("blur"), 0, 60, blur_def),
        "exposure": round(_flt(raw.get("exposure"), -2.0, 1.0, base["exposure"]), 2),
        "saturation": _num(raw.get("saturation"), 0, 200, base["saturation"]),
        "contrast": _num(raw.get("contrast"), 50, 150, base["contrast"]),
        "bgZoom": _num(raw.get("bgZoom", raw.get("bg_zoom")), 100, 200, base["bgZoom"]),
        "topFade": _num(raw.get("topFade", raw.get("top_fade")), 0, 100, base["topFade"]),
        "bottomFade": _num(raw.get("bottomFade", raw.get("bottom_fade")), 0, 100, base["bottomFade"]),
    }


def _even_dim(v: float, lo: int = 2, hi: int = 100000) -> int:
    n = int(round(v / 2.0)) * 2
    return max(lo, min(hi, n))


def _compute_cover_crop(src_w: int, src_h: int, dst_w: int, dst_h: int, zoom: float, pan_x: float, pan_y: float) -> dict:
    """Compute strictly even source crop coordinates for cover-fit + zoom + clamped pan (-100..+100)."""
    sw = max(2, int(src_w))
    sh = max(2, int(src_h))
    src_ar = sw / float(sh)
    dst_ar = max(1, dst_w) / float(max(1, dst_h))
    z = max(1.0, float(zoom) / 100.0)
    if src_ar > dst_ar:
        vis_w = (dst_ar / src_ar) / z
        vis_h = 1.0 / z
    else:
        vis_w = 1.0 / z
        vis_h = (src_ar / dst_ar) / z
    crop_w = _even_dim(sw * vis_w, 2, sw & ~1)
    crop_h = _even_dim(sh * vis_h, 2, sh & ~1)
    max_x = max(0, (sw & ~1) - crop_w)
    max_y = max(0, (sh & ~1) - crop_h)
    ux = max(0.0, min(1.0, 0.5 + float(pan_x) / 200.0))
    uy = max(0.0, min(1.0, 0.5 + float(pan_y) / 200.0))
    crop_x = min(max_x, max(0, (int(round(max_x * ux)) & ~1)))
    crop_y = min(max_y, max(0, (int(round(max_y * uy)) & ~1)))
    return {"cropW": crop_w, "cropH": crop_h, "cropX": crop_x, "cropY": crop_y}


def compute_free_frame_geometry(raw_cfg, src_w: int = 1920, src_h: int = 1080, out_w: int = 1080, out_h: int = 1920) -> dict:
    cfg = clean_free_frame(raw_cfg)
    ow, oh = _even_dim(out_w), _even_dim(out_h)
    dst_w = _even_dim(ow * cfg["widthPct"] / 100.0, 2, ow)
    dst_h = _even_dim(oh * cfg["heightPct"] / 100.0, 2, oh)
    dst_x = max(0, min(ow - dst_w, (int(round((ow - dst_w) / 2.0)) & ~1)))
    dst_y = max(0, min(oh - dst_h, (int(round((oh - dst_h) * (cfg["posY"] / 100.0))) & ~1)))
    bg_crop = _compute_cover_crop(src_w, src_h, ow, oh, cfg["bgZoom"], 0, 0)
    crop = _compute_cover_crop(src_w, src_h, dst_w, dst_h, cfg["zoom"], cfg["panX"], cfg["panY"])
    hook_y = max(180, dst_y - 160) if dst_y >= 260 else 230
    cap_y = min(oh - 240, dst_y + dst_h + 150) if (oh - (dst_y + dst_h)) >= 260 else 1420
    return {
        "config": cfg,
        "outW": ow,
        "outH": oh,
        "dstX": dst_x,
        "dstY": dst_y,
        "dstW": dst_w,
        "dstH": dst_h,
        "bgCrop": bg_crop,
        **crop,
        "hookY": hook_y,
        "capY": cap_y,
    }


def default_studio_blur() -> dict:
    return {
        "bgMode": "custom_blur",
        "blur": 28,
        "exposure": -0.45,
        "saturation": 15,
        "contrast": 105,
        "bgZoom": 115,
        "topFade": 85,
        "bottomFade": 20,
        "fgHeight": 72,
        "posY": 50.0,
        "zoom": 115,
        "panX": 0,
        "panY": 0,
        "feather": 12,
    }


def clean_studio_blur(raw) -> dict:
    base = default_studio_blur()
    if not isinstance(raw, dict):
        return dict(base)
    bg_mode = _norm_canvas_bg_mode(raw.get("bgMode", raw.get("bg_mode", raw.get("bg", base["bgMode"]))), base["bgMode"])
    blur_def = 24 if bg_mode == "blur" else 28
    return {
        "bgMode": bg_mode,
        "blur": _num(raw.get("blur"), 0, 60, blur_def),
        "exposure": round(_flt(raw.get("exposure"), -2.0, 1.0, base["exposure"]), 2),
        "saturation": _num(raw.get("saturation"), 0, 200, base["saturation"]),
        "contrast": _num(raw.get("contrast"), 50, 150, base["contrast"]),
        "bgZoom": _num(raw.get("bgZoom", raw.get("bg_zoom")), 100, 200, base["bgZoom"]),
        "topFade": _num(raw.get("topFade", raw.get("top_fade")), 0, 100, base["topFade"]),
        "bottomFade": _num(raw.get("bottomFade", raw.get("bottom_fade")), 0, 100, base["bottomFade"]),
        "fgHeight": _num(raw.get("fgHeight", raw.get("fg_height")), 40, 95, base["fgHeight"]),
        "posY": round(_flt(raw.get("posY", raw.get("pos_y")), 0.0, 100.0, base["posY"]), 2),
        "zoom": _num(raw.get("zoom"), 100, 250, base["zoom"]),
        "panX": _num(raw.get("panX", raw.get("pan_x")), -100, 100, base["panX"]),
        "panY": _num(raw.get("panY", raw.get("pan_y")), -100, 100, base["panY"]),
        "feather": _num(raw.get("feather"), 0, 40, base["feather"]),
    }


def compute_studio_blur_geometry(raw_cfg, src_w: int = 1920, src_h: int = 1080, out_w: int = 1080, out_h: int = 1920) -> dict:
    cfg = clean_studio_blur(raw_cfg)
    ow, oh = _even_dim(out_w), _even_dim(out_h)
    fg_w = ow
    fg_h = _even_dim(oh * cfg["fgHeight"] / 100.0, 40, oh)
    fg_y = max(0, min(oh - fg_h, (int(round((oh - fg_h) * (cfg["posY"] / 100.0))) & ~1)))
    bg_crop = _compute_cover_crop(src_w, src_h, ow, oh, cfg["bgZoom"], 0, 0)
    fg_crop = _compute_cover_crop(src_w, src_h, fg_w, fg_h, cfg["zoom"], cfg["panX"], cfg["panY"])
    hook_y = max(160, fg_y // 2) if fg_y >= 200 else 210
    cap_y = min(oh - 220, fg_y + fg_h - 140)
    return {
        "config": cfg,
        "outW": ow,
        "outH": oh,
        "fgX": 0,
        "fgY": fg_y,
        "fgW": fg_w,
        "fgH": fg_h,
        "bgCrop": bg_crop,
        "fgCrop": fg_crop,
        "hookY": hook_y,
        "capY": cap_y,
    }


def _cam(v):
    """Where the streamer's camera goes in the clip: {"x", "y", "w", "h"} as shares of the 9:16 frame (0-100), or None."""
    if not isinstance(v, dict):
        return None
    try:
        w, h = max(15.0, min(100.0, float(v["w"]))), max(8.0, min(100.0, float(v["h"])))
        x, y = max(0.0, min(100.0 - w, float(v["x"]))), max(0.0, min(100.0 - h, float(v["y"])))
    except (KeyError, TypeError, ValueError):
        return None
    return {"x": round(x, 1), "y": round(y, 1), "w": round(w, 1), "h": round(h, 1)}


def legacy(style="bounce", layout="blur") -> dict:
    """The look of a clip made before templates, from its caption style and layout."""
    return _look(LEGACY.get(style, LEGACY["bounce"]), layout if layout in LAYOUTS else "blur")


def _name(v):
    return re.sub(r"\s+", " ", re.sub(r"[\x00-\x1f\x7f<>{}]+", " ", str(v or ""))).strip()[:40]


def _file():
    return config.user_dir(ctx.uid()) / "templates.json"


def _read() -> dict:
    u = ctx.uid()
    got = _mem.get(u)
    if got is None:
        try:
            raw = json.loads(_file().read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            raw = {}
        own = []
        for t in raw.get("list") or []:
            if isinstance(t, dict) and re.fullmatch(r"t-[0-9a-f]{8}", str(t.get("id", ""))):
                own.append({"id": t["id"], "name": _name(t.get("name")) or "My style", "look": clean_look(t.get("look"))})
        got = {"list": own[:MAX_OWN], "default": str(raw.get("default") or "")}
        _mem[u] = got
    return copy.deepcopy(got)


def _write(data: dict):
    with _lock:
        f = _file()
        f.parent.mkdir(parents=True, exist_ok=True)
        tmp = f.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
        tmp.replace(f)
        _mem[ctx.uid()] = copy.deepcopy(data)
    ctx.bump()


def all_templates() -> dict:
    """Everything the Templates page and the pickers need: ready-made ones first, then the account's own."""
    from . import render                 # (render uses this module, so it is fetched here)
    refresh_fonts()
    d = _read()
    hq = lambda t: dict(t, hq=render.needed_height(t["look"]) > 1080)                         # noqa: E731
    return {"builtin": [hq(dict(t, builtin=True)) for t in copy.deepcopy(BUILTIN)], "own": [hq(t) for t in d["list"]],
            "default": default_id(d), "fonts": dict(FONTS), "anims": ANIMS, "layouts": LAYOUT_NAMES,
            "filters": dict(video_filters.FILTERS),
            # how big each font's letters are for its caption size, so the browser preview matches the clip
            "em": {n: round(render._Font.get(n).em(1), 4) for n in FONTS},
            "hk": {n: round(render.hook_scale(n), 4) for n in FONTS},
            "sample_cam": _sample_cam_quiet(), "sample_v": sample_v()}


def _sample_cam_quiet():
    f = config.user_dir(ctx.uid()) / "style-sample-cam.json"      # only what's already known: never slows the page
    try:
        return json.loads(f.read_text(encoding="utf-8")).get("cam") if f.is_file() else None
    except Exception:  # noqa: BLE001
        return None


def default_id(d=None) -> str:
    d = d or _read()
    ids = {t["id"] for t in d["list"]} | set(_BY_ID)
    return d["default"] if d["default"] in ids else DEFAULT_ID


def get(tid):
    """A template by id (ready-made or the account's own), or None."""
    if tid in _BY_ID:
        return copy.deepcopy(_BY_ID[tid])
    if not tid or ctx.uid_or_none() is None:
        return None
    return next((t for t in _read()["list"] if t["id"] == tid), None)


def pick(tid=None, creator=None):
    """(template id, look) for new clips: the one asked for, else the streamer's, else the account's default."""
    for t in (tid, (creator or {}).get("template")):
        got = get(t) if t else None
        if got:
            return got["id"], clean_look(got["look"])
    if ctx.uid_or_none() is None:
        return DEFAULT_ID, clean_look(_BY_ID[DEFAULT_ID]["look"])
    d = default_id()
    return d, clean_look(get(d)["look"])


def add(data: dict) -> dict:
    d = _read()
    if len(d["list"]) >= MAX_OWN:
        raise ValueError(f"You can keep up to {MAX_OWN} styles. Delete one to make room.")
    name = _name(data.get("name")) or "My style"
    t = {"id": "t-" + secrets.token_hex(4), "name": name, "look": clean_look(data.get("look"))}
    d["list"].append(t)
    if data.get("default"):
        d["default"] = t["id"]
    _write(d)
    return t


def edit(tid: str, data: dict) -> dict:
    d = _read()
    t = next((x for x in d["list"] if x["id"] == tid), None)
    if not t:
        raise KeyError("No such template")
    if "name" in data:
        t["name"] = _name(data["name"]) or t["name"]
    if "look" in data:
        t["look"] = clean_look(data["look"])
    _write(d)
    return t


def copy_template(tid: str) -> dict:
    """Create an independent saved copy of a style under Yours without changing which style is default."""
    src = get(tid)
    if not src:
        raise KeyError("No such template")
    d = _read()
    if len(d["list"]) >= MAX_OWN:
        raise ValueError(f"You can keep up to {MAX_OWN} styles. Delete one to make room.")
    base = _name(src.get("name")) or "My style"
    taken = {str(x.get("name") or "").strip().lower() for x in d["list"]}
    cand = f"{base[:35].rstrip()} copy"
    n = 2
    while cand.lower() in taken:
        suffix = f" copy {n}"
        cand = f"{base[:40 - len(suffix)].rstrip()}{suffix}"
        n += 1
    t = {"id": "t-" + secrets.token_hex(4), "name": _name(cand) or "My style copy",
         "look": clean_look(copy.deepcopy(src.get("look")))}
    d["list"].append(t)
    _write(d)
    return copy.deepcopy(t)


def drop(tid: str):
    d = _read()
    if not any(x["id"] == tid for x in d["list"]):
        raise KeyError("No such template")
    d["list"] = [x for x in d["list"] if x["id"] != tid]
    if d["default"] == tid:
        d["default"] = ""
    _write(d)


def set_default(tid: str):
    if not get(tid):
        raise KeyError("No such template")
    d = _read()
    d["default"] = tid
    _write(d)


def for_legacy(style, layout) -> str:
    """The template that draws clips the way a streamer's old caption style and layout did: a ready-made one when
    there is one, otherwise one made for it in the account's list (once; the same look is reused)."""
    style = style if style in LEGACY else "bounce"
    layout = layout if layout in LAYOUTS else "blur"
    if layout == "blur":
        return "b-" + style
    if style == "hype" and layout == "crop":
        return "b-full"
    look = clean_look(legacy(style, layout))
    d = _read()
    same = next((t for t in d["list"] if t["look"] == look), None)
    if same:
        return same["id"]
    if len(d["list"]) >= MAX_OWN:
        return "b-" + style
    return add({"name": f"{LEGACY_NAMES[style]} · {LAYOUT_NAMES[layout]}", "look": look})["id"]


SAMPLE_SECONDS = 10


def _job_sources(j) -> list:
    """The files of one video or recording the previews can be cut from: the whole video, else its clips' footage,
    else the pieces of its recording (longest first)."""
    out = [j.get("source_path")] + [c.get("src") for c in reversed(j.get("clips") or []) if c.get("status") == "done"]
    buf = Path(j.get("dir") or "") / "buffer"
    # a recording still going: only its finished clips (the pieces being written now come out broken)
    if j.get("dir") and buf.is_dir() and j.get("status") != "live":
        out += [str(p) for p in sorted(buf.glob("*.ts"), key=lambda p: -p.stat().st_size)[:4]]
    return [x for x in out if x and Path(x).is_file()]


def sample_videos() -> list:
    """The account's videos and recordings that previews can play, newest first."""
    from . import creators, jobs
    picked = _picked()
    out = []
    for j in jobs.list_jobs():
        if not _job_sources(j):
            continue
        c = creators.get(j["creator"]) if j.get("creator") else None
        out.append({"id": j["id"], "title": j.get("title") or (j.get("source") or {}).get("name") or "Video", "kind": j.get("kind"),
                    "streamer": c["name"] if c else "", "created": j.get("created"), "picked": j["id"] == picked,
                    "live": j.get("status") == "live",        # recording right now (a past stream is just a recording)
                    "thumb": j.get("thumbUrl") or (f"/media/{j['id']}/thumb.jpg" if j.get("thumb") else f"/api/templates/videos/{j['id']}/thumb.jpg")})
        if len(out) >= 40:
            break
    return out


def video_thumb(job_id: str):
    """A picture of a video or recording for the list (made once from its footage), or None."""
    import subprocess
    from . import jobs, media
    j = next((x for x in jobs.list_jobs() if x["id"] == job_id), None)
    if not j:
        return None
    out = Path(j["dir"]) / "style-thumb.jpg"
    if out.is_file():
        return out
    for src in _job_sources(j)[:3]:
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", "1", "-i", src, "-frames:v", "1", "-vf", "scale=480:-2", "-q:v", "5", str(out)],
                       capture_output=True, timeout=60, creationflags=media.NO_WINDOW)
        if out.is_file() and out.stat().st_size > 1000:
            return out
    return None


def _picked() -> str:
    f = config.user_dir(ctx.uid()) / "style-sample-pick.txt"
    return f.read_text(encoding="utf-8").strip() if f.is_file() else ""


_sample_lock = threading.RLock()


def _clear_sample_cache(d: Path):
    """Remove derived low-res grid proxy and poster files so they regenerate for a new preview video."""
    for n in ("style-sample-thumb.mp4", "style-sample-thumb.tmp.mp4", "style-sample-poster.jpg", "style-sample-poster.tmp.jpg"):
        (d / n).unlink(missing_ok=True)


def pick_sample(job_id: str):
    """Previews play this video or recording from now on (made again now)."""
    from . import jobs
    j = next((x for x in jobs.list_jobs() if x["id"] == job_id), None)
    if not j or not _job_sources(j):
        raise KeyError("That video can't be used for previews.")
    d = config.user_dir(ctx.uid())
    (d / "style-sample-pick.txt").write_text(job_id, encoding="utf-8")
    for n in ("style-sample.txt", "style-sample-cam.json"):
        (d / n).unlink(missing_ok=True)
    _clear_sample_cache(d)
    sample()
    return sample_cam()


def sample_v() -> int:
    """Changes when the preview video does (so pages fetch the new one)."""
    f = config.user_dir(ctx.uid()) / "style-sample.mp4"
    return int(f.stat().st_mtime) if f.is_file() else 0


def sample() -> tuple:
    """(video, picture) the style previews play: ten silent seconds of the video the account picked for it, else its
    newest video, so people see their styles on their own footage; or moving colours when they have none yet.
    Made once and kept; a blurred picture of it is kept too (style-sample-blur.jpg), for the fill behind the video."""
    import subprocess
    from . import jobs, media
    d = config.user_dir(ctx.uid())
    d.mkdir(parents=True, exist_ok=True)
    mp4, jpg, made, blur = d / "style-sample.mp4", d / "style-sample.jpg", d / "style-sample.txt", d / "style-sample-blur.jpg"
    picked, cands = _picked(), []
    for j in jobs.list_jobs():
        if j["id"] == picked:
            cands = _job_sources(j) + cands
        else:
            cands += _job_sources(j)[:2]
        if len(cands) >= 12 and not picked:
            break
    cands = list(dict.fromkeys(cands))[:12]
    # kept once made, so previews don't change with every new video; made again when its video is gone (or when it
    # was the moving colours and there's a video now)
    if mp4.is_file() and mp4.stat().st_size > 20000 and jpg.is_file() and blur.is_file() and made.is_file():
        was = made.read_text(encoding="utf-8")
        if (was == "colours" and not cands) or (was != "colours" and Path(was).is_file()):
            return mp4, jpg
    tmp = d / "style-sample.tmp.mp4"

    from . import render

    def make(inp, allow_cuda_decode=True):
        return render.encode_sample(inp, tmp, allow_cuda_decode=allow_cuda_decode)

    ok, key = False, "colours"
    for src in cands:
        try:      # how long this file really is (a recording's piece is much shorter than the recording)
            dur = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", src],
                                       capture_output=True, text=True, timeout=30, creationflags=media.NO_WINDOW).stdout.strip() or 0)
        except (ValueError, subprocess.SubprocessError, OSError):
            continue
        if dur < 3:
            continue
        start = max(0.0, min(dur * 0.3, dur - SAMPLE_SECONDS - 1)) if dur > SAMPLE_SECONDS + 2 else 0.0
        if make(["-ss", f"{start:.1f}", "-t", str(SAMPLE_SECONDS), "-i", src], allow_cuda_decode=True):
            ok, key = True, src
            break
    if not ok and not make(["-f", "lavfi", "-i", f"gradients=s=640x360:c0=0x5B3B2C:c1=0xC26A3A:c2=0x3A5A6B:c3=0xFF8B33:speed=0.03:d={SAMPLE_SECONDS}"], allow_cuda_decode=False):
        raise RuntimeError("Couldn't make the style preview video")
    tmp.replace(mp4)
    _clear_sample_cache(d)
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", "0", "-i", str(mp4), "-frames:v", "1", "-q:v", "4", str(jpg)],
                   capture_output=True, timeout=60, creationflags=media.NO_WINDOW, check=True)
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(jpg), "-vf", "scale=96:54,boxblur=6:2,eq=brightness=-0.14:saturation=1.15,scale=320:180",
                    "-q:v", "5", str(blur)], capture_output=True, timeout=60, creationflags=media.NO_WINDOW, check=True)
    made.write_text(key, encoding="utf-8")
    (d / "style-sample-cam.json").unlink(missing_ok=True)
    return mp4, jpg


def sample_poster() -> Path:
    """Lightweight (~360px wide) cached static poster frame for idle Styles grid cards."""
    import subprocess
    from . import media
    mp4, jpg = sample()
    poster = mp4.with_name("style-sample-poster.jpg")
    src_mtime = mp4.stat().st_mtime_ns
    if poster.is_file() and poster.stat().st_size > 1000 and poster.stat().st_mtime_ns >= src_mtime:
        return poster
    with _sample_lock:
        if poster.is_file() and poster.stat().st_size > 1000 and poster.stat().st_mtime_ns >= mp4.stat().st_mtime_ns:
            return poster
        tmp = mp4.with_name("style-sample-poster.tmp.jpg")
        src = jpg if jpg.is_file() else mp4
        try:
            subprocess.run(
                ["ffmpeg", "-y", "-v", "error", "-i", str(src), "-vf", "scale='min(360,iw)':-2",
                 "-frames:v", "1", "-q:v", "5", str(tmp)],
                capture_output=True, timeout=30, creationflags=media.NO_WINDOW, check=True,
            )
            if tmp.is_file() and tmp.stat().st_size > 1000:
                tmp.replace(poster)
                return poster
        except Exception:  # noqa: BLE001
            pass
        finally:
            tmp.unlink(missing_ok=True)
    return jpg


def sample_thumb() -> Path:
    """Tiny low-res (~320px wide, 24fps, muted) cached proxy MP4 for hover-to-play Styles grid cards.
    Full-resolution style-sample.mp4 remains completely untouched for the Style Editor."""
    import subprocess
    from . import media
    mp4, _ = sample()
    thumb = mp4.with_name("style-sample-thumb.mp4")
    src_mtime = mp4.stat().st_mtime_ns
    if thumb.is_file() and thumb.stat().st_size > 2000 and thumb.stat().st_mtime_ns >= src_mtime:
        return thumb
    with _sample_lock:
        if thumb.is_file() and thumb.stat().st_size > 2000 and thumb.stat().st_mtime_ns >= mp4.stat().st_mtime_ns:
            return thumb
        tmp = mp4.with_name("style-sample-thumb.tmp.mp4")
        try:
            subprocess.run(
                ["ffmpeg", "-y", "-v", "error", "-i", str(mp4),
                 "-vf", "scale='min(320,iw)':-2", "-r", "24", "-an",
                 "-c:v", "libx264", "-preset", "ultrafast", "-crf", "28",
                 "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(tmp)],
                capture_output=True, timeout=60, creationflags=media.NO_WINDOW, check=True,
            )
            if tmp.is_file() and tmp.stat().st_size > 2000:
                tmp.replace(thumb)
                return thumb
        except Exception:  # noqa: BLE001
            pass
        finally:
            tmp.unlink(missing_ok=True)
    return mp4



def sample_cam():
    """Where the streamer's cam is in the preview video (so previews show the real cam in a style's cam box), or None."""
    from . import facecam
    d = config.user_dir(ctx.uid())
    f, mp4 = d / "style-sample-cam.json", d / "style-sample.mp4"
    if f.is_file():
        try:
            return json.loads(f.read_text(encoding="utf-8")).get("cam")
        except Exception:  # noqa: BLE001
            pass
    if not mp4.is_file():
        return None
    src = (d / "style-sample.txt").read_text(encoding="utf-8") if (d / "style-sample.txt").is_file() else ""
    try:      # looked for in the full video it was cut from: the preview itself is too small to read well
        cam = facecam.find([src if src != "colours" and Path(src).is_file() else mp4], 12)
    except Exception:  # noqa: BLE001
        cam = None
    f.write_text(json.dumps({"cam": cam}), encoding="utf-8")
    return cam


def label(tid) -> str:
    t = get(tid)
    return t["name"] if t else ""