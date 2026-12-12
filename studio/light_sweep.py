"""Crimson Light Sweep (AE Deep Glow + CC Light Sweep + optional Chromatic Aberration)
schema, sanitization, dual-line splitting, timing curves, safe font resolution, and
high-fidelity RGBA After Effects overlay renderer.

Pure stdlib at import time so template validation, unit tests, and the JS twin in
web/index.html share 100% deterministic math and preview-to-export parity. When Pillow
(and optionally NumPy) are available at render time, renders authentic multi-pass Gaussian
Deep Glow, clipped angled specular Light Sweep with sweep-to-white halo shift, directional
3D bevel, and optional RGB-split Chromatic Aberration composited cleanly over FFmpeg video.
"""
import math
import os
import re
import subprocess
from pathlib import Path

REF_W = 1080
REF_H = 1920
CAP_MAX_W_LS = 860.0

DEFAULT_L1_FONT = "Cinzel Bold"
DEFAULT_L2_FONT = "Libre Baskerville"

# Editorial serif + flared display fonts supported by Light Sweep (in addition to all bundled PeakCut fonts)
LS_EXTRA_FONTS = (
    "Cinzel Bold",
    "Libre Baskerville",
    "Playfair Display",
    "Georgia Bold",
    "Georgia",
    "Times New Roman",
)

# All known font names (Light Sweep editorial fonts + bundled PeakCut fonts)
KNOWN_FONTS = LS_EXTRA_FONTS + (
    "Poppins ExtraBold",
    "Poppins Black",
    "Anton",
    "Archivo Black",
    "Bebas Neue",
    "Bangers",
    "Luckiest Guy",
    "Lilita One",
    "Titan One",
    "Permanent Marker",
    "Righteous",
)

BUNDLED_FONT_FILES = {
    "Poppins ExtraBold": "Poppins-ExtraBold.ttf",
    "Poppins Black": "Poppins-Black.ttf",
    "Anton": "Anton-Regular.ttf",
    "Archivo Black": "ArchivoBlack-Regular.ttf",
    "Bebas Neue": "BebasNeue-Regular.ttf",
    "Bangers": "Bangers-Regular.ttf",
    "Luckiest Guy": "LuckiestGuy-Regular.ttf",
    "Lilita One": "LilitaOne-Regular.ttf",
    "Titan One": "TitanOne-Regular.ttf",
    "Permanent Marker": "PermanentMarker-Regular.ttf",
    "Righteous": "Righteous-Regular.ttf",
}

# Cross-platform system font candidate lists for editorial serifs (checked safely after studio/fonts/)
_SERIF_CANDIDATES = {
    "Cinzel Bold": (
        "Cinzel-Bold.ttf",
        "CinzelBold.ttf",
        r"C:\Windows\Fonts\georgiab.ttf",
        r"C:\Windows\Fonts\cambriab.ttf",
        r"C:\Windows\Fonts\timesbd.ttf",
        r"C:\Windows\Fonts\palab.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSerif-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSerif-Bold.ttf",
        "/System/Library/Fonts/Supplemental/Georgia Bold.ttf",
        "/System/Library/Fonts/Supplemental/Times New Roman Bold.ttf",
    ),
    "Libre Baskerville": (
        "LibreBaskerville-Regular.ttf",
        r"C:\Windows\Fonts\georgia.ttf",
        r"C:\Windows\Fonts\times.ttf",
        r"C:\Windows\Fonts\pala.ttf",
        r"C:\Windows\Fonts\cambria.ttc",
        "/usr/share/fonts/truetype/dejavu/DejaVuSerif.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSerif-Regular.ttf",
        "/System/Library/Fonts/Supplemental/Georgia.ttf",
        "/System/Library/Fonts/Supplemental/Times New Roman.ttf",
    ),
    "Playfair Display": (
        "PlayfairDisplay-Regular.ttf",
        "PlayfairDisplay-Bold.ttf",
        r"C:\Windows\Fonts\georgia.ttf",
        r"C:\Windows\Fonts\pala.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSerif.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSerif-Regular.ttf",
        "/System/Library/Fonts/Supplemental/Georgia.ttf",
    ),
    "Georgia Bold": (
        "Georgia-Bold.ttf",
        r"C:\Windows\Fonts\georgiab.ttf",
        r"C:\Windows\Fonts\timesbd.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSerif-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSerif-Bold.ttf",
        "/System/Library/Fonts/Supplemental/Georgia Bold.ttf",
    ),
    "Georgia": (
        "Georgia.ttf",
        r"C:\Windows\Fonts\georgia.ttf",
        r"C:\Windows\Fonts\times.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSerif.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSerif-Regular.ttf",
        "/System/Library/Fonts/Supplemental/Georgia.ttf",
    ),
    "Times New Roman": (
        "TimesNewRoman.ttf",
        r"C:\Windows\Fonts\times.ttf",
        r"C:\Windows\Fonts\georgia.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSerif-Regular.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSerif.ttf",
        "/System/Library/Fonts/Supplemental/Times New Roman.ttf",
    ),
}

VALID_SPLIT_BALANCES = ("balanced", "top_short", "top_long", "pause")
VALID_L1_CASES = ("upper", "title", "as_spoken")
VALID_L2_CASES = ("lower", "as_spoken", "upper")
VALID_SWEEP_MODES = ("follow_words", "continuous", "single_pass", "static")
VALID_CA_SCOPES = ("glow_edges", "full_text", "sweep_reactive")
VALID_EXIT_MODES = ("simultaneous", "ghost_wave", "hard_cut")
VALID_EASINGS = ("ease_out", "ease_in_out", "linear")

CLAUSE_WORDS = frozenset({
    "and", "but", "or", "so", "because", "that", "than", "when", "while", "if", "then",
    "until", "before", "after", "where", "which", "who", "yet", "though",
    "toh", "aur", "par", "lekin", "kyunki", "jab", "tab", "agar",
})

_LS_ANIM_ALIASES = frozenset({
    "light_sweep", "light-sweep", "lightsweep", "light sweep",
    "crimson_light_sweep", "crimson-light-sweep", "crimsonlightsweep", "crimson light sweep",
})

_FONT_PATH_CACHE: dict = {}


def normalize_anim(anim, cap=None) -> str:
    """Normalize any Light Sweep / Crimson Light Sweep alias to canonical 'light_sweep'."""
    s = str(anim or "").strip()
    low = s.lower()
    if low in _LS_ANIM_ALIASES:
        return "light_sweep"
    if not s and isinstance(cap, dict):
        if isinstance(cap.get("lightSweep"), dict) or isinstance(cap.get("light_sweep"), dict):
            return "light_sweep"
    return s


def _all_bundled() -> dict:
    try:
        from . import templates
        templates.refresh_fonts()
        return {**BUNDLED_FONT_FILES, **templates.FONTS}
    except Exception:
        return BUNDLED_FONT_FILES


def resolve_font_path(name: str, is_line2: bool = False) -> Path:
    """Safely resolve a .ttf/.otf font path across studio/fonts, config.FONTS_DIR, and OS serif fonts; never raises FileNotFoundError."""
    key = (str(name or ""), bool(is_line2))
    cached = _FONT_PATH_CACHE.get(key)
    try:
        from . import templates
        dyn = templates.font_path(str(name or ""))
        if dyn and dyn.is_file():
            _FONT_PATH_CACHE[key] = dyn
            return dyn
    except Exception:
        pass
    if cached and cached.is_file():
        return cached
    fonts_dir = Path(__file__).resolve().parent / "fonts"
    candidates = []
    _bf = _all_bundled()
    if name in _bf:
        candidates.append(fonts_dir / _bf[name])
        try:
            from . import config
            candidates.append(Path(config.FONTS_DIR) / _bf[name])
        except Exception:
            pass
    if name in _SERIF_CANDIDATES:
        for c in _SERIF_CANDIDATES[name]:
            p = Path(c)
            if not p.is_absolute():
                candidates.append(fonts_dir / c)
            else:
                candidates.append(p)
    # Safe fallbacks for serif vs display
    if is_line2:
        for c in _SERIF_CANDIDATES["Libre Baskerville"]:
            p = Path(c)
            candidates.append(p if p.is_absolute() else (fonts_dir / c))
    else:
        for c in _SERIF_CANDIDATES["Cinzel Bold"]:
            p = Path(c)
            candidates.append(p if p.is_absolute() else (fonts_dir / c))
    candidates.append(fonts_dir / "Poppins-ExtraBold.ttf")
    for p in candidates:
        try:
            if p.is_file():
                _FONT_PATH_CACHE[key] = p
                return p
        except OSError:
            continue
    # Last resort: any .ttf/.otf inside studio/fonts
    for p in sorted(fonts_dir.iterdir()):
        if p.is_file() and p.suffix.lower() in (".ttf", ".otf"):
            _FONT_PATH_CACHE[key] = p
            return p
    return fonts_dir / "Poppins-ExtraBold.ttf"


