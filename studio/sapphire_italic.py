"""Sapphire Italic + Soft Word Rise caption renderer and configuration.

High-fidelity, 1:1 parity caption engine for PeakCut:
- Dual font pairing: Coolvetica Regular (body, upright 400) + EB Garamond 08 Italic (highlight, italic 400)
- Optical tuning: 0.8 design px accent weight expansion + 1.11x leading capital scale on shared baselines
- True directional per-glyph 3D relief (upper-left icy-cyan rim + right-side shade)
- Independent Photoshop-style Shadow layers: Inner Shadow (strictly clipped inside glyph mask),
  Drop Shadow, and unioned wide-feathered Charcoal + Midnight-Navy Ambient Dark Backing (zero overlap seams)
- True linear-light multi-band Deep Glow pyramid (4 bands normal, 5 bands highlight)
- Exact Soft Word Rise cubic-Bezier motion + 4 Exit Styles (Cut, Soft Fade, Blur Dissolve, Silk Sink)
- Pre-baked word sprite cache + hold-frame reuse for fast exports.
"""
from __future__ import annotations

import colorsys
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from . import config

# ---- Design-space reference constants (720x1280 grid; 1.5x at 1080x1920) ----
DESIGN_W = 720
DESIGN_H = 1280
CAP_MAX_W_RATIO = 0.82
CAP_MAX_W_DESIGN = DESIGN_W * CAP_MAX_W_RATIO  # 590.4 design px

BODY_DEFAULT_FONT = "Coolvetica Regular"
HIGHLIGHT_DEFAULT_FONT = "EB Garamond 08 Italic"

# Exact motion constants (Soft Word Rise)
MOTION_BEZIER = (0.02, 0.40, 0.05, 1.00)
MOTION_BASE_DUR_MS = 825.0
OPACITY_KEYS_MS = ((0.0, 0.00), (110.0, 0.42), (260.0, 0.84), (440.0, 0.97), (825.0, 1.00))
ACCENT_LIGHT_KEYS_MS = ((0.0, 0.00), (140.0, 0.25), (380.0, 0.78), (640.0, 0.96), (825.0, 1.00))

# Exact linear-light Deep Glow bands (sigma_design_px, unnormalized gain)
GLOW_BANDS_NORMAL = (
    (1.6, 0.080),
    (4.0, 0.155),
    (9.0, 0.160),
    (18.0, 0.025),
)
GLOW_BANDS_HIGHLIGHT = (
    (1.6, 0.266),
    (4.0, 0.390),
    (10.0, 0.191),
    (25.0, 0.081),
    (45.0, 0.050),
)

# Exact directional 3D relief constants
LIGHT_FROM = (-1.0, -0.25)  # upper-left light (+y down)
RELIEF_SOFTNESS_PX = 0.75
REGULAR_RIM_RGB = (255, 255, 255)
REGULAR_RIM_WIDTH_PX = 1.1
REGULAR_RIM_STRENGTH = 0.40
REGULAR_SHADE_RGB = (144, 149, 166)  # #9095A6
REGULAR_SHADE_WIDTH_PX = 1.8
REGULAR_SHADE_STRENGTH = 0.35
REGULAR_GLOW_RGB = (250, 250, 255)   # #FAFAFF

ACCENT_RIM_WIDTH_PX = 2.1
ACCENT_RIM_STRENGTH = 0.90
ACCENT_SHADE_WIDTH_PX = 2.5
ACCENT_SHADE_STRENGTH = 0.80

OPTICAL_WEIGHT_PX = 0.8
CAPITAL_HEIGHT_SCALE = 1.11
ACCENT_TRACKING_OFFSET_PX = -1.1

# Ambient dark backing defaults (unioned wide-feathered studio shadow)
BACKING_EXPAND_X_PX = 30.0
BACKING_EXPAND_Y_PX = 24.0
BACKING_OFFSET_Y_PX = 7.0
BACKING_FEATHER_SIGMA_PX = 30.0
CHARCOAL_BACKING_RGB = (21, 21, 28)  # #15151C

# Exit transition defaults
SOFT_FADE_EXIT_MS = 240
BLUR_DISSOLVE_MAX_SIGMA_PX = 10.0
SILK_SINK_TRAVEL_PX = 24.0
SILK_SINK_MAX_STAGGER_MS = 28.0

VALID_EXIT_STYLES = ("cut", "soft_fade", "blur_dissolve", "silk_sink")
VALID_HIGHLIGHT_MODES = ("auto", "active", "off")

ANIM_ALIASES = frozenset({
    "soft_word_rise", "soft-word-rise", "softwordrise", "soft word rise",
    "sapphire_italic", "sapphire-italic", "sapphireitalic", "sapphire italic", "sapphire",
})

# Smart keyword heuristic lists (mirrors web/index.html 1:1)
_STOP_WORDS = frozenset({
    "i", "a", "an", "the", "would", "could", "should", "and", "to", "in", "of", "on",
    "at", "by", "for", "with", "about", "as", "into", "from", "up", "down", "out",
    "over", "under", "is", "are", "was", "were", "be", "been", "being", "am",
    "we", "you", "it", "he", "she", "they", "me", "him", "her", "us", "them",
    "my", "your", "his", "our", "their", "its", "this", "that", "these", "those",
    "so", "but", "or", "nor", "if", "then", "than", "just", "very", "really",
    "actually", "literally", "basically", "well", "yeah", "yes", "no", "not",
    "do", "does", "did", "have", "has", "had", "will", "can", "may", "might",
    "dont", "don't", "cant", "can't", "wont", "won't", "im", "i'm", "ive", "i've",
    "youre", "you're", "its", "it's", "thats", "that's", "we're", "they're",
    "there", "here", "where", "when", "what", "who", "how", "why", "which",
    "all", "some", "any", "more", "most", "much", "many", "too", "also", "now",
    "still", "even", "only", "back", "get", "got", "go", "going", "went",
    "like", "ok", "okay", "gonna", "wanna", "gotta", "one", "two",
    "hai", "hain", "ho", "tha", "thi", "ye", "yeh", "woh", "wo", "ki", "ka",
    "ke", "ko", "se", "me", "mein", "par", "pe", "toh", "na", "ab", "aur",
    "bhi", "yaar", "bhai", "kya", "hum", "tum", "aap", "jo", "jab", "tab", "bas", "ek",
})
_PUNCH_WORDS = frozenset({
    "instagram", "youtube", "tiktok", "viral", "million", "billion", "thousand",
    "money", "brand", "business", "creator", "audience", "growth", "secret",
    "truth", "power", "future", "world", "history", "legend", "moment", "dream",
    "empire", "freedom", "legacy", "focus", "discipline", "victory", "miracle",
    "never", "always", "everything", "nothing", "impossible", "insane", "crazy",
    "built", "changed", "destroyed", "unstoppable", "champion", "record", "gold",
    "fire", "storm", "silence", "light", "content", "channel", "income", "profit",
    "attention", "strategy", "system", "skill", "wealth", "success", "master",
})


def _clamp_int(v, lo: int, hi: int, default: int) -> int:
    try:
        return max(lo, min(hi, int(round(float(v)))))
    except (TypeError, ValueError):
        return default


def _clamp_float(v, lo: float, hi: float, default: float, ndigits: int = 2) -> float:
    try:
        return round(max(lo, min(hi, float(v))), ndigits)
    except (TypeError, ValueError):
        return default


def _clean_hex(v, default: str) -> str:
    s = str(v or "").strip().lstrip("#").upper()
    if re.fullmatch(r"[0-9A-F]{3}", s):
        s = "".join(ch * 2 for ch in s)
    return s if re.fullmatch(r"[0-9A-F]{6}", s) else default


def _hex_to_rgb(h: str) -> tuple[int, int, int]:
    c = _clean_hex(h, "FFFFFF")
    return (int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16))


def _rgb_to_hex(rgb: tuple[int, int, int]) -> str:
    return f"{max(0, min(255, int(rgb[0]))):02X}{max(0, min(255, int(rgb[1]))):02X}{max(0, min(255, int(rgb[2]))):02X}"


def _hls_to_rgb255(h: float, l: float, s: float) -> tuple[int, int, int]:
    r, g, b = colorsys.hls_to_rgb(h % 1.0, max(0.0, min(1.0, l)), max(0.0, min(1.0, s)))
    return (int(round(r * 255)), int(round(g * 255)), int(round(b * 255)))


def normalize_anim(raw_anim, cap: dict | None = None) -> str:
    s = str(raw_anim or "").strip().lower()
    if s in ANIM_ALIASES:
        return "soft_word_rise"
    if isinstance(cap, dict) and not s:
        if isinstance(cap.get("sapphireItalic"), dict) or isinstance(cap.get("sapphire_italic"), dict):
            return "soft_word_rise"
    return str(raw_anim or "")


def default_config() -> dict:
    """Calibrated default configuration for Sapphire Italic + Soft Word Rise."""
    return {
        # Group 1: Typography & Spacing
        "bodyFont": BODY_DEFAULT_FONT,
        "highlightFont": HIGHLIGHT_DEFAULT_FONT,
        "fontSize": 47,
        "highlightSizeRatio": 129,
        "letterSpacing": -0.7,
        "wordSpacing": 10,
        "lineSpacing": 40,
        "maxLines": 2,
        # Group 2: Colors & Deep Glow
        "normalColor": "FAFAFC",
        "highlightColor": "407CEC",
        "glowMatchHighlightColor": True,
        "customGlowColor": "205BFF",
        "glowIntensity": 100,
        "glowSpread": 100,
        # Group 3: Shadow (A. Inner Shadow, B. Drop Shadow, C. Ambient Dark Backing)
        "innerShadowEnabled": True,
        "innerShadowColor": "152553",
        "innerShadowAutoTint": True,
        "innerShadowOpacity": 35,
        "innerShadowAngle": 0,
        "innerShadowDistance": 2.0,
        "innerShadowChoke": 15,
        "innerShadowBlur": 3.0,
        "specularRim": 100,
        "dropShadowEnabled": False,
        "dropShadowColor": "000000",
        "dropShadowOpacity": 65,
        "dropShadowAngle": 90,
        "dropShadowDistance": 6,
        "dropShadowSpread": 0,
        "dropShadowBlur": 14,
        "backingEnabled": True,
        "backingOpacity": 67,
        "backingSoftness": 100,
        "backingSpread": 100,
        "navyPoolOpacity": 63,
        # Group 4: Animation (Soft Word Rise)
        "riseDistance": 55,
        "motionDurationMs": 825,
        "wordStaggerMs": 142,
        "exitStyle": "cut",
        "exitDurationMs": 240,
        "highlightMode": "auto",
    }


