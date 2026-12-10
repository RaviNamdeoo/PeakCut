"""Extensible multi-filter stackable video color, light, clarity, and glow pipeline for PeakCut clips.

Runs purely with native FFmpeg C/SIMD filters inside ``filter_complex`` (no Python
frame piping), strictly AFTER layout/facecam compositing and strictly BEFORE logos,
captions, headings, and persistent text overlays.

Filters are stackable/mergeable under ``look["videoFilter"]``:
    {
        "active": ["custom", "anamorphic_glow", "deep_glow_2"],
        "configs": {
            "custom": { ... },
            "anamorphic_glow": { ... },
            "deep_glow_2": { ... },
        },
    }

Older single-filter styles (``{"id": "anamorphic_glow", ...}`` or ``{"id": "none"}``)
are automatically hydrated into the stackable schema. When ``active`` is empty (or every
active filter is a neutral no-op), zero FFmpeg filters are emitted.
"""
import math
import re

# Extensible registry of video filters (Slot 1: custom, Slot 2: anamorphic_glow, Slot 3: deep_glow_2, Slot 4: crisp_4k_cc).
FILTERS = {
    "custom": "Custom",
    "anamorphic_glow": "Anamorphic Glow",
    "deep_glow_2": "Deep Glow 2",
    "crisp_4k_cc": "4K Crisp CC",
}

VALID_BLEND_MODES = ("screen", "add")
DG2_GLOW_MODES = ("exponential", "inverse_square", "gaussian")
DG2_BLEND_MODES = ("screen", "add", "lighten", "normal")
DG2_ABERRATION_CHANNELS = ("red_blue", "red_green", "green_blue")
DG2_TONE_MAPPINGS = ("none", "reinhard", "aces", "soft_clip")
DG2_QUALITY_PRESETS = ("low", "medium", "high")
DG2_VIEWS = ("final", "glow_only", "input_threshold")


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


def _flt(v, lo: float, hi: float, d: float, digits: int = 1) -> float:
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
        s = v.strip().lower()
        if s in ("1", "true", "yes", "on"):
            return True
        if s in ("0", "false", "no", "off", ""):
            return False
    return d


def _enum(v, valid: tuple, d: str) -> str:
    s = str(v or "").strip().lower().replace("-", "_").replace(" ", "_")
    return s if s in valid else d


def _pick(raw: dict, camel: str, snake: str, default=None):
    if camel in raw and raw[camel] is not None:
        return raw[camel]
    if snake in raw and raw[snake] is not None:
        return raw[snake]
    return default


def default_custom() -> dict:
    """Default neutral parameters for Custom Color, Light & Detail Adjustments."""
    return {
        # Basic controls
        "masterStrength": 100,
        "exposure": 0.0,
        "brightness": 0,
        "contrast": 0,
        "saturation": 0,
        "vibrance": 0,
        # Advanced A: Tone & Dynamic Range
        "highlights": 0,
        "shadows": 0,
        "whites": 0,
        "blacks": 0,
        "gamma": 1.0,
        "fade": 0,
        # Advanced B: Color Balance
        "temperature": 0,
        "tint": 0,
        "hue": 0,
        # Advanced C: Detail & Optics
        "sharpness": 0,
        "clarity": 0,
        "vignette": 0,
    }


def clean_custom(raw) -> dict:
    """Validate and clamp a custom filter config dict (camelCase or snake_case)."""
    d = default_custom()
    if not isinstance(raw, dict):
        return d
    hue_raw = _pick(raw, "hue", "hue_shift")
    if hue_raw is None:
        hue_raw = raw.get("hueShift")
    fade_raw = _pick(raw, "fade", "fade_lift")
    if fade_raw is None:
        fade_raw = raw.get("fadeLift")
    return {
        # Basic controls
        "masterStrength": _int(_pick(raw, "masterStrength", "master_strength"), 0, 100, d["masterStrength"]),
        "exposure": _flt(_pick(raw, "exposure", "exposure"), -2.0, 2.0, d["exposure"], 2),
        "brightness": _int(_pick(raw, "brightness", "brightness"), -50, 50, d["brightness"]),
        "contrast": _int(_pick(raw, "contrast", "contrast"), -50, 50, d["contrast"]),
        "saturation": _int(_pick(raw, "saturation", "saturation"), -100, 100, d["saturation"]),
        "vibrance": _int(_pick(raw, "vibrance", "vibrance"), -50, 50, d["vibrance"]),
        # Advanced A: Tone & Dynamic Range
        "highlights": _int(_pick(raw, "highlights", "highlights"), -50, 50, d["highlights"]),
        "shadows": _int(_pick(raw, "shadows", "shadows"), -50, 50, d["shadows"]),
        "whites": _int(_pick(raw, "whites", "whites"), -50, 50, d["whites"]),
        "blacks": _int(_pick(raw, "blacks", "blacks"), -50, 50, d["blacks"]),
        "gamma": _flt(_pick(raw, "gamma", "gamma"), 0.5, 2.0, d["gamma"], 2),
        "fade": _int(fade_raw, 0, 40, d["fade"]),
        # Advanced B: Color Balance
        "temperature": _int(_pick(raw, "temperature", "temperature"), -50, 50, d["temperature"]),
        "tint": _int(_pick(raw, "tint", "tint"), -50, 50, d["tint"]),
        "hue": _int(hue_raw, -180, 180, d["hue"]),
        # Advanced C: Detail & Optics
        "sharpness": _int(_pick(raw, "sharpness", "sharpness"), 0, 150, d["sharpness"]),
        "clarity": _int(_pick(raw, "clarity", "clarity"), -40, 60, d["clarity"]),
        "vignette": _int(_pick(raw, "vignette", "vignette"), 0, 50, d["vignette"]),
    }


def default_anamorphic_glow() -> dict:
    """Default parameters for Anamorphic Clarity & Horizontal Highlight Glow CC."""
    return {
        # Basic controls
        "masterStrength": 100,
        "sharpness": 85,
        "glowIntensity": 55,
        "contrast": 16,
        "vibrance": 15,
        # Advanced A: Two-stage sharpening & clarity
        "fineRadius": 2.0,
        "fineThreshold": 4,
        "clarity": 22,
        "clarityRadius": 28,
        # Advanced B: Anamorphic horizontal glow
        "glowThreshold": 74,
        "glowSmooth": 18,
        "glowRadiusX": 75,
        "glowRadiusY": 6,
        "roundBloomMix": 28,
        "blendMode": "screen",
        "glowTintColor": "FFFFFF",
        "glowTintStrength": 0,
        # Advanced C: Tonal & polish
        "blacks": -12,
        "highlights": 10,
        "coolShadowBalance": 12,
        "vignette": 14,
    }


def clean_anamorphic_glow(raw) -> dict:
    """Validate and clamp an anamorphic_glow config dict (camelCase or snake_case)."""
    d = default_anamorphic_glow()
    if not isinstance(raw, dict):
        return d
    return {
        # Basic controls
        "masterStrength": _int(_pick(raw, "masterStrength", "master_strength"), 0, 100, d["masterStrength"]),
        "sharpness": _int(_pick(raw, "sharpness", "sharpness"), 0, 150, d["sharpness"]),
        "glowIntensity": _int(_pick(raw, "glowIntensity", "glow_intensity"), 0, 150, d["glowIntensity"]),
        "contrast": _int(_pick(raw, "contrast", "contrast"), -30, 50, d["contrast"]),
        "vibrance": _int(_pick(raw, "vibrance", "vibrance"), -30, 50, d["vibrance"]),
        # Advanced A: Two-stage sharpening & clarity
        "fineRadius": _flt(_pick(raw, "fineRadius", "fine_radius"), 0.5, 5.0, d["fineRadius"], 1),
        "fineThreshold": _int(_pick(raw, "fineThreshold", "fine_threshold"), 0, 20, d["fineThreshold"]),
        "clarity": _int(_pick(raw, "clarity", "clarity"), 0, 60, d["clarity"]),
        "clarityRadius": _int(_pick(raw, "clarityRadius", "clarity_radius"), 10, 50, d["clarityRadius"]),
        # Advanced B: Anamorphic horizontal glow
        "glowThreshold": _int(_pick(raw, "glowThreshold", "glow_threshold"), 40, 95, d["glowThreshold"]),
        "glowSmooth": _int(_pick(raw, "glowSmooth", "glow_smooth"), 5, 40, d["glowSmooth"]),
        "glowRadiusX": _int(_pick(raw, "glowRadiusX", "glow_radius_x"), 10, 200, d["glowRadiusX"]),
        "glowRadiusY": _int(_pick(raw, "glowRadiusY", "glow_radius_y"), 1, 30, d["glowRadiusY"]),
        "roundBloomMix": _int(_pick(raw, "roundBloomMix", "round_bloom_mix"), 0, 100, d["roundBloomMix"]),
        "blendMode": _enum(_pick(raw, "blendMode", "blend_mode"), VALID_BLEND_MODES, d["blendMode"]),
        "glowTintColor": _hex(_pick(raw, "glowTintColor", "glow_tint_color"), d["glowTintColor"]),
        "glowTintStrength": _int(_pick(raw, "glowTintStrength", "glow_tint_strength"), 0, 50, d["glowTintStrength"]),
        # Advanced C: Tonal & polish
        "blacks": _int(_pick(raw, "blacks", "blacks"), -30, 20, d["blacks"]),
        "highlights": _int(_pick(raw, "highlights", "highlights"), -20, 30, d["highlights"]),
        "coolShadowBalance": _int(_pick(raw, "coolShadowBalance", "cool_shadow_balance"), 0, 40, d["coolShadowBalance"]),
        "vignette": _int(_pick(raw, "vignette", "vignette"), 0, 40, d["vignette"]),
    }