def default_config() -> dict:
    """Return a fresh copy of the exact Crimson Light Sweep defaults (calibrated to 1080x1920)."""
    return {
        # A. Master Placement, Layout & Opacity
        "masterOpacity": 100,
        "maxWords": 7,
        "splitBalance": "balanced",
        "lineGap": 6.0,
        # B. Line 1 (Hero Top Line)
        "l1Font": DEFAULT_L1_FONT,
        "l1Size": 70,
        "l1Opacity": 100,
        "l1Color": "E8141C",
        "l1Case": "upper",
        "l1Spacing": 2.0,
        "l1Bevel": True,
        "l1BevelStrength": 40,
        # C. Line 2 (Editorial Bottom Line)
        "l2Font": DEFAULT_L2_FONT,
        "l2Size": 54,
        "l2Opacity": 100,
        "l2Color": "F2F2F2",
        "l2Case": "lower",
        "l2Spacing": 0.0,
        # D. Light Sweep & Dynamic White Inner Glow (Line 1)
        "sweepEnabled": True,
        "sweepColor": "FFFFFF",
        "sweepIntensity": 115,
        "sweepGlowShift": 85,
        "sweepWidth": 32,
        "sweepAngle": -18,
        "sweepMode": "follow_words",
        "sweepDurationMs": 1100,
        # E. After Effects Deep Glow (Independent Same-Word-Color Outer Bloom)
        "l1GlowIntensity": 100,
        "l1GlowOpacity": 68,
        "l1GlowRadius": 32.0,
        "l1GlowMatchColor": True,
        "l1GlowColor": "FF1620",
        "l2GlowIntensity": 45,
        "l2GlowOpacity": 32,
        "l2GlowRadius": 14.0,
        "l2GlowMatchColor": True,
        "l2GlowColor": "FFFFFF",
        "glowThreshold": 62,
        # F. Chromatic Aberration (Toggleable, OFF by default)
        "caEnabled": False,
        "caOpacity": 55,
        "caDistance": 2.5,
        "caAngle": 0,
        "caScope": "glow_edges",
        # G. Independent Shadow Controls
        "shadowColor": "000000",
        "shadowOpacity": 74,
        "shadowBlur": 18.0,
        "shadowDistance": 3.0,
        "shadowAngle": 90,
        # H. Transition Timing Controls
        "l1AppearMs": 180,
        "l2AppearMs": 140,
        "microBlur": 1.5,
        "exitMode": "simultaneous",
        "exitMs": 90,
        "easing": "ease_out",
    }


def default_cap() -> dict:
    """Full caption look dict for the Crimson Light Sweep preset."""
    return {
        "show": True,
        "anim": "light_sweep",
        "font": "Poppins ExtraBold",
        "color": "E8141C",
        "hi": "FFFFFF",
        "key": "F2F2F2",
        "outline": 0,
        "shadow": False,
        "size": 70,
        "per": 7,
        "upper": True,
        "pop": 100,
        "x": 50.0,
        "y": 61.0,
        "bg": False,
        "bgc": "000000",
        "hue_shift": False,
        "two_tone": False,
        "glow": 68,
        "italic": False,
        "wipe": False,
        "lightSweep": default_config(),
    }


def _hex(v, d: str) -> str:
    s = str(v or "").strip().lstrip("#").upper()
    return s if re.fullmatch(r"[0-9A-F]{6}", s) else d


def _int(v, lo: int, hi: int, d: int) -> int:
    try:
        x = float(v)
        if not math.isfinite(x):
            return d
        return max(lo, min(hi, int(round(x))))
    except (TypeError, ValueError):
        return d


def _flt(v, lo: float, hi: float, d: float, digits: int = 2) -> float:
    try:
        x = float(v)
        if not math.isfinite(x):
            return d
        return round(max(lo, min(hi, x)), digits)
    except (TypeError, ValueError):
        return d


def _enum(v, valid: tuple, d: str) -> str:
    s = str(v or "").strip()
    return s if s in valid else d


def _bool(v, d: bool) -> bool:
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return bool(v)
    if isinstance(v, str):
        low = v.strip().lower()
        if low in ("1", "true", "yes", "on"):
            return True
        if low in ("0", "false", "no", "off"):
            return False
    return d


def _pick(raw: dict, camel: str, snake: str, default=None):
    if camel in raw and raw[camel] is not None:
        return raw[camel]
    if snake in raw and raw[snake] is not None:
        return raw[snake]
    return default


