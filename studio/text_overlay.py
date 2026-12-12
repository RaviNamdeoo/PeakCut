"""Persistent Full-Video Text Overlay with physically inspired After Effects Deep Glow.

Pure stdlib at import time so template sanitization, unit tests, and the JS twin in
web/index.html share 100% deterministic defaults, clamping, and coordinate math.

At render time, renders ONE single transparent RGBA PNG per clip:
  - Primary engine (Pillow + NumPy float32): genuine 5-to-7 octave downsampled
    inverse-square linear-light Gaussian blur pyramid, smoothstep input threshold,
    anisotropic aspect-ratio glow stretch, glow-pass chromatic aberration, tint,
    blend modes (Screen / Add / Lighten / Normal), ordered/triangular anti-banding
    dither, independent drop shadow, outline/stroke, rounded background box,
    letter spacing, italic slant, rotation, and dynamic zero-clip bounding box.
  - Fallback engine (FFmpeg + Python stdlib, when Pillow/NumPy are absent):
    renders the same persistent overlay features using bundled .ttf fonts via
    FFmpeg drawtext + multi-octave gblur + rgbashift + blend into a single
    transparent RGBA PNG so exports and tests work in minimal environments too.
"""
import math
import re
import subprocess
import zlib
import struct
from pathlib import Path

REF_W = 1080
REF_H = 1920

DEFAULT_FONT = "Poppins ExtraBold"

VALID_BLEND_MODES = ("screen", "add", "lighten", "normal")
VALID_CA_CHANNELS = ("rb", "rg", "gb")
VALID_QUALITIES = ("fast", "balanced", "high")
VALID_VIEWS = ("final", "glow_only", "input")
VALID_CASES = ("as_typed", "upper", "lower")
VALID_ALIGNS = ("left", "center", "right")

QUALITY_OCTAVES = {"fast": 5, "balanced": 6, "high": 7}

_FONT_PATH_CACHE: dict = {}


def default_config() -> dict:
    """Return a fresh copy of the default persistent Text overlay configuration."""
    return {
        # Enable & content
        "show": False,
        "text": "",
        # 1. Deep Glow (AE physically inspired multi-octave linear-light pyramid)
        "glowEnabled": False,
        "glowRadius": 220,
        "glowExposure": 0.35,
        "glowThreshold": 0,
        "glowThresholdSmooth": 25,
        "glowBlendMode": "screen",
        "glowGamma": 2.2,
        "glowAspectRatio": 1.0,
        "glowCaEnabled": False,
        "glowCaChannels": "rb",
        "glowCaAmount": 0.25,
        "glowTintEnabled": False,
        "glowTintColor": "FF8B33",
        "glowTintStrength": 50,
        "glowQuality": "balanced",
        "glowDither": True,
        "glowView": "final",
        "glowSourceOpacity": 100,
        # 2. Drop / Ambient Shadow
        "shadowEnabled": False,
        "shadowColor": "000000",
        "shadowOpacity": 70,
        "shadowBlur": 14,
        "shadowDistance": 3,
        "shadowAngle": 90,
        # 3. Outline / Stroke
        "outlineEnabled": False,
        "outlineColor": "000000",
        "outlineWidth": 3,
        # 4. Background Box
        "boxEnabled": False,
        "boxColor": "000000",
        "boxOpacity": 55,
        "boxPadding": 14,
        "boxRadius": 14,
        # Permanent Typography & Look
        "font": DEFAULT_FONT,
        "size": 44,
        "color": "FFFFFF",
        "opacity": 85,
        "letterSpacing": 1,
        "textCase": "as_typed",
        "align": "center",
        "lineHeight": 1.2,
        "italic": False,
        "rotation": 0,
        # Precise Placement (0..100% with 3-decimal 1-pixel precision; 50% = 540px, 90% = 1728px)
        "x": 50.0,
        "y": 90.0,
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


def _enum(v, valid: tuple, d: str) -> str:
    s = str(v or "").strip().lower()
    return s if s in valid else d


def _pick(raw: dict, camel: str, snake: str, default=None):
    if camel in raw and raw[camel] is not None:
        return raw[camel]
    if snake in raw and raw[snake] is not None:
        return raw[snake]
    return default


def _available_fonts() -> dict:
    try:
        from . import templates
        templates.refresh_fonts()
        return dict(templates.FONTS)
    except Exception:  # noqa: BLE001
        return {DEFAULT_FONT: "Poppins-ExtraBold.ttf"}


def resolve_font_path(name: str) -> Path:
    """Resolve a font name from templates.FONTS to its .ttf/.otf path in studio/fonts or config.FONTS_DIR safely."""
    key = str(name or "").strip()
    try:
        from . import templates
        dyn = templates.font_path(key)
        if dyn and dyn.is_file():
            _FONT_PATH_CACHE[key] = dyn
            return dyn
    except Exception:  # noqa: BLE001
        pass
    if key in _FONT_PATH_CACHE and _FONT_PATH_CACHE[key].is_file():
        return _FONT_PATH_CACHE[key]
    fonts_dir = Path(__file__).resolve().parent / "fonts"
    fonts_map = _available_fonts()
    candidates = []
    if key in fonts_map:
        candidates.append(fonts_dir / fonts_map[key])
        try:
            from . import config
            candidates.append(Path(config.FONTS_DIR) / fonts_map[key])
        except Exception:  # noqa: BLE001
            pass
    candidates.append(fonts_dir / "Poppins-ExtraBold.ttf")
    for p in candidates:
        try:
            if p.is_file():
                _FONT_PATH_CACHE[key] = p
                return p
        except OSError:
            continue
    for p in sorted(fonts_dir.iterdir()):
        if p.is_file() and p.suffix.lower() in (".ttf", ".otf"):
            _FONT_PATH_CACHE[key] = p
            return p
    return fonts_dir / "Poppins-ExtraBold.ttf"


def _clean_text(v) -> str:
    s = str(v or "").replace("\r\n", "\n").replace("\r", "\n")
    s = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]+", "", s)
    return s[:300]