def default_deep_glow_2() -> dict:
    """Default parameters for Deep Glow 2 (essential AE Deep Glow 2 parameter set)."""
    return {
        # Basic: Main
        "masterStrength": 100,
        "glowMode": "exponential",
        "blendMode": "screen",
        "radius": 240,
        "exposure": 0.85,
        # Basic: Input
        "threshold": 65,
        "thresholdSmooth": 20,
        "saturationBias": 0,
        # Advanced: Gamma & Aspect Ratio
        "sceneGamma": 2.2,
        "aspectRatio": 1.0,
        "enableAngle": False,
        "angle": 0,
        # Advanced: Chromatic Aberration (Pixel + Glow Dispersion)
        "enablePixelAberration": False,
        "aberrationChannels": "red_blue",
        "pixelOffset": 1.0,
        "enableGlowAberration": False,
        "multiplyRed": 80,
        "multiplyGreen": 100,
        "multiplyBlue": 120,
        # Advanced: Tone Mapping
        "toneMapping": "none",
        "toneMappingMix": 100,
        # Advanced: Quality & Output
        "qualityPreset": "medium",
        "view": "final",
        "sourceOpacity": 100,
    }


def clean_deep_glow_2(raw) -> dict:
    """Validate and clamp a deep_glow_2 config dict (camelCase or snake_case)."""
    d = default_deep_glow_2()
    if not isinstance(raw, dict):
        return d
    tm_raw = _pick(raw, "toneMapping", "tone_mapping")
    if tm_raw is None:
        tm_raw = _pick(raw, "toneMappingOp", "tone_mapping_op", d["toneMapping"])
    tm_norm = str(tm_raw or d["toneMapping"]).strip().lower().replace("-", "_").replace(" ", "_")
    if tm_norm == "aces_filmic":
        tm_norm = "aces"
    return {
        # Basic: Main
        "masterStrength": _int(_pick(raw, "masterStrength", "master_strength"), 0, 100, d["masterStrength"]),
        "glowMode": _enum(_pick(raw, "glowMode", "glow_mode"), DG2_GLOW_MODES, d["glowMode"]),
        "blendMode": _enum(_pick(raw, "blendMode", "blend_mode"), DG2_BLEND_MODES, d["blendMode"]),
        "radius": _int(_pick(raw, "radius", "radius"), 0, 500, d["radius"]),
        "exposure": _flt(_pick(raw, "exposure", "exposure"), 0.0, 3.0, d["exposure"], 2),
        # Basic: Input
        "threshold": _int(_pick(raw, "threshold", "threshold"), 0, 100, d["threshold"]),
        "thresholdSmooth": _int(_pick(raw, "thresholdSmooth", "threshold_smooth"), 0, 100, d["thresholdSmooth"]),
        "saturationBias": _int(_pick(raw, "saturationBias", "saturation_bias"), 0, 100, d["saturationBias"]),
        # Advanced: Gamma & Aspect Ratio
        "sceneGamma": _flt(_pick(raw, "sceneGamma", "scene_gamma"), 1.0, 3.0, d["sceneGamma"], 2),
        "aspectRatio": _flt(_pick(raw, "aspectRatio", "aspect_ratio"), 0.2, 5.0, d["aspectRatio"], 2),
        "enableAngle": _bool(_pick(raw, "enableAngle", "enable_angle"), d["enableAngle"]),
        "angle": _int(_pick(raw, "angle", "angle"), -180, 180, d["angle"]),
        # Advanced: Chromatic Aberration
        "enablePixelAberration": _bool(_pick(raw, "enablePixelAberration", "enable_pixel_aberration"), d["enablePixelAberration"]),
        "aberrationChannels": _enum(_pick(raw, "aberrationChannels", "aberration_channels"), DG2_ABERRATION_CHANNELS, d["aberrationChannels"]),
        "pixelOffset": _flt(_pick(raw, "pixelOffset", "pixel_offset"), 0.0, 20.0, d["pixelOffset"], 1),
        "enableGlowAberration": _bool(_pick(raw, "enableGlowAberration", "enable_glow_aberration"), d["enableGlowAberration"]),
        "multiplyRed": _int(_pick(raw, "multiplyRed", "multiply_red"), 20, 200, d["multiplyRed"]),
        "multiplyGreen": _int(_pick(raw, "multiplyGreen", "multiply_green"), 20, 200, d["multiplyGreen"]),
        "multiplyBlue": _int(_pick(raw, "multiplyBlue", "multiply_blue"), 20, 200, d["multiplyBlue"]),
        # Advanced: Tone Mapping
        "toneMapping": tm_norm if tm_norm in DG2_TONE_MAPPINGS else d["toneMapping"],
        "toneMappingMix": _int(_pick(raw, "toneMappingMix", "tone_mapping_mix"), 0, 100, d["toneMappingMix"]),
        # Advanced: Quality & Output
        "qualityPreset": _enum(_pick(raw, "qualityPreset", "quality_preset"), DG2_QUALITY_PRESETS, d["qualityPreset"]),
        "view": _enum(_pick(raw, "view", "view"), DG2_VIEWS, d["view"]),
        "sourceOpacity": _int(_pick(raw, "sourceOpacity", "source_opacity"), 0, 100, d["sourceOpacity"]),
    }


def default_crisp_4k_cc() -> dict:
    """Default parameters for 4K Crisp CC (Viral 4K Oversharpen + Lumetri Pop + Polish Glow + CC Vignette)."""
    return {
        # Basic controls
        "masterStrength": 100,
        "sharpenAmount": 10,
        "unsharpAmount": 25,
        "brightness": 40,
        "contrast": 25,
        "saturation": 18,
        "vibrance": 25,
        # Advanced A: Oversharpen Detail
        "unsharpRadius": 10.0,
        # Advanced B: Lumetri Exposure & Tonal Balance
        "exposure": 0.20,
        "shadowsTone": 0,
        "midtonesTone": 0,
        "highlightsTone": 0,
        "colorTemp": 0,
        # Advanced C: Subtle Polish Glow
        "glowRadius": 75,
        "glowIntensity": 0.10,
        # Advanced D: CC Vignette
        "vignetteAmount": 75,
        "angleOfView": 16,
    }