def clean_config(raw) -> dict:
    """Validate and clamp a lightSweep config dict, accepting camelCase or snake_case keys."""
    base = default_config()
    if not isinstance(raw, dict):
        return base
    l1_font = str(_pick(raw, "l1Font", "l1_font", base["l1Font"]) or "").strip()
    l2_font = str(_pick(raw, "l2Font", "l2_font", base["l2Font"]) or "").strip()
    l1_case_raw = _pick(raw, "l1Case", "l1_case", None)
    if l1_case_raw is None:
        l1_up_raw = _pick(raw, "l1Upper", "l1_upper", None)
        l1_case = ("upper" if _bool(l1_up_raw, True) else "as_spoken") if l1_up_raw is not None else base["l1Case"]
    else:
        l1_case = _enum(l1_case_raw, VALID_L1_CASES, base["l1Case"])
    return {
        # A. Master Placement, Layout & Opacity
        "masterOpacity": _int(_pick(raw, "masterOpacity", "master_opacity"), 0, 100, base["masterOpacity"]),
        "maxWords": _int(_pick(raw, "maxWords", "max_words"), 3, 10, base["maxWords"]),
        "splitBalance": _enum(_pick(raw, "splitBalance", "split_balance"), VALID_SPLIT_BALANCES, base["splitBalance"]),
        "lineGap": _flt(_pick(raw, "lineGap", "line_gap"), 0.0, 36.0, base["lineGap"], 1),
        # B. Line 1
        "l1Font": l1_font if (l1_font in KNOWN_FONTS or l1_font in _all_bundled()) else base["l1Font"],
        "l1Size": _int(_pick(raw, "l1Size", "l1_size"), 36, 130, base["l1Size"]),
        "l1Opacity": _int(_pick(raw, "l1Opacity", "l1_opacity"), 0, 100, base["l1Opacity"]),
        "l1Color": _hex(_pick(raw, "l1Color", "l1_color"), base["l1Color"]),
        "l1Case": l1_case,
        "l1Spacing": _flt(_pick(raw, "l1Spacing", "l1_spacing"), -2.0, 20.0, base["l1Spacing"], 1),
        "l1Bevel": _bool(_pick(raw, "l1Bevel", "l1_bevel", base["l1Bevel"]), base["l1Bevel"]),
        "l1BevelStrength": _int(_pick(raw, "l1BevelStrength", "l1_bevel_strength"), 0, 100, base["l1BevelStrength"]),
        # C. Line 2
        "l2Font": l2_font if (l2_font in KNOWN_FONTS or l2_font in _all_bundled()) else base["l2Font"],
        "l2Size": _int(_pick(raw, "l2Size", "l2_size"), 28, 110, base["l2Size"]),
        "l2Opacity": _int(_pick(raw, "l2Opacity", "l2_opacity"), 0, 100, base["l2Opacity"]),
        "l2Color": _hex(_pick(raw, "l2Color", "l2_color"), base["l2Color"]),
        "l2Case": _enum(_pick(raw, "l2Case", "l2_case"), VALID_L2_CASES, base["l2Case"]),
        "l2Spacing": _flt(_pick(raw, "l2Spacing", "l2_spacing"), -2.0, 16.0, base["l2Spacing"], 1),
        # D. Light Sweep
        "sweepEnabled": _bool(_pick(raw, "sweepEnabled", "sweep_enabled", base["sweepEnabled"]), base["sweepEnabled"]),
        "sweepColor": _hex(_pick(raw, "sweepColor", "sweep_color"), base["sweepColor"]),
        "sweepIntensity": _int(_pick(raw, "sweepIntensity", "sweep_intensity"), 0, 180, base["sweepIntensity"]),
        "sweepGlowShift": _int(_pick(raw, "sweepGlowShift", "sweep_glow_shift"), 0, 100, base["sweepGlowShift"]),
        "sweepWidth": _int(_pick(raw, "sweepWidth", "sweep_width"), 15, 65, base["sweepWidth"]),
        "sweepAngle": _int(_pick(raw, "sweepAngle", "sweep_angle"), -45, 45, base["sweepAngle"]),
        "sweepMode": _enum(_pick(raw, "sweepMode", "sweep_mode"), VALID_SWEEP_MODES, base["sweepMode"]),
        "sweepDurationMs": _int(_pick(raw, "sweepDurationMs", "sweep_duration_ms"), 300, 2500, base["sweepDurationMs"]),
        # E. Deep Glow
        "l1GlowIntensity": _int(_pick(raw, "l1GlowIntensity", "l1_glow_intensity"), 0, 200, base["l1GlowIntensity"]),
        "l1GlowOpacity": _int(_pick(raw, "l1GlowOpacity", "l1_glow_opacity"), 0, 100, base["l1GlowOpacity"]),
        "l1GlowRadius": _flt(_pick(raw, "l1GlowRadius", "l1_glow_radius"), 0.0, 65.0, base["l1GlowRadius"], 1),
        "l1GlowMatchColor": _bool(_pick(raw, "l1GlowMatchColor", "l1_glow_match_color", base["l1GlowMatchColor"]), base["l1GlowMatchColor"]),
        "l1GlowColor": _hex(_pick(raw, "l1GlowColor", "l1_glow_color"), base["l1GlowColor"]),
        "l2GlowIntensity": _int(_pick(raw, "l2GlowIntensity", "l2_glow_intensity"), 0, 150, base["l2GlowIntensity"]),
        "l2GlowOpacity": _int(_pick(raw, "l2GlowOpacity", "l2_glow_opacity"), 0, 100, base["l2GlowOpacity"]),
        "l2GlowRadius": _flt(_pick(raw, "l2GlowRadius", "l2_glow_radius"), 0.0, 35.0, base["l2GlowRadius"], 1),
        "l2GlowMatchColor": _bool(_pick(raw, "l2GlowMatchColor", "l2_glow_match_color", base["l2GlowMatchColor"]), base["l2GlowMatchColor"]),
        "l2GlowColor": _hex(_pick(raw, "l2GlowColor", "l2_glow_color"), base["l2GlowColor"]),
        "glowThreshold": _int(_pick(raw, "glowThreshold", "glow_threshold"), 0, 85, base["glowThreshold"]),
        # F. Chromatic Aberration
        "caEnabled": _bool(_pick(raw, "caEnabled", "ca_enabled", base["caEnabled"]), base["caEnabled"]),
        "caOpacity": _int(_pick(raw, "caOpacity", "ca_opacity"), 0, 100, base["caOpacity"]),
        "caDistance": _flt(_pick(raw, "caDistance", "ca_distance"), 0.5, 10.0, base["caDistance"], 1),
        "caAngle": _int(_pick(raw, "caAngle", "ca_angle"), 0, 360, base["caAngle"]),
        "caScope": _enum(_pick(raw, "caScope", "ca_scope"), VALID_CA_SCOPES, base["caScope"]),
        # G. Shadow
        "shadowColor": _hex(_pick(raw, "shadowColor", "shadow_color"), base["shadowColor"]),
        "shadowOpacity": _int(_pick(raw, "shadowOpacity", "shadow_opacity"), 0, 100, base["shadowOpacity"]),
        "shadowBlur": _flt(_pick(raw, "shadowBlur", "shadow_blur"), 0.0, 45.0, base["shadowBlur"], 1),
        "shadowDistance": _flt(_pick(raw, "shadowDistance", "shadow_distance"), 0.0, 30.0, base["shadowDistance"], 1),
        "shadowAngle": _int(_pick(raw, "shadowAngle", "shadow_angle"), 0, 360, base["shadowAngle"]),
        # H. Transitions
        "l1AppearMs": _int(_pick(raw, "l1AppearMs", "l1_appear_ms"), 40, 500, base["l1AppearMs"]),
        "l2AppearMs": _int(_pick(raw, "l2AppearMs", "l2_appear_ms"), 40, 500, base["l2AppearMs"]),
        "microBlur": _flt(_pick(raw, "microBlur", "micro_blur"), 0.0, 5.0, base["microBlur"], 1),
        "exitMode": _enum(_pick(raw, "exitMode", "exit_mode"), VALID_EXIT_MODES, base["exitMode"]),
        "exitMs": _int(_pick(raw, "exitMs", "exit_ms"), 0, 600, base["exitMs"]),
        "easing": _enum(raw.get("easing"), VALID_EASINGS, base["easing"]),
    }


def format_word(word: str, line_idx: int, cfg: dict) -> str:
    """Apply Line 1 or Line 2 case rules and clean trailing light punctuation."""
    t = re.sub(r"[.,;:]+$", "", str(word or "").strip())
    if not t:
        t = str(word or "").strip()
    mode = cfg.get("l1Case", "upper") if line_idx == 0 else cfg.get("l2Case", "lower")
    if mode == "upper":
        return t.upper()
    if mode == "lower":
        return t.lower()
    if mode == "title":
        return (t[0].upper() + t[1:].lower()) if t else t
    return t


def _norm_tok(w: str) -> str:
    return re.sub(r"^[^a-z0-9']+|[^a-z0-9']+$", "", str(w or "").lower())


def split_two_lines(words: list, l1_widths: list, l2_widths: list, sp1: float, sp2: float,
                    max_w: float, balance: str = "balanced") -> list:
    """Deterministically split word indices 0..n-1 into a tight 2-line editorial pair [line1, line2].

    Mirrored identically in web/index.html (`lsSplitTwoLines`) for 100% preview/export parity.
    For 1-word phrases returns `[[0]]`. For 2+ words returns `[line1_indices, line2_indices]`.
    """
    n = len(words)
    if n == 0:
        return []
    if n == 1:
        return [[0]]

    def _w(ws, sp, a, b):
        cnt = b - a
        return 0.0 if cnt <= 0 else sum(ws[a:b]) + sp * (cnt - 1)

    # Precompute natural pause/clause break affinities
    b_scores = [0.0] * n
    for c in range(1, n):
        pw, cw = words[c - 1], words[c]
        s = 0.0
        if isinstance(pw, dict) and isinstance(cw, dict) and "e" in pw and "s" in cw:
            gap = max(0.0, float(cw["s"]) - float(pw["e"]))
            s += min(gap, 1.0) * 600.0
        ptxt = (pw["w"] if isinstance(pw, dict) else str(pw)).strip()
        ctxt = _norm_tok(cw["w"] if isinstance(cw, dict) else str(cw))
        if ptxt.endswith((".", "?", "!")):
            s += 360.0
        elif ptxt.endswith((",", ";", ":", "—", "-")):
            s += 260.0
        if ctxt in CLAUSE_WORDS:
            s += 140.0
        b_scores[c] = s

    best_cost = None
    best_cut = 1
    for c in range(1, n):
        w1 = _w(l1_widths, sp1, 0, c)
        w2 = _w(l2_widths, sp2, c, n)
        over = (max(0.0, w1 - max_w) + max(0.0, w2 - max_w)) * 12.0
        tot = max(1.0, w1 + w2)
        wr = w1 / tot
        cr = c / float(n)
        if balance == "top_short":
            inv = 450.0 if w1 > w2 * 1.04 else 0.0
            cost = over + abs(wr - 0.36) * 1000.0 + abs(cr - 0.36) * 320.0 + inv - b_scores[c] * 0.25
        elif balance == "top_long":
            inv = 450.0 if w2 > w1 * 1.04 else 0.0
            cost = over + abs(wr - 0.64) * 1000.0 + abs(cr - 0.64) * 320.0 + inv - b_scores[c] * 0.25
        elif balance == "pause":
            cost = over + max(w1, w2) + abs(w1 - w2) * 0.35 - b_scores[c]
        else:  # "balanced"
            cost = over + max(w1, w2) + abs(w1 - w2) * 0.55 - b_scores[c] * 0.2
        if best_cost is None or cost < best_cost:
            best_cost, best_cut = cost, c
    return [list(range(0, best_cut)), list(range(best_cut, n))]