def clean_config(raw) -> dict:
    """Validate and clamp a textOverlay config dict, accepting camelCase or snake_case keys."""
    base = default_config()
    if not isinstance(raw, dict):
        return base
    fonts_map = _available_fonts()
    font_raw = str(_pick(raw, "font", "font_family", base["font"]) or "").strip()
    font_val = font_raw if font_raw in fonts_map else base["font"]

    return {
        "show": _bool(_pick(raw, "show", "enabled", base["show"]), base["show"]),
        "text": _clean_text(_pick(raw, "text", "content", base["text"])),
        # Deep Glow
        "glowEnabled": _bool(_pick(raw, "glowEnabled", "glow_enabled", base["glowEnabled"]), base["glowEnabled"]),
        "glowRadius": _int(_pick(raw, "glowRadius", "glow_radius"), 0, 500, base["glowRadius"]),
        "glowExposure": _flt(_pick(raw, "glowExposure", "glow_exposure"), 0.0, 3.0, base["glowExposure"], 2),
        "glowThreshold": _int(_pick(raw, "glowThreshold", "glow_threshold"), 0, 100, base["glowThreshold"]),
        "glowThresholdSmooth": _int(_pick(raw, "glowThresholdSmooth", "glow_threshold_smooth"), 0, 100, base["glowThresholdSmooth"]),
        "glowBlendMode": _enum(_pick(raw, "glowBlendMode", "glow_blend_mode"), VALID_BLEND_MODES, base["glowBlendMode"]),
        "glowGamma": _flt(_pick(raw, "glowGamma", "glow_gamma"), 1.0, 3.0, base["glowGamma"], 1),
        "glowAspectRatio": _flt(_pick(raw, "glowAspectRatio", "glow_aspect_ratio"), 0.25, 4.0, base["glowAspectRatio"], 2),
        "glowCaEnabled": _bool(_pick(raw, "glowCaEnabled", "glow_ca_enabled", base["glowCaEnabled"]), base["glowCaEnabled"]),
        "glowCaChannels": _enum(_pick(raw, "glowCaChannels", "glow_ca_channels"), VALID_CA_CHANNELS, base["glowCaChannels"]),
        "glowCaAmount": _flt(_pick(raw, "glowCaAmount", "glow_ca_amount"), 0.0, 5.0, base["glowCaAmount"], 2),
        "glowTintEnabled": _bool(_pick(raw, "glowTintEnabled", "glow_tint_enabled", base["glowTintEnabled"]), base["glowTintEnabled"]),
        "glowTintColor": _hex(_pick(raw, "glowTintColor", "glow_tint_color"), base["glowTintColor"]),
        "glowTintStrength": _int(_pick(raw, "glowTintStrength", "glow_tint_strength"), 0, 100, base["glowTintStrength"]),
        "glowQuality": _enum(_pick(raw, "glowQuality", "glow_quality"), VALID_QUALITIES, base["glowQuality"]),
        "glowDither": _bool(_pick(raw, "glowDither", "glow_dither", base["glowDither"]), base["glowDither"]),
        "glowView": _enum(_pick(raw, "glowView", "glow_view"), VALID_VIEWS, base["glowView"]),
        "glowSourceOpacity": _int(_pick(raw, "glowSourceOpacity", "glow_source_opacity"), 0, 100, base["glowSourceOpacity"]),
        # Shadow
        "shadowEnabled": _bool(_pick(raw, "shadowEnabled", "shadow_enabled", base["shadowEnabled"]), base["shadowEnabled"]),
        "shadowColor": _hex(_pick(raw, "shadowColor", "shadow_color"), base["shadowColor"]),
        "shadowOpacity": _int(_pick(raw, "shadowOpacity", "shadow_opacity"), 0, 100, base["shadowOpacity"]),
        "shadowBlur": _int(_pick(raw, "shadowBlur", "shadow_blur"), 0, 45, base["shadowBlur"]),
        "shadowDistance": _int(_pick(raw, "shadowDistance", "shadow_distance"), 0, 30, base["shadowDistance"]),
        "shadowAngle": _int(_pick(raw, "shadowAngle", "shadow_angle"), 0, 360, base["shadowAngle"]),
        # Outline / Stroke
        "outlineEnabled": _bool(_pick(raw, "outlineEnabled", "outline_enabled", base["outlineEnabled"]), base["outlineEnabled"]),
        "outlineColor": _hex(_pick(raw, "outlineColor", "outline_color"), base["outlineColor"]),
        "outlineWidth": _int(_pick(raw, "outlineWidth", "outline_width"), 1, 16, base["outlineWidth"]),
        # Background Box
        "boxEnabled": _bool(_pick(raw, "boxEnabled", "box_enabled", base["boxEnabled"]), base["boxEnabled"]),
        "boxColor": _hex(_pick(raw, "boxColor", "box_color"), base["boxColor"]),
        "boxOpacity": _int(_pick(raw, "boxOpacity", "box_opacity"), 0, 100, base["boxOpacity"]),
        "boxPadding": _int(_pick(raw, "boxPadding", "box_padding"), 4, 40, base["boxPadding"]),
        "boxRadius": _int(_pick(raw, "boxRadius", "box_radius"), 0, 50, base["boxRadius"]),
        # Permanent Typography & Look
        "font": font_val,
        "size": _int(_pick(raw, "size", "font_size"), 16, 160, base["size"]),
        "color": _hex(_pick(raw, "color", "text_color"), base["color"]),
        "opacity": _int(_pick(raw, "opacity", "master_opacity"), 0, 100, base["opacity"]),
        "letterSpacing": _int(_pick(raw, "letterSpacing", "letter_spacing"), -4, 24, base["letterSpacing"]),
        "textCase": _enum(_pick(raw, "textCase", "text_case"), VALID_CASES, base["textCase"]),
        "align": _enum(_pick(raw, "align", "text_align"), VALID_ALIGNS, base["align"]),
        "lineHeight": _flt(_pick(raw, "lineHeight", "line_height"), 0.9, 2.0, base["lineHeight"], 2),
        "italic": _bool(_pick(raw, "italic", "is_italic", base["italic"]), base["italic"]),
        "rotation": _int(_pick(raw, "rotation", "rotate"), -45, 45, base["rotation"]),
        # Placement (3-decimal precision guarantees exact 1-pixel persistence)
        "x": _flt(_pick(raw, "x", "pos_x"), 0.0, 100.0, base["x"], 3),
        "y": _flt(_pick(raw, "y", "pos_y"), 0.0, 100.0, base["y"], 3),
    }


def apply_case(text: str, mode: str) -> str:
    if mode == "upper":
        return text.upper()
    if mode == "lower":
        return text.lower()
    return text


def hex_to_rgb(code: str) -> tuple:
    h = _hex(code, "FFFFFF")
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))


def shadow_offset(distance: float, angle_deg: float) -> tuple:
    d = max(0.0, float(distance or 0.0))
    if d <= 0.001:
        return (0.0, 0.0)
    rad = math.radians(float(angle_deg or 0.0))
    return (round(d * math.cos(rad), 2), round(d * math.sin(rad), 2))


def aspect_radii(radius: float, aspect_ratio: float) -> tuple:
    """Compute anisotropic (rx, ry) glow radii preserving energy across Aspect Ratio [0.25..4.0]."""
    r = max(0.0, float(radius))
    ar = max(0.25, min(4.0, float(aspect_ratio or 1.0)))
    sq = math.sqrt(ar)
    return (r * sq, r / sq)


def has_pil_numpy() -> bool:
    """True when real Pillow + NumPy are available (not stubs)."""
    try:
        import numpy as np
        from PIL import Image, ImageDraw, ImageFilter, ImageFont  # noqa: F401
        return hasattr(np, "zeros") and hasattr(Image, "new")
    except Exception:  # noqa: BLE001
        return False