def clean_crisp_4k_cc(raw) -> dict:
    """Validate and clamp a crisp_4k_cc config dict (camelCase or snake_case)."""
    d = default_crisp_4k_cc()
    if not isinstance(raw, dict):
        return d
    return {
        # Basic controls
        "masterStrength": _int(_pick(raw, "masterStrength", "master_strength"), 0, 100, d["masterStrength"]),
        "sharpenAmount": _int(_pick(raw, "sharpenAmount", "sharpen_amount"), 0, 50, d["sharpenAmount"]),
        "unsharpAmount": _int(_pick(raw, "unsharpAmount", "unsharp_amount"), 0, 100, d["unsharpAmount"]),
        "brightness": _int(_pick(raw, "brightness", "brightness"), -50, 100, d["brightness"]),
        "contrast": _int(_pick(raw, "contrast", "contrast"), -50, 100, d["contrast"]),
        "saturation": _int(_pick(raw, "saturation", "saturation"), -100, 100, d["saturation"]),
        "vibrance": _int(_pick(raw, "vibrance", "vibrance"), -50, 100, d["vibrance"]),
        # Advanced A: Oversharpen Detail
        "unsharpRadius": _flt(_pick(raw, "unsharpRadius", "unsharp_radius"), 1.0, 30.0, d["unsharpRadius"], 1),
        # Advanced B: Lumetri Exposure & Tonal Balance
        "exposure": _flt(_pick(raw, "exposure", "exposure"), -2.0, 2.0, d["exposure"], 2),
        "shadowsTone": _int(_pick(raw, "shadowsTone", "shadows_tone"), -30, 30, d["shadowsTone"]),
        "midtonesTone": _int(_pick(raw, "midtonesTone", "midtones_tone"), -30, 30, d["midtonesTone"]),
        "highlightsTone": _int(_pick(raw, "highlightsTone", "highlights_tone"), -30, 30, d["highlightsTone"]),
        "colorTemp": _int(_pick(raw, "colorTemp", "color_temp"), -30, 30, d["colorTemp"]),
        # Advanced C: Subtle Polish Glow
        "glowRadius": _int(_pick(raw, "glowRadius", "glow_radius"), 0, 200, d["glowRadius"]),
        "glowIntensity": _flt(_pick(raw, "glowIntensity", "glow_intensity"), 0.0, 1.0, d["glowIntensity"], 2),
        # Advanced D: CC Vignette
        "vignetteAmount": _int(_pick(raw, "vignetteAmount", "vignette_amount"), 0, 100, d["vignetteAmount"]),
        "angleOfView": _int(_pick(raw, "angleOfView", "angle_of_view"), 5, 90, d["angleOfView"]),
    }


def default_config() -> dict:
    """Default top-level stackable videoFilter object stored on a look."""
    return {
        "active": [],
        "configs": {
            "custom": default_custom(),
            "anamorphic_glow": default_anamorphic_glow(),
            "deep_glow_2": default_deep_glow_2(),
            "crisp_4k_cc": default_crisp_4k_cc(),
        },
    }


def clean_config(raw) -> dict:
    """Validate and normalize a top-level stackable videoFilter dict.

    Backward-compatible with legacy single-filter dicts ``{"id": "anamorphic_glow", ...}``.
    """
    if not isinstance(raw, dict):
        return default_config()

    active: list[str] = []
    seen: set[str] = set()
    raw_active = raw.get("active")
    if isinstance(raw_active, (list, tuple)):
        for item in raw_active:
            fid = str(item or "").strip().lower()
            if fid in FILTERS and fid not in seen:
                seen.add(fid)
                active.append(fid)
    else:
        raw_id = raw.get("id")
        if raw_id is None:
            raw_id = _pick(raw, "filterId", "filter_id", "none")
        fid = str(raw_id or "none").strip().lower()
        if fid in FILTERS:
            active.append(fid)

    cfgs = raw.get("configs") if isinstance(raw.get("configs"), dict) else {}
    cu_raw = cfgs.get("custom")
    if cu_raw is None and isinstance(raw.get("custom"), dict):
        cu_raw = raw.get("custom")

    ag_raw = cfgs.get("anamorphic_glow")
    if ag_raw is None:
        ag_raw = cfgs.get("anamorphicGlow")
    if ag_raw is None and isinstance(raw.get("anamorphic_glow"), dict):
        ag_raw = raw.get("anamorphic_glow")
    if ag_raw is None and isinstance(raw.get("anamorphicGlow"), dict):
        ag_raw = raw.get("anamorphicGlow")

    dg_raw = cfgs.get("deep_glow_2")
    if dg_raw is None:
        dg_raw = cfgs.get("deepGlow2")
    if dg_raw is None and isinstance(raw.get("deep_glow_2"), dict):
        dg_raw = raw.get("deep_glow_2")
    if dg_raw is None and isinstance(raw.get("deepGlow2"), dict):
        dg_raw = raw.get("deepGlow2")

    cc_raw = cfgs.get("crisp_4k_cc")
    if cc_raw is None:
        cc_raw = cfgs.get("crisp4kCc")
    if cc_raw is None and isinstance(raw.get("crisp_4k_cc"), dict):
        cc_raw = raw.get("crisp_4k_cc")
    if cc_raw is None and isinstance(raw.get("crisp4kCc"), dict):
        cc_raw = raw.get("crisp4kCc")

    return {
        "active": active,
        "configs": {
            "custom": clean_custom(cu_raw),
            "anamorphic_glow": clean_anamorphic_glow(ag_raw),
            "deep_glow_2": clean_deep_glow_2(dg_raw),
            "crisp_4k_cc": clean_crisp_4k_cc(cc_raw),
        },
    }


def is_default_config(raw) -> bool:
    """True when no filters are active and every per-filter config matches defaults."""
    cfg = clean_config(raw)
    return cfg == default_config()


def is_filter_noop(fid: str, fcfg) -> bool:
    """True when a filter would produce zero visual change (masterStrength==0 or neutral sliders)."""
    if fid == "custom":
        c = clean_custom(fcfg)
        if c["masterStrength"] <= 0:
            return True
        return (
            abs(c["exposure"]) < 0.001
            and c["brightness"] == 0
            and c["contrast"] == 0
            and c["saturation"] == 0
            and c["vibrance"] == 0
            and c["highlights"] == 0
            and c["shadows"] == 0
            and c["whites"] == 0
            and c["blacks"] == 0
            and abs(c["gamma"] - 1.0) < 0.001
            and c["fade"] == 0
            and c["temperature"] == 0
            and c["tint"] == 0
            and c["hue"] == 0
            and c["sharpness"] == 0
            and c["clarity"] == 0
            and c["vignette"] == 0
        )
    if fid == "anamorphic_glow":
        ag = clean_anamorphic_glow(fcfg)
        if ag["masterStrength"] <= 0:
            return True
        return (
            ag["sharpness"] == 0
            and ag["glowIntensity"] == 0
            and ag["contrast"] == 0
            and ag["vibrance"] == 0
            and ag["clarity"] == 0
            and ag["blacks"] == 0
            and ag["highlights"] == 0
            and ag["coolShadowBalance"] == 0
            and ag["vignette"] == 0
        )
    if fid == "deep_glow_2":
        dg = clean_deep_glow_2(fcfg)
        if dg["masterStrength"] <= 0:
            return True
        return dg["exposure"] <= 0.001 and dg["sourceOpacity"] >= 100
    if fid == "crisp_4k_cc":
        cc = clean_crisp_4k_cc(fcfg)
        if cc["masterStrength"] <= 0:
            return True
        return (
            cc["sharpenAmount"] == 0
            and cc["unsharpAmount"] == 0
            and cc["brightness"] == 0
            and cc["contrast"] == 0
            and abs(cc["exposure"]) < 0.001
            and cc["saturation"] == 0
            and cc["vibrance"] == 0
            and cc["shadowsTone"] == 0
            and cc["midtonesTone"] == 0
            and cc["highlightsTone"] == 0
            and cc["colorTemp"] == 0
            and (cc["glowIntensity"] <= 0.001 or cc["glowRadius"] <= 0)
            and cc["vignetteAmount"] == 0
        )
    return True


def active_effective_filters(raw) -> list[str]:
    """Ordered list of active filter IDs that are not neutral no-ops."""
    cfg = clean_config(raw)
    return [fid for fid in cfg["active"] if not is_filter_noop(fid, cfg["configs"].get(fid))]


def is_active(raw) -> bool:
    """True when at least one active filter will perform a non-noop visual pass."""
    return bool(active_effective_filters(raw))


def _summarize_custom(c: dict) -> str:
    bits: list[str] = []
    if c["masterStrength"] < 100:
        bits.append(f"strength={c['masterStrength']}%")
    if abs(c["exposure"]) >= 0.001:
        bits.append(f"exp={c['exposure']:+.2f}")
    if c["brightness"]:
        bits.append(f"br={c['brightness']:+d}")
    if c["contrast"]:
        bits.append(f"ct={c['contrast']:+d}")
    if c["saturation"]:
        bits.append(f"sat={c['saturation']:+d}")
    if c["vibrance"]:
        bits.append(f"vib={c['vibrance']:+d}")
    if c["highlights"]:
        bits.append(f"hi={c['highlights']:+d}")
    if c["shadows"]:
        bits.append(f"sh={c['shadows']:+d}")
    if c["whites"]:
        bits.append(f"wh={c['whites']:+d}")
    if c["blacks"]:
        bits.append(f"bl={c['blacks']:+d}")
    if abs(c["gamma"] - 1.0) >= 0.001:
        bits.append(f"gamma={c['gamma']:.2f}")
    if c["fade"]:
        bits.append(f"fade={c['fade']}%")
    if c["temperature"]:
        bits.append(f"temp={c['temperature']:+d}")
    if c["tint"]:
        bits.append(f"tint={c['tint']:+d}")
    if c["hue"]:
        bits.append(f"hue={c['hue']:+d}")
    if c["sharpness"]:
        bits.append(f"sharp={c['sharpness']}%")
    if c["clarity"]:
        bits.append(f"clarity={c['clarity']:+d}")
    if c["vignette"]:
        bits.append(f"vig={c['vignette']}%")
    return "custom: " + (" ".join(bits) if bits else "neutral")