def shadow_offset(distance: float, angle_deg: float) -> tuple:
    """Compute (dx, dy) shadow offset in px (0 deg = right, 90 deg = down)."""
    d = max(0.0, float(distance or 0.0))
    if d <= 0.001:
        return (0.0, 0.0)
    rad = math.radians(float(angle_deg or 0.0))
    return (round(d * math.cos(rad), 2), round(d * math.sin(rad), 2))


def ca_offset(distance: float, angle_deg: float) -> tuple:
    """Compute (dx, dy) RGB channel offset in px (0 deg = horizontal split)."""
    d = max(0.0, float(distance or 0.0))
    rad = math.radians(float(angle_deg or 0.0))
    return (round(d * math.cos(rad), 2), round(d * math.sin(rad), 2))


def ease_val(t: float, mode: str = "ease_out") -> float:
    x = max(0.0, min(1.0, float(t)))
    if mode == "linear":
        return x
    if mode == "ease_in_out":
        return 2.0 * x * x if x < 0.5 else 1.0 - ((-2.0 * x + 2.0) ** 2) / 2.0
    # ease_out (default)
    return 1.0 - (1.0 - x) ** 2


def word_timings(word_starts_ms: list, line_indices: list, dur_ms: int, cfg: dict) -> list:
    """Compute clamped appear, thresholded glow, and exit intervals for every word across Line 1 & Line 2.

    Mirrored identically in web/index.html (`lsWordTimings`).
    Returns list of dicts `{a0, a1, ga0, ga1, d0, d1, gd0, gd1, has_exit, line}`.
    """
    n = len(word_starts_ms)
    dur_ms = max(120, int(dur_ms))
    if n == 0:
        return []

    l1_app_cfg = int(cfg.get("l1AppearMs", 180))
    l2_app_cfg = int(cfg.get("l2AppearMs", 140))
    exit_mode = cfg.get("exitMode", "simultaneous")
    exit_cfg = int(cfg.get("exitMs", 90))
    thresh = max(0.0, min(0.85, float(cfg.get("glowThreshold", 62)) / 100.0))
    extinguish_frac = max(0.18, min(1.0, 1.0 - thresh * (0.55 / 0.62)))

    appears = []
    for idx, raw_s in enumerate(word_starts_ms):
        ln = line_indices[idx] if idx < len(line_indices) else 0
        app_cfg = l1_app_cfg if ln == 0 else l2_app_cfg
        a0 = max(0, min(dur_ms - 40, int(round(raw_s))))
        max_app = max(20, (dur_ms - a0) // 2)
        app = max(20, min(app_cfg, max_app))
        a1 = min(dur_ms - 8, a0 + app)
        if a1 <= a0:
            a1 = min(dur_ms, a0 + 10)
        appears.append((a0, a1, ln))

    if exit_mode == "hard_cut" or exit_cfg <= 0:
        out = []
        for a0, a1, ln in appears:
            ga0 = min(a1 - 1, a0 + int(round((a1 - a0) * thresh)))
            ga1 = max(ga0 + 1, a1)
            out.append({
                "a0": a0, "a1": a1, "ga0": ga0, "ga1": ga1,
                "d0": dur_ms, "d1": dur_ms, "gd0": dur_ms, "gd1": dur_ms,
                "has_exit": False, "line": ln,
            })
        return out

    earliest_end = appears[0][1]
    max_exit = max(30, dur_ms - earliest_end)
    sweep_ms = max(30, min(exit_cfg, max_exit))
    sweep_start = max(0, dur_ms - sweep_ms)

    overlap = 0.55
    if n == 1 or exit_mode == "simultaneous":
        word_exit_ms = float(sweep_ms)
    else:
        denom = n - (n - 1) * overlap
        word_exit_ms = max(30.0, min(float(sweep_ms), float(sweep_ms) / max(1.0, denom)))

    out = []
    for idx, (a0, a1, ln) in enumerate(appears):
        rank = 0.0 if (n == 1 or exit_mode == "simultaneous") else (idx / float(n - 1))
        raw_d0 = sweep_start + rank * max(0.0, sweep_ms - word_exit_ms)
        raw_d1 = raw_d0 + word_exit_ms
        d0 = max(a1, int(round(raw_d0)))
        d1 = min(dur_ms, int(round(raw_d1)))
        has_exit = d1 > d0 + 4
        if not has_exit:
            if dur_ms - a1 >= 20:
                d0, d1, has_exit = a1, dur_ms, True
            else:
                d0, d1 = dur_ms, dur_ms
        ga0 = min(a1 - 1, a0 + int(round((a1 - a0) * thresh)))
        ga1 = max(ga0 + 1, a1)
        if has_exit:
            gd0 = d0
            gd1 = min(d1, max(gd0 + 1, d0 + int(round((d1 - d0) * extinguish_frac))))
        else:
            gd0, gd1 = d0, d1
        out.append({
            "a0": a0, "a1": a1, "ga0": ga0, "ga1": ga1,
            "d0": d0, "d1": d1, "gd0": gd0, "gd1": gd1,
            "has_exit": has_exit, "line": ln,
        })
    return out


def eval_word_state(tm: dict, elapsed_ms: float, dur_ms: int, easing: str) -> tuple:
    """Return (core_progress, glow_progress) in [0..1] for one word at elapsed_ms."""
    a0, a1 = tm["a0"], tm["a1"]
    ga0, ga1 = tm["ga0"], tm["ga1"]
    d0, d1 = tm["d0"], tm["d1"]
    gd0, gd1 = tm["gd0"], tm["gd1"]
    has_exit = tm["has_exit"]

    if elapsed_ms < a0:
        core_p = 0.0
    elif elapsed_ms < a1:
        core_p = ease_val((elapsed_ms - a0) / max(1.0, float(a1 - a0)), easing)
    elif not has_exit:
        core_p = 1.0 if elapsed_ms <= dur_ms else 0.0
    elif elapsed_ms < d0:
        core_p = 1.0
    elif elapsed_ms < d1:
        core_p = 1.0 - ease_val((elapsed_ms - d0) / max(1.0, float(d1 - d0)), easing)
    else:
        core_p = 0.0

    if elapsed_ms < ga0:
        glow_p = 0.0
    elif elapsed_ms < ga1:
        glow_p = ease_val((elapsed_ms - ga0) / max(1.0, float(ga1 - ga0)), easing)
    elif not has_exit:
        glow_p = 1.0 if elapsed_ms <= dur_ms else 0.0
    elif elapsed_ms < gd0:
        glow_p = 1.0
    elif elapsed_ms < gd1:
        glow_p = 1.0 - ease_val((elapsed_ms - gd0) / max(1.0, float(gd1 - gd0)), easing)
    else:
        glow_p = 0.0

    return core_p, glow_p


def sweep_center_u(elapsed_ms: float, l1_starts_ms: list, l1_end_ms: float, dur_ms: int, cfg: dict) -> float:
    """Compute normalized horizontal Light Sweep center u in [-0.35 .. 1.35] across Line 1 width.

    Mirrored identically in web/index.html (`lsSweepCenterU`).
    """
    mode = cfg.get("sweepMode", "follow_words")
    sw_dur = max(300.0, float(cfg.get("sweepDurationMs", 1100)))
    if mode == "static":
        return 0.50
    if mode == "continuous":
        p = (elapsed_ms % sw_dur) / sw_dur
        return -0.25 + 1.50 * p
    if mode == "single_pass":
        p = max(0.0, min(1.0, elapsed_ms / sw_dur))
        return -0.25 + 1.50 * ease_val(p, "ease_in_out")
    # "follow_words" (default): tracks active Line 1 speech smoothly from left to right, then glides gently across
    if not l1_starts_ms:
        return 0.50
    t0 = float(l1_starts_ms[0])
    t1 = max(t0 + 250.0, float(l1_end_ms), t0 + sw_dur * 0.72)
    if elapsed_ms <= t0:
        return 0.08
    if elapsed_ms <= t1:
        p = (elapsed_ms - t0) / max(1.0, t1 - t0)
        return 0.08 + 0.84 * ease_val(p, "ease_out")
    # After Line 1 finishes revealing, gentle slow follow-through glide across the hero line
    extra = (elapsed_ms - t1) / max(400.0, sw_dur * 1.35)
    return 0.92 - 0.42 * min(1.0, extra)


def hex_to_rgb(code: str) -> tuple:
    h = _hex(code, "FFFFFF")
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))