def default_cap() -> dict:
    cfg = default_config()
    return {
        "show": True,
        "anim": "soft_word_rise",
        "font": "Poppins ExtraBold",
        "color": cfg["normalColor"],
        "hi": cfg["highlightColor"],
        "key": cfg["highlightColor"],
        "outline": 0,
        "shadow": False,
        "size": cfg["fontSize"],
        "per": 6,
        "upper": False,
        "pop": 100,
        "bg": False,
        "bgc": "000000",
        "x": 50.0,
        "y": 62.0,
        "hue_shift": False,
        "two_tone": False,
        "glow": 100,
        "italic": False,
        "wipe": False,
        "sapphireItalic": cfg,
    }


def clean_config(raw) -> dict:
    """Validate and clamp Sapphire Italic settings with backward compatibility."""
    d = default_config()
    if not isinstance(raw, dict):
        return d

    def get(camel: str, snake: str, fallback):
        if camel in raw and raw[camel] is not None:
            return raw[camel]
        if snake in raw and raw[snake] is not None:
            return raw[snake]
        return fallback

    def has_any(*keys: str) -> bool:
        return any(k in raw and raw[k] is not None for k in keys)

    body_font = str(get("bodyFont", "body_font", d["bodyFont"]) or "").strip() or d["bodyFont"]
    hi_font = str(get("highlightFont", "highlight_font", d["highlightFont"]) or "").strip() or d["highlightFont"]

    exit_raw = str(get("exitStyle", "exit_style", d["exitStyle"])).strip().lower()
    exit_style = exit_raw if exit_raw in VALID_EXIT_STYLES else d["exitStyle"]

    hi_mode_raw = str(get("highlightMode", "highlight_mode", d["highlightMode"])).strip().lower()
    hi_mode = hi_mode_raw if hi_mode_raw in VALID_HIGHLIGHT_MODES else d["highlightMode"]

    # Backward compatibility: legacy innerRelief -> specularRim
    if has_any("specularRim", "specular_rim"):
        spec_rim = _clamp_int(get("specularRim", "specular_rim", d["specularRim"]), 0, 150, d["specularRim"])
    elif has_any("innerRelief", "inner_relief"):
        spec_rim = _clamp_int(get("innerRelief", "inner_relief", d["specularRim"]), 0, 150, d["specularRim"])
    else:
        spec_rim = d["specularRim"]

    backing_opacity = _clamp_int(get("backingOpacity", "backing_opacity", d["backingOpacity"]), 0, 100, d["backingOpacity"])
    if has_any("backingEnabled", "backing_enabled"):
        backing_enabled = bool(get("backingEnabled", "backing_enabled", d["backingEnabled"]))
    else:
        backing_enabled = backing_opacity > 0

    def get_any(keys: tuple[str, ...], fallback):
        for k in keys:
            if k in raw and raw[k] is not None:
                return raw[k]
        return fallback

    return {
        "bodyFont": body_font,
        "highlightFont": hi_font,
        "fontSize": _clamp_int(get_any(("fontSize", "font_size"), d["fontSize"]), 16, 140, d["fontSize"]),
        "highlightSizeRatio": _clamp_int(get_any(("highlightSizeRatio", "highlight_size_ratio", "highlightRatio", "highlight_ratio"), d["highlightSizeRatio"]), 60, 200, d["highlightSizeRatio"]),
        "letterSpacing": _clamp_float(get_any(("letterSpacing", "letter_spacing"), d["letterSpacing"]), -10.0, 30.0, d["letterSpacing"], 1),
        "wordSpacing": _clamp_int(get_any(("wordSpacing", "word_spacing"), d["wordSpacing"]), -10, 60, d["wordSpacing"]),
        "lineSpacing": _clamp_int(get_any(("lineSpacing", "line_spacing"), d["lineSpacing"]), -10, 120, d["lineSpacing"]),
        "maxLines": _clamp_int(get_any(("maxLines", "max_lines"), d["maxLines"]), 1, 2, d["maxLines"]),
        "normalColor": _clean_hex(get_any(("normalColor", "normal_color", "bodyColor", "body_color"), d["normalColor"]), d["normalColor"]),
        "highlightColor": _clean_hex(get_any(("highlightColor", "highlight_color"), d["highlightColor"]), d["highlightColor"]),
        "glowMatchHighlightColor": bool(get("glowMatchHighlightColor", "glow_match_highlight_color", d["glowMatchHighlightColor"])),
        "customGlowColor": _clean_hex(get("customGlowColor", "custom_glow_color", d["customGlowColor"]), d["customGlowColor"]),
        "glowIntensity": _clamp_int(get("glowIntensity", "glow_intensity", d["glowIntensity"]), 0, 300, d["glowIntensity"]),
        "glowSpread": _clamp_int(get("glowSpread", "glow_spread", d["glowSpread"]), 0, 300, d["glowSpread"]),
        "innerShadowEnabled": bool(get("innerShadowEnabled", "inner_shadow_enabled", d["innerShadowEnabled"])),
        "innerShadowColor": _clean_hex(get("innerShadowColor", "inner_shadow_color", d["innerShadowColor"]), d["innerShadowColor"]),
        "innerShadowAutoTint": bool(get("innerShadowAutoTint", "inner_shadow_auto_tint", d["innerShadowAutoTint"])),
        "innerShadowOpacity": _clamp_int(get("innerShadowOpacity", "inner_shadow_opacity", d["innerShadowOpacity"]), 0, 100, d["innerShadowOpacity"]),
        "innerShadowAngle": _clamp_int(get("innerShadowAngle", "inner_shadow_angle", d["innerShadowAngle"]), -180, 180, d["innerShadowAngle"]),
        "innerShadowDistance": _clamp_float(get("innerShadowDistance", "inner_shadow_distance", d["innerShadowDistance"]), 0.0, 24.0, d["innerShadowDistance"], 1),
        "innerShadowChoke": _clamp_int(get("innerShadowChoke", "inner_shadow_choke", d["innerShadowChoke"]), 0, 100, d["innerShadowChoke"]),
        "innerShadowBlur": _clamp_float(get("innerShadowBlur", "inner_shadow_blur", d["innerShadowBlur"]), 0.0, 24.0, d["innerShadowBlur"], 1),
        "specularRim": spec_rim,
        "dropShadowEnabled": bool(get("dropShadowEnabled", "drop_shadow_enabled", d["dropShadowEnabled"])),
        "dropShadowColor": _clean_hex(get("dropShadowColor", "drop_shadow_color", d["dropShadowColor"]), d["dropShadowColor"]),
        "dropShadowOpacity": _clamp_int(get("dropShadowOpacity", "drop_shadow_opacity", d["dropShadowOpacity"]), 0, 100, d["dropShadowOpacity"]),
        "dropShadowAngle": _clamp_int(get("dropShadowAngle", "drop_shadow_angle", d["dropShadowAngle"]), -180, 180, d["dropShadowAngle"]),
        "dropShadowDistance": _clamp_int(get("dropShadowDistance", "drop_shadow_distance", d["dropShadowDistance"]), 0, 40, d["dropShadowDistance"]),
        "dropShadowSpread": _clamp_int(get("dropShadowSpread", "drop_shadow_spread", d["dropShadowSpread"]), 0, 100, d["dropShadowSpread"]),
        "dropShadowBlur": _clamp_int(get("dropShadowBlur", "drop_shadow_blur", d["dropShadowBlur"]), 0, 50, d["dropShadowBlur"]),
        "backingEnabled": backing_enabled,
        "backingOpacity": backing_opacity,
        "backingSoftness": _clamp_int(get("backingSoftness", "backing_softness", d["backingSoftness"]), 0, 200, d["backingSoftness"]),
        "backingSpread": _clamp_int(get("backingSpread", "backing_spread", d["backingSpread"]), 0, 200, d["backingSpread"]),
        "navyPoolOpacity": _clamp_int(get("navyPoolOpacity", "navy_pool_opacity", d["navyPoolOpacity"]), 0, 100, d["navyPoolOpacity"]),
        "riseDistance": _clamp_int(get_any(("riseDistance", "rise_distance", "risePx", "rise_px"), d["riseDistance"]), 0, 220, d["riseDistance"]),
        "motionDurationMs": _clamp_int(get_any(("motionDurationMs", "motion_duration_ms", "durationMs", "duration_ms"), d["motionDurationMs"]), 100, 2000, d["motionDurationMs"]),
        "wordStaggerMs": _clamp_int(get_any(("wordStaggerMs", "word_stagger_ms", "staggerMs", "stagger_ms"), d["wordStaggerMs"]), 0, 500, d["wordStaggerMs"]),
        "exitStyle": exit_style,
        "exitDurationMs": _clamp_int(get("exitDurationMs", "exit_duration_ms", d["exitDurationMs"]), 80, 700, d["exitDurationMs"]),
        "highlightMode": hi_mode,
    }


def compute_line_step(base_px: float, line_spacing: float, scale: float) -> float:
    """Shared baseline-to-baseline vertical spacing formula (exact 1:1 with web/index.html).

    At default fontSize=47, lineSpacing=40, scale=1 -> 58.44 design px.
    Allows tight negative lineSpacing down to -10 px and wide expansion up to +120 px.
    """
    return max(base_px * 0.32, base_px * 0.52 + float(line_spacing) * float(scale) * 0.85)


def effective_highlight_colors(cfg: dict) -> dict:
    """Derive harmonious glow, icy specular rim, deep shade, navy pool, and inner shadow colors.

    Preserves exact calibrated reference hexes for the default Sapphire Blue (#407CEC)
    and smoothly adapts in HSL space for any custom highlight color.
    """
    hi_hex = _clean_hex(cfg.get("highlightColor"), "407CEC")
    match = bool(cfg.get("glowMatchHighlightColor", True))
    hr, hg, hb = _hex_to_rgb(hi_hex)

    if hi_hex == "407CEC":
        auto_glow_rgb = (32, 91, 255)       # #205BFF
        rim_rgb = (151, 202, 255)           # #97CAFF
        shade_rgb = (21, 53, 173)           # #1535AD
        pool_rgb = (7, 19, 72)              # #071348
        inner_auto_rgb = (21, 37, 83)       # #152553
    else:
        h, l, s = colorsys.rgb_to_hls(hr / 255.0, hg / 255.0, hb / 255.0)
        auto_glow_rgb = _hls_to_rgb255(h, max(0.46, min(0.60, l * 0.96)), min(1.0, s * 1.24 + 0.14))
        rim_rgb = _hls_to_rgb255(h, min(0.84, max(0.72, l + 0.22)), min(1.0, s * 0.95))
        shade_rgb = _hls_to_rgb255(h, max(0.16, min(0.42, l * 0.62)), min(1.0, s * 1.06))
        pool_rgb = _hls_to_rgb255(h, max(0.08, min(0.18, l * 0.25)), min(1.0, s * 0.92))
        inner_auto_rgb = _hls_to_rgb255(h, max(0.11, min(0.24, l * 0.34)), min(0.90, s * 0.78))

    if match:
        glow_rgb = auto_glow_rgb
        glow_hex = _rgb_to_hex(glow_rgb)
    else:
        glow_hex = _clean_hex(cfg.get("customGlowColor"), _rgb_to_hex(auto_glow_rgb))
        glow_rgb = _hex_to_rgb(glow_hex)

    inner_rgb = inner_auto_rgb if bool(cfg.get("innerShadowAutoTint", True)) else _hex_to_rgb(
        _clean_hex(cfg.get("innerShadowColor"), "152553")
    )

    return {
        "hiHex": hi_hex,
        "hiRgb": (hr, hg, hb),
        "glowHex": glow_hex,
        "glowRgb": glow_rgb,
        "rimRgb": rim_rgb,
        "shadeRgb": shade_rgb,
        "poolRgb": pool_rgb,
        "innerShadowRgb": inner_rgb,
    }