def _summarize_anamorphic_glow(ag: dict) -> str:
    return (
        f"anamorphic_glow: strength={ag['masterStrength']}%"
        f" sharp={ag['sharpness']}%"
        f" clarity={ag['clarity']}%"
        f" hglow={ag['glowIntensity']}%"
        f" rx={ag['glowRadiusX']}"
        f" ry={ag['glowRadiusY']}"
        f" blend={ag['blendMode']}"
    )


def _summarize_deep_glow_2(dg: dict) -> str:
    bits = [
        f"mode={dg['glowMode']}",
        f"r={dg['radius']}",
        f"exp={dg['exposure']:.2f}",
        f"thr={dg['threshold']}%",
        f"blend={dg['blendMode']}",
    ]
    if dg["masterStrength"] < 100:
        bits.insert(0, f"strength={dg['masterStrength']}%")
    if dg["enableGlowAberration"]:
        bits.append(f"gab={dg['multiplyRed']}/{dg['multiplyGreen']}/{dg['multiplyBlue']}")
    if dg["enablePixelAberration"] and dg["pixelOffset"] > 0:
        bits.append(f"pab={dg['aberrationChannels']}:{dg['pixelOffset']:.1f}px")
    if dg["toneMapping"] != "none":
        bits.append(f"tm={dg['toneMapping']}({dg['toneMappingMix']}%)")
    return "deep_glow_2: " + " ".join(bits)


def _summarize_crisp_4k_cc(cc: dict) -> str:
    r_val = cc["unsharpRadius"]
    r_str = str(int(r_val)) if abs(r_val - round(r_val)) < 0.05 else f"{r_val:.1f}"
    bits = [
        f"sharp={cc['sharpenAmount']}",
        f"usm={cc['unsharpAmount']}@{r_str}px",
        f"bc={cc['brightness']}/{cc['contrast']}",
        f"exp={cc['exposure']:+.2f}",
        f"vib={cc['vibrance']:+d}",
        f"glow={cc['glowIntensity']:.2f}@{cc['glowRadius']}px",
        f"vig={cc['vignetteAmount']}@{cc['angleOfView']}",
    ]
    if cc["masterStrength"] < 100:
        bits.insert(0, f"strength={cc['masterStrength']}%")
    return "crisp_4k_cc: " + " ".join(bits)


def format_log_line(raw) -> str:
    """Plain-language diagnostic log line summarizing all active merged video filters."""
    cfg = clean_config(raw)
    eff = active_effective_filters(cfg)
    if not eff:
        return "[PeakCut] Video filters: active=[]"
    summaries: list[str] = []
    for fid in eff:
        if fid == "custom":
            summaries.append(_summarize_custom(cfg["configs"]["custom"]))
        elif fid == "anamorphic_glow":
            summaries.append(_summarize_anamorphic_glow(cfg["configs"]["anamorphic_glow"]))
        elif fid == "deep_glow_2":
            summaries.append(_summarize_deep_glow_2(cfg["configs"]["deep_glow_2"]))
        elif fid == "crisp_4k_cc":
            summaries.append(_summarize_crisp_4k_cc(cfg["configs"]["crisp_4k_cc"]))
        else:
            summaries.append(fid)
    return f"[PeakCut] Video filters: active=[{', '.join(eff)}] ({', '.join(summaries)})"


def _odd(n: int, lo: int, hi: int) -> int:
    v = max(lo, min(hi, int(round(n))))
    if v % 2 == 0:
        v = v + 1 if v < hi else v - 1
    return max(lo, min(hi, v))


def _hex_rgb01(h: str) -> tuple[float, float, float]:
    c = _hex(h, "FFFFFF")
    return (
        int(c[0:2], 16) / 255.0,
        int(c[2:4], 16) / 255.0,
        int(c[4:6], 16) / 255.0,
    )


def _build_custom_ffmpeg(
    c: dict, in_label: str, out_label: str, out_w: int, out_h: int, prefix: str = "vfc"
) -> str:
    """Build minimal native FFmpeg C/SIMD sub-filters for Custom (emitting only non-zero sliders)."""
    if is_filter_noop("custom", c):
        return ""

    strength = c["masterStrength"] / 100.0
    p = prefix
    parts: list[str] = []
    use_mix = strength < 0.999
    if use_mix:
        parts.append(f"[{in_label}]split=2[{p}_dry][{p}_in]")
        cur = f"{p}_in"
    else:
        cur = in_label

    chain: list[str] = []

    if abs(c["exposure"]) >= 0.001:
        gain = 2.0 ** c["exposure"]
        chain.append("format=gbrp")
        chain.append(
            f"lutrgb=r='clip(val*{gain:.4f},0,255)'"
            f":g='clip(val*{gain:.4f},0,255)'"
            f":b='clip(val*{gain:.4f},0,255)'"
        )

    if (
        c["brightness"] != 0
        or c["contrast"] != 0
        or c["saturation"] != 0
        or c["vibrance"] != 0
        or abs(c["gamma"] - 1.0) >= 0.001
    ):
        eq_ct = max(0.25, min(2.0, 1.0 + c["contrast"] / 100.0))
        eq_br = max(-0.5, min(0.5, c["brightness"] / 125.0))
        eq_sat = max(0.0, min(2.5, (1.0 + c["saturation"] / 100.0) * (1.0 + c["vibrance"] / 115.0)))
        eq_gm = max(0.5, min(2.0, c["gamma"]))
        chain.append(f"eq=contrast={eq_ct:.3f}:brightness={eq_br:.4f}:saturation={eq_sat:.3f}:gamma={eq_gm:.3f}")

    if (
        c["highlights"] != 0
        or c["shadows"] != 0
        or c["whites"] != 0
        or c["blacks"] != 0
        or c["fade"] != 0
    ):
        y0 = max(0.0, min(0.32, c["fade"] * 0.0045 + max(0, c["blacks"]) * 0.0022))
        y1 = max(max(y0 + 0.02, 0.04), min(0.48, 0.25 + c["shadows"] * 0.0036 + c["blacks"] * 0.0024 + c["fade"] * 0.0022))
        y2 = max(y1 + 0.03, min(0.65, 0.50 + (c["shadows"] + c["highlights"]) * 0.0008 + c["fade"] * 0.0008))
        y3 = max(y2 + 0.03, min(0.97, 0.75 + c["highlights"] * 0.0036 + c["whites"] * 0.0022))
        y4 = max(y3 + 0.02, min(1.0, 1.0 + min(0, c["highlights"]) * 0.0020 + c["whites"] * 0.0025))
        chain.append(f"curves=m='0/{y0:.3f} 0.25/{y1:.3f} 0.5/{y2:.3f} 0.75/{y3:.3f} 1/{y4:.3f}'")

    if c["temperature"] != 0 or c["tint"] != 0:
        temp = c["temperature"] / 50.0
        tnt = c["tint"] / 50.0
        rm = max(-0.45, min(0.45, temp * 0.22 + tnt * 0.08))
        gm = max(-0.45, min(0.45, -tnt * 0.22))
        bm = max(-0.45, min(0.45, -temp * 0.22 + tnt * 0.08))
        chain.append(
            f"colorbalance=rs={rm * 0.65:.4f}:gs={gm * 0.65:.4f}:bs={bm * 0.65:.4f}"
            f":rm={rm:.4f}:gm={gm:.4f}:bm={bm:.4f}"
            f":rh={rm * 0.55:.4f}:gh={gm * 0.55:.4f}:bh={bm * 0.55:.4f}"
        )

    if c["hue"] != 0:
        chain.append(f"hue=h={c['hue']}")

    if c["sharpness"] > 0:
        la = min(2.5, (c["sharpness"] / 100.0) * 1.35)
        chain.append(f"unsharp=lx=5:ly=5:la={la:.3f}:cx=3:cy=3:ca=0")
    if c["clarity"] != 0:
        ca_amt = max(-0.85, min(1.25, (c["clarity"] / 60.0) * 1.10))
        chain.append(f"unsharp=lx=11:ly=11:la={ca_amt:.3f}:cx=3:cy=3:ca=0")

    if c["vignette"] > 0:
        vig_ang = (c["vignette"] / 50.0) * 0.72
        chain.append(f"vignette=angle={vig_ang:.4f}")

    if not chain:
        return ""

    if use_mix:
        chain.append("format=gbrp")
        parts.append(f"[{cur}]{','.join(chain)}[{p}_wet]")
        parts.append(f"[{p}_dry]format=gbrp[{p}_dry_rgb]")
        parts.append(
            f"[{p}_wet][{p}_dry_rgb]blend=all_mode=normal:all_opacity={strength:.4f},"
            f"format=yuv420p,setsar=1[{out_label}]"
        )
    else:
        parts.append(f"[{cur}]{','.join(chain)},format=yuv420p,setsar=1[{out_label}]")

    return ";".join(parts)