def format_log_line(cfg: dict, out_w: int = REF_W, out_h: int = REF_H) -> str:
    """Return the standardized concise terminal log line for active persistent text overlay."""
    c = clean_config(cfg)
    preview = c["text"].replace("\n", " ").strip()
    if len(preview) > 28:
        preview = preview[:25] + "..."
    px = int(round(out_w * c["x"] / 100.0))
    py = int(round(out_h * c["y"] / 100.0))
    glow_s = "on" if c["glowEnabled"] else "off"
    ca_s = "on" if (c["glowEnabled"] and c["glowCaEnabled"]) else "off"
    sh_s = "on" if c["shadowEnabled"] else "off"
    return (
        f"[PeakCut] Text overlay: text={preview!r} font={c['font']} "
        f"glow={glow_s} ca={ca_s} shadow={sh_s} pos=({px}px,{py}px)"
    )


# ---------------------------------------------------------------------------
# Primary Engine: Pillow + NumPy 100% float32 Linear-Light Multi-Octave Deep Glow
# ---------------------------------------------------------------------------
_OCTAVE_FRACS = {
    5: (0.04, 0.10, 0.24, 0.52, 1.00),
    6: (0.03, 0.07, 0.15, 0.30, 0.58, 1.00),
    7: (0.025, 0.055, 0.11, 0.22, 0.42, 0.70, 1.00),
}