def _norm_tok(word: str) -> str:
    return re.sub(r"^[^a-z0-9']+|[^a-z0-9']+$", "", str(word or "").strip().lower())


def select_smart_keywords(words: list[dict], cfg: dict, strong: set[str] | None = None) -> set[int]:
    """Select 1-2 meaningful focal words per cue for Sapphire Italic highlight mode."""
    mode = str(cfg.get("highlightMode", "auto"))
    if mode != "auto" or not words:
        return set()
    strong = strong or set()
    n = len(words)
    raws = [
        re.sub(r"[.,;:]+$", "", str(w.get("w", "") if isinstance(w, dict) else w).strip())
        for w in words
    ]
    toks = [_norm_tok(r) for r in raws]
    scores: list[tuple[int, int]] = []
    for i, (raw, tok) in enumerate(zip(raws, toks)):
        if not tok or tok in _STOP_WORDS:
            continue
        sc = 0
        if tok in strong:
            sc += 56
        if tok in _PUNCH_WORDS:
            sc += 48
        if i > 0 and raw[:1].isupper() and any(ch.islower() for ch in raw[1:]):
            sc += 44
        if re.search(r"[\d$%]", raw):
            sc += 50
        if len(tok) >= 8:
            sc += 34
        elif len(tok) >= 6:
            sc += 24
        elif len(tok) >= 5:
            sc += 16
        elif len(tok) >= 4:
            sc += 10
        else:
            sc += 4
        if n >= 3 and i >= n // 2:
            sc += 8
        if sc > 0:
            scores.append((sc, i))
    if not scores:
        return set()
    scores.sort(key=lambda t: (-t[0], t[1]))
    chosen = {scores[0][1]}
    if n >= 5 and len(scores) >= 2 and scores[1][0] >= 36 and scores[1][0] >= scores[0][0] * 0.62:
        chosen.add(scores[1][1])
    return chosen


def _cubic_sample(a: float, b: float, t: float) -> float:
    return ((1.0 - 3.0 * b + 3.0 * a) * t + (3.0 * b - 6.0 * a)) * t * t + 3.0 * a * t


def _cubic_slope(a: float, b: float, t: float) -> float:
    return (3.0 * (1.0 - 3.0 * b + 3.0 * a) * t + 2.0 * (3.0 * b - 6.0 * a)) * t + 3.0 * a


def solve_bezier_x(u: float, x1: float = MOTION_BEZIER[0], x2: float = MOTION_BEZIER[2]) -> float:
    """Solve cubic-bezier x(t) = u for parameter t in [0, 1] via Newton-Raphson + bisection."""
    x = max(0.0, min(1.0, float(u)))
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    t = x
    for _ in range(8):
        dx = _cubic_sample(x1, x2, t) - x
        if abs(dx) < 1e-7:
            return t
        d = _cubic_slope(x1, x2, t)
        if abs(d) < 1e-6:
            break
        t = max(0.0, min(1.0, t - dx / d))
    if abs(_cubic_sample(x1, x2, t) - x) > 1e-5:
        lo, hi = 0.0, 1.0
        t = x
        for _ in range(18):
            if _cubic_sample(x1, x2, t) < x:
                lo = t
            else:
                hi = t
            t = 0.5 * (lo + hi)
    return t


def cubic_bezier_y(x: float, bez: tuple[float, float, float, float] = MOTION_BEZIER) -> float:
    """Evaluate exact cubic-bezier(x1, y1, x2, y2) at normalized progress x in [0, 1]."""
    u = max(0.0, min(1.0, float(x)))
    if u <= 0.0:
        return 0.0
    if u >= 1.0:
        return 1.0
    x1, y1, x2, y2 = bez
    t = solve_bezier_x(u, x1, x2)
    return max(0.0, min(1.0, _cubic_sample(y1, y2, t)))


cubic_bezier = cubic_bezier_y


def compute_cue_word_schedule(
    cue_words: list[dict],
    cue_dur_ms: float,
    cfg: dict,
) -> tuple[list[float], list[float]]:
    """Compute exact cue-relative word onset times and per-word motion durations.

    Compresses timing cleanly on short spoken cues (0.7s-1.4s) so every word finishes
    settling BEFORE the cue exit begins (never hanging half-risen at cue end).
    """
    n = len(cue_words)
    if n == 0:
        return ([], [])
    dur_ms = max(120.0, float(cue_dur_ms))
    eff_exit = effective_exit_ms(dur_ms, cfg)
    avail_ms = max(140.0, dur_ms - eff_exit - 40.0)
    stagger = max(0.0, float(cfg.get("wordStaggerMs", 142)))
    base_mot = max(100.0, float(cfg.get("motionDurationMs", MOTION_BASE_DUR_MS)))

    g0_s = float(cue_words[0].get("s", 0.0))
    raw_spoken = [max(0.0, (float(w.get("s", g0_s)) - g0_s) * 1000.0) for w in cue_words]
    has_speech_ts = any(t > 1.0 for t in raw_spoken[1:])

    if stagger <= 0.0:
        starts = [0.0] * n
    else:
        starts = [0.0]
        for i in range(1, n):
            if has_speech_ts:
                # Track real Whisper word timing while keeping gentle stagger separation
                s_i = max(raw_spoken[i], i * stagger * 0.35)
            else:
                s_i = i * stagger
            starts.append(s_i)
        max_span = avail_ms * 0.65
        if starts[-1] > max_span and starts[-1] > 1e-4:
            ratio = max_span / starts[-1]
            starts = [s * ratio for s in starts]

    # Per-word motion duration: exact motionDurationMs on normal cues, cleanly compressed on short cues
    word_durs = [min(base_mot, max(120.0, avail_ms - s_ms)) for s_ms in starts]
    return (starts, word_durs)


def eval_key_curve(age_ms: float, dur_ms: float, keys: tuple[tuple[float, float], ...]) -> float:
    """Evaluate smoothstep keyframe curve scaled proportionally to motionDurationMs."""
    if age_ms <= 0.0:
        return keys[0][1]
    d = max(1.0, float(dur_ms))
    if age_ms >= d:
        return keys[-1][1]
    scaled_t = (age_ms / d) * MOTION_BASE_DUR_MS
    for i in range(1, len(keys)):
        t0, v0 = keys[i - 1]
        t1, v1 = keys[i]
        if scaled_t <= t1:
            f = (scaled_t - t0) / max(1e-5, t1 - t0)
            s = f * f * (3.0 - 2.0 * f)
            return v0 + (v1 - v0) * s
    return keys[-1][1]


def effective_exit_ms(cue_dur_ms: float, cfg: dict) -> float:
    """Clamp exitDurationMs to never exceed 45% of cue duration on very short cues."""
    if str(cfg.get("exitStyle", "cut")) == "cut":
        return 0.0
    req = max(80.0, min(700.0, float(cfg.get("exitDurationMs", SOFT_FADE_EXIT_MS))))
    return min(req, max(20.0, float(cue_dur_ms) * 0.45))


def eval_word_motion(
    age_ms: float,
    dur_ms: float,
    cue_elapsed_ms: float,
    cue_dur_ms: float,
    cfg: dict,
    word_index: int = 0,
    word_count: int = 1,
) -> tuple[float, float, float, float, float, float]:
    """Return (rise_p, opacity, accent_light, sink_px_design, blur_frac, glow_bloom).

    Supports all 4 Exit Styles: cut, soft_fade, blur_dissolve, silk_sink.
    Mirrors web/index.html's sapEvalWordMotion 1:1.
    """
    if age_ms <= 0.0:
        return (0.0, 0.0, 0.0, 0.0, 0.0, 1.0)
    mot_dur = max(100.0, float(dur_ms))
    rise_p = cubic_bezier_y(age_ms / mot_dur)
    opacity = eval_key_curve(age_ms, mot_dur, OPACITY_KEYS_MS)
    accent_light = eval_key_curve(age_ms, mot_dur, ACCENT_LIGHT_KEYS_MS)
    sink_px = 0.0
    blur_frac = 0.0
    glow_bloom = 1.0

    exit_style = str(cfg.get("exitStyle", "cut"))
    if cue_elapsed_ms >= cue_dur_ms:
        return (rise_p, 0.0, 0.0, SILK_SINK_TRAVEL_PX if exit_style == "silk_sink" else 0.0,
                1.0 if exit_style == "blur_dissolve" else 0.0, 1.0)

    eff_exit = effective_exit_ms(cue_dur_ms, cfg)
    if eff_exit > 0.0:
        rem = cue_dur_ms - cue_elapsed_ms
        if exit_style == "soft_fade" and rem < eff_exit:
            p = max(0.0, min(1.0, 1.0 - rem / max(1.0, eff_exit)))
            sm = 1.0 - p * p * (3.0 - 2.0 * p)
            opacity *= sm
            accent_light *= sm
        elif exit_style == "blur_dissolve" and rem < eff_exit:
            p = max(0.0, min(1.0, 1.0 - rem / max(1.0, eff_exit)))
            sm = 1.0 - p * p * (3.0 - 2.0 * p)
            opacity *= sm
            accent_light *= max(0.0, 1.0 - p * 0.85)
            blur_frac = p * p * (2.0 - p)
            glow_bloom = 1.0 + 0.20 * math.sin(math.pi * p)
        elif exit_style == "silk_sink":
            wc = max(1, int(word_count))
            wi = max(0, min(wc - 1, int(word_index)))
            stagger = min(SILK_SINK_MAX_STAGGER_MS, (eff_exit * 0.35) / max(1, wc - 1)) if wc > 1 else 0.0
            w_dur = max(35.0, eff_exit - stagger * max(0, wc - 1))
            w_start = (cue_dur_ms - eff_exit) + wi * stagger
            if cue_elapsed_ms > w_start:
                p = max(0.0, min(1.0, (cue_elapsed_ms - w_start) / w_dur))
                ease_in = p * p * (1.5 - 0.5 * p)
                sink_px = SILK_SINK_TRAVEL_PX * ease_in
                opacity *= (1.0 - p * p * (3.0 - 2.0 * p))
                accent_light *= max(0.0, 1.0 - p * 1.35)

    return (
        rise_p,
        max(0.0, min(1.0, opacity)),
        max(0.0, min(1.0, accent_light)),
        sink_px,
        max(0.0, min(1.0, blur_frac)),
        glow_bloom,
    )