def _build_anamorphic_glow_ffmpeg(
    ag: dict, in_label: str, out_label: str, out_w: int, out_h: int, prefix: str = "vfg"
) -> str:
    """Build the 4-stage native FFmpeg C/SIMD filtergraph for Anamorphic Glow."""
    if is_filter_noop("anamorphic_glow", ag):
        return ""

    strength = ag["masterStrength"] / 100.0
    out_w = max(16, int(out_w) & ~1)
    out_h = max(16, int(out_h) & ~1)
    p = prefix
    parts: list[str] = []

    use_mix = strength < 0.999
    if use_mix:
        parts.append(f"[{in_label}]split=2[{p}_dry][{p}_in]")
        cur = f"{p}_in"
    else:
        cur = in_label

    s1: list[str] = []
    contrast_f = max(0.5, min(1.8, 1.0 + ag["contrast"] / 100.0))
    sat_f = max(0.4, min(1.8, 1.0 + ag["vibrance"] / 100.0))
    bright_f = max(-0.15, min(0.15, ag["highlights"] * 0.001 + ag["blacks"] * 0.0012))
    if abs(contrast_f - 1.0) > 0.001 or abs(sat_f - 1.0) > 0.001 or abs(bright_f) > 0.001:
        s1.append(f"eq=contrast={contrast_f:.3f}:saturation={sat_f:.3f}:brightness={bright_f:.4f}")

    if ag["blacks"] != 0 or ag["highlights"] != 0:
        y0 = max(0.0, min(0.08, ag["blacks"] * 0.0025))
        y1 = max(0.08, min(0.42, 0.25 + ag["blacks"] * 0.0032))
        y2 = max(0.58, min(0.92, 0.75 + ag["highlights"] * 0.0032))
        y3 = max(0.92, min(1.0, 1.0 + min(0, ag["highlights"]) * 0.002))
        s1.append(f"curves=m='0/{y0:.3f} 0.25/{y1:.3f} 0.5/0.5 0.75/{y2:.3f} 1/{y3:.3f}'")

    if ag["coolShadowBalance"] > 0:
        cs = ag["coolShadowBalance"]
        rs = -cs * 0.0035
        gs = cs * 0.0008
        bs = cs * 0.0045
        s1.append(f"colorbalance=rs={rs:.4f}:gs={gs:.4f}:bs={bs:.4f}")

    if ag["sharpness"] > 0:
        fine_ms = _odd(round(ag["fineRadius"] * 2.0) + 1, 3, 11)
        thr_atten = max(0.45, 1.0 - ag["fineThreshold"] / 45.0)
        fine_amt = min(2.8, (ag["sharpness"] / 100.0) * 1.45 * thr_atten)
        s1.append(f"unsharp=lx={fine_ms}:ly={fine_ms}:la={fine_amt:.3f}:cx=3:cy=3:ca=0")

    if ag["clarity"] > 0:
        clar_ms = _odd(7 + round((ag["clarityRadius"] - 10) / 40.0 * 6.0), 7, 13)
        clar_amt = min(1.2, (ag["clarity"] / 100.0) * 1.35)
        s1.append(f"unsharp=lx={clar_ms}:ly={clar_ms}:la={clar_amt:.3f}:cx=3:cy=3:ca=0")

    s1.append("format=gbrp")

    has_glow = ag["glowIntensity"] > 0
    if has_glow:
        parts.append(f"[{cur}]{','.join(s1)},split=2[{p}_base][{p}_gsrc]")

        if out_w >= 640 and out_h >= 640:
            ds = 4 if ag["glowRadiusX"] >= 48 else 2
        elif out_w >= 320 and out_h >= 320:
            ds = 2
        else:
            ds = 1
        gw = max(16, (out_w // ds) & ~1)
        gh = max(16, (out_h // ds) & ~1)

        thr = ag["glowThreshold"] / 100.0
        sm = ag["glowSmooth"] / 100.0
        lo = max(12.0, min(244.0, (thr - sm * 0.5) * 255.0))
        hi = max(lo + 5.0, min(255.0, (thr + sm * 0.5) * 255.0))
        span = hi - lo
        iso_expr = (
            f"if(lte(val,{lo:.2f}),0,"
            f"if(gte(val,{hi:.2f}),val,"
            f"val*pow((val-{lo:.2f})/{span:.2f},2)*(3-2*(val-{lo:.2f})/{span:.2f})))"
        )
        iso_lut = f"lutrgb=r='{iso_expr}':g='{iso_expr}':b='{iso_expr}'"

        g_scale = gw / 1080.0
        sx = max(0.8, ag["glowRadiusX"] * g_scale * 0.65)
        sy = max(0.25, ag["glowRadiusY"] * g_scale * 0.50)
        if ag["glowRadiusX"] > ag["glowRadiusY"] and sx < sy * 1.5:
            sx = max(sx, sy * 1.5)

        rb_mix = ag["roundBloomMix"] / 100.0
        if rb_mix > 0.005:
            parts.append(f"[{p}_gsrc]scale={gw}:{gh}:flags=bilinear,{iso_lut},split=2[{p}_gh][{p}_gr]")
            parts.append(f"[{p}_gh]gblur=sigma={sx:.2f}:sigmaV={sy:.2f}:steps=2[{p}_bh]")
            sr = max(0.8, min(sx * 0.35, max(sy * 2.0, 4.5 * g_scale)))
            parts.append(f"[{p}_gr]gblur=sigma={sr:.2f}:sigmaV={sr:.2f}:steps=2[{p}_br]")
            rb_op = max(0.01, min(0.55, rb_mix * 0.45))
            glow_pre = f"[{p}_bh][{p}_br]blend=all_mode=addition:all_opacity={rb_op:.4f}"
        else:
            parts.append(f"[{p}_gsrc]scale={gw}:{gh}:flags=bilinear,{iso_lut},gblur=sigma={sx:.2f}:sigmaV={sy:.2f}:steps=2[{p}_bh]")
            glow_pre = f"[{p}_bh]"

        tr, tg, tb = _hex_rgb01(ag["glowTintColor"])
        ts = ag["glowTintStrength"] / 100.0
        g_gain = (ag["glowIntensity"] / 100.0) * 1.45
        gr = g_gain * ((1.0 - ts) + ts * tr)
        gg = g_gain * ((1.0 - ts) + ts * tg)
        gb = g_gain * ((1.0 - ts) + ts * tb)
        gain_lut = (
            f"lutrgb=r='clip(val*{gr:.4f},0,255)'"
            f":g='clip(val*{gg:.4f},0,255)'"
            f":b='clip(val*{gb:.4f},0,255)'"
        )
        sep = "" if glow_pre.endswith("]") else ","
        parts.append(f"{glow_pre}{sep}{gain_lut},scale={out_w}:{out_h}:flags=bilinear[{p}_glow]")

        ff_blend = "addition" if ag["blendMode"] == "add" else "screen"
        post: list[str] = [f"blend=all_mode={ff_blend}"]
        if ag["vignette"] > 0:
            vig_ang = (ag["vignette"] / 40.0) * 0.62
            post.append(f"vignette=angle={vig_ang:.4f}")
        if use_mix:
            parts.append(f"[{p}_base][{p}_glow]{','.join(post)}[{p}_wet]")
            parts.append(f"[{p}_dry]format=gbrp[{p}_dry_rgb]")
            parts.append(
                f"[{p}_wet][{p}_dry_rgb]blend=all_mode=normal:all_opacity={strength:.4f},"
                f"format=yuv420p,setsar=1[{out_label}]"
            )
        else:
            parts.append(
                f"[{p}_base][{p}_glow]{','.join(post)},format=yuv420p,setsar=1[{out_label}]"
            )
    else:
        if ag["vignette"] > 0:
            vig_ang = (ag["vignette"] / 40.0) * 0.62
            s1.append(f"vignette=angle={vig_ang:.4f}")
        if use_mix:
            parts.append(f"[{cur}]{','.join(s1)}[{p}_wet]")
            parts.append(f"[{p}_dry]format=gbrp[{p}_dry_rgb]")
            parts.append(
                f"[{p}_wet][{p}_dry_rgb]blend=all_mode=normal:all_opacity={strength:.4f},"
                f"format=yuv420p,setsar=1[{out_label}]"
            )
        else:
            parts.append(f"[{cur}]{','.join(s1)},format=yuv420p,setsar=1[{out_label}]")

    return ";".join(parts)


def _dg2_post_lut_expr(exposure: float, scene_gamma: float, tm_op: str, tm_mix: float) -> str:
    """Bit-depth-safe (16-bit maxval) linear exposure + optional tone mapping + linear->sRGB LUT."""
    gain = max(0.0, exposure * 2.15)
    inv_g = 1.0 / max(1.0, scene_gamma)
    x = f"((val/maxval)*{gain:.4f})"
    if tm_op == "none" or tm_mix <= 0.001:
        return f"clip(maxval*pow(clip({x},0,1),{inv_g:.4f}),0,maxval)"
    if tm_op == "reinhard":
        tm = f"({x}/(1+{x}))"
    elif tm_op == "aces":
        tm = f"clip(({x}*(2.51*{x}+0.03))/({x}*(2.43*{x}+0.59)+0.14),0,1)"
    else:  # soft_clip
        tm = f"(1-exp(-{x}*1.45))"
    if tm_mix >= 0.999:
        m = tm
    else:
        m = f"(clip({x},0,1)*{1.0 - tm_mix:.4f}+{tm}*{tm_mix:.4f})"
    return f"clip(maxval*pow(clip({m},0,1),{inv_g:.4f}),0,maxval)"


def _build_deep_glow_2_ffmpeg(
    dg: dict, in_label: str, out_label: str, out_w: int, out_h: int, prefix: str = "vfd"
) -> str:
    """Build 100% native FFmpeg C/SIMD 16-bit anti-banded multi-octave Deep Glow 2 filtergraph.

    Runs the entire linear-light threshold -> multi-octave gblur (steps=4) -> exposure/tone-map ->
    bicubic upscale -> composite path in 16-bit planar RGB (``gbrp16le``, 65,536 levels/channel),
    finishing with error-diffusion dithering (``sws_dither=ed``) into ``yuv420p`` to eliminate
    dark-area banding and rectangular box halo artifacts.

    Always exports Final Result (preview-only ``view`` is ignored during MP4 export).
    """
    if is_filter_noop("deep_glow_2", dg):
        return ""

    strength = dg["masterStrength"] / 100.0
    out_w = max(16, int(out_w) & ~1)
    out_h = max(16, int(out_h) & ~1)
    p = prefix
    parts: list[str] = []
    dither_out = "scale=flags=bicubic+accurate_rnd+full_chroma_int:sws_dither=ed,format=yuv420p,setsar=1"

    use_mix = strength < 0.999
    if use_mix:
        parts.append(f"[{in_label}]format=gbrp16le,split=2[{p}_dry][{p}_in]")
        cur = f"{p}_in"
    else:
        cur = in_label

    # Source opacity scaling on base when < 100%
    has_glow = dg["exposure"] > 0.001
    so = dg["sourceOpacity"] / 100.0
    if not has_glow:
        src_lut = f"lutrgb=r='val*{so:.4f}':g='val*{so:.4f}':b='val*{so:.4f}'"
        if use_mix:
            parts.append(f"[{cur}]{src_lut}[{p}_wet]")
            parts.append(
                f"[{p}_wet][{p}_dry]blend=all_mode=normal:all_opacity={strength:.4f},"
                f"{dither_out}[{out_label}]"
            )
        else:
            parts.append(f"[{cur}]format=gbrp16le,{src_lut},{dither_out}[{out_label}]")
        return ";".join(parts)

    if use_mix:
        parts.append(f"[{cur}]split=2[{p}_base0][{p}_gsrc]")
    else:
        parts.append(f"[{cur}]format=gbrp16le,split=2[{p}_base0][{p}_gsrc]")

    if so < 0.999:
        parts.append(
            f"[{p}_base0]lutrgb=r='val*{so:.4f}':g='val*{so:.4f}':b='val*{so:.4f}'[{p}_base]"
        )
        base_lbl = f"{p}_base"
    else:
        base_lbl = f"{p}_base0"

    # Sensible resolution downsampling by Quality Preset (Low=1/4, Medium=1/3, High=1/2, >=64px)
    q = dg["qualityPreset"]
    ds = 4 if q == "low" else (2 if q == "high" else 3)
    gw = min(out_w, max(64, (out_w // ds) & ~1))
    gh = min(out_h, max(64, (out_h // ds) & ~1))

    # Step 1: Bicubic downscale + optional Saturation Bias + 16-bit soft-knee Threshold + Linear Gamma
    gprep: list[str] = [f"scale={gw}:{gh}:flags=bicubic"]
    if dg["saturationBias"] > 0:
        sb = 1.0 + (dg["saturationBias"] / 100.0) * 0.95
        gprep.append(f"eq=saturation={sb:.3f}")
        gprep.append("format=gbrp16le")

    gamma = dg["sceneGamma"]
    thr = dg["threshold"] / 100.0
    sm = dg["thresholdSmooth"] / 100.0
    u = "(val/maxval)"
    if dg["threshold"] == 0 and dg["thresholdSmooth"] == 0:
        lin_expr = f"maxval*pow({u},{gamma:.3f})"
    else:
        lo_n = max(0.0, min(0.98, thr - sm * 0.5))
        hi_n = max(lo_n + 0.01, min(1.0, thr + sm * 0.5))
        span_n = hi_n - lo_n
        lin_expr = (
            f"if(lte({u},{lo_n:.4f}),0,"
            f"if(gte({u},{hi_n:.4f}),maxval*pow({u},{gamma:.3f}),"
            f"maxval*pow({u},{gamma:.3f})*pow(({u}-{lo_n:.4f})/{span_n:.4f},2)*(3-2*({u}-{lo_n:.4f})/{span_n:.4f})))"
        )
    gprep.append(f"lutrgb=r='{lin_expr}':g='{lin_expr}':b='{lin_expr}'")

    # Optional Angle rotation (zero cost when OFF; keep 16-bit gbrp16le)
    use_angle = bool(dg["enableAngle"]) and abs(dg["angle"]) > 0.5
    if use_angle:
        rad_a = math.radians(dg["angle"])
        gprep.append(f"rotate={rad_a:.5f}:c=black@0:bilinear=1")
        gprep.append("format=gbrp16le")

    parts.append(f"[{p}_gsrc]{','.join(gprep)}[{p}_gp]")

    # Step 2: 16-bit Multi-Octave Smooth Gaussian Blur (steps=4) + Optional Glow Aberration
    g_scale = gw / 1080.0
    ar = max(0.2, min(5.0, dg["aspectRatio"]))
    ar_x = math.sqrt(ar)
    ar_y = 1.0 / ar_x
    base_sig = max(0.35, dg["radius"] * g_scale * 0.34)
    sx = max(0.25, base_sig * ar_x)
    sy = max(0.25, base_sig * ar_y)
    mode = dg["glowMode"]

    if dg["radius"] < 2:
        blur_lbl = f"{p}_gp"
    elif dg["enableGlowAberration"]:
        # Authentic 16-bit per-channel radius dispersion (extractplanes on gbrp16le -> gray16le)
        parts.append(f"[{p}_gp]format=gbrp16le,extractplanes=r+g+b[{p}_pr][{p}_pg][{p}_pb]")
        ch_muls = (
            ("r", dg["multiplyRed"] / 100.0),
            ("g", dg["multiplyGreen"] / 100.0),
            ("b", dg["multiplyBlue"] / 100.0),
        )
        for ch, mul in ch_muls:
            cx = max(0.25, sx * mul)
            cy = max(0.25, sy * mul)
            if mode == "gaussian":
                parts.append(f"[{p}_p{ch}]gblur=sigma={cx:.2f}:sigmaV={cy:.2f}:steps=4[{p}_b{ch}]")
            else:
                if mode == "inverse_square":
                    m1, w1, m2, w2 = 0.20, 0.56, 1.32, 0.44
                else:
                    m1, w1, m2, w2 = 0.28, 0.46, 1.28, 0.54
                parts.append(f"[{p}_p{ch}]split=2[{p}_p{ch}1][{p}_p{ch}2]")
                parts.append(
                    f"[{p}_p{ch}1]gblur=sigma={max(0.25, cx * m1):.2f}:sigmaV={max(0.25, cy * m1):.2f}:steps=4[{p}_b{ch}1]"
                )
                parts.append(
                    f"[{p}_p{ch}2]gblur=sigma={max(0.25, cx * m2):.2f}:sigmaV={max(0.25, cy * m2):.2f}:steps=4[{p}_b{ch}2]"
                )
                parts.append(f"[{p}_b{ch}1][{p}_b{ch}2]mix=inputs=2:weights='{w1:.3f} {w2:.3f}'[{p}_b{ch}]")
        parts.append(f"[{p}_bg][{p}_bb][{p}_br]mergeplanes=0x001020:gbrp16le[{p}_bmerged]")
        blur_lbl = f"{p}_bmerged"
    elif mode == "gaussian":
        parts.append(f"[{p}_gp]gblur=sigma={sx:.2f}:sigmaV={sy:.2f}:steps=4[{p}_bgau]")
        blur_lbl = f"{p}_bgau"
    else:
        # Smooth 3-octave overlapping Gaussian pyramid (tight, mid, wide) in 16-bit with steps=4
        if mode == "inverse_square":
            octs = (
                (0.15, 0.48),
                (0.48, 0.32),
                (1.42, 0.20),
            )
        else:  # exponential
            octs = (
                (0.22, 0.36),
                (0.62, 0.36),
                (1.48, 0.28),
            )
        n_oct = len(octs)
        split_outs = "".join(f"[{p}_o{i}]" for i in range(n_oct))
        parts.append(f"[{p}_gp]split={n_oct}{split_outs}")
        for i, (mul, wt) in enumerate(octs):
            ox = max(0.25, sx * mul)
            oy = max(0.25, sy * mul)
            parts.append(
                f"[{p}_o{i}]gblur=sigma={ox:.2f}:sigmaV={oy:.2f}:steps=4,"
                f"lutrgb=r='clip(val*{wt:.3f},0,maxval)':g='clip(val*{wt:.3f},0,maxval)':b='clip(val*{wt:.3f},0,maxval)'[{p}_bo{i}]"
            )
        parts.append(f"[{p}_bo0][{p}_bo1]blend=all_mode=addition[{p}_bs01]")
        parts.append(f"[{p}_bs01][{p}_bo2]blend=all_mode=addition[{p}_bsum]")
        blur_lbl = f"{p}_bsum"

    # Step 3: Optional inverse Angle rotation + 16-bit Exposure/ToneMap/sRGB + Bicubic Upscale
    post_glow: list[str] = []
    if use_angle:
        rad_a = math.radians(dg["angle"])
        post_glow.append(f"rotate={-rad_a:.5f}:c=black@0:bilinear=1")
        post_glow.append("format=gbrp16le")
    post_expr = _dg2_post_lut_expr(dg["exposure"], gamma, dg["toneMapping"], dg["toneMappingMix"] / 100.0)
    post_glow.append(f"lutrgb=r='{post_expr}':g='{post_expr}':b='{post_expr}'")
    post_glow.append(f"scale={out_w}:{out_h}:flags=bicubic")

    # Step 4: Optional Pixel Aberration on 16-bit glow buffer only (zero cost when OFF)
    if dg["enablePixelAberration"] and dg["pixelOffset"] > 0.05:
        px = max(1, int(round(dg["pixelOffset"] * (out_w / 1080.0))))
        ch_mode = dg["aberrationChannels"]
        if ch_mode == "red_green":
            sh_args = f"rh={px}:gh={-px}"
        elif ch_mode == "green_blue":
            sh_args = f"gh={px}:bh={-px}"
        else:
            sh_args = f"rh={px}:bh={-px}"
        post_glow.append(f"rgbashift={sh_args}")

    parts.append(f"[{blur_lbl}]{','.join(post_glow)}[{p}_glow]")

    # Step 5: 16-bit Composite onto source + optional Master Strength mix + Error-Diffusion Dither -> yuv420p
    bm = dg["blendMode"]
    if bm == "normal":
        comp_seg = f"[{p}_glow][{base_lbl}]blend=all_mode=normal:all_opacity=0.80"
    else:
        ff_bm = "addition" if bm == "add" else ("lighten" if bm == "lighten" else "screen")
        comp_seg = f"[{base_lbl}][{p}_glow]blend=all_mode={ff_bm}"

    if use_mix:
        parts.append(f"{comp_seg}[{p}_wet]")
        parts.append(
            f"[{p}_wet][{p}_dry]blend=all_mode=normal:all_opacity={strength:.4f},"
            f"{dither_out}[{out_label}]"
        )
    else:
        parts.append(f"{comp_seg},{dither_out}[{out_label}]")

    return ";".join(parts)


def _crisp_tone_lut_expr(
    brightness: int,
    contrast: int,
    exposure: float,
    shadows_tone: int,
    midtones_tone: int,
    highlights_tone: int,
    ch_gain: float = 1.0,
) -> str:
    """Build 16-bit maxval-normalized FFmpeg lutrgb expression matching modern AE Brightness/Contrast + Lumetri Tone.

    Preserves true black (0.0) and white (1.0) anchor points so dark backgrounds stay deep and punchy
    while midtones lift cleanly with zero milky grey washout.
    """
    u = "(val/maxval)"
    expr = u
    # Stage 2a: Modern AE Brightness (anchor-preserving midtone lift curve)
    if brightness != 0:
        b = brightness / 100.0
        expr = f"clip({expr}+{b * 0.42:.5f}*{expr}*(1-{expr})*(1+0.35*(1-{expr})),0,1)"
    # Stage 2b: Modern AE Contrast (anchor-preserving smooth S-curve)
    if contrast != 0:
        ct = contrast / 100.0
        expr = f"clip({expr}+{ct * 0.75:.5f}*{expr}*(1-{expr})*(2*{expr}-1),0,1)"
    # Stage 3a: Lumetri Exposure EV (gamma-safe linear exposure: x * 2^(EV / 2.2))
    if abs(exposure) >= 0.001:
        ev_gain = 2.0 ** (exposure / 2.2)
        expr = f"clip({expr}*{ev_gain:.5f},0,1)"
    # Stage 3b: Compact Tonal Balance (Shadows / Midtones / Highlights — all anchor-preserving)
    if shadows_tone != 0:
        sh = shadows_tone * 0.0065
        expr = f"clip({expr}+{sh:.5f}*pow(1-{expr},2)*{expr},0,1)"
    if midtones_tone != 0:
        md = midtones_tone * 0.0045
        expr = f"clip({expr}+{md:.5f}*4*{expr}*(1-{expr}),0,1)"
    if highlights_tone != 0:
        hi = highlights_tone * 0.0065
        expr = f"clip({expr}+{hi:.5f}*pow({expr},2)*(1-{expr}),0,1)"
    # Stage 3c: Color Temp channel gain (R/B warm-cool balance)
    if abs(ch_gain - 1.0) >= 0.0005:
        expr = f"clip({expr}*{ch_gain:.5f},0,1)"
    return f"clip(maxval*{expr},0,maxval)"


def _build_crisp_4k_cc_ffmpeg(
    cc: dict, in_label: str, out_label: str, out_w: int, out_h: int, prefix: str = "vfcc"
) -> str:
    """Build 6-stage 100% native FFmpeg C/SIMD pipeline for 4K Crisp CC with zero banding.

    Stage 1: Dual Oversharpen (fine 5x5 unsharp + wide unsharp mask)
    Stage 2 & 3: 16-bit gbrp16le Modern AE Brightness/Contrast + Lumetri Exposure/Tonal Balance/Temp + Saturation/Vibrance
    Stage 4: 16-bit gbrp16le Subtle Polish Glow (1/3 downsample, gblur steps=4, bicubic upscale, screen blend)
    Stage 5: CC Vignette (smooth radial framing with dither=1)
    Stage 6: Master Strength mix + error-diffusion dither -> yuv420p
    """
    if is_filter_noop("crisp_4k_cc", cc):
        return ""

    p = prefix
    strength = cc["masterStrength"] / 100.0
    use_mix = strength < 0.995
    parts: list[str] = []

    if use_mix:
        parts.append(f"[{in_label}]split=2[{p}_dry][{p}_in]")
        cur_lbl = f"{p}_in"
    else:
        cur_lbl = in_label

    # Stage 1: Dual Oversharpen on native luma (fast C/SIMD, zero colorspace overhead)
    st1: list[str] = []
    if cc["sharpenAmount"] > 0:
        fine_amt = min(3.5, cc["sharpenAmount"] * 0.055)
        st1.append(f"unsharp=5:5:{fine_amt:.3f}:3:3:0.0")
    if cc["unsharpAmount"] > 0:
        usm_m = _odd(int(round(cc["unsharpRadius"] * (out_w / 1080.0) * 0.9)) + 3, 5, 13)
        usm_amt = min(2.5, cc["unsharpAmount"] * 0.022)
        st1.append(f"unsharp={usm_m}:{usm_m}:{usm_amt:.3f}:3:3:0.0")

    # Enter 16-bit planar RGB (gbrp16le) for zero-banding Stages 2, 3, and 4
    st23: list[str] = st1 + ["format=gbrp16le"]

    # Stage 2 + Stage 3a/b/c: Modern AE Brightness & Contrast + Lumetri Exposure/Tonal Balance/Temp
    need_tone_lut = (
        cc["brightness"] != 0
        or cc["contrast"] != 0
        or abs(cc["exposure"]) >= 0.001
        or cc["shadowsTone"] != 0
        or cc["midtonesTone"] != 0
        or cc["highlightsTone"] != 0
        or cc["colorTemp"] != 0
    )
    if need_tone_lut:
        r_gain = 1.0 + cc["colorTemp"] * 0.0045
        b_gain = 1.0 - cc["colorTemp"] * 0.0045
        r_expr = _crisp_tone_lut_expr(
            cc["brightness"], cc["contrast"], cc["exposure"],
            cc["shadowsTone"], cc["midtonesTone"], cc["highlightsTone"], r_gain,
        )
        g_expr = _crisp_tone_lut_expr(
            cc["brightness"], cc["contrast"], cc["exposure"],
            cc["shadowsTone"], cc["midtonesTone"], cc["highlightsTone"], 1.0,
        )
        b_expr = _crisp_tone_lut_expr(
            cc["brightness"], cc["contrast"], cc["exposure"],
            cc["shadowsTone"], cc["midtonesTone"], cc["highlightsTone"], b_gain,
        )
        st23.append(f"lutrgb=r='{r_expr}':g='{g_expr}':b='{b_expr}'")

    # Stage 3d: 16-bit Rec.709 Saturation via colorchannelmixer (stays in gbrp16le)
    if cc["saturation"] != 0:
        s = max(0.0, 1.0 + cc["saturation"] / 100.0)
        wr, wg, wb = 0.2126, 0.7152, 0.0722
        rr = wr + (1.0 - wr) * s
        rg = wg * (1.0 - s)
        rb = wb * (1.0 - s)
        gr = wr * (1.0 - s)
        gg = wg + (1.0 - wg) * s
        gb = wb * (1.0 - s)
        br = wr * (1.0 - s)
        bg = wg * (1.0 - s)
        bb = wb + (1.0 - wb) * s
        st23.append(
            f"colorchannelmixer=rr={rr:.4f}:rg={rg:.4f}:rb={rb:.4f}:"
            f"gr={gr:.4f}:gg={gg:.4f}:gb={gb:.4f}:"
            f"br={br:.4f}:bg={bg:.4f}:bb={bb:.4f}"
        )

    # Stage 3e: Skin-safe Vibrance (stays in 16-bit gbrp16le)
    if cc["vibrance"] != 0:
        vib = max(-2.0, min(2.0, cc["vibrance"] * 0.01))
        st23.append(f"vibrance=intensity={vib:.3f}")

    # Stage 4: Subtle Polish Glow in 16-bit gbrp16le (ONLY when glowIntensity > 0 and glowRadius > 0)
    use_glow = cc["glowIntensity"] > 0.001 and cc["glowRadius"] > 0
    dither_out = "scale=flags=bicubic+accurate_rnd+full_chroma_int:sws_dither=ed,format=yuv420p,setsar=1"

    if use_glow:
        parts.append(f"[{cur_lbl}]{','.join(st23)},split=2[{p}_base][{p}_gsrc]")
        gw = max(64, (int(round(out_w / 3)) // 2) * 2)
        gh = max(64, (int(round(out_h / 3)) // 2) * 2)
        g_sig = max(0.5, cc["glowRadius"] * (gw / 1080.0) * 0.48)
        # Soft highlight knee (0.42..0.95) in linear-like space so shadows stay completely clean
        u = "(val/maxval)"
        g_in = (
            f"if(lte({u},0.42),0,"
            f"if(gte({u},0.95),maxval*pow({u},2.0),"
            f"maxval*pow({u},2.0)*pow(({u}-0.42)/0.53,2)*(3-2*({u}-0.42)/0.53)))"
        )
        # Return from linear-like glow to sRGB scaled cleanly by subtle glowIntensity
        g_int = cc["glowIntensity"] * 1.15
        g_out = f"clip(maxval*{g_int:.4f}*pow(max(0,{u}),0.5),0,maxval)"
        parts.append(
            f"[{p}_gsrc]scale={gw}:{gh}:flags=bicubic,"
            f"lutrgb=r='{g_in}':g='{g_in}':b='{g_in}',"
            f"gblur=sigma={g_sig:.2f}:steps=4,"
            f"lutrgb=r='{g_out}':g='{g_out}':b='{g_out}',"
            f"scale={out_w}:{out_h}:flags=bicubic[{p}_glow]"
        )
        parts.append(f"[{p}_base][{p}_glow]blend=all_mode=screen,{dither_out}[{p}_s4]")
        post_lbl = f"{p}_s4"
    else:
        parts.append(f"[{cur_lbl}]{','.join(st23)},{dither_out}[{p}_s4]")
        post_lbl = f"{p}_s4"

    # Stage 5: CC Vignette (smooth radial framing with dither=1, zero center blackout)
    tail: list[str] = []
    if cc["vignetteAmount"] > 0:
        amt_eff = math.sqrt(cc["vignetteAmount"] / 100.0)
        fov = max(0.0, min(1.0, (cc["angleOfView"] - 5.0) / 85.0))
        vig_rad = max(0.04, min(1.38, amt_eff * (0.62 + 0.55 * fov)))
        tail.append(f"vignette=angle={vig_rad:.4f}:dither=1:eval=init")

    # Stage 6: Master Strength mix (zero extra pass when 100%)
    if use_mix:
        if tail:
            parts.append(f"[{post_lbl}]{','.join(tail)}[{p}_wet]")
            wet_lbl = f"{p}_wet"
        else:
            wet_lbl = post_lbl
        parts.append(
            f"[{wet_lbl}][{p}_dry]blend=all_mode=normal:all_opacity={strength:.4f},format=yuv420p,setsar=1[{out_label}]"
        )
    else:
        if tail:
            parts.append(f"[{post_lbl}]{','.join(tail)},format=yuv420p,setsar=1[{out_label}]")
        else:
            # Rename final label directly without extra filter
            parts[-1] = parts[-1].rsplit(f"[{post_lbl}]", 1)[0] + f"[{out_label}]"

    return ";".join(parts)


def build_ffmpeg_filter(
    vf_cfg, in_label: str, out_label: str, out_w: int, out_h: int
) -> str:
    """Chain every active non-noop video filter sequentially in one native FFmpeg filter_complex segment."""
    cfg = clean_config(vf_cfg)
    eff = active_effective_filters(cfg)
    if not eff:
        return ""

    segments: list[str] = []
    total = len(eff)
    for idx, fid in enumerate(eff):
        step_in = in_label if idx == 0 else f"vfs_{idx - 1}"
        step_out = out_label if idx == total - 1 else f"vfs_{idx}"
        prefix = f"vf{idx}"
        seg = ""
        if fid == "custom":
            seg = _build_custom_ffmpeg(
                cfg["configs"]["custom"], step_in, step_out, out_w, out_h, prefix=prefix
            )
        elif fid == "anamorphic_glow":
            seg = _build_anamorphic_glow_ffmpeg(
                cfg["configs"]["anamorphic_glow"], step_in, step_out, out_w, out_h, prefix=prefix
            )
        elif fid == "deep_glow_2":
            seg = _build_deep_glow_2_ffmpeg(
                cfg["configs"]["deep_glow_2"], step_in, step_out, out_w, out_h, prefix=prefix
            )
        elif fid == "crisp_4k_cc":
            seg = _build_crisp_4k_cc_ffmpeg(
                cfg["configs"]["crisp_4k_cc"], step_in, step_out, out_w, out_h, prefix=prefix
            )
        if seg:
            segments.append(seg)

    if not segments:
        return ""
    return ";".join(segments) + ";"