def _hex_norm(code: str) -> tuple:
    r, g, b = hex_to_rgb(code)
    return (r / 255.0, g / 255.0, b / 255.0)


# ---------------------------------------------------------------------------
# True After Effects RGBA Overlay Renderer (Pillow + NumPy -> FFmpeg qtrle)
# ---------------------------------------------------------------------------
def has_rgba_renderer() -> bool:
    """True when Pillow + NumPy are installed for full RGBA Deep Glow + Light Sweep export."""
    try:
        import PIL.Image  # noqa: F401
        import PIL.ImageDraw  # noqa: F401
        import PIL.ImageFilter  # noqa: F401
        import PIL.ImageFont  # noqa: F401
        import numpy  # noqa: F401
        return True
    except ImportError:
        return False


def _draw_spaced_text_mask(text: str, font, spacing_px: float, canvas_size: tuple, origin_xy: tuple):
    """Render an antialiased grayscale alpha mask of `text` with exact letter spacing."""
    from PIL import Image, ImageDraw
    im = Image.new("L", canvas_size, 0)
    draw = ImageDraw.Draw(im)
    x, y = float(origin_xy[0]), float(origin_xy[1])
    if abs(spacing_px) < 0.05 or len(text) <= 1:
        draw.text((x, y), text, font=font, fill=255)
        return im
    for ch in text:
        draw.text((x, y), ch, font=font, fill=255)
        x += float(font.getlength(ch)) + spacing_px
    return im


def _measure_spaced_pil(text: str, font, spacing_px: float) -> float:
    if not text:
        return 0.0
    base = float(font.getlength(text))
    if abs(spacing_px) >= 0.05 and len(text) > 1:
        base += spacing_px * (len(text) - 1)
    return max(1.0, base)


def _shift_2d(arr, dx: int, dy: int):
    """Zero-padded 2D numpy shift (no wrap-around)."""
    import numpy as np
    h, w = arr.shape
    out = np.zeros_like(arr)
    src_y0 = max(0, -dy)
    src_y1 = min(h, h - dy)
    dst_y0 = max(0, dy)
    dst_y1 = dst_y0 + (src_y1 - src_y0)
    src_x0 = max(0, -dx)
    src_x1 = min(w, w - dx)
    dst_x0 = max(0, dx)
    dst_x1 = dst_x0 + (src_x1 - src_x0)
    if src_y1 > src_y0 and src_x1 > src_x0:
        out[dst_y0:dst_y1, dst_x0:dst_x1] = arr[src_y0:src_y1, src_x0:src_x1]
    return out


def _blur_mask_np(mask_img, radius: float):
    """Gaussian blur a PIL L-mode mask and return float32 array in [0..1]."""
    import numpy as np
    from PIL import ImageFilter
    r = max(0.0, float(radius))
    im = mask_img.filter(ImageFilter.GaussianBlur(radius=r)) if r > 0.1 else mask_img
    return np.asarray(im, dtype=np.float32) * (1.0 / 255.0)


def _over_premul(dst_rgb, dst_a, src_rgb, src_a):
    """Standard Porter-Duff Source-Over with premultiplied float32 buffers."""
    inv = 1.0 - src_a
    dst_rgb[:] = src_rgb + dst_rgb * inv[..., None]
    dst_a[:] = src_a + dst_a * inv


def _add_glow_premul(dst_rgb, dst_a, col_rgb: tuple, mask_f, strength: float):
    """Screen/additive light accumulation for authentic emissive AE Deep Glow."""
    import numpy as np
    if strength <= 0.002:
        return
    a = np.clip(mask_f * strength, 0.0, 1.0)
    # Emissive glow adds light cleanly without darkening underlying video
    c = np.array(col_rgb, dtype=np.float32)
    add_rgb = a[..., None] * c[None, None, :]
    dst_rgb[:] = np.clip(dst_rgb + add_rgb * (1.0 - dst_rgb * 0.28), 0.0, 1.0)
    dst_a[:] = np.clip(dst_a + a * (1.0 - dst_a), 0.0, 1.0)