def _box_radii_for_sigma(sigma: float, n: int = 3) -> list[int]:
    """Exact 3-pass sliding-box half-radii matching a Gaussian of standard deviation `sigma`."""
    if sigma <= 0.25:
        return []
    w_ideal = math.sqrt((12.0 * sigma * sigma / n) + 1.0)
    wl = int(math.floor(w_ideal))
    if wl % 2 == 0:
        wl -= 1
    wl = max(1, wl)
    wu = wl + 2
    m_ideal = (12.0 * sigma * sigma - n * wl * wl - 4.0 * n * wl - 3.0 * n) / (-4.0 * wl - 4.0)
    m = int(round(m_ideal))
    return [((wl if i < m else wu) - 1) // 2 for i in range(n)]


def _box_blur_1d_f32(arr, r: int, axis: int):
    """Exact O(W*H) 1D sliding-window box blur via float64 cumsum (zero drift, O(1)/px for any radius)."""
    import numpy as np
    if r <= 0:
        return arr
    win = 2 * r + 1
    inv_w = 1.0 / float(win)
    if axis == 1:
        pad_w = ((0, 0), (r + 1, r)) + (((0, 0),) if arr.ndim == 3 else ())
        padded = np.pad(arr, pad_w, mode="constant", constant_values=0.0)
        cs = np.cumsum(padded, axis=1, dtype=np.float64)
        return ((cs[:, win:] - cs[:, :-win]) * inv_w).astype(np.float32)
    pad_h = ((r + 1, r), (0, 0)) + (((0, 0),) if arr.ndim == 3 else ())
    padded = np.pad(arr, pad_h, mode="constant", constant_values=0.0)
    cs = np.cumsum(padded, axis=0, dtype=np.float64)
    return ((cs[win:, :] - cs[:-win, :]) * inv_w).astype(np.float32)


def _blur_2d_aniso_f32(arr, sx: float, sy: float):
    """100% float32 separable 3-pass sliding-box Gaussian blur with independent X/Y sigmas."""
    out = arr
    for r in _box_radii_for_sigma(sx, 3):
        if r > 0:
            out = _box_blur_1d_f32(out, r, axis=1)
    for r in _box_radii_for_sigma(sy, 3):
        if r > 0:
            out = _box_blur_1d_f32(out, r, axis=0)
    return out


def _resize_bilinear_rgb(arr, dst_h: int, dst_w: int):
    """Smooth float32 bilinear resize for HxWx3 linear-light buffers."""
    import numpy as np
    src_h, src_w, _ = arr.shape
    if src_h == dst_h and src_w == dst_w:
        return arr.copy()
    ys = (np.arange(dst_h, dtype=np.float32) + 0.5) * (src_h / float(dst_h)) - 0.5
    xs = (np.arange(dst_w, dtype=np.float32) + 0.5) * (src_w / float(dst_w)) - 0.5
    ys = np.clip(ys, 0.0, max(0.0, src_h - 1.0))
    xs = np.clip(xs, 0.0, max(0.0, src_w - 1.0))
    y0 = np.floor(ys).astype(np.int32)
    x0 = np.floor(xs).astype(np.int32)
    y1 = np.minimum(y0 + 1, src_h - 1)
    x1 = np.minimum(x0 + 1, src_w - 1)
    wy = (ys - y0)[:, None, None]
    wx = (xs - x0)[None, :, None]
    top = arr[y0][:, x0] * (1.0 - wx) + arr[y0][:, x1] * wx
    bot = arr[y1][:, x0] * (1.0 - wx) + arr[y1][:, x1] * wx
    return (top * (1.0 - wy) + bot * wy).astype(np.float32)


def _sample_channel_radial_shift(ch2d, scale_f: float, dx_px: float):
    """Smooth float32 bilinear sub-pixel radial scale + horizontal offset (glow-pass CA)."""
    import numpy as np
    h, w = ch2d.shape
    cy, cx = (h - 1) * 0.5, (w - 1) * 0.5
    ys = (np.arange(h, dtype=np.float32) - cy) / max(0.5, scale_f) + cy
    xs = (np.arange(w, dtype=np.float32) - cx) / max(0.5, scale_f) + cx - dx_px
    valid_y = (ys >= 0.0) & (ys <= h - 1.0)
    valid_x = (xs >= 0.0) & (xs <= w - 1.0)
    ys_c = np.clip(ys, 0.0, max(0.0, h - 1.0))
    xs_c = np.clip(xs, 0.0, max(0.0, w - 1.0))
    y0 = np.floor(ys_c).astype(np.int32)
    x0 = np.floor(xs_c).astype(np.int32)
    y1 = np.minimum(y0 + 1, h - 1)
    x1 = np.minimum(x0 + 1, w - 1)
    wy = (ys_c - y0)[:, None]
    wx = (xs_c - x0)[None, :]
    v00 = ch2d[y0][:, x0]
    v01 = ch2d[y0][:, x1]
    v10 = ch2d[y1][:, x0]
    v11 = ch2d[y1][:, x1]
    out = (v00 * (1.0 - wx) + v01 * wx) * (1.0 - wy) + (v10 * (1.0 - wx) + v11 * wx) * wy
    mask = valid_y[:, None] & valid_x[None, :]
    return np.where(mask, out, 0.0).astype(np.float32)


def _apply_deep_glow_np(src_rgba, cfg: dict, scale: float, out_w: int, render_view: str = "final"):
    """100% float32 single-buffer 5-to-7 octave inverse-square linear-light AE Deep Glow.

    Zero 8-bit blur intermediates, zero tiny-mip downsampling (<128px short side),
    and properly un-premultiplied straight emissive RGB (zero muddy grey fog).
    `src_rgba`: float32 HxWx4 straight RGBA in [0..1].
    Returns float32 HxWx4 straight RGBA in [0..1].
    """
    import numpy as np

    h, w, _ = src_rgba.shape
    src_rgb = np.clip(src_rgba[..., :3], 0.0, 1.0)
    src_a = np.clip(src_rgba[..., 3], 0.0, 1.0)

    if render_view == "input":
        return src_rgba

    gamma = float(cfg["glowGamma"])
    exposure = float(cfg["glowExposure"])
    radius_px = float(cfg["glowRadius"]) * scale
    rx_max, ry_max = aspect_radii(radius_px, cfg["glowAspectRatio"])
    octaves = QUALITY_OCTAVES.get(cfg["glowQuality"], 6)
    fracs = _OCTAVE_FRACS.get(octaves, _OCTAVE_FRACS[6])

    # 1. Input threshold smoothstep knee on sRGB luminance (0% passes 100% cleanly)
    th = cfg["glowThreshold"] / 100.0
    sm = max(0.02, cfg["glowThresholdSmooth"] / 100.0)
    if th > 0.001:
        lum = 0.2126 * src_rgb[..., 0] + 0.7152 * src_rgb[..., 1] + 0.0722 * src_rgb[..., 2]
        lo = th - sm * 0.5
        hi = th + sm * 0.5
        t = np.clip((lum - lo) / max(1e-4, hi - lo), 0.0, 1.0)
        th_mask = t * t * (3.0 - 2.0 * t)
    else:
        th_mask = np.ones((h, w), dtype=np.float32)

    # 2. Convert source emission to float32 linear light (strictly from Text + Outline)
    lin_base = np.power(src_rgb, gamma) * (src_a * th_mask)[..., None]

    # 3. Single smooth buffer (full-res or at most 1/2-res, NEVER smaller than 128px short side)
    glow_lin = np.zeros((h, w, 3), dtype=np.float32)
    if exposure > 0.001 and (rx_max > 0.2 or ry_max > 0.2):
        raw_weights = [1.0 / (1.0 + 0.45 * (k * k)) for k in range(len(fracs))]
        w_sum = sum(raw_weights)
        weights = [wt / w_sum for wt in raw_weights]

        use_half = (max(w, h) > 720) and (min(w, h) >= 256) and (w % 2 == 0) and (h % 2 == 0)
        if use_half:
            bh, bw = h // 2, w // 2
            work_base = _resize_bilinear_rgb(lin_base, bh, bw)
            sx_scale = sy_scale = 0.5
        else:
            bh, bw = h, w
            work_base = lin_base
            sx_scale = sy_scale = 1.0

        acc = np.zeros((bh, bw, 3), dtype=np.float32)
        for k, frac in enumerate(fracs):
            # Smooth geometric radii across 0.03R..1.00R (sigma = 0.40 * R * frac)
            sig_x = rx_max * frac * 0.40 * sx_scale
            sig_y = ry_max * frac * 0.40 * sy_scale
            blurred = _blur_2d_aniso_f32(work_base, sig_x, sig_y)
            acc += blurred * weights[k]

        glow_lin = _resize_bilinear_rgb(acc, h, w) if use_half else acc

        # 4. Exposure in linear space + smooth shoulder highlight roll-off
        gain = exposure * 3.6
        g = glow_lin * gain
        glow_lin = g / (1.0 + g * 0.45)

        # 5. Optional Tint (luminance-preserving in linear light)
        if cfg["glowTintEnabled"] and cfg["glowTintStrength"] > 0:
            tr, tg, tb = (c / 255.0 for c in hex_to_rgb(cfg["glowTintColor"]))
            tint_lin = np.array([tr ** gamma, tg ** gamma, tb ** gamma], dtype=np.float32)
            t_lum = float(0.2126 * tint_lin[0] + 0.7152 * tint_lin[1] + 0.0722 * tint_lin[2])
            if t_lum > 1e-4:
                tint_lin = tint_lin / max(0.35, t_lum)
            g_lum = (0.2126 * glow_lin[..., 0] + 0.7152 * glow_lin[..., 1] + 0.0722 * glow_lin[..., 2])[..., None]
            tinted = g_lum * tint_lin[None, None, :]
            mix = cfg["glowTintStrength"] / 100.0
            glow_lin = glow_lin * (1.0 - mix) + tinted * mix

        # 6. Glow-pass-only Chromatic Aberration (smooth float32 bilinear shift)
        if cfg["glowCaEnabled"] and cfg["glowCaAmount"] > 0.005:
            amt = cfg["glowCaAmount"] / 100.0
            scale_delta = amt * 1.35
            dx_px = max(1.0 * scale, amt * out_w * 0.55)
            ch_map = {"rb": (0, 2), "rg": (0, 1), "gb": (1, 2)}
            c_a, c_b = ch_map.get(cfg["glowCaChannels"], (0, 2))
            ca_out = glow_lin.copy()
            ca_out[..., c_a] = _sample_channel_radial_shift(glow_lin[..., c_a], 1.0 + scale_delta, dx_px)
            ca_out[..., c_b] = _sample_channel_radial_shift(glow_lin[..., c_b], max(0.75, 1.0 - scale_delta), -dx_px)
            glow_lin = ca_out

    # 7. Convert float32 linear light back to sRGB + smooth emissive alpha
    glow_srgb = np.power(np.clip(glow_lin, 0.0, 1.0), 1.0 / gamma)
    glow_a = np.clip(np.max(glow_srgb, axis=-1), 0.0, 1.0)

    if render_view == "glow_only":
        out_rgb = np.where(glow_a[..., None] > 1e-4, glow_srgb / np.maximum(glow_a[..., None], 1e-4), 0.0)
        return np.concatenate([np.clip(out_rgb, 0.0, 1.0), glow_a[..., None]], axis=-1)

    # 8. Composite Deep Glow + sharp Text (scaled by Source Opacity) using Blend Mode in float32
    src_op = cfg["glowSourceOpacity"] / 100.0
    sa = src_a * src_op
    sp = src_rgb * sa[..., None]

    mode = cfg["glowBlendMode"]
    if mode == "add":
        comp_premul = np.clip(sp + glow_srgb, 0.0, 1.0)
        comp_a = np.clip(sa + glow_a * (1.0 - sa), 0.0, 1.0)
    elif mode == "lighten":
        comp_premul = np.maximum(sp, glow_srgb)
        comp_a = np.maximum(sa, glow_a)
    elif mode == "normal":
        comp_premul = sp + glow_srgb * (1.0 - sa[..., None])
        comp_a = sa + glow_a * (1.0 - sa)
    else:  # "screen" (default)
        comp_premul = 1.0 - (1.0 - sp) * (1.0 - glow_srgb)
        comp_a = sa + glow_a * (1.0 - sa)

    # Properly un-premultiply straight emissive RGB so faint white glow is (255,255,255,alpha) — zero muddy grey fog
    out_a = np.clip(np.maximum(comp_a, np.max(comp_premul, axis=-1)), 0.0, 1.0)
    out_rgb = np.where(out_a[..., None] > 1e-4, comp_premul / np.maximum(out_a[..., None], 1e-4), 0.0)
    return np.concatenate([np.clip(out_rgb, 0.0, 1.0), out_a[..., None]], axis=-1)


def _draw_spaced_line(draw, text: str, x: float, y: float, font, spacing_px: float,
                      fill, stroke_width: int = 0, stroke_fill=None):
    if abs(spacing_px) < 0.05 or len(text) <= 1:
        draw.text((x, y), text, font=font, fill=fill,
                  stroke_width=stroke_width, stroke_fill=stroke_fill)
        return
    cx = x
    for ch in text:
        draw.text((cx, y), ch, font=font, fill=fill,
                  stroke_width=stroke_width, stroke_fill=stroke_fill)
        cx += float(font.getlength(ch)) + spacing_px


def _measure_spaced(text: str, font, spacing_px: float) -> float:
    if not text:
        return 0.0
    w = float(font.getlength(text))
    if abs(spacing_px) >= 0.05 and len(text) > 1:
        w += spacing_px * (len(text) - 1)
    return max(0.0, w)


def _render_overlay_pil_numpy(cfg: dict, out_w: int, out_h: int, png_path: Path, render_view: str = "final") -> dict:
    import numpy as np
    from PIL import Image, ImageDraw, ImageFont

    scale = out_w / float(REF_W)
    text_str = apply_case(cfg["text"], cfg["textCase"])
    lines = text_str.split("\n")
    if not any(ln.strip() for ln in lines):
        return None

    font_path = str(resolve_font_path(cfg["font"]))
    font_px = max(6, int(round(cfg["size"] * scale)))
    font = ImageFont.truetype(font_path, font_px)
    sp = cfg["letterSpacing"] * scale

    line_ws = [_measure_spaced(ln, font, sp) for ln in lines]
    max_line_w = max(line_ws) if line_ws else 0.0
    asc, desc = font.getmetrics()
    base_line_h = max(float(font_px), float(asc + desc * 0.85))
    step_y = base_line_h * float(cfg["lineHeight"])
    text_h = base_line_h + step_y * max(0, len(lines) - 1)

    italic_extra = font_px * 0.22 if cfg["italic"] else 0.0
    outline_w = int(round(cfg["outlineWidth"] * scale)) if cfg["outlineEnabled"] else 0
    box_pad = int(round(cfg["boxPadding"] * scale)) if cfg["boxEnabled"] else 0
    box_r = int(round(cfg["boxRadius"] * scale)) if cfg["boxEnabled"] else 0

    block_w = max_line_w + italic_extra + outline_w * 2 + box_pad * 2
    block_h = text_h + outline_w * 2 + box_pad * 2

    rot_deg = float(cfg["rotation"])
    if abs(rot_deg) > 0.01:
        rad = math.radians(abs(rot_deg))
        rot_w = block_w * math.cos(rad) + block_h * math.sin(rad)
        rot_h = block_w * math.sin(rad) + block_h * math.cos(rad)
    else:
        rot_w, rot_h = block_w, block_h

    # Generous padding (>= 1.5 * max(rx, ry)) during blur so halos never clip
    glow_pad_x = glow_pad_y = 0.0
    if cfg["glowEnabled"] and cfg["glowRadius"] > 0:
        rx, ry = aspect_radii(cfg["glowRadius"] * scale, cfg["glowAspectRatio"])
        glow_pad_x = max(rx, ry) * 1.55
        glow_pad_y = max(rx, ry) * 1.55
        if cfg["glowCaEnabled"] and cfg["glowCaAmount"] > 0:
            ca_extra = (cfg["glowCaAmount"] / 100.0) * out_w * 0.8 + 8.0 * scale
            glow_pad_x += ca_extra
            glow_pad_y += ca_extra * 0.5
    sh_pad_x = sh_pad_y = 0.0
    if cfg["shadowEnabled"] and cfg["shadowOpacity"] > 0:
        sdx, sdy = shadow_offset(cfg["shadowDistance"] * scale, cfg["shadowAngle"])
        sh_b = cfg["shadowBlur"] * scale * 2.2
        sh_pad_x = abs(sdx) + sh_b
        sh_pad_y = abs(sdy) + sh_b

    pad_x = int(math.ceil(max(glow_pad_x, sh_pad_x, 18.0 * scale)))
    pad_y = int(math.ceil(max(glow_pad_y, sh_pad_y, 18.0 * scale)))

    anchor_x = out_w * (cfg["x"] / 100.0)
    anchor_y = out_h * (cfg["y"] / 100.0)

    rx0 = max(0, int(math.floor(anchor_x - rot_w / 2.0 - pad_x)))
    ry0 = max(0, int(math.floor(anchor_y - rot_h / 2.0 - pad_y)))
    rx1 = min(out_w, int(math.ceil(anchor_x + rot_w / 2.0 + pad_x)))
    ry1 = min(out_h, int(math.ceil(anchor_y + rot_h / 2.0 + pad_y)))

    rw = max(4, (rx1 - rx0 + 1) & ~1)
    rh = max(4, (ry1 - ry0 + 1) & ~1)
    if rx0 + rw > out_w:
        rx0 = max(0, out_w - rw)
    if ry0 + rh > out_h:
        ry0 = max(0, out_h - rh)

    local_cx = anchor_x - rx0
    local_cy = anchor_y - ry0

    # Render crisp foreground (Text + optional Outline ONLY — never Box/Shadow)
    fg_img = Image.new("RGBA", (rw, rh), (0, 0, 0, 0))
    fg_draw = ImageDraw.Draw(fg_img)

    text_rgb = hex_to_rgb(cfg["color"])
    out_rgb = hex_to_rgb(cfg["outlineColor"])
    top_y = local_cy - text_h / 2.0
    align = cfg["align"]

    for i, ln in enumerate(lines):
        if not ln:
            continue
        lw = line_ws[i]
        if align == "left":
            lx = local_cx - max_line_w / 2.0
        elif align == "right":
            lx = local_cx + max_line_w / 2.0 - lw
        else:
            lx = local_cx - lw / 2.0
        ly = top_y + i * step_y
        _draw_spaced_line(
            fg_draw, ln, lx, ly, font, sp,
            fill=text_rgb + (255,),
            stroke_width=outline_w,
            stroke_fill=out_rgb + (255,) if outline_w > 0 else None,
        )

    if cfg["italic"]:
        shear = 0.18
        fg_img = fg_img.transform(
            (rw, rh),
            Image.AFFINE,
            (1.0, shear, -shear * local_cy, 0.0, 1.0, 0.0),
            resample=Image.BICUBIC,
        )

    # 1. Background Box (drawn behind Shadow, Glow & Text)
    box_img = None
    if cfg["boxEnabled"] and cfg["boxOpacity"] > 0:
        box_img = Image.new("RGBA", (rw, rh), (0, 0, 0, 0))
        b_rgb = hex_to_rgb(cfg["boxColor"])
        b_a = int(round(255 * cfg["boxOpacity"] / 100.0))
        bx0 = local_cx - (max_line_w + italic_extra) / 2.0 - outline_w - box_pad
        by0 = local_cy - text_h / 2.0 - outline_w - box_pad
        bx1 = local_cx + (max_line_w + italic_extra) / 2.0 + outline_w + box_pad
        by1 = local_cy + text_h / 2.0 + outline_w + box_pad
        r_clamped = min(box_r, int(max(0, min(bx1 - bx0, by1 - by0) / 2.0)))
        ImageDraw.Draw(box_img).rounded_rectangle(
            (bx0, by0, bx1, by1), radius=r_clamped, fill=b_rgb + (b_a,)
        )

    if abs(rot_deg) > 0.01:
        fg_img = fg_img.rotate(-rot_deg, resample=Image.BICUBIC, center=(local_cx, local_cy))
        if box_img is not None:
            box_img = box_img.rotate(-rot_deg, resample=Image.BICUBIC, center=(local_cx, local_cy))

    fg_np = np.asarray(fg_img, dtype=np.float32) * (1.0 / 255.0)

    # 2. Independent Drop / Ambient Shadow (100% float32 sliding-box blur, zero 8-bit blur)
    sh_img = None
    if cfg["shadowEnabled"] and cfg["shadowOpacity"] > 0:
        sdx, sdy = shadow_offset(cfg["shadowDistance"] * scale, cfg["shadowAngle"])
        sh_rgb = hex_to_rgb(cfg["shadowColor"])
        sh_a_np = fg_np[..., 3].copy()
        sh_sig = cfg["shadowBlur"] * scale * 0.55
        if sh_sig > 0.25:
            sh_a_np = _blur_2d_aniso_f32(sh_a_np, sh_sig, sh_sig)
        sh_a_np *= (cfg["shadowOpacity"] / 100.0)
        ix, iy = int(round(sdx)), int(round(sdy))
        if ix or iy:
            shifted = np.zeros_like(sh_a_np)
            sy0, sy1 = max(0, -iy), min(rh, rh - iy)
            dy0 = max(0, iy)
            sx0, sx1 = max(0, -ix), min(rw, rw - ix)
            dx0 = max(0, ix)
            if sy1 > sy0 and sx1 > sx0:
                shifted[dy0:dy0 + (sy1 - sy0), dx0:dx0 + (sx1 - sx0)] = sh_a_np[sy0:sy1, sx0:sx1]
            sh_a_np = shifted
        sh_rgba = np.zeros((rh, rw, 4), dtype=np.float32)
        sh_rgba[..., 0] = sh_rgb[0] / 255.0
        sh_rgba[..., 1] = sh_rgb[1] / 255.0
        sh_rgba[..., 2] = sh_rgb[2] / 255.0
        sh_rgba[..., 3] = np.clip(sh_a_np, 0.0, 1.0)
        sh_img = sh_rgba

    # 3 & 4. Deep Glow + Sharp Text (+ Outline), strictly extracted from fg_np ONLY
    if cfg["glowEnabled"]:
        fg_glow = _apply_deep_glow_np(fg_np, cfg, scale, out_w, render_view=render_view)
    else:
        fg_glow = fg_np

    # Composite layers strictly bottom-to-top: Background Box -> Shadow -> Deep Glow + Text
    comp_rgb = np.zeros((rh, rw, 3), dtype=np.float32)
    comp_a = np.zeros((rh, rw), dtype=np.float32)

    def _over(layer_rgba):
        nonlocal comp_rgb, comp_a
        la = layer_rgba[..., 3]
        lrgb = layer_rgba[..., :3] * la[..., None]
        inv = 1.0 - la
        comp_rgb = lrgb + comp_rgb * inv[..., None]
        comp_a = la + comp_a * inv

    if render_view != "glow_only":
        if box_img is not None:
            _over(np.asarray(box_img, dtype=np.float32) * (1.0 / 255.0))
        if sh_img is not None:
            _over(sh_img)
    _over(fg_glow)

    # Un-premultiply cleanly & apply Master Opacity
    master_op = cfg["opacity"] / 100.0
    final_a = np.clip(comp_a * master_op, 0.0, 1.0)
    final_rgb = np.where(comp_a[..., None] > 1e-4, comp_rgb / np.maximum(comp_a[..., None], 1e-4), 0.0)
    final_rgba = np.concatenate([np.clip(final_rgb, 0.0, 1.0), final_a[..., None]], axis=-1)

    # Deterministic TPDF anti-banding dither on float32 sRGB RGB + Alpha before uint8 rounding
    if cfg["glowEnabled"] and cfg["glowDither"]:
        yy, xx = np.mgrid[0:rh, 0:rw]
        h1 = ((xx * 1664525 + yy * 1013904223) & 0xFFFF).astype(np.float32) / 65535.0
        h2 = (((xx + 37) * 22695477 + (yy + 91) * 1103515245) & 0xFFFF).astype(np.float32) / 65535.0
        dither = (h1 + h2 - 1.0) * (0.9 / 255.0)
        mask_d = (final_a > 1e-4).astype(np.float32)
        final_rgba[..., :3] = np.clip(final_rgba[..., :3] + (dither * mask_d)[..., None], 0.0, 1.0)
        final_rgba[..., 3] = np.clip(final_rgba[..., 3] + dither * mask_d, 0.0, 1.0)

    out_u8 = np.clip(np.round(final_rgba * 255.0), 0, 255).astype(np.uint8)

    # Trim empty transparent pixels (alpha == 0) to minimize per-frame FFmpeg alpha-blend area
    nz_y, nz_x = np.nonzero(out_u8[..., 3] > 0)
    if nz_y.size > 0:
        cy0 = max(0, int(nz_y.min()) - 2)
        cx0 = max(0, int(nz_x.min()) - 2)
        cy1 = min(rh, int(nz_y.max()) + 3)
        cx1 = min(rw, int(nz_x.max()) + 3)
        cw = max(4, min(rw - cx0, (cx1 - cx0 + 1) & ~1))
        ch = max(4, min(rh - cy0, (cy1 - cy0 + 1) & ~1))
        out_u8 = out_u8[cy0:cy0 + ch, cx0:cx0 + cw]
        rx0 += cx0
        ry0 += cy0
        rw, rh = cw, ch

    Image.fromarray(out_u8, mode="RGBA").save(png_path, format="PNG", compress_level=1)
    return {"path": png_path, "x": rx0, "y": ry0, "w": rw, "h": rh}


# ---------------------------------------------------------------------------
# Minimal-Environment Fallback Engine (FFmpeg 32-bit float gbrapf32le Deep Glow)
# Used ONLY if Pillow or NumPy are not installed (e.g. headless CI sandbox).
# ---------------------------------------------------------------------------
def _ff_escape_path(p: Path) -> str:
    return p.resolve().as_posix().replace(":", r"\:").replace("'", r"\'")


def _ff_escape_text(s: str) -> str:
    return (
        s.replace("\\", "\\\\")
        .replace(":", r"\:")
        .replace("'", r"\'")
        .replace("%", r"\%")
    )


def _render_overlay_ffmpeg_fallback(cfg: dict, out_w: int, out_h: int, png_path: Path,
                                    render_view: str = "final", creationflags: int = 0) -> dict:
    """Render a transparent RGBA PNG via FFmpeg drawtext + 32-bit float gbrapf32le multi-octave Deep Glow."""
    scale = out_w / float(REF_W)
    text_str = apply_case(cfg["text"], cfg["textCase"])
    lines = [ln for ln in text_str.split("\n")]
    if not any(ln.strip() for ln in lines):
        return None

    font_path = resolve_font_path(cfg["font"])
    font_px = max(6, int(round(cfg["size"] * scale)))
    sp = cfg["letterSpacing"] * scale
    est_char_w = font_px * 0.62 + max(0.0, sp)
    max_line_w = max((len(ln) * est_char_w for ln in lines), default=font_px * 2.0)
    step_y = font_px * float(cfg["lineHeight"])
    text_h = font_px + step_y * max(0, len(lines) - 1)

    outline_w = int(round(cfg["outlineWidth"] * scale)) if cfg["outlineEnabled"] else 0
    box_pad = int(round(cfg["boxPadding"] * scale)) if cfg["boxEnabled"] else 0

    block_w = max_line_w + outline_w * 2 + box_pad * 2 + font_px
    block_h = text_h + outline_w * 2 + box_pad * 2 + font_px * 0.5

    glow_pad_x = glow_pad_y = 0.0
    if cfg["glowEnabled"] and cfg["glowRadius"] > 0:
        rx, ry = aspect_radii(cfg["glowRadius"] * scale, cfg["glowAspectRatio"])
        glow_pad_x = max(rx, ry) * 1.55
        glow_pad_y = max(rx, ry) * 1.55
        if cfg["glowCaEnabled"] and cfg["glowCaAmount"] > 0:
            glow_pad_x += (cfg["glowCaAmount"] / 100.0) * out_w * 0.8 + 10.0 * scale
    sh_pad_x = sh_pad_y = 0.0
    if cfg["shadowEnabled"] and cfg["shadowOpacity"] > 0:
        sdx, sdy = shadow_offset(cfg["shadowDistance"] * scale, cfg["shadowAngle"])
        sh_pad_x = abs(sdx) + cfg["shadowBlur"] * scale * 2.0
        sh_pad_y = abs(sdy) + cfg["shadowBlur"] * scale * 2.0

    pad_x = int(math.ceil(max(glow_pad_x, sh_pad_x, 24.0 * scale)))
    pad_y = int(math.ceil(max(glow_pad_y, sh_pad_y, 24.0 * scale)))

    anchor_x = out_w * (cfg["x"] / 100.0)
    anchor_y = out_h * (cfg["y"] / 100.0)

    rx0 = max(0, int(math.floor(anchor_x - block_w / 2.0 - pad_x)))
    ry0 = max(0, int(math.floor(anchor_y - block_h / 2.0 - pad_y)))
    rx1 = min(out_w, int(math.ceil(anchor_x + block_w / 2.0 + pad_x)))
    ry1 = min(out_h, int(math.ceil(anchor_y + block_h / 2.0 + pad_y)))
    rw = max(4, (rx1 - rx0 + 1) & ~1)
    rh = max(4, (ry1 - ry0 + 1) & ~1)
    if rx0 + rw > out_w:
        rx0 = max(0, out_w - rw)
    if ry0 + rh > out_h:
        ry0 = max(0, out_h - rh)

    local_cx = anchor_x - rx0
    local_cy = anchor_y - ry0
    f_esc = _ff_escape_path(font_path)
    txt_col = f"0x{cfg['color']}"
    out_col = f"0x{cfg['outlineColor']}"
    bord_expr = f":borderw={outline_w}:bordercolor={out_col}" if outline_w > 0 else ""

    top_y = local_cy - text_h / 2.0
    dt_filters = []
    for i, ln in enumerate(lines):
        if not ln:
            continue
        ly = top_y + i * step_y
        if cfg["align"] == "left":
            x_expr = f"{max(0.0, local_cx - max_line_w / 2.0):.1f}"
        elif cfg["align"] == "right":
            x_expr = f"{local_cx + max_line_w / 2.0:.1f}-text_w"
        else:
            x_expr = f"{local_cx:.1f}-text_w/2"
        dt_filters.append(
            f"drawtext=fontfile='{f_esc}':text='{_ff_escape_text(ln)}':expansion=none"
            f":fontsize={font_px}:fontcolor={txt_col}{bord_expr}:x={x_expr}:y={ly:.1f}"
        )
    dt_chain = ",".join(dt_filters)

    rot_rad = math.radians(float(cfg["rotation"]))
    rot_f = f",rotate={rot_rad:.5f}:c=0x00000000:ow={rw}:oh={rh}" if abs(cfg["rotation"]) > 0 else ""

    parts = [f"color=c=0x00000000:s={rw}x{rh}:d=0.04,format=rgba,{dt_chain}{rot_f}[fg0]"]

    # 1. Background Box (replace=1 writes exact alpha onto transparent canvas)
    base_parts = [f"color=c=0x00000000:s={rw}x{rh}:d=0.04,format=rgba"]
    if cfg["boxEnabled"] and cfg["boxOpacity"] > 0 and render_view != "glow_only":
        bx0 = max(0, int(round(local_cx - max_line_w / 2.0 - outline_w - box_pad)))
        by0 = max(0, int(round(local_cy - text_h / 2.0 - outline_w - box_pad)))
        bw = max(4, min(rw - bx0, int(round(max_line_w + (outline_w + box_pad) * 2))))
        bh = max(4, min(rh - by0, int(round(text_h + (outline_w + box_pad) * 2))))
        b_op = cfg["boxOpacity"] / 100.0
        base_parts.append(f"drawbox=x={bx0}:y={by0}:w={bw}:h={bh}:color=0x{cfg['boxColor']}@{b_op:.3f}:t=fill:replace=1")
    parts.append(",".join(base_parts) + "[base0]")

    # 2. Drop / Ambient Shadow (32-bit float gbrapf32le Gaussian blur)
    cur_base = "base0"
    if cfg["shadowEnabled"] and cfg["shadowOpacity"] > 0 and render_view != "glow_only":
        sdx, sdy = shadow_offset(cfg["shadowDistance"] * scale, cfg["shadowAngle"])
        sh_r, sh_g, sh_b = hex_to_rgb(cfg["shadowColor"])
        sh_op = cfg["shadowOpacity"] / 100.0
        sh_sig = max(0.5, cfg["shadowBlur"] * scale * 0.55)
        parts.append("[fg0]split=2[fg_for_sh][fg1]")
        parts.append(
            f"[fg_for_sh]lutrgb=r={sh_r}:g={sh_g}:b={sh_b},format=gbrapf32le,"
            f"gblur=sigma={sh_sig:.2f}:planes=0xf,format=rgba,colorchannelmixer=aa={sh_op:.3f}[sh0]"
        )
        parts.append(f"[{cur_base}][sh0]overlay={int(round(sdx))}:{int(round(sdy))}:format=auto[base1]")
        cur_base = "base1"
        fg_lbl = "fg1"
    else:
        fg_lbl = "fg0"

    # 3 & 4. 32-bit Float Multi-Octave Emissive Deep Glow (unpremultiply prevents muddy grey fog!)
    if cfg["glowEnabled"] and cfg["glowRadius"] > 0 and cfg["glowExposure"] > 0 and render_view != "input":
        rx, ry = aspect_radii(cfg["glowRadius"] * scale, cfg["glowAspectRatio"])
        parts.append(f"[{fg_lbl}]split=4[fg_core][g0][g1][g2]")
        s0x, s0y = max(1.0, rx * 0.045), max(1.0, ry * 0.045)
        s1x, s1y = max(2.5, rx * 0.15), max(2.5, ry * 0.15)
        s2x, s2y = max(5.0, rx * 0.34), max(5.0, ry * 0.34)
        exp_val = max(0.05, float(cfg["glowExposure"]))
        inv_g = 1.0 / max(1.0, float(cfg["glowGamma"]))
        tint_f = ""
        if cfg["glowTintEnabled"] and cfg["glowTintStrength"] > 0:
            tr, tg, tb = hex_to_rgb(cfg["glowTintColor"])
            m = cfg["glowTintStrength"] / 100.0
            tint_f = (
                f",lutrgb=r='clip(val*{1 - m:.2f}+{tr * m:.1f},0,255)'"
                f":g='clip(val*{1 - m:.2f}+{tg * m:.1f},0,255)'"
                f":b='clip(val*{1 - m:.2f}+{tb * m:.1f},0,255)'"
            )
        ca_f = ""
        if cfg["glowCaEnabled"] and cfg["glowCaAmount"] > 0.005:
            shift_px = max(2, int(round((cfg["glowCaAmount"] / 100.0) * out_w * 0.75)))
            ch = cfg["glowCaChannels"]
            if ch == "rg":
                ca_f = f",rgbashift=rh={shift_px}:gh=-{shift_px}:edge=smear"
            elif ch == "gb":
                ca_f = f",rgbashift=gh={shift_px}:bh=-{shift_px}:edge=smear"
            else:
                ca_f = f",rgbashift=rh={shift_px}:bh=-{shift_px}:edge=smear"
        # Blur in 32-bit float (gbrapf32le), apply optional CA shift in premultiplied space, unpremultiply
        # for pure luminous straight RGB (zero muddy grey fog), then apply 16-bit rgba64le exposure + shoulder + 1/gamma!
        pre_gamma = (
            f"format=rgba{ca_f},unpremultiply=inplace=1,format=rgba64le" if ca_f
            else "unpremultiply=inplace=1,format=rgba64le"
        )
        def _band_gamma(gain: float) -> str:
            return (
                f"lutrgb=a='min(65535,65535*pow(min(1,"
                f"(val/65535*{gain:.3f})/(1+val/65535*{gain:.3f}*0.45)),{inv_g:.4f}))'"
            )
        parts.append(
            f"[g0]format=gbrapf32le,premultiply=inplace=1,gblur=sigma={s0x:.2f}:sigmaV={s0y:.2f}:planes=0xf,"
            f"{pre_gamma},{_band_gamma(exp_val * 3.0)},format=rgba{tint_f}[gb0]"
        )
        parts.append(
            f"[g1]format=gbrapf32le,premultiply=inplace=1,gblur=sigma={s1x:.2f}:sigmaV={s1y:.2f}:planes=0xf,"
            f"{pre_gamma},{_band_gamma(exp_val * 2.2)},format=rgba{tint_f}[gb1]"
        )
        parts.append(
            f"[g2]format=gbrapf32le,premultiply=inplace=1,gblur=sigma={s2x:.2f}:sigmaV={s2y:.2f}:planes=0xf,"
            f"{pre_gamma},{_band_gamma(exp_val * 1.6)},format=rgba{tint_f}[gb2]"
        )
        parts.append("[gb2][gb1]overlay=0:0:format=auto[gm1]")
        parts.append("[gm1][gb0]overlay=0:0:format=auto[glow_all]")
        if render_view == "glow_only":
            final_lbl = "glow_all"
        else:
            src_op = cfg["glowSourceOpacity"] / 100.0
            parts.append(f"[{cur_base}][glow_all]overlay=0:0:format=auto[with_glow]")
            if src_op < 0.995:
                parts.append(f"[fg_core]colorchannelmixer=aa={src_op:.3f}[fg_s]")
                parts.append("[with_glow][fg_s]overlay=0:0:format=auto[comp0]")
            else:
                parts.append("[with_glow][fg_core]overlay=0:0:format=auto[comp0]")
            final_lbl = "comp0"
    else:
        parts.append(f"[{cur_base}][{fg_lbl}]overlay=0:0:format=auto[comp0]")
        final_lbl = "comp0"

    master_op = cfg["opacity"] / 100.0
    if master_op < 0.995:
        parts.append(f"[{final_lbl}]colorchannelmixer=aa={master_op:.3f}[outv]")
        final_lbl = "outv"

    cmd = [
        "ffmpeg", "-y", "-v", "error",
        "-filter_complex", ";".join(parts),
        "-map", f"[{final_lbl}]",
        "-frames:v", "1",
        "-compression_level", "1",
        str(png_path),
    ]
    subprocess.run(cmd, check=True, capture_output=True, timeout=60, creationflags=creationflags)
    return {"path": png_path, "x": rx0, "y": ry0, "w": rw, "h": rh}


def render_overlay_png(cfg: dict, out_w: int, out_h: int, png_path: Path,
                       creationflags: int = 0) -> dict | None:
    """Render the persistent full-video Text overlay as ONE single transparent RGBA PNG.

    Final MP4 export ALWAYS renders 'final' (ignoring any preview-only 'glowView' helper).
    Returns `{"path": Path, "x": int, "y": int, "w": int, "h": int}` or None if disabled/empty.
    """
    c = clean_config(cfg)
    if not c["show"] or not c["text"].strip() or c["opacity"] <= 0:
        return None
    png_path = Path(png_path)
    png_path.parent.mkdir(parents=True, exist_ok=True)
    if has_pil_numpy():
        return _render_overlay_pil_numpy(c, out_w, out_h, png_path, render_view="final")
    return _render_overlay_ffmpeg_fallback(c, out_w, out_h, png_path, render_view="final", creationflags=creationflags)