def split_lines_prelocked(widths: list[float], word_gap: float, max_w: float, max_lines: int = 2) -> list[list[int]]:
    """Split cue words into 1 or 2 visually balanced lines with pre-locked final X slots."""
    n = len(widths)
    if n == 0:
        return []
    if n == 1 or max_lines <= 1:
        return [list(range(n))]

    def span(a: int, b: int) -> float:
        cnt = b - a
        if cnt <= 0:
            return 0.0
        return sum(widths[a:b]) + word_gap * (cnt - 1)

    total = span(0, n)
    if (n <= 2 and total <= max_w) or (n <= 3 and total <= max_w * 0.72):
        return [list(range(n))]

    best_cost = float("inf")
    best_cut = max(1, n // 2)
    for cut in range(1, n):
        w1 = span(0, cut)
        w2 = span(cut, n)
        over = (max(0.0, w1 - max_w) + max(0.0, w2 - max_w)) * 40.0
        cost = over + max(w1, w2) + abs(w1 - w2) * 0.45
        if cost < best_cost:
            best_cost = cost
            best_cut = cut
    return [list(range(0, best_cut)), list(range(best_cut, n))]


def _font_search_dirs() -> list[Path]:
    dirs = [Path(__file__).parent / "fonts"]
    if config.FONTS_DIR and config.FONTS_DIR.is_dir():
        dirs.append(config.FONTS_DIR)
    for sys_dir in (
        Path("/usr/share/fonts"),
        Path("/usr/local/share/fonts"),
        Path.home() / ".local/share/fonts",
        Path("C:/Windows/Fonts"),
        Path("/Library/Fonts"),
        Path.home() / "Library/Fonts",
    ):
        if sys_dir.is_dir():
            dirs.append(sys_dir)
    return dirs


def resolve_font_path(name: str, is_highlight: bool = False) -> Path:
    """Resolve Coolvetica-Rg.ttf, eb-garamond.08-italic.ttf, or any discovered PeakCut font."""
    from . import templates
    templates.refresh_fonts()
    raw = str(name or "").strip()
    if raw in templates.FONTS:
        p = templates.font_path(raw)
        if p.is_file():
            return p

    low = raw.lower()
    if is_highlight or "garamond" in low:
        preferred = (
            "eb-garamond.08-italic.ttf", "ebgaramond08-italic.ttf",
            "ebgaramond-italic.ttf", "eb-garamond-italic.ttf",
            "ebgaramond-mediumitalic.ttf", "c059-roman.ttf",
        )
    else:
        preferred = (
            "coolvetica-rg.ttf", "coolvetica rg.ttf", "coolveticarg.ttf",
            "coolvetica.ttf", "poppins-extrabold.ttf",
        )

    for d in _font_search_dirs():
        for fname in preferred:
            direct = d / fname
            if direct.is_file():
                return direct
        if d == Path(__file__).parent / "fonts" or (config.FONTS_DIR and d == config.FONTS_DIR):
            try:
                for p in d.iterdir():
                    if p.is_file() and p.name.lower() in preferred:
                        return p
            except OSError:
                pass
        elif d in (Path("/usr/share/fonts"), Path("/usr/local/share/fonts")):
            for fname in preferred[:4]:
                for hit in d.rglob(fname):
                    if hit.is_file():
                        return hit

    fallback = "C059 Roman" if is_highlight else "Poppins ExtraBold"
    return templates.font_path(fallback)


def has_rgba_renderer() -> bool:
    """True when Pillow + NumPy are available for exact optical RGBA rendering."""
    try:
        import numpy  # noqa: F401
        from PIL import Image, ImageDraw, ImageFilter, ImageFont  # noqa: F401
        return True
    except Exception:
        return False


def linear_to_srgb(x):
    """Exact piecewise IEC 61966-2-1 linear -> sRGB transfer (supports float or numpy array)."""
    if isinstance(x, (int, float)):
        c = 0.0 if x <= 0.0 else (1.0 if x >= 1.0 else float(x))
        if c <= 0.0031308:
            return 12.92 * c
        return 1.055 * (c ** (1.0 / 2.4)) - 0.055
    import numpy as np

    arr = np.clip(x, 0.0, 1.0).astype(np.float32, copy=False)
    return np.where(
        arr <= 0.0031308,
        12.92 * arr,
        1.055 * np.power(np.maximum(arr, 0.0031308), 1.0 / 2.4) - 0.055,
    ).astype(np.float32, copy=False)


def srgb_to_linear(x):
    """Exact piecewise IEC 61966-2-1 sRGB -> linear transfer (supports float or numpy array)."""
    if isinstance(x, (int, float)):
        c = 0.0 if x <= 0.0 else (1.0 if x >= 1.0 else float(x))
        if c <= 0.04045:
            return c / 12.92
        return ((c + 0.055) / 1.055) ** 2.4
    import numpy as np

    arr = np.clip(x, 0.0, 1.0).astype(np.float32, copy=False)
    return np.where(
        arr <= 0.04045,
        arr / 12.92,
        np.power((arr + 0.055) / 1.055, 2.4),
    ).astype(np.float32, copy=False)


def ign_dither_scalar(x: int, y: int) -> float:
    """Interleaved Gradient Noise zero-mean dither offset in [-0.6/255, +0.6/255]."""
    f1 = (0.06711056 * float(x) + 0.00583715 * float(y)) % 1.0
    ign = (52.9829189 * f1) % 1.0
    return (ign - 0.5) * (1.2 / 255.0)


def ign_dither_grid(h: int, w: int):
    """Vectorized Interleaved Gradient Noise grid for banding-free 8-bit quantization."""
    import numpy as np

    ys = np.arange(h, dtype=np.float32)[:, None]
    xs = np.arange(w, dtype=np.float32)[None, :]
    f1 = np.mod(0.06711056 * xs + 0.00583715 * ys, 1.0)
    ign = np.mod(52.9829189 * f1, 1.0)
    return ((ign - 0.5) * (1.2 / 255.0)).astype(np.float32)


def gaussian_kernel_1d(sigma: float) -> list[float]:
    """Build normalized 1D Gaussian kernel with >=3.5*sigma half-width and smooth zero-tapered tail."""
    sig = float(sigma)
    if sig <= 0.15:
        return [1.0]
    rad = max(1, int(math.ceil(sig * 3.5)))
    inv_2s2 = 1.0 / (2.0 * sig * sig)
    edge_val = math.exp(-(rad * rad) * inv_2s2)
    taper_start = rad * 0.90
    weights = []
    total = 0.0
    for i in range(-rad, rad + 1):
        ai = abs(i)
        v = max(0.0, math.exp(-(i * i) * inv_2s2) - edge_val)
        if ai > taper_start and rad > taper_start:
            t = (ai - taper_start) / (rad - taper_start)
            v *= 0.5 * (1.0 + math.cos(math.pi * t))
        weights.append(v)
        total += v
    if total <= 1e-12:
        return [1.0]
    return [w / total for w in weights]


def _gaussian_blur_f32(arr, sigma: float):
    """Fast separable Gaussian blur on a 2D float32 numpy array (3.5*sigma zero-tapered kernel)."""
    import numpy as np

    sig = float(sigma)
    if sig <= 0.15:
        return arr.astype(np.float32, copy=True)

    h, w = arr.shape
    ds = 4 if sig >= 9.0 else (2 if sig >= 3.5 else 1)
    if ds > 1 and h >= ds * 4 and w >= ds * 4:
        from PIL import Image
        sw = max(4, (w + ds - 1) // ds)
        sh = max(4, (h + ds - 1) // ds)
        small = np.asarray(
            Image.fromarray(arr.astype(np.float32), mode="F").resize((sw, sh), Image.BILINEAR),
            dtype=np.float32,
        )
        blurred_small = _gaussian_blur_1d_sep(small, sig / ds)
        return np.asarray(
            Image.fromarray(blurred_small, mode="F").resize((w, h), Image.BILINEAR),
            dtype=np.float32,
        )
    return _gaussian_blur_1d_sep(arr.astype(np.float32, copy=False), sig)


def _gaussian_blur_1d_sep(arr, sigma: float):
    import numpy as np

    sig = float(sigma)
    if sig <= 0.15:
        return arr.astype(np.float32, copy=True)
    k = np.array(gaussian_kernel_1d(sig), dtype=np.float32)
    radius = (len(k) - 1) // 2

    # Horizontal pass with zero padding (avoids edge streaks on sprite bounds)
    h, w = arr.shape
    pad_x = np.pad(arr, ((0, 0), (radius, radius)), mode="constant", constant_values=0.0)
    tmp = np.zeros((h, w), dtype=np.float32)
    for idx, weight in enumerate(k):
        if weight > 0.0:
            tmp += weight * pad_x[:, idx:idx + w]

    # Vertical pass
    pad_y = np.pad(tmp, ((radius, radius), (0, 0)), mode="constant", constant_values=0.0)
    out = np.zeros((h, w), dtype=np.float32)
    for idx, weight in enumerate(k):
        if weight > 0.0:
            out += weight * pad_y[idx:idx + h, :]
    return out


def _sample_bilinear(arr, dx: float, dy: float):
    """Sample 2D float32 array at (x + dx, y + dy) with bilinear interpolation (0 outside bounds)."""
    import numpy as np

    h, w = arr.shape
    # Coordinate grid of sample source positions
    ys = np.arange(h, dtype=np.float32) + float(dy)
    xs = np.arange(w, dtype=np.float32) + float(dx)

    x0 = np.floor(xs).astype(np.int32)
    y0 = np.floor(ys).astype(np.int32)
    fx = (xs - x0).astype(np.float32)[None, :]
    fy = (ys - y0).astype(np.float32)[:, None]

    # Pad by 2 with zeros to sample out-of-bounds cleanly as 0
    padded = np.pad(arr, ((1, 2), (1, 2)), mode="constant", constant_values=0.0)
    x0c = np.clip(x0 + 1, 0, w + 1)
    y0c = np.clip(y0 + 1, 0, h + 1)

    v00 = padded[y0c[:, None], x0c[None, :]]
    v10 = padded[y0c[:, None], x0c[None, :] + 1]
    v01 = padded[y0c[:, None] + 1, x0c[None, :]]
    v11 = padded[y0c[:, None] + 1, x0c[None, :] + 1]
    return (v00 * (1.0 - fx) + v10 * fx) * (1.0 - fy) + (v01 * (1.0 - fx) + v11 * fx) * fy


def _dilate_mask_f32(mask, radius_px: float):
    """Sub-pixel morphological dilation on float32 coverage mask for optical accent weight."""
    import numpy as np

    r = float(radius_px)
    if r <= 0.05:
        return mask
    # Smooth fractional dilation via multi-offset max at 8 compass directions
    out = mask.copy()
    diag = r * 0.70710678
    for dx, dy in (
        (r, 0.0), (-r, 0.0), (0.0, r), (0.0, -r),
        (diag, diag), (-diag, diag), (diag, -diag), (-diag, -diag),
    ):
        shifted = _sample_bilinear(mask, dx, dy)
        np.maximum(out, shifted, out=out)
    return out


def _measure_word_px(text: str, font, cap_font, lsp_px: float, is_highlight: bool) -> float:
    if not text:
        return 1.0
    total = 0.0
    for i, ch in enumerate(text):
        use_f = cap_font if (is_highlight and ch.isupper() and cap_font is not None) else font
        adv = float(use_f.getlength(ch))
        total += adv
        if i + 1 < len(text):
            total += lsp_px
    return max(1.0, total)


def _rasterize_word_mask(text: str, font_path: Path, size_px: float, lsp_px: float,
                         is_highlight: bool, pad_px: int, scale: float):
    """Rasterize 2x supersampled antialiased coverage mask M in [0, 1] + baseline anchor."""
    import numpy as np
    from PIL import Image, ImageDraw, ImageFont

    ss = 2
    sz_hi = max(10, int(round(size_px * ss)))
    font = ImageFont.truetype(str(font_path), sz_hi)
    cap_font = (
        ImageFont.truetype(str(font_path), max(10, int(round(size_px * CAPITAL_HEIGHT_SCALE * ss))))
        if is_highlight else None
    )
    lsp_hi = lsp_px * ss

    adv_total = _measure_word_px(text, font, cap_font, lsp_hi, is_highlight)
    asc, desc = font.getmetrics()
    if cap_font is not None:
        c_asc, c_desc = cap_font.getmetrics()
        asc = max(asc, c_asc)
        desc = max(desc, c_desc)

    # Measure true tight glyph extents relative to exact alphabetic baseline (anchor="ls")
    min_top = -asc
    max_bot = desc
    for ch in text:
        use_f = cap_font if (is_highlight and ch.isupper() and cap_font is not None) else font
        try:
            bb = use_f.getbbox(ch, anchor="ls")
        except TypeError:
            bb = use_f.getbbox(ch)
        if bb:
            min_top = min(min_top, int(bb[1]))
            max_bot = max(max_bot, int(bb[3]))

    top_room_hi = max(asc, -min_top)
    bot_room_hi = max(desc, max_bot)
    line_h_hi = max(sz_hi, top_room_hi + bot_room_hi)
    pad_hi = int(pad_px) * ss
    # Extra right/left room for italic overhang
    extra_x_hi = int(math.ceil(size_px * (0.35 if is_highlight else 0.16))) * ss
    # Lock base_y_hi to an exact even integer so base_y = base_y_hi / 2 is an exact integer row (0.0 px baseline drift)
    base_y_hi = int(math.ceil(pad_hi + top_room_hi + line_h_hi * 0.08))
    base_y_hi += base_y_hi % 2
    w_hi = max(16, int(math.ceil(adv_total + pad_hi * 2 + extra_x_hi * 2)))
    h_hi = max(16, int(math.ceil(base_y_hi + bot_room_hi + pad_hi + line_h_hi * 0.08)))

    # Ensure even dimensions for clean 2x downsample
    w_hi += w_hi % 2
    h_hi += h_hi % 2
    w = w_hi // ss
    h = h_hi // ss

    draw_x_hi = float(pad_hi + extra_x_hi)

    img = Image.new("L", (w_hi, h_hi), 0)
    dr = ImageDraw.Draw(img)
    cx = draw_x_hi
    for i, ch in enumerate(text):
        use_f = cap_font if (is_highlight and ch.isupper() and cap_font is not None) else font
        dr.text((cx, float(base_y_hi)), ch, font=use_f, fill=255, anchor="ls")
        cx += float(use_f.getlength(ch)) + (lsp_hi if i + 1 < len(text) else 0.0)

    # Downsample 2x with Lanczos for crisp antialiased glyph coverage
    img_1x = img.resize((w, h), Image.LANCZOS)
    mask = np.asarray(img_1x, dtype=np.float32) / 255.0

    # Optical accent weight expansion BEFORE shading (0.8 design px on highlight words)
    if is_highlight and OPTICAL_WEIGHT_PX > 0.0:
        mask = _dilate_mask_f32(mask, OPTICAL_WEIGHT_PX * scale * 0.5)

    return mask, draw_x_hi / ss, float(base_y_hi // ss), adv_total / ss, asc / ss, desc / ss


def _bake_word_sprite(
    text: str,
    font_path: Path,
    size_px: float,
    lsp_px: float,
    is_highlight: bool,
    cfg: dict,
    scale: float,
    hi_colors: dict,
) -> dict:
    """Pre-bake exact optical sprites ONCE per unique word + visual config.

    Produces:
    - glow_lin: float32 (H, W, 3) linear-light multi-band Deep Glow energy
    - drop_rgba: float32 (H, W, 4) premultiplied Photoshop Drop Shadow layer (or None)
    - face_rgba: float32 (H, W, 4) premultiplied sculpted 3D relief + Inner Shadow face
    - face_dim_rgba: float32 (H, W, 4) deeper indigo face for accent rise / Silk Sink ramp (highlight words)
    - blur_mips: list of (sigma_frac, float32 (H, W, 4)) pre-baked Blur Dissolve sprites (when exitStyle=='blur_dissolve')
    - mask_q: float32 compact mask for unioned backing silhouette
    """
    import numpy as np

    spread = max(0.0, cfg["glowSpread"] / 100.0)
    g_int = max(0.0, cfg["glowIntensity"] / 100.0)
    bands = GLOW_BANDS_HIGHLIGHT if is_highlight else GLOW_BANDS_NORMAL
    max_glow_sig = (bands[-1][0] * spread * scale) if (g_int > 0.005 and spread > 0.005) else 0.0

    ds_on = bool(cfg["dropShadowEnabled"]) and cfg["dropShadowOpacity"] > 0
    ds_pad = (cfg["dropShadowDistance"] + cfg["dropShadowBlur"] * 2.2) * scale if ds_on else 0.0
    blur_dis_pad = (BLUR_DISSOLVE_MAX_SIGMA_PX * 2.5 * scale) if cfg["exitStyle"] == "blur_dissolve" else 0.0

    # Pad >= 4.0 * maxEffectiveSigma + expandPx so wide halos never clip against sprite borders
    expand_x = BACKING_EXPAND_X_PX * scale * max(0.0, cfg["backingSpread"] / 100.0)
    pad_px = int(math.ceil(max(
        min(max_glow_sig * 4.0 + expand_x, 320.0 * scale),
        ds_pad,
        blur_dis_pad,
        24.0 * scale,
    )))

    mask, pad_x, base_y, text_w, asc, desc = _rasterize_word_mask(
        text, font_path, size_px, lsp_px, is_highlight, pad_px, scale
    )
    h, w = mask.shape

    # ---- 1. True Directional 3D Relief + Independent Photoshop Inner Shadow (strictly clipped to M) ----
    base_rgb = np.array(
        hi_colors["hiRgb"] if is_highlight else _hex_to_rgb(cfg["normalColor"]),
        dtype=np.float32,
    ) / 255.0
    rim_rgb = np.array(hi_colors["rimRgb"] if is_highlight else REGULAR_RIM_RGB, dtype=np.float32) / 255.0
    shade_rgb = np.array(hi_colors["shadeRgb"] if is_highlight else REGULAR_SHADE_RGB, dtype=np.float32) / 255.0

    soft_b = _gaussian_blur_f32(mask, RELIEF_SOFTNESS_PX * scale)
    lx, ly = LIGHT_FROM
    lmag = math.hypot(lx, ly) or 1.0
    lx /= lmag
    ly /= lmag

    rim_w = (ACCENT_RIM_WIDTH_PX if is_highlight else REGULAR_RIM_WIDTH_PX) * scale
    shade_w = (ACCENT_SHADE_WIDTH_PX if is_highlight else REGULAR_SHADE_WIDTH_PX) * scale
    rim_str = (ACCENT_RIM_STRENGTH if is_highlight else REGULAR_RIM_STRENGTH) * (cfg["specularRim"] / 100.0)
    shade_str = ACCENT_SHADE_STRENGTH if is_highlight else REGULAR_SHADE_STRENGTH

    left_edge = np.clip(1.0 - _sample_bilinear(soft_b, lx * rim_w, ly * rim_w), 0.0, 1.0)
    right_edge = np.clip(1.0 - _sample_bilinear(soft_b, -lx * shade_w, -ly * shade_w), 0.0, 1.0)

    # Shaded RGB inside glyph mask M
    rgb = np.broadcast_to(base_rgb, (h, w, 3)).copy()
    if shade_str > 0.001:
        k_sh = np.clip(right_edge * shade_str, 0.0, 1.0)[..., None]
        rgb = rgb * (1.0 - k_sh) + shade_rgb * k_sh

    # Independent Photoshop Inner Shadow (clipped strictly inside M)
    if cfg["innerShadowEnabled"] and cfg["innerShadowOpacity"] > 0:
        inv_m = 1.0 - mask
        ang_rad = math.radians(float(cfg["innerShadowAngle"]))
        dist_px = float(cfg["innerShadowDistance"]) * scale
        in_dx = math.cos(ang_rad) * dist_px
        in_dy = -math.sin(ang_rad) * dist_px
        # Sample inverted mask shifted toward the light source to create inset shadow on that inner edge
        shifted_inv = _sample_bilinear(inv_m, -in_dx, -in_dy)
        blur_px = float(cfg["innerShadowBlur"]) * scale
        if blur_px > 0.15:
            in_sh = _gaussian_blur_f32(shifted_inv, blur_px * 0.55)
        else:
            in_sh = shifted_inv
        choke = float(cfg["innerShadowChoke"]) / 100.0
        if choke > 0.005:
            in_sh = np.clip(in_sh / max(0.08, 1.0 - choke * 0.85), 0.0, 1.0)
        in_op = (float(cfg["innerShadowOpacity"]) / 100.0) * (1.0 if is_highlight else 0.55)
        in_col = np.array(
            hi_colors["innerShadowRgb"] if is_highlight else (36, 40, 54),
            dtype=np.float32,
        ) / 255.0
        k_in = np.clip(in_sh * in_op, 0.0, 1.0)[..., None]
        rgb = rgb * (1.0 - k_in) + in_col * k_in

    # Apply luminous Specular Rim Highlight on top so the icy-cyan upper-left ridge stays vivid
    rgb_dim = None
    if is_highlight:
        # Deeper indigo state for Soft Word Rise entrance / Silk Sink outro dimming
        rgb_dim = rgb * 0.72 + shade_rgb * 0.28
        if rim_str > 0.001:
            k_rim_dim = np.clip(left_edge * rim_str * 0.22, 0.0, 1.0)[..., None]
            rgb_dim = rgb_dim * (1.0 - k_rim_dim) + rim_rgb * k_rim_dim

    if rim_str > 0.001:
        k_rim = np.clip(left_edge * rim_str, 0.0, 1.0)[..., None]
        rgb = rgb * (1.0 - k_rim) + rim_rgb * k_rim

    # Premultiplied RGBA face
    face_rgba = np.empty((h, w, 4), dtype=np.float32)
    face_rgba[..., :3] = np.clip(rgb, 0.0, 1.0) * mask[..., None]
    face_rgba[..., 3] = mask

    face_dim_rgba = None
    if rgb_dim is not None:
        face_dim_rgba = np.empty((h, w, 4), dtype=np.float32)
        face_dim_rgba[..., :3] = np.clip(rgb_dim, 0.0, 1.0) * mask[..., None]
        face_dim_rgba[..., 3] = mask

    # ---- 2. Independent Photoshop Drop Shadow Layer (default OFF) ----
    drop_rgba = None
    if ds_on:
        ds_ang = math.radians(float(cfg["dropShadowAngle"]))
        ds_dist = float(cfg["dropShadowDistance"]) * scale
        ds_dx = math.cos(ds_ang) * ds_dist
        ds_dy = math.sin(ds_ang) * ds_dist
        ds_mask = _sample_bilinear(mask, -ds_dx, -ds_dy)
        ds_spread = float(cfg["dropShadowSpread"]) / 100.0
        if ds_spread > 0.01:
            ds_mask = _dilate_mask_f32(ds_mask, ds_spread * max(1.0, cfg["dropShadowBlur"] * 0.35 * scale))
        ds_blur = float(cfg["dropShadowBlur"]) * scale
        if ds_blur > 0.2:
            ds_mask = _gaussian_blur_f32(ds_mask, ds_blur * 0.5)
        ds_alpha = np.clip(ds_mask * (cfg["dropShadowOpacity"] / 100.0), 0.0, 1.0)
        ds_col = np.array(_hex_to_rgb(cfg["dropShadowColor"]), dtype=np.float32) / 255.0
        drop_rgba = np.empty((h, w, 4), dtype=np.float32)
        drop_rgba[..., :3] = ds_col * ds_alpha[..., None]
        drop_rgba[..., 3] = ds_alpha

    # ---- 3. True Linear-Light Multi-Band Deep Glow Pyramid (stored in linear float32 RGB!) ----
    glow_lin = None
    if g_int > 0.005:
        glow_tint = np.array(
            hi_colors["glowRgb"] if is_highlight else REGULAR_GLOW_RGB,
            dtype=np.float32,
        ) / 255.0
        glow_tint_lin = srgb_to_linear(glow_tint)

        energy = np.zeros((h, w), dtype=np.float32)
        if spread <= 0.005:
            total_gain = sum(g for _, g in bands) * 0.45 * g_int
            energy += mask * total_gain
        else:
            for sig_d, gain in bands:
                sig = sig_d * spread * scale
                b = _gaussian_blur_f32(mask, sig)
                energy += b * (gain * g_int)

        glow_lin = (energy[..., None] * glow_tint_lin[None, None, :]).astype(np.float32, copy=False)

    # ---- 4. Pre-baked Blur Dissolve Mip Sprites (3 compact levels when exitStyle == 'blur_dissolve') ----
    blur_mips = None
    if cfg["exitStyle"] == "blur_dissolve":
        blur_mips = []
        for frac in (0.35, 0.70, 1.00):
            sig = BLUR_DISSOLVE_MAX_SIGMA_PX * frac * scale
            mip = np.empty((h, w, 4), dtype=np.float32)
            for ch_i in range(4):
                mip[..., ch_i] = _gaussian_blur_f32(face_rgba[..., ch_i], sig)
            blur_mips.append((frac, mip))

    return {
        "mask": mask,
        "face_rgba": face_rgba,
        "face_dim_rgba": face_dim_rgba,
        "drop_rgba": drop_rgba,
        "glow_lin": glow_lin,
        "blur_mips": blur_mips,
        "pad_x": pad_x,
        "base_y": base_y,
        "w": w,
        "h": h,
        "text_w": text_w,
        "asc": asc,
        "desc": desc,
    }


def _blit_premul_over(dst, src, x0: int, y0: int, alpha: float = 1.0):
    """Alpha-composite premultiplied float32 RGBA sprite over dst RGBA canvas."""
    import numpy as np

    if src is None or alpha <= 0.002:
        return
    dh, dw = dst.shape[:2]
    sh, sw = src.shape[:2]
    sx0 = max(0, -x0)
    sy0 = max(0, -y0)
    dx0 = max(0, x0)
    dy0 = max(0, y0)
    cw = min(sw - sx0, dw - dx0)
    ch = min(sh - sy0, dh - dy0)
    if cw <= 0 or ch <= 0:
        return

    s_patch = src[sy0:sy0 + ch, sx0:sx0 + cw]
    if alpha < 0.999:
        s_rgb = s_patch[..., :3] * alpha
        s_a = s_patch[..., 3:4] * alpha
    else:
        s_rgb = s_patch[..., :3]
        s_a = s_patch[..., 3:4]

    d_patch = dst[dy0:dy0 + ch, dx0:dx0 + cw]
    inv_a = 1.0 - s_a
    d_patch[..., :3] = s_rgb + d_patch[..., :3] * inv_a
    d_patch[..., 3:4] = s_a + d_patch[..., 3:4] * inv_a


def _accum_glow_linear(dst_lin, glow_lin, x0: int, y0: int, strength: float = 1.0):
    """Accumulate pre-baked linear-light Deep Glow additively into a frame-wide float32 buffer."""
    if glow_lin is None or strength <= 1e-4:
        return
    dh, dw = dst_lin.shape[:2]
    sh, sw = glow_lin.shape[:2]
    sx0 = max(0, -x0)
    sy0 = max(0, -y0)
    dx0 = max(0, x0)
    dy0 = max(0, y0)
    cw = min(sw - sx0, dw - dx0)
    ch = min(sh - sy0, dh - dy0)
    if cw <= 0 or ch <= 0:
        return
    dst_lin[dy0:dy0 + ch, dx0:dx0 + cw] += glow_lin[sy0:sy0 + ch, sx0:sx0 + cw] * float(strength)


def _stamp_union_backing_box(buf, x_c: float, y_c: float, rx: float, ry: float, weight: float, q_scale: float):
    """Stamp a smooth rounded pill silhouette into a 1/4-res union buffer via np.maximum (ZERO overlap seams!)."""
    import numpy as np

    if weight <= 0.002:
        return
    bh, bw = buf.shape
    qx = x_c * q_scale
    qy = y_c * q_scale
    qrx = max(1.5, rx * q_scale)
    qry = max(1.5, ry * q_scale)

    ix0 = max(0, int(math.floor(qx - qrx - 2)))
    ix1 = min(bw, int(math.ceil(qx + qrx + 2)))
    iy0 = max(0, int(math.floor(qy - qry - 2)))
    iy1 = min(bh, int(math.ceil(qy + qry + 2)))
    if ix1 <= ix0 or iy1 <= iy0:
        return

    xs = (np.arange(ix0, ix1, dtype=np.float32) + 0.5 - qx)[None, :]
    ys = (np.arange(iy0, iy1, dtype=np.float32) + 0.5 - qy)[:, None]
    # Rounded pill distance field
    rr = min(qrx, qry) * 0.85
    bx = max(0.0, qrx - rr)
    by = max(0.0, qry - rr)
    dx = np.maximum(np.abs(xs) - bx, 0.0)
    dy = np.maximum(np.abs(ys) - by, 0.0)
    dist = np.sqrt(dx * dx + dy * dy) - rr
    cov = np.clip(0.5 - dist, 0.0, 1.0) * float(weight)
    np.maximum(buf[iy0:iy1, ix0:ix1], cov, out=buf[iy0:iy1, ix0:ix1])


def prepare_cue_plan(
    cue_words: list[dict],
    cue_start_s: float,
    cue_end_s: float,
    cfg: dict,
    out_w: int,
    out_h: int,
    cap_x_pct: float,
    cap_y_px: float,
    strong: set[str] | None = None,
    sprite_cache: dict | None = None,
) -> dict:
    """Measure, line-split, pre-lock X/Y, and pre-bake all sprites ONCE per cue."""
    from PIL import ImageFont

    sap = clean_config(cfg)
    scale = out_w / float(DESIGN_W)
    max_w = CAP_MAX_W_DESIGN * scale

    base_px = max(12.0, sap["fontSize"] * scale)
    hi_px = max(14.0, sap["fontSize"] * (sap["highlightSizeRatio"] / 100.0) * scale)
    body_lsp = sap["letterSpacing"] * scale
    hi_lsp = (sap["letterSpacing"] + ACCENT_TRACKING_OFFSET_PX) * scale
    wgap = sap["wordSpacing"] * scale

    body_path = resolve_font_path(sap["bodyFont"], is_highlight=False)
    hi_path = resolve_font_path(sap["highlightFont"], is_highlight=True)

    f_body = ImageFont.truetype(str(body_path), max(10, int(round(base_px))))
    f_hi = ImageFont.truetype(str(hi_path), max(10, int(round(hi_px))))
    f_hi_cap = ImageFont.truetype(str(hi_path), max(10, int(round(hi_px * CAPITAL_HEIGHT_SCALE))))

    texts = [re.sub(r"[.,;:]+$", "", str(w.get("w", "")).strip()) or str(w.get("w", "")).strip() for w in cue_words]
    hi_mode = sap["highlightMode"]
    kw_set = select_smart_keywords(cue_words, sap, strong) if hi_mode == "auto" else set()
    hi_colors = effective_highlight_colors(sap)

    widths = []
    for i, txt in enumerate(texts):
        use_hi = (i in kw_set) or (hi_mode == "active")
        w_px = _measure_word_px(
            txt,
            f_hi if use_hi else f_body,
            f_hi_cap if use_hi else None,
            hi_lsp if use_hi else body_lsp,
            use_hi,
        )
        widths.append(w_px)

    lines = split_lines_prelocked(widths, wgap, max_w, sap["maxLines"])
    step_y = compute_line_step(base_px, sap["lineSpacing"], scale)
    total_h = base_px + step_y * max(0, len(lines) - 1)
    cx_center = out_w * (float(cap_x_pct) / 100.0)
    top_y = float(cap_y_px) - total_h * 0.5

    dur_ms = max(120.0, (cue_end_s - cue_start_s) * 1000.0)
    starts_ms, word_durs_ms = compute_cue_word_schedule(cue_words, dur_ms, sap)

    cache = sprite_cache if sprite_cache is not None else {}

    def get_sprite(txt: str, is_hi: bool):
        key = (
            txt, is_hi, str(hi_path if is_hi else body_path),
            round(hi_px if is_hi else base_px, 2),
            round(hi_lsp if is_hi else body_lsp, 2),
        )
        sp = cache.get(key)
        if sp is None:
            sp = _bake_word_sprite(
                txt,
                hi_path if is_hi else body_path,
                hi_px if is_hi else base_px,
                hi_lsp if is_hi else body_lsp,
                is_hi,
                sap,
                scale,
                hi_colors,
            )
            cache[key] = sp
        return sp

    items = []
    for li, idxs in enumerate(lines):
        ln_w = sum(widths[i] for i in idxs) + wgap * max(0, len(idxs) - 1)
        x = cx_center - ln_w * 0.5
        # Lock line baseline_y to an exact integer row so regular + italic words share the exact alphabetic baseline
        baseline_y = float(round(top_y + base_px * 0.82 + li * step_y))
        for wi in idxs:
            txt = texts[wi]
            is_kw = wi in kw_set
            sp_norm = get_sprite(txt, False) if (hi_mode == "active" or not is_kw) else None
            sp_hi = get_sprite(txt, True) if (hi_mode == "active" or is_kw) else None
            items.append({
                "idx": wi,
                "text": txt,
                "is_kw": is_kw,
                "start_ms": starts_ms[wi],
                "mot_dur_ms": word_durs_ms[wi],
                "final_x": x,
                "baseline_y": baseline_y,
                "width": widths[wi],
                "sp_norm": sp_norm,
                "sp_hi": sp_hi,
            })
            x += widths[wi] + wgap

    return {
        "sap": sap,
        "scale": scale,
        "hi_colors": hi_colors,
        "cue_start_s": cue_start_s,
        "cue_end_s": cue_end_s,
        "dur_ms": dur_ms,
        "starts_ms": starts_ms,
        "word_durs_ms": word_durs_ms,
        "items": items,
        "word_count": len(cue_words),
    }


def render_cue_frame_rgba(plan: dict, elapsed_ms: float, out_w: int, out_h: int):
    """Render one straight-RGBA frame (uint8 HxWx4) using pre-baked word sprites & unioned studio backing."""
    import numpy as np
    from PIL import Image

    sap = plan["sap"]
    scale = plan["scale"]
    hi_colors = plan["hi_colors"]
    dur_ms = plan["dur_ms"]
    rise_px = sap["riseDistance"] * scale
    default_mot = float(sap["motionDurationMs"])
    hi_mode = sap["highlightMode"]
    starts_ms = plan["starts_ms"]
    word_count = plan["word_count"]

    active_idx = -1
    if hi_mode == "active":
        for i, s_ms in enumerate(starts_ms):
            if elapsed_ms >= s_ms:
                active_idx = i

    visible = []
    for it in plan["items"]:
        age_ms = elapsed_ms - it["start_ms"]
        if age_ms <= 0.0:
            continue
        w_mot = float(it.get("mot_dur_ms", default_mot))
        rise_p, op, acc, sink_px, blur_frac, glow_bloom = eval_word_motion(
            age_ms, w_mot, elapsed_ms, dur_ms, sap, it["idx"], word_count
        )
        if op <= 0.002:
            continue
        is_hi = (it["idx"] == active_idx) if hi_mode == "active" else it["is_kw"]
        sp = (it["sp_hi"] if is_hi else it["sp_norm"]) or it["sp_hi"] or it["sp_norm"]
        y_off = (1.0 - rise_p) * rise_px + sink_px * scale
        dx = int(round(it["final_x"] - sp["pad_x"]))
        dy = int(round(it["baseline_y"] - sp["base_y"] + y_off))
        visible.append((it, sp, dx, dy, y_off, op, acc, is_hi, blur_frac, glow_bloom))

    frame = np.zeros((out_h, out_w, 4), dtype=np.float32)
    if not visible:
        return np.zeros((out_h, out_w, 4), dtype=np.uint8)

    # ---- Pass 1: Unified Seamless Dark Backing (Backmost, max()-unioned, ZERO overlap seams!) ----
    if sap["backingEnabled"] and (sap["backingOpacity"] > 0 or sap["navyPoolOpacity"] > 0):
        q_div = 4
        qw = max(8, (out_w + q_div - 1) // q_div)
        qh = max(8, (out_h + q_div - 1) // q_div)
        q_scale = 1.0 / q_div
        char_union = np.zeros((qh, qw), dtype=np.float32)
        navy_union = np.zeros((qh, qw), dtype=np.float32)
        has_navy = False

        bk_spread = max(0.0, sap["backingSpread"] / 100.0)
        exp_x = BACKING_EXPAND_X_PX * scale * bk_spread
        exp_y = BACKING_EXPAND_Y_PX * scale * bk_spread
        off_y = BACKING_OFFSET_Y_PX * scale

        for it, sp, _dx, _dy, y_off, op, acc, is_hi, _bf, _gb in visible:
            cx_w = it["final_x"] + sp["text_w"] * 0.5
            cy_w = it["baseline_y"] + y_off - sp["asc"] * 0.34 + off_y
            rx = sp["text_w"] * 0.5 + exp_x
            ry = (sp["asc"] + sp["desc"]) * 0.48 + exp_y
            _stamp_union_backing_box(char_union, cx_w, cy_w, rx, ry, op, q_scale)
            if is_hi and sap["navyPoolOpacity"] > 0:
                has_navy = True
                _stamp_union_backing_box(navy_union, cx_w, cy_w, rx * 1.06, ry * 1.08, op * (0.35 + 0.65 * acc), q_scale)

        feather_sig = BACKING_FEATHER_SIGMA_PX * scale * (sap["backingSoftness"] / 100.0) * q_scale
        char_a = np.zeros((out_h, out_w), dtype=np.float32)
        navy_a = np.zeros((out_h, out_w), dtype=np.float32)
        if sap["backingOpacity"] > 0:
            char_blur = _gaussian_blur_1d_sep(char_union, feather_sig) if feather_sig > 0.2 else char_union
            char_full = np.asarray(
                Image.fromarray(char_blur, mode="F").resize((out_w, out_h), Image.BILINEAR),
                dtype=np.float32,
            )
            char_a = np.clip(char_full * (sap["backingOpacity"] / 100.0), 0.0, 1.0)

        if has_navy and sap["navyPoolOpacity"] > 0:
            navy_blur = _gaussian_blur_1d_sep(navy_union, feather_sig * 1.05) if feather_sig > 0.2 else navy_union
            navy_full = np.asarray(
                Image.fromarray(navy_blur, mode="F").resize((out_w, out_h), Image.BILINEAR),
                dtype=np.float32,
            )
            navy_a = np.clip(navy_full * (sap["navyPoolOpacity"] / 100.0), 0.0, 1.0)

        # Single unified studio cloud: max() opacity never double-darkens where navy overlaps charcoal
        out_bk_a = np.maximum(char_a, navy_a)
        navy_mix = np.where(out_bk_a > 1e-6, np.clip(navy_a / np.maximum(out_bk_a, 1e-6), 0.0, 1.0), 0.0)
        char_col = np.array(CHARCOAL_BACKING_RGB, dtype=np.float32) / 255.0
        navy_col = np.array(hi_colors["poolRgb"], dtype=np.float32) / 255.0
        bk_rgb = char_col * (1.0 - navy_mix[..., None]) + navy_col * navy_mix[..., None]
        frame[..., :3] = bk_rgb * out_bk_a[..., None]
        frame[..., 3] = out_bk_a

    # ---- Pass 2: Pure Linear-Light Additive Deep Glow (Middle, accumulated in float32 linear space!) ----
    glow_accum_lin = None
    for _it, sp, dx, dy, _y_off, op, acc, is_hi, _bf, glow_bloom in visible:
        if sp["glow_lin"] is not None:
            g_str = min(1.35, op * (acc if is_hi else (0.40 + 0.60 * acc)) * glow_bloom)
            if g_str > 1e-4:
                if glow_accum_lin is None:
                    glow_accum_lin = np.zeros((out_h, out_w, 3), dtype=np.float32)
                _accum_glow_linear(glow_accum_lin, sp["glow_lin"], dx, dy, g_str)

    if glow_accum_lin is not None:
        # Smooth filmic roll-off in linear space, then exact piecewise IEC 61966-2-1 sRGB transfer
        bloom_lin = 1.0 - np.exp(-glow_accum_lin * 1.15)
        bloom_srgb = linear_to_srgb(bloom_lin)
        # Strictly linear alpha contribution near zero AND preserve premultiplied invariant (a >= max(rgb))
        # so un-premultiplying for FFmpeg straight-alpha overlay NEVER clips luminous glow brightness!
        bloom_a = bloom_srgb.max(axis=-1)
        frame[..., :3] = np.clip(frame[..., :3] + bloom_srgb, 0.0, 1.0)
        frame[..., 3] = np.clip(
            np.maximum(frame[..., 3] + bloom_a * (1.0 - frame[..., 3]), frame[..., :3].max(axis=-1)),
            0.0,
            1.0,
        )

    # ---- Pass 3: Optional Drop Shadow & Crisp Sculpted Letter Faces (Frontmost) ----
    for _it, sp, dx, dy, _y_off, op, _acc, _is_hi, _bf, _gb in visible:
        if sp["drop_rgba"] is not None:
            _blit_premul_over(frame, sp["drop_rgba"], dx, dy, op)

    for _it, sp, dx, dy, _y_off, op, acc, is_hi, blur_frac, _gb in visible:
        if blur_frac > 0.01 and sp["blur_mips"]:
            mips = sp["blur_mips"]
            levels = [(0.0, sp["face_rgba"])] + mips
            lo_f, lo_img = levels[0]
            hi_f, hi_img = levels[-1]
            for li in range(1, len(levels)):
                if blur_frac <= levels[li][0] or li == len(levels) - 1:
                    lo_f, lo_img = levels[li - 1]
                    hi_f, hi_img = levels[li]
                    break
            t = max(0.0, min(1.0, (blur_frac - lo_f) / max(1e-4, hi_f - lo_f)))
            if 1.0 - t > 0.005:
                _blit_premul_over(frame, lo_img, dx, dy, op * (1.0 - t))
            if t > 0.005:
                _blit_premul_over(frame, hi_img, dx, dy, op * t)
        elif is_hi and sp["face_dim_rgba"] is not None and acc < 0.995:
            _blit_premul_over(frame, sp["face_dim_rgba"], dx, dy, op * (1.0 - acc))
            if acc > 0.005:
                _blit_premul_over(frame, sp["face_rgba"], dx, dy, op * acc)
        else:
            _blit_premul_over(frame, sp["face_rgba"], dx, dy, op)

    # Un-premultiply cleanly + apply Interleaved Gradient Noise (IGN) dithering where value > 0.0002
    a = np.clip(frame[..., 3], 0.0, 1.0)
    safe_a = np.where(a > 1e-6, a, 1.0)[..., None]
    rgb_straight = np.where(a[..., None] > 1e-6, np.clip(frame[..., :3] / safe_a, 0.0, 1.0), 0.0)

    dither = ign_dither_grid(out_h, out_w)
    rgb_d = np.where(rgb_straight > 0.0002, np.clip(rgb_straight + dither[..., None], 0.0, 1.0), 0.0)
    a_d = np.where(a > 0.0002, np.clip(a + dither, 0.0, 1.0), 0.0)

    out = np.zeros((out_h, out_w, 4), dtype=np.uint8)
    out[..., :3] = np.clip(np.round(rgb_d * 255.0), 0, 255).astype(np.uint8)
    out[..., 3] = np.clip(np.round(a_d * 255.0), 0, 255).astype(np.uint8)
    return out


def _group_words_for_sapphire(words: list[dict], start: float, end: float, sap: dict) -> list[list[dict]]:
    """Group clip words into balanced 1-2 line cues matching PeakCut's caption pacing."""
    inside = [
        dict(w, w=re.sub(r"[\x00-\x1f\x7f{}\\]+", " ", str(w.get("w", ""))).strip())
        for w in (words or [])
        if float(w.get("s", -1.0)) >= start - 0.05 and float(w.get("s", 1e9)) < end
    ]
    inside = sorted((w for w in inside if w["w"]), key=lambda w: float(w["s"]))
    if not inside:
        return []
    for i in range(len(inside) - 1):
        inside[i]["e"] = max(float(inside[i]["s"]), min(float(inside[i]["e"]), float(inside[i + 1]["s"])))

    max_words = 4 if int(sap.get("maxLines", 2)) <= 1 else 6
    max_chars = 34 if max_words <= 4 else 52
    groups: list[list[dict]] = []
    cur: list[dict] = []
    for w in inside:
        if cur and (
            len(cur) >= max_words
            or sum(len(x["w"]) for x in cur) + len(w["w"]) > max_chars
            or float(w["s"]) - float(cur[-1]["e"]) > 0.45
            or cur[-1]["w"][-1:] in ".?!"
        ):
            groups.append(cur)
            cur = []
        cur.append(w)
    if cur:
        groups.append(cur)
    return groups


def render_overlay_video(
    words: list[dict],
    start: float,
    end: float,
    cap: dict,
    out_w: int,
    out_h: int,
    cap_y: float,
    out_path: Path,
    fps: float = 30.0,
    creationflags: int = 0,
    highlight_words: list[str] | set[str] | None = None,
    ffmpeg_bin: str = "ffmpeg",
) -> dict | None:
    """Render full-fidelity straight-RGBA overlay video (.mov qtrle) tightly banded around cap_y.

    Matches studio/render.py's exact overlay contract (`{"path": Path, "x": int, "y": int, "w": int, "h": int}`).
    """
    if not has_rgba_renderer() or not words:
        return None
    dur = max(0.0, float(end) - float(start))
    if dur <= 0.04:
        return None

    cap = cap if isinstance(cap, dict) else {}
    raw_sap = (
        cap.get("sapphireItalic") if isinstance(cap.get("sapphireItalic"), dict)
        else cap.get("sapphire_italic") if isinstance(cap.get("sapphire_italic"), dict)
        else cap
    )
    sap = clean_config(raw_sap)
    raw_x = cap.get("x")
    cap_x_pct = max(0.0, min(100.0, float(raw_x))) if raw_x is not None else 50.0
    strong = {_norm_tok(w) for w in (highlight_words or []) if _norm_tok(w)}

    groups = _group_words_for_sapphire(words, float(start), float(end), sap)
    if not groups:
        return None

    # Compute a tight horizontal band [ry .. ry + rh] around cap_y with generous headroom for
    # wide backing feather, 5-band Deep Glow, riseDistance, Drop Shadow, and Silk Sink exit.
    scale = out_w / float(DESIGN_W)
    base_px = max(12.0, sap["fontSize"] * scale)
    hi_px = max(14.0, sap["fontSize"] * (sap["highlightSizeRatio"] / 100.0) * scale)
    step_y = compute_line_step(base_px, sap["lineSpacing"], scale)
    max_lines = int(sap["maxLines"])
    text_block_h = max(base_px, hi_px) + step_y * max(0, max_lines - 1)
    glow_sig = GLOW_BANDS_HIGHLIGHT[-1][0] * max(0.0, sap["glowSpread"] / 100.0) * scale if sap["glowIntensity"] > 0 else 0.0
    bk_pad = (
        BACKING_EXPAND_Y_PX * scale * max(0.0, sap["backingSpread"] / 100.0)
        + BACKING_FEATHER_SIGMA_PX * scale * max(0.0, sap["backingSoftness"] / 100.0) * 3.5
        + abs(BACKING_OFFSET_Y_PX) * scale
    ) if sap["backingEnabled"] else 0.0
    ds_pad = (sap["dropShadowDistance"] + sap["dropShadowBlur"] * 2.5) * scale if sap["dropShadowEnabled"] else 0.0
    rise_px = sap["riseDistance"] * scale
    sink_px = SILK_SINK_TRAVEL_PX * scale if sap["exitStyle"] == "silk_sink" else 0.0
    pad_top = math.ceil(max(glow_sig * 3.8, bk_pad, ds_pad, 48.0 * scale) + hi_px * 0.55)
    pad_bot = math.ceil(max(glow_sig * 3.8, bk_pad, ds_pad, 48.0 * scale) + hi_px * 0.45 + rise_px + sink_px)

    ry = max(0, int(math.floor(float(cap_y) - text_block_h * 0.5 - pad_top)) & ~1)
    ry1 = min(int(out_h), int(math.ceil(float(cap_y) + text_block_h * 0.5 + pad_bot)))
    rh = max(16, (ry1 - ry + 1) & ~1)
    if ry + rh > out_h:
        ry = max(0, (out_h - rh) & ~1)
        rh = min(out_h - ry, rh) & ~1
    rw = int(out_w) & ~1
    local_cap_y = float(cap_y) - float(ry)

    fps_val = max(15.0, min(60.0, float(fps or 30.0)))
    total_frames = max(1, int(math.ceil(dur * fps_val)))

    # Pre-plan all cues and share a single sprite cache across the entire clip
    sprite_cache: dict = {}
    plans = []
    tail_pad = 0.08 if sap["exitStyle"] == "cut" else min(0.24, sap["exitDurationMs"] / 1000.0 * 0.5 + 0.08)
    for gi, g in enumerate(groups):
        if not g:
            continue
        gs = max(0.0, float(g[0]["s"]) - float(start))
        nxt_s = max(0.0, float(groups[gi + 1][0]["s"]) - float(start)) if gi + 1 < len(groups) else dur
        ge = min(dur, nxt_s, max(float(g[-1]["e"]) - float(start) + tail_pad, gs + 0.20))
        if ge - gs < 0.04:
            continue
        plans.append(prepare_cue_plan(
            g, gs, ge, sap, rw, rh, cap_x_pct, local_cap_y, strong=strong, sprite_cache=sprite_cache
        ))

    if not plans:
        return None

    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "error",
        "-f", "rawvideo", "-vcodec", "rawvideo", "-pix_fmt", "rgba",
        "-s", f"{rw}x{rh}", "-r", f"{fps_val:.3f}", "-i", "pipe:0",
        "-c:v", "qtrle", "-pix_fmt", "argb",
        str(out_path),
    ]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=creationflags)
    blank_bytes = bytes(rw * rh * 4)

    plan_idx = 0
    cached_hold_key = None
    cached_hold_bytes = None

    try:
        for fi in range(total_frames):
            t_s = fi / fps_val
            while plan_idx < len(plans) and t_s >= plans[plan_idx]["cue_end_s"]:
                plan_idx += 1
                cached_hold_key = None
                cached_hold_bytes = None
            if plan_idx >= len(plans) or t_s < plans[plan_idx]["cue_start_s"]:
                proc.stdin.write(blank_bytes)
                continue

            pl = plans[plan_idx]
            elapsed_ms = max(0.0, (t_s - pl["cue_start_s"]) * 1000.0)
            eff_exit = effective_exit_ms(pl["dur_ms"], sap)
            settled_ms = max(
                (float(it["start_ms"]) + float(it.get("mot_dur_ms", sap["motionDurationMs"])) for it in pl["items"]),
                default=0.0,
            ) + 10.0
            exit_begin_ms = pl["dur_ms"] - eff_exit if eff_exit > 0.0 else pl["dur_ms"]

            # Hold-frame reuse: once every word has settled and before exit starts, reuse exact bytes
            is_settled = (sap["highlightMode"] != "active") and (settled_ms <= elapsed_ms < exit_begin_ms)
            if is_settled and cached_hold_key == plan_idx and cached_hold_bytes is not None:
                proc.stdin.write(cached_hold_bytes)
                continue

            rgba = render_cue_frame_rgba(pl, elapsed_ms, rw, rh)
            raw_bytes = rgba.tobytes()
            if is_settled:
                cached_hold_key = plan_idx
                cached_hold_bytes = raw_bytes
            proc.stdin.write(raw_bytes)
        proc.stdin.close()
        stderr = proc.stderr.read().decode("utf-8", "replace") if proc.stderr else ""
        ret = proc.wait(timeout=180)
        if ret != 0 or not out_path.is_file():
            raise RuntimeError(f"Sapphire Italic overlay encode failed (rc={ret}): {stderr[-400:]}")
    finally:
        if proc.stdin and not proc.stdin.closed:
            proc.stdin.close()
        if proc.poll() is None:
            proc.kill()

    return {"path": out_path, "x": 0, "y": ry, "w": rw, "h": rh}