def _prepare_phrase_plan(group: list, cap: dict, cfg: dict, out_w: int, out_h: int,
                         anchor_x: float, anchor_y: float):
    """Pre-compute exact pre-locked 2-line coordinates and pre-blurred masks for one caption phrase."""
    import numpy as np
    from PIL import Image, ImageFont

    scale = out_w / float(REF_W)
    max_w = CAP_MAX_W_LS * scale

    f1_path = str(resolve_font_path(cfg["l1Font"], is_line2=False))
    f2_path = str(resolve_font_path(cfg["l2Font"], is_line2=True))

    s1 = max(24, int(round(cfg["l1Size"] * scale)))
    s2 = max(18, int(round(cfg["l2Size"] * scale)))
    sp1 = cfg["l1Spacing"] * scale
    sp2 = cfg["l2Spacing"] * scale

    f1 = ImageFont.truetype(f1_path, s1)
    f2 = ImageFont.truetype(f2_path, s2)

    raw_words = [w["w"] for w in group]
    l1_cand = [format_word(t, 0, cfg) for t in raw_words]
    l2_cand = [format_word(t, 1, cfg) for t in raw_words]

    w1s = [_measure_spaced_pil(t, f1, sp1) for t in l1_cand]
    w2s = [_measure_spaced_pil(t, f2, sp2) for t in l2_cand]
    gap1 = max(4.0, float(f1.getlength(" ")) + sp1 * 0.9)
    gap2 = max(4.0, float(f2.getlength(" ")) + sp2 * 0.9)

    lines = split_two_lines(group, w1s, w2s, gap1, gap2, max_w, cfg["splitBalance"])

    # Shrink proportionally if either line exceeds max_w so captions never clip off-frame
    def _line_w(idxs, ws, gap):
        return sum(ws[i] for i in idxs) + gap * max(0, len(idxs) - 1) if idxs else 0.0

    widest1 = _line_w(lines[0], w1s, gap1) if len(lines) >= 1 else 0.0
    widest2 = _line_w(lines[1], w2s, gap2) if len(lines) >= 2 else 0.0
    widest = max(widest1, widest2)
    if widest > max_w and widest > 0:
        shrink = max_w / widest
        s1 = max(20, int(round(s1 * shrink)))
        s2 = max(16, int(round(s2 * shrink)))
        sp1 *= shrink
        sp2 *= shrink
        f1 = ImageFont.truetype(f1_path, s1)
        f2 = ImageFont.truetype(f2_path, s2)
        w1s = [_measure_spaced_pil(t, f1, sp1) for t in l1_cand]
        w2s = [_measure_spaced_pil(t, f2, sp2) for t in l2_cand]
        gap1 = max(4.0, float(f1.getlength(" ")) + sp1 * 0.9)
        gap2 = max(4.0, float(f2.getlength(" ")) + sp2 * 0.9)
        widest1 = _line_w(lines[0], w1s, gap1) if len(lines) >= 1 else 0.0
        widest2 = _line_w(lines[1], w2s, gap2) if len(lines) >= 2 else 0.0

    # Measure vertical metrics tightly
    asc1, desc1 = f1.getmetrics()
    asc2, desc2 = f2.getmetrics()
    h1 = max(s1 * 0.95, float(asc1 + desc1 * 0.35))
    h2 = max(s2 * 0.95, float(asc2 + desc2 * 0.65))
    v_gap = cfg["lineGap"] * scale
    total_h = h1 + (v_gap + h2 if len(lines) >= 2 else 0.0)

    # Tight padded bounding box around (anchor_x, anchor_y) for fast compositing
    max_r = max(
        cfg["l1GlowRadius"] * 1.45,
        cfg["l2GlowRadius"] * 1.45,
        cfg["shadowBlur"] * 1.5 + cfg["shadowDistance"],
        cfg["caDistance"] * 2.5 if cfg["caEnabled"] else 0.0,
        24.0,
    ) * scale
    pad = int(math.ceil(max_r + 22.0 * scale))
    block_w = max(widest1, widest2, 60.0)
    rx0 = max(0, int(math.floor(anchor_x - block_w / 2.0 - pad)))
    ry0 = max(0, int(math.floor(anchor_y - total_h / 2.0 - pad)))
    rx1 = min(out_w, int(math.ceil(anchor_x + block_w / 2.0 + pad)))
    ry1 = min(out_h, int(math.ceil(anchor_y + total_h / 2.0 + pad)))
    # Ensure even dimensions >= 4 for FFmpeg video overlay safety
    rw = max(4, (rx1 - rx0 + 1) & ~1)
    rh = max(4, (ry1 - ry0 + 1) & ~1)
    if rx0 + rw > out_w:
        rx0 = max(0, out_w - rw)
    if ry0 + rh > out_h:
        ry0 = max(0, out_h - rh)

    local_ax = anchor_x - rx0
    local_ay = anchor_y - ry0
    top_y = local_ay - total_h / 2.0

    l1_x0 = local_ax - widest1 / 2.0
    l1_x1 = local_ax + widest1 / 2.0
    l1_cy = top_y + h1 * 0.5

    # Pre-rasterize every word's crisp mask, bevel map, 3-pass glow masks, and shadow mask ONCE per phrase
    l1_r = cfg["l1GlowRadius"] * scale
    l2_r = cfg["l2GlowRadius"] * scale
    sh_r = cfg["shadowBlur"] * scale
    sdx, sdy = shadow_offset(cfg["shadowDistance"] * scale, cfg["shadowAngle"])
    sdx_i, sdy_i = int(round(sdx)), int(round(sdy))

    word_items = []
    line_indices = [0] * len(group)

    for li, ln_idxs in enumerate(lines):
        is_l1 = (li == 0)
        font_use = f1 if is_l1 else f2
        sp_use = sp1 if is_l1 else sp2
        ws_use = w1s if is_l1 else w2s
        gap_use = gap1 if is_l1 else gap2
        texts_use = l1_cand if is_l1 else l2_cand
        ln_w = widest1 if is_l1 else widest2
        cursor_x = local_ax - ln_w / 2.0
        y_draw = top_y if is_l1 else (top_y + h1 + v_gap)

        # Glow radii (inverse-square 3-pass stack)
        g_rad = l1_r if is_l1 else l2_r
        r_tight = max(1.5 * scale, g_rad * 0.16) if g_rad > 0.2 else 0.0
        r_mid = max(3.5 * scale, g_rad * 0.56) if g_rad > 0.2 else 0.0
        r_wide = max(7.0 * scale, g_rad * 1.28) if g_rad > 0.2 else 0.0

        for wi in ln_idxs:
            line_indices[wi] = li
            txt = texts_use[wi]
            mask_img = _draw_spaced_text_mask(txt, font_use, sp_use, (rw, rh), (cursor_x, y_draw))
            mask_f = np.asarray(mask_img, dtype=np.float32) * (1.0 / 255.0)
            # Soft micro-blur version for silky entry resolve on Line 1
            mb_r = cfg["microBlur"] * scale if is_l1 else 0.0
            mask_mb = _blur_mask_np(mask_img, mb_r) if mb_r > 0.1 else None
            # Shadow mask (shifted by shadowDistance/Angle)
            sh_raw = _blur_mask_np(mask_img, sh_r) if cfg["shadowOpacity"] > 0 else None
            sh_mask = _shift_2d(sh_raw, sdx_i, sdy_i) if sh_raw is not None and (sdx_i or sdy_i) else sh_raw
            # 3-pass Deep Glow masks
            g_tight = _blur_mask_np(mask_img, r_tight) if r_tight > 0 else None
            g_mid = _blur_mask_np(mask_img, r_mid) if r_mid > 0 else None
            g_wide = _blur_mask_np(mask_img, r_wide) if (r_wide > 0 and is_l1) else None
            # Subtle sculpted 3D bevel on Line 1 (upper-left luminous coral rim + lower-right dark crimson inner rim)
            bev_hi = bev_lo = None
            if is_l1 and cfg["l1Bevel"] and cfg["l1BevelStrength"] > 0:
                bshift = max(1, int(round(1.6 * scale)))
                bev_hi = np.clip(mask_f - _shift_2d(mask_f, bshift, bshift), 0.0, 1.0) * mask_f
                bev_lo = np.clip(mask_f - _shift_2d(mask_f, -bshift, -bshift), 0.0, 1.0) * mask_f

            word_items.append({
                "idx": wi,
                "line": li,
                "mask": mask_f,
                "mask_mb": mask_mb,
                "sh": sh_mask,
                "g_tight": g_tight,
                "g_mid": g_mid,
                "g_wide": g_wide,
                "bev_hi": bev_hi,
                "bev_lo": bev_lo,
            })
            cursor_x += ws_use[wi] + gap_use

    # Precompute angled coordinate grid for Line 1 Light Sweep
    yy, xx = np.mgrid[0:rh, 0:rw].astype(np.float32)
    ang_rad = math.radians(float(cfg["sweepAngle"]))
    tan_a = math.tan(ang_rad)
    # Angled projection along Line 1 horizontal axis
    l1_span = max(16.0, l1_x1 - l1_x0)
    proj_u = ((xx - l1_x0) - (yy - l1_cy) * tan_a) / l1_span

    return {
        "rx": rx0, "ry": ry0, "rw": rw, "rh": rh,
        "scale": scale,
        "lines": lines,
        "line_indices": line_indices,
        "words": word_items,
        "proj_u": proj_u,
    }


def render_phrase_frame_rgba(plan: dict, timings: list, elapsed_ms: float, dur_ms: int,
                             l1_starts_ms: list, l1_end_ms: float, cfg: dict):
    """Composite one RGBA frame (uint8 HxWx4 numpy array) for a Crimson Light Sweep phrase.

    Strictly enforces Section 5 bottom-to-top compositing order:
      1. Soft Black Ambient Shadow (Line 1 & Line 2)
      2. Optional Chromatic Aberration Fringe (Glow & Edges / Sweep-Reactive scope)
      3. Multi-Pass Deep Glow Outer & Mid Bloom (Line 1 crimson + sweep-to-white shift; Line 2 white)
      4. Line 1 Base Crimson Fill + Sculpted Bevel + Clipped Dynamic Light Sweep & White Inner Glow
      5. Line 2 Crisp Off-White Editorial Serif Fill
      6. Optional Full-Text Chromatic Aberration pass (Full Text scope)
    """
    import numpy as np

    rw, rh = plan["rw"], plan["rh"]
    scale = plan["scale"]
    easing = cfg["easing"]
    master_op = cfg["masterOpacity"] / 100.0
    if master_op <= 0.002:
        return np.zeros((rh, rw, 4), dtype=np.uint8)

    l1_op = (cfg["l1Opacity"] / 100.0) * master_op
    l2_op = (cfg["l2Opacity"] / 100.0) * master_op
    sh_op = (cfg["shadowOpacity"] / 100.0) * master_op

    l1_col = _hex_norm(cfg["l1Color"])
    l2_col = _hex_norm(cfg["l2Color"])
    sw_col = _hex_norm(cfg["sweepColor"])

    def _glow_tint(col_rgb: tuple) -> tuple:
        mx = max(col_rgb)
        if mx <= 0.01:
            return col_rgb
        boost = min(1.12, 1.0 / mx)
        return (min(1.0, col_rgb[0] * boost), min(1.0, col_rgb[1] * boost), min(1.0, col_rgb[2] * boost))

    l1_gcol = _glow_tint(l1_col) if cfg["l1GlowMatchColor"] else _hex_norm(cfg["l1GlowColor"])
    l2_gcol = _glow_tint(l2_col) if cfg["l2GlowMatchColor"] else _hex_norm(cfg["l2GlowColor"])
    sh_col = _hex_norm(cfg["shadowColor"])

    # Compute Light Sweep spatial bell curve across Line 1
    sweep_on = bool(cfg["sweepEnabled"]) and cfg["sweepIntensity"] > 0
    if sweep_on:
        u_c = sweep_center_u(elapsed_ms, l1_starts_ms, l1_end_ms, dur_ms, cfg)
        half_w = max(0.08, (cfg["sweepWidth"] / 100.0) * 0.5)
        dist = (plan["proj_u"] - u_c) / half_w
        sweep_field = np.exp(-0.5 * (dist * dist) * 2.4).astype(np.float32)
    else:
        sweep_field = None

    # Accumulate per-line spatial masks weighted by each word's animated progress
    sh_acc = np.zeros((rh, rw), dtype=np.float32)
    l1_core_acc = np.zeros((rh, rw), dtype=np.float32)
    l1_bev_hi = np.zeros((rh, rw), dtype=np.float32)
    l1_bev_lo = np.zeros((rh, rw), dtype=np.float32)
    l1_gt = np.zeros((rh, rw), dtype=np.float32)
    l1_gm = np.zeros((rh, rw), dtype=np.float32)
    l1_gw = np.zeros((rh, rw), dtype=np.float32)

    l2_core_acc = np.zeros((rh, rw), dtype=np.float32)
    l2_gt = np.zeros((rh, rw), dtype=np.float32)
    l2_gm = np.zeros((rh, rw), dtype=np.float32)

    for item in plan["words"]:
        tm = timings[item["idx"]]
        core_p, glow_p = eval_word_state(tm, elapsed_ms, dur_ms, easing)
        if core_p <= 0.002 and glow_p <= 0.002:
            continue
        is_l1 = (item["line"] == 0)
        line_op = l1_op if is_l1 else l2_op
        if line_op <= 0.002:
            continue

        # Subtle micro-blur interpolation on Line 1 entry
        if is_l1 and item["mask_mb"] is not None and core_p < 0.99:
            w_mask = item["mask"] * core_p + item["mask_mb"] * (1.0 - core_p)
        else:
            w_mask = item["mask"]

        eff_core = w_mask * (core_p * line_op)
        if item["sh"] is not None and sh_op > 0.002:
            sh_acc = np.maximum(sh_acc, item["sh"] * (core_p * sh_op * (cfg["l1Opacity"] if is_l1 else cfg["l2Opacity"]) / 100.0))

        if is_l1:
            l1_core_acc = np.maximum(l1_core_acc, eff_core)
            if item["bev_hi"] is not None:
                l1_bev_hi = np.maximum(l1_bev_hi, item["bev_hi"] * (core_p * line_op))
                l1_bev_lo = np.maximum(l1_bev_lo, item["bev_lo"] * (core_p * line_op))
            if glow_p > 0.002:
                gp = glow_p * line_op
                if item["g_tight"] is not None:
                    l1_gt = np.maximum(l1_gt, item["g_tight"] * gp)
                if item["g_mid"] is not None:
                    l1_gm = np.maximum(l1_gm, item["g_mid"] * gp)
                if item["g_wide"] is not None:
                    l1_gw = np.maximum(l1_gw, item["g_wide"] * gp)
        else:
            l2_core_acc = np.maximum(l2_core_acc, eff_core)
            if glow_p > 0.002:
                gp = glow_p * line_op
                if item["g_tight"] is not None:
                    l2_gt = np.maximum(l2_gt, item["g_tight"] * gp)
                if item["g_mid"] is not None:
                    l2_gm = np.maximum(l2_gm, item["g_mid"] * gp)

    dst_rgb = np.zeros((rh, rw, 3), dtype=np.float32)
    dst_a = np.zeros((rh, rw), dtype=np.float32)

    # 1. Unified Soft Black Ambient Shadow (bottom-most)
    if sh_op > 0.002:
        sh_a = np.clip(sh_acc, 0.0, 1.0)
        sh_c = np.array(sh_col, dtype=np.float32)
        _over_premul(dst_rgb, dst_a, sh_a[..., None] * sh_c[None, None, :], sh_a)

    # Helper for optional Chromatic Aberration pass (Red #FF1E3C + Cyan #00E5FF split)
    ca_on = bool(cfg["caEnabled"]) and cfg["caOpacity"] > 0 and cfg["caDistance"] >= 0.4
    cdx, cdy = ca_offset(cfg["caDistance"] * scale, cfg["caAngle"]) if ca_on else (0.0, 0.0)
    cdx_i, cdy_i = int(round(cdx)), int(round(cdy))
    if ca_on and cdx_i == 0 and cdy_i == 0:
        cdx_i = 1
    ca_alpha = (cfg["caOpacity"] / 100.0) * master_op

    def _apply_ca(mask_src, weight: float):
        if weight <= 0.005:
            return
        m_r = _shift_2d(mask_src, -cdx_i, -cdy_i)
        m_c = _shift_2d(mask_src, cdx_i, cdy_i)
        _add_glow_premul(dst_rgb, dst_a, (1.0, 0.118, 0.235), m_r, weight * 0.85)
        _add_glow_premul(dst_rgb, dst_a, (0.0, 0.898, 1.0), m_c, weight * 0.85)

    # 2. Optional Chromatic Aberration Fringe (Glow & Edges / Sweep-Reactive scope)
    if ca_on and cfg["caScope"] in ("glow_edges", "sweep_reactive"):
        edge_base = np.clip(np.maximum(l1_gt, l2_gt) * 0.85 + np.maximum(l1_core_acc, l2_core_acc) * 0.45, 0.0, 1.0)
        if cfg["caScope"] == "sweep_reactive" and sweep_field is not None:
            edge_base = edge_base * (0.15 + 1.15 * sweep_field)
        _apply_ca(edge_base, ca_alpha * 0.85)

    # 3. Multi-Pass Inverse-Square Deep Glow (Line 1 crimson + sweep-to-white shift; Line 2 pure white)
    l1_gstr = (cfg["l1GlowIntensity"] / 100.0) * (cfg["l1GlowOpacity"] / 100.0)
    if l1_gstr > 0.002:
        # Wide atmospheric scatter -> Mid color bloom -> Tight hot inner halo
        _add_glow_premul(dst_rgb, dst_a, l1_gcol, l1_gw, l1_gstr * 0.34)
        _add_glow_premul(dst_rgb, dst_a, l1_gcol, l1_gm, l1_gstr * 0.68)
        _add_glow_premul(dst_rgb, dst_a, l1_gcol, l1_gt, l1_gstr * 0.95)
        # Dynamic Sweep-to-White Glow Shift (shifts tight halo & local bloom to rose-white where sweep passes)
        if sweep_on and cfg["sweepGlowShift"] > 0:
            shift_s = (cfg["sweepGlowShift"] / 100.0) * min(1.5, cfg["sweepIntensity"] / 100.0)
            rose_white = (
                min(1.0, sw_col[0] * 0.96 + l1_gcol[0] * 0.04),
                min(1.0, sw_col[1] * 0.92 + l1_gcol[1] * 0.08),
                min(1.0, sw_col[2] * 0.93 + l1_gcol[2] * 0.07),
            )
            _add_glow_premul(dst_rgb, dst_a, rose_white, l1_gt * sweep_field, l1_gstr * shift_s * 1.15)
            _add_glow_premul(dst_rgb, dst_a, rose_white, l1_gm * sweep_field, l1_gstr * shift_s * 0.55)

    l2_gstr = (cfg["l2GlowIntensity"] / 100.0) * (cfg["l2GlowOpacity"] / 100.0)
    if l2_gstr > 0.002:
        _add_glow_premul(dst_rgb, dst_a, l2_gcol, l2_gm, l2_gstr * 0.55)
        _add_glow_premul(dst_rgb, dst_a, l2_gcol, l2_gt, l2_gstr * 0.82)

    # 4. Line 1 Base Crimson Fill + Subtle Sculpted Bevel + Clipped Dynamic Light Sweep & Localized White Inner Glow
    if l1_op > 0.002:
        l1_a = np.clip(l1_core_acc, 0.0, 1.0)
        base_c = np.array(l1_col, dtype=np.float32)[None, None, :]
        fill_rgb = np.broadcast_to(base_c, (rh, rw, 3)).copy()

        # Subtle directional 3D bevel (pale coral upper-left + deep dark crimson lower-right)
        if cfg["l1Bevel"] and cfg["l1BevelStrength"] > 0:
            bs = (cfg["l1BevelStrength"] / 100.0) * 0.55
            coral = np.array([1.0, 0.72, 0.74], dtype=np.float32)
            dark_rim = np.array([l1_col[0] * 0.32, l1_col[1] * 0.18, l1_col[2] * 0.22], dtype=np.float32)
            hi_w = np.clip(l1_bev_hi * bs, 0.0, 0.75)[..., None]
            lo_w = np.clip(l1_bev_lo * bs, 0.0, 0.75)[..., None]
            fill_rgb = fill_rgb * (1.0 - hi_w) + coral * hi_w
            fill_rgb = fill_rgb * (1.0 - lo_w) + dark_rim * lo_w

        # Strictly clipped Light Sweep inside Line 1 glyphs (#E8141C -> #FFB6BA -> #FFFFFF peak)
        if sweep_on and sweep_field is not None:
            si = cfg["sweepIntensity"] / 100.0
            # Soft mid rose-pink lift + hot white center peak
            mid_lift = np.clip(sweep_field * si * 0.85, 0.0, 1.0)[..., None]
            peak_lift = np.clip((sweep_field ** 2.2) * si * 0.95, 0.0, 1.0)[..., None]
            rose = np.array([1.0, 0.714, 0.729], dtype=np.float32)
            peak = np.array(sw_col, dtype=np.float32)
            fill_rgb = fill_rgb * (1.0 - mid_lift) + rose * mid_lift
            fill_rgb = fill_rgb * (1.0 - peak_lift) + peak * peak_lift

        _over_premul(dst_rgb, dst_a, fill_rgb * l1_a[..., None], l1_a)

    # 5. Line 2 Crisp Off-White Editorial Serif Fill (zero light sweep, zero red bleed)
    if l2_op > 0.002:
        l2_a = np.clip(l2_core_acc, 0.0, 1.0)
        l2_c = np.array(l2_col, dtype=np.float32)[None, None, :]
        _over_premul(dst_rgb, dst_a, l2_a[..., None] * l2_c, l2_a)

    # 6. Optional Full-Text Chromatic Aberration pass (if Full Text scope is selected)
    if ca_on and cfg["caScope"] == "full_text":
        full_m = np.maximum(l1_core_acc, l2_core_acc)
        _apply_ca(full_m, ca_alpha * 0.95)

    # Convert premultiplied float32 -> straight RGBA uint8 for FFmpeg overlay
    out = np.zeros((rh, rw, 4), dtype=np.uint8)
    nz = dst_a > 1e-4
    straight = np.zeros_like(dst_rgb)
    straight[nz] = np.clip(dst_rgb[nz] / dst_a[nz, None], 0.0, 1.0)
    out[..., :3] = np.round(straight * 255.0).astype(np.uint8)
    out[..., 3] = np.round(np.clip(dst_a, 0.0, 1.0) * 255.0).astype(np.uint8)
    return out


def render_overlay_video(words: list, start: float, end: float, cap: dict, out_w: int, out_h: int,
                         cap_y: float, out_path: Path, fps: int = 30, creationflags: int = 0) -> dict | None:
    """Render a compact transparent RGBA overlay video (`qtrle` .mov) tightly cropped to the caption region.

    Returns `{"path": out_path, "x": rx, "y": ry, "w": rw, "h": rh}` or None if no captions to render.
    """
    if not has_rgba_renderer():
        return None
    import numpy as np

    cfg = clean_config(cap.get("lightSweep") or cap.get("light_sweep"))
    dur = max(0.05, float(end) - float(start))
    inside = [dict(w, w=re.sub(r"[\x00-\x1f\x7f{}\\]+", " ", str(w.get("w", ""))).strip())
              for w in words if w.get("s", -1) >= start - 0.05 and w.get("s", 1e9) < end]
    inside = sorted((w for w in inside if w["w"]), key=lambda w: w["s"])
    if not inside:
        return None
    for i, w in enumerate(inside[:-1]):
        w["e"] = max(w["s"], min(w["e"], inside[i + 1]["s"]))

    # Group words into phrases (maxWords per phrase, natural pauses / sentence ends)
    max_words = cfg["maxWords"]
    max_chars = max(46, max_words * 10)
    groups, cur = [], []
    for w in inside:
        if cur and (len(cur) >= max_words or sum(len(x["w"]) for x in cur) + len(w["w"]) > max_chars
                    or w["s"] - cur[-1]["e"] > 0.45 or cur[-1]["w"][-1:] in ".?!"):
            groups.append(cur)
            cur = []
        cur.append(w)
    if cur:
        groups.append(cur)

    raw_x = cap.get("x")
    anchor_x = float(round(out_w * (max(0.0, min(100.0, float(raw_x))) / 100.0))) if raw_x is not None else out_w / 2.0
    anchor_y = float(cap_y)

    # Build phrase schedule and union bounding box
    tail = max(0.18, cfg["exitMs"] / 1000.0 + 0.12)
    scheduled = []
    ux0, uy0, ux1, uy1 = out_w, out_h, 0, 0
    for gi, g in enumerate(groups):
        g_start = max(0.0, g[0]["s"] - start)
        nxt_s = (groups[gi + 1][0]["s"] - start) if gi + 1 < len(groups) else dur
        g_end = min(g[-1]["e"] - start + tail, nxt_s, dur)
        if g_end - g_start < 0.04:
            continue
        plan = _prepare_phrase_plan(g, cap, cfg, out_w, out_h, anchor_x, anchor_y)
        dur_ms = max(120, int(round((g_end - g_start) * 1000)))
        starts_ms = [max(0, int(round((w["s"] - start - g_start) * 1000))) for w in g]
        tms = word_timings(starts_ms, plan["line_indices"], dur_ms, cfg)
        l1_idxs = plan["lines"][0] if plan["lines"] else []
        l1_starts = [starts_ms[i] for i in l1_idxs]
        l1_end_ms = max((tms[i]["a1"] for i in l1_idxs), default=dur_ms * 0.5)
        scheduled.append((g_start, g_end, dur_ms, plan, tms, l1_starts, l1_end_ms))
        ux0 = min(ux0, plan["rx"])
        uy0 = min(uy0, plan["ry"])
        ux1 = max(ux1, plan["rx"] + plan["rw"])
        uy1 = max(uy1, plan["ry"] + plan["rh"])

    if not scheduled:
        return None

    # Even union canvas dimensions
    rw = max(4, (ux1 - ux0 + 1) & ~1)
    rh = max(4, (uy1 - uy0 + 1) & ~1)
    if ux0 + rw > out_w:
        ux0 = max(0, out_w - rw)
    if uy0 + rh > out_h:
        uy0 = max(0, out_h - rh)

    total_frames = max(1, int(math.ceil(dur * fps)))
    blank_bytes = bytes(rw * rh * 4)

    cmd = [
        "ffmpeg", "-y", "-v", "error",
        "-f", "rawvideo", "-pix_fmt", "rgba", "-s", f"{rw}x{rh}", "-r", str(fps), "-i", "pipe:0",
        "-c:v", "qtrle", "-pix_fmt", "argb",
        str(out_path),
    ]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=creationflags)
    try:
        s_idx = 0
        n_sched = len(scheduled)
        for fi in range(total_frames):
            t_sec = fi / float(fps)
            while s_idx < n_sched and t_sec >= scheduled[s_idx][1]:
                s_idx += 1
            if s_idx >= n_sched or t_sec < scheduled[s_idx][0]:
                proc.stdin.write(blank_bytes)
                continue
            g_start, _g_end, dur_ms, plan, tms, l1_starts, l1_end_ms = scheduled[s_idx]
            elapsed_ms = max(0.0, (t_sec - g_start) * 1000.0)
            frame = render_phrase_frame_rgba(plan, tms, elapsed_ms, dur_ms, l1_starts, l1_end_ms, cfg)
            if plan["rw"] == rw and plan["rh"] == rh and plan["rx"] == ux0 and plan["ry"] == uy0:
                proc.stdin.write(frame.tobytes())
            else:
                full = np.zeros((rh, rw, 4), dtype=np.uint8)
                ox, oy = plan["rx"] - ux0, plan["ry"] - uy0
                full[oy:oy + plan["rh"], ox:ox + plan["rw"]] = frame
                proc.stdin.write(full.tobytes())
        proc.stdin.close()
        stderr = proc.stderr.read().decode("utf-8", "replace")
        rc = proc.wait(timeout=180)
        if rc != 0 or not out_path.is_file():
            raise RuntimeError(f"Light Sweep overlay encode failed: {stderr[-400:]}")
    finally:
        if proc.stdin and not proc.stdin.closed:
            proc.stdin.close()
        if proc.poll() is None:
            proc.kill()

    return {"path": out_path, "x": ux0, "y": uy0, "w": rw, "h": rh}
