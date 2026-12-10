"""End-to-end verification tests for:
  1. Multi-filter stackable Filter tab: Custom (Slot 1) + Anamorphic Glow (Slot 2) + Deep Glow 2 (Slot 3)
  2. Crimson Light Sweep top editorial serif font tile fix (Cinzel Bold, Libre Baskerville, Times New Roman, etc.)
  3. 22/22 Font & Feature Preservation Audit
  4. Real FFmpeg merged-stack pixel proofs (Anamorphic Glow, Custom + Anamorphic Glow, Deep Glow 2 Exponential + Glow Aberration + Merged Custom + Deep Glow 2)

Runs with pure Python stdlib + ffmpeg + node (no Pillow/NumPy required).
"""
import atexit
import contextlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# Isolated temporary PEAKCUT_DATA before importing studio modules
_TMP_ROOT = Path(tempfile.mkdtemp(prefix="pk_vf_test_"))
atexit.register(shutil.rmtree, _TMP_ROOT, ignore_errors=True)
os.environ["PEAKCUT_DATA"] = str(_TMP_ROOT / "data")
os.environ["DATABASE_URL"] = ""

HAS_FULL_ENV = True
for _dep in ("PIL", "numpy", "sqlalchemy"):
    try:
        __import__(_dep)
    except ImportError:
        HAS_FULL_ENV = False
        break

if not HAS_FULL_ENV:
    if "PIL" not in sys.modules:
        pil_mod = types.ModuleType("PIL")
        img_mod = types.ModuleType("PIL.Image")
        draw_mod = types.ModuleType("PIL.ImageDraw")
        font_mod = types.ModuleType("PIL.ImageFont")
        filt_mod = types.ModuleType("PIL.ImageFilter")

        class _StubFont:
            def __init__(self, size):
                self.size = size

            def getmetrics(self):
                return (int(self.size * 0.8), int(self.size * 0.2))

            def getlength(self, s):
                return float(len(s) * self.size * 0.58)

            def getbbox(self, s):
                return (0, int(self.size * 0.12), int(self.getlength(s)), int(self.size * 0.85))

        font_mod.truetype = lambda path, size: _StubFont(size)
        pil_mod.Image = img_mod
        pil_mod.ImageDraw = draw_mod
        pil_mod.ImageFont = font_mod
        pil_mod.ImageFilter = filt_mod
        sys.modules["PIL"] = pil_mod
        sys.modules["PIL.Image"] = img_mod
        sys.modules["PIL.ImageDraw"] = draw_mod
        sys.modules["PIL.ImageFont"] = font_mod
        sys.modules["PIL.ImageFilter"] = filt_mod

    if "numpy" not in sys.modules:
        sys.modules["numpy"] = types.ModuleType("numpy")

    if "studio.media" not in sys.modules:
        media_stub = types.ModuleType("studio.media")
        media_stub.NO_WINDOW = 0

        def _stub_run(cmd, cwd=None, timeout=None, check=True):
            return subprocess.run(
                cmd, cwd=cwd, timeout=timeout, check=check,
                capture_output=True, text=True,
            )

        media_stub.run = _stub_run
        sys.modules["studio.media"] = media_stub

    if "studio.split" not in sys.modules:
        sys.modules["studio.split"] = types.ModuleType("studio.split")

    if "studio.db" not in sys.modules:
        db_stub = types.ModuleType("studio.db")
        db_stub.templates = None
        db_stub.users = None
        db_stub.engine = None
        sys.modules["studio.db"] = db_stub

    if "sqlalchemy" not in sys.modules:
        sa_stub = types.ModuleType("sqlalchemy")
        sa_stub.and_ = lambda *a: a
        sa_stub.delete = lambda *a: None
        sa_stub.insert = lambda *a: None
        sa_stub.select = lambda *a: None
        sa_stub.update = lambda *a: None
        sys.modules["sqlalchemy"] = sa_stub

from studio import config, render, templates, video_filters  # noqa: E402

EXPECTED_FONTS = [
    "Poppins ExtraBold", "Poppins Black", "Anton", "Archivo Black", "Bebas Neue",
    "Bangers", "Luckiest Guy", "Lilita One", "Titan One", "Permanent Marker", "Righteous",
    "Akira Expanded Super Bold", "Authentica", "Autography", "Bebas Kai",
    "C059 Bold", "C059 Roman", "Clust", "Cluts PERSONAL USED", "Handwind",
    "Sharpen", "Sign Style DEMO",
]


def _read_frame_rgb(video_path: Path, w: int, h: int, t: float = 0.4) -> bytes:
    cmd = [
        "ffmpeg", "-v", "error", "-ss", f"{t:.2f}", "-i", str(video_path),
        "-frames:v", "1", "-vf", f"scale={w}:{h}", "-pix_fmt", "rgb24", "-f", "rawvideo", "-",
    ]
    p = subprocess.run(cmd, capture_output=True, check=True)
    expected = w * h * 3
    assert len(p.stdout) == expected, f"Expected {expected} RGB bytes, got {len(p.stdout)}"
    return p.stdout


def _rect_mean_luma(buf: bytes, w: int, x0: int, y0: int, x1: int, y1: int) -> float:
    total = 0.0
    count = 0
    for y in range(y0, y1):
        row = y * w * 3
        for x in range(x0, x1):
            i = row + x * 3
            r, g, b = buf[i], buf[i + 1], buf[i + 2]
            total += 0.2126 * r + 0.7152 * g + 0.0722 * b
            count += 1
    return total / max(1, count)


def _rect_mean_rgb(buf: bytes, w: int, x0: int, y0: int, x1: int, y1: int) -> tuple[float, float, float]:
    sr = sg = sb = 0.0
    count = 0
    for y in range(y0, y1):
        row = y * w * 3
        for x in range(x0, x1):
            i = row + x * 3
            sr += buf[i]
            sg += buf[i + 1]
            sb += buf[i + 2]
            count += 1
    n = max(1, count)
    return (sr / n, sg / n, sb / n)


def _extract_main_script() -> str:
    html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
    scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, flags=re.S)
    assert scripts, "No inline <script> block found in web/index.html"
    return max(scripts, key=len)


def test_registry_stacking_noop_and_legacy_hydration():
    # 1. Registry order: Custom (Slot 1), Anamorphic Glow (Slot 2), Deep Glow 2 (Slot 3), 4K Crisp CC (Slot 4)
    assert list(video_filters.FILTERS.keys()) == ["custom", "anamorphic_glow", "deep_glow_2", "crisp_4k_cc"], (
        f"Expected ['custom', 'anamorphic_glow', 'deep_glow_2', 'crisp_4k_cc'], got {list(video_filters.FILTERS.keys())}"
    )
    assert video_filters.FILTERS == {
        "custom": "Custom",
        "anamorphic_glow": "Anamorphic Glow",
        "deep_glow_2": "Deep Glow 2",
        "crisp_4k_cc": "4K Crisp CC",
    }

    # 2. Defaults & neutral no-op detection
    d = video_filters.default_config()
    assert d["active"] == []
    assert d["configs"]["custom"] == {
        "masterStrength": 100,
        "exposure": 0.0,
        "brightness": 0,
        "contrast": 0,
        "saturation": 0,
        "vibrance": 0,
        "highlights": 0,
        "shadows": 0,
        "whites": 0,
        "blacks": 0,
        "gamma": 1.0,
        "fade": 0,
        "temperature": 0,
        "tint": 0,
        "hue": 0,
        "sharpness": 0,
        "clarity": 0,
        "vignette": 0,
    }
    assert video_filters.is_default_config(d) is True
    assert video_filters.is_active(d) is False
    assert video_filters.is_filter_noop("custom", d["configs"]["custom"]) is True
    assert video_filters.is_filter_noop("anamorphic_glow", d["configs"]["anamorphic_glow"]) is False
    assert video_filters.build_ffmpeg_filter(d, "v0", "vf0", 1080, 1920) == ""

    # Ticked Custom with neutral sliders => effective no-op, empty FFmpeg filtergraph
    neutral_custom_ticked = {"active": ["custom"]}
    assert video_filters.is_active(neutral_custom_ticked) is False
    assert video_filters.build_ffmpeg_filter(neutral_custom_ticked, "v0", "vf0", 1080, 1920) == ""

    # Minimal sub-filter emission for Custom: exposure-only emits ONLY lutrgb (no eq/curves/hue/unsharp/vignette)
    exp_only = {"active": ["custom"], "configs": {"custom": {"exposure": 0.60}}}
    ff_exp = video_filters.build_ffmpeg_filter(exp_only, "v0", "vf0", 1080, 1920)
    assert "lutrgb=" in ff_exp
    for skipped in ("eq=", "curves=", "colorbalance=", "hue=", "unsharp=", "vignette="):
        assert skipped not in ff_exp, f"Exposure-only custom filter should not emit {skipped}: {ff_exp}"

    # 3. Legacy single-filter backward compatibility
    leg_none = video_filters.clean_config({"id": "none"})
    assert leg_none["active"] == []
    leg_ag = video_filters.clean_config({"id": "anamorphic_glow", "configs": {"anamorphic_glow": {"glowIntensity": 80}}})
    assert leg_ag["active"] == ["anamorphic_glow"]
    assert leg_ag["configs"]["anamorphic_glow"]["glowIntensity"] == 80

    # 4. Multi-filter stacking + snake_case + out-of-range clamping + deduplication
    messy = {
        "active": ["CUSTOM", "anamorphic_glow", "custom", "invalid_id"],
        "configs": {
            "custom": {
                "master_strength": 150,
                "exposure": 9.5,
                "brightness": -99,
                "contrast": 99,
                "saturation": -200,
                "vibrance": 99,
                "highlights": 99,
                "shadows": -99,
                "whites": 99,
                "blacks": -99,
                "gamma": 0.1,
                "fade_lift": 90,
                "temperature": 99,
                "tint": -99,
                "hue_shift": 360,
                "sharpness": 500,
                "clarity": -99,
                "vignette": 99,
            },
            "anamorphicGlow": {
                "master_strength": 999,
                "sharpness": -50,
                "glow_intensity": 250,
                "contrast": 100,
                "vibrance": -100,
                "fine_radius": 9.9,
                "fine_threshold": 50,
                "clarity": 99,
                "clarity_radius": 5,
                "glow_threshold": 10,
                "glow_smooth": 99,
                "glow_radius_x": 500,
                "glow_radius_y": 0,
                "round_bloom_mix": 120,
                "blend_mode": "ADD",
                "glow_tint_color": "#aabbcc",
                "glow_tint_strength": 90,
                "blacks": -99,
                "highlights": 99,
                "cool_shadow_balance": 99,
                "vignette": 99,
            },
        },
    }
    c = video_filters.clean_config(messy)
    assert c["active"] == ["custom", "anamorphic_glow"]
    ccu = c["configs"]["custom"]
    assert ccu == {
        "masterStrength": 100, "exposure": 2.0, "brightness": -50, "contrast": 50,
        "saturation": -100, "vibrance": 50, "highlights": 50, "shadows": -50,
        "whites": 50, "blacks": -50, "gamma": 0.5, "fade": 40,
        "temperature": 50, "tint": -50, "hue": 180,
        "sharpness": 150, "clarity": -40, "vignette": 50,
    }
    cag = c["configs"]["anamorphic_glow"]
    assert cag["masterStrength"] == 100
    assert cag["sharpness"] == 0
    assert cag["glowIntensity"] == 150
    assert cag["blendMode"] == "add"
    assert cag["glowTintColor"] == "AABBCC"

    # 5. Merged terminal log line
    merged_cfg = {
        "active": ["custom", "anamorphic_glow"],
        "configs": {"custom": {"exposure": 0.60}},
    }
    log_line = video_filters.format_log_line(merged_cfg)
    assert log_line.startswith("[PeakCut] Video filters: active=[custom, anamorphic_glow] (custom: exp=+0.60, anamorphic_glow:"), (
        f"Unexpected merged log line: {log_line}"
    )

    # 6. Zero legacy pollution in templates.clean_look()
    legacy_none = templates.clean_look({"layout": "blur", "videoFilter": {"id": "none"}})
    assert "videoFilter" not in legacy_none, "Default empty videoFilter must be omitted from clean_look()"
    empty_active = templates.clean_look({"layout": "blur", "videoFilter": {"active": []}})
    assert "videoFilter" not in empty_active
    active_look = templates.clean_look({"layout": "blur", "videoFilter": merged_cfg})
    assert active_look["videoFilter"]["active"] == ["custom", "anamorphic_glow"]
    assert active_look["videoFilter"]["configs"]["custom"]["exposure"] == 0.6

    # 7. Deep Glow 2 defaults, clamping, snake_case, no-op, zero bloat, and preview-only view
    dg_def = video_filters.default_deep_glow_2()
    assert dg_def == {
        "masterStrength": 100,
        "glowMode": "exponential",
        "blendMode": "screen",
        "radius": 240,
        "exposure": 0.85,
        "threshold": 65,
        "thresholdSmooth": 20,
        "saturationBias": 0,
        "sceneGamma": 2.2,
        "aspectRatio": 1.0,
        "enableAngle": False,
        "angle": 0,
        "enablePixelAberration": False,
        "aberrationChannels": "red_blue",
        "pixelOffset": 1.0,
        "enableGlowAberration": False,
        "multiplyRed": 80,
        "multiplyGreen": 100,
        "multiplyBlue": 120,
        "toneMapping": "none",
        "toneMappingMix": 100,
        "qualityPreset": "medium",
        "view": "final",
        "sourceOpacity": 100,
    }
    # Zero bloat: excluded AE Deep Glow 2 clutter must never exist in schema
    for forbidden in ("tint", "glowTint", "lensDirt", "inputMask", "unmult", "halfFloat", "bufferExpansion"):
        assert all(forbidden.lower() not in k.lower() for k in dg_def.keys()), f"Unexpected bloat key: {forbidden}"
    assert video_filters.is_filter_noop("deep_glow_2", dg_def) is False
    assert video_filters.is_filter_noop("deep_glow_2", {"masterStrength": 0}) is True
    assert video_filters.is_filter_noop("deep_glow_2", {"exposure": 0.0, "sourceOpacity": 100}) is True
    assert video_filters.is_filter_noop("deep_glow_2", {"exposure": 0.0, "sourceOpacity": 50}) is False

    dg_messy = video_filters.clean_deep_glow_2({
        "master_strength": 150,
        "glow_mode": "INVERSE_SQUARE",
        "blend_mode": "LIGHTEN",
        "radius": 999,
        "exposure": 9.9,
        "threshold": -20,
        "threshold_smooth": 200,
        "saturation_bias": 150,
        "scene_gamma": 9.0,
        "aspect_ratio": 0.01,
        "enable_angle": "true",
        "angle": 999,
        "enable_pixel_aberration": 1,
        "aberration_channels": "GREEN_BLUE",
        "pixel_offset": 99.9,
        "enable_glow_aberration": "yes",
        "multiply_red": 5,
        "multiply_green": 100,
        "multiply_blue": 500,
        "tone_mapping": "ACES Filmic",
        "tone_mapping_mix": 120,
        "quality_preset": "HIGH",
        "view": "glow_only",
        "source_opacity": -5,
    })
    assert dg_messy == {
        "masterStrength": 100,
        "glowMode": "inverse_square",
        "blendMode": "lighten",
        "radius": 500,
        "exposure": 3.0,
        "threshold": 0,
        "thresholdSmooth": 100,
        "saturationBias": 100,
        "sceneGamma": 3.0,
        "aspectRatio": 0.2,
        "enableAngle": True,
        "angle": 180,
        "enablePixelAberration": True,
        "aberrationChannels": "green_blue",
        "pixelOffset": 20.0,
        "enableGlowAberration": True,
        "multiplyRed": 20,
        "multiplyGreen": 100,
        "multiplyBlue": 200,
        "toneMapping": "aces",
        "toneMappingMix": 100,
        "qualityPreset": "high",
        "view": "glow_only",
        "sourceOpacity": 0,
    }
    # Preview-only `view` MUST NOT affect final FFmpeg MP4 export
    ff_final = video_filters.build_ffmpeg_filter(
        {"active": ["deep_glow_2"], "configs": {"deep_glow_2": {"view": "final"}}}, "v0", "vf0", 1080, 1920
    )
    ff_thr = video_filters.build_ffmpeg_filter(
        {"active": ["deep_glow_2"], "configs": {"deep_glow_2": {"view": "input_threshold"}}}, "v0", "vf0", 1080, 1920
    )
    assert ff_final and ff_final == ff_thr, "Preview-only view must be ignored during FFmpeg export"

    # 8. 4K Crisp CC (Slot 4) defaults, clamping, snake_case, neutral no-op, clean_look persistence, and log line
    cc_def = video_filters.default_crisp_4k_cc()
    assert cc_def == {
        "masterStrength": 100,
        "sharpenAmount": 10,
        "unsharpAmount": 25,
        "brightness": 40,
        "contrast": 25,
        "saturation": 18,
        "vibrance": 25,
        "unsharpRadius": 10.0,
        "exposure": 0.20,
        "shadowsTone": 0,
        "midtonesTone": 0,
        "highlightsTone": 0,
        "colorTemp": 0,
        "glowRadius": 75,
        "glowIntensity": 0.10,
        "vignetteAmount": 75,
        "angleOfView": 16,
    }
    assert video_filters.is_filter_noop("crisp_4k_cc", cc_def) is False
    assert video_filters.is_filter_noop("crisp_4k_cc", {"masterStrength": 0}) is True
    assert video_filters.is_filter_noop(
        "crisp_4k_cc",
        {
            "sharpenAmount": 0, "unsharpAmount": 0, "brightness": 0, "contrast": 0,
            "exposure": 0.0, "saturation": 0, "vibrance": 0,
            "shadowsTone": 0, "midtonesTone": 0, "highlightsTone": 0, "colorTemp": 0,
            "glowIntensity": 0.0, "vignetteAmount": 0,
        },
    ) is True
    cc_messy = video_filters.clean_crisp_4k_cc({
        "master_strength": 150,
        "sharpen_amount": 99,
        "unsharp_amount": -5,
        "brightness": 200,
        "contrast": -90,
        "saturation": 150,
        "vibrance": -80,
        "unsharp_radius": 99.9,
        "exposure": 5.0,
        "shadows_tone": -50,
        "midtones_tone": 50,
        "highlights_tone": -99,
        "color_temp": 99,
        "glow_radius": 999,
        "glow_intensity": 2.5,
        "vignette_amount": 150,
        "angle_of_view": 1,
    })
    assert cc_messy == {
        "masterStrength": 100,
        "sharpenAmount": 50,
        "unsharpAmount": 0,
        "brightness": 100,
        "contrast": -50,
        "saturation": 100,
        "vibrance": -50,
        "unsharpRadius": 30.0,
        "exposure": 2.0,
        "shadowsTone": -30,
        "midtonesTone": 30,
        "highlightsTone": -30,
        "colorTemp": 30,
        "glowRadius": 200,
        "glowIntensity": 1.0,
        "vignetteAmount": 100,
        "angleOfView": 5,
    }
    cc_log = video_filters.format_log_line({"active": ["crisp_4k_cc"]})
    assert cc_log == (
        "[PeakCut] Video filters: active=[crisp_4k_cc] "
        "(crisp_4k_cc: sharp=10 usm=25@10px bc=40/25 exp=+0.20 vib=+25 glow=0.10@75px vig=75@16)"
    ), f"Unexpected 4K Crisp CC log line: {cc_log!r}"
    cc_look = templates.clean_look({"layout": "crop", "videoFilter": {"active": ["crisp_4k_cc"], "configs": {"crisp_4k_cc": {"brightness": 45}}}})
    assert cc_look["videoFilter"]["active"] == ["crisp_4k_cc"]
    assert cc_look["videoFilter"]["configs"]["crisp_4k_cc"]["brightness"] == 45
    print("PASS: test_registry_stacking_noop_and_legacy_hydration")


def test_font_and_feature_preservation_audit():
    actual_fonts = list(templates.FONTS.keys())
    assert len(actual_fonts) == 22, f"Expected 22 fonts, found {len(actual_fonts)}"
    assert actual_fonts == EXPECTED_FONTS, f"FONTS mismatch: {actual_fonts}"
    fonts_dir = ROOT / "studio" / "fonts"
    for name, fname in templates.FONTS.items():
        fp = fonts_dir / fname
        assert fp.is_file(), f"Missing font file for {name}: {fp}"

    render_src = (ROOT / "studio" / "render.py").read_text(encoding="utf-8")
    assert "h264_nvenc" in render_src, "h264_nvenc pipeline missing from studio/render.py"
    assert '"-hwaccel", "cuda"' in render_src or "'-hwaccel', 'cuda'" in render_src, "CUDA hwaccel missing"
    print("PASS: test_font_and_feature_preservation_audit (22/22 fonts intact)")


def test_frontend_syntax_light_sweep_fonts_and_stackable_parity():
    html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
    js = _extract_main_script()

    # 1. JS syntax verification via node --check
    with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as tf:
        tf.write(js)
        tmp_js = Path(tf.name)
    try:
        p = subprocess.run(["node", "--check", str(tmp_js)], capture_output=True, text=True)
        assert p.returncode == 0, f"web/index.html JS syntax error:\n{p.stderr}"
    finally:
        tmp_js.unlink(missing_ok=True)

    # 2. Exact Style Editor tab order: Captions | Heading | Layout | Filter | Text
    expected_tabs = '[["captions", "Captions"], ["heading", "Heading"], ["layout", "Layout"], ["filter", "Filter"], ["text", "Text"]]'
    assert expected_tabs in html, "Style Editor tab order must be Captions | Heading | Layout | Filter | Text"

    # 3. Task 1: Crimson Light Sweep top editorial serif font tiles have valid single-quoted serif font-family + weight
    for marker in [
        "Cinzel:wght@700",
        "Libre+Baskerville:wght@400;700",
        "Playfair+Display:wght@400;700",
        "font-family:'Cinzel','pcf C059 Bold','C059 Bold',Georgia,serif;font-weight:700",
        "font-family:'Libre Baskerville','pcf C059 Roman','C059 Roman',Georgia,serif;font-weight:400",
        "font-family:'Playfair Display','pcf C059 Bold',Georgia,serif;font-weight:700",
        "font-family:'Times New Roman',Times,Georgia,serif;font-weight:400",
        'data-ls-font-sec="1"',
        'data-act="lsfonttarget"',
    ]:
        assert marker in html, f"Missing Crimson Light Sweep serif font marker: {marker}"
    # Verify broken double-quote attribute bug is gone
    assert 'if (f === "Cinzel Bold") return \'"Cinzel"' not in html

    # 4. Stackable Filter tab UI: Custom Slot 1, Anamorphic Glow Slot 2, Deep Glow 2 Slot 3, 4K Crisp CC Slot 4
    idx_vf_obj = js.index("const VIDEO_FILTERS =")
    vf_obj_snip = js[idx_vf_obj:idx_vf_obj + 220]
    assert (
        vf_obj_snip.index("custom:")
        < vf_obj_snip.index("anamorphic_glow:")
        < vf_obj_snip.index("deep_glow_2:")
        < vf_obj_snip.index("crisp_4k_cc:")
    ), "VIDEO_FILTERS must be strictly ordered: custom -> anamorphic_glow -> deep_glow_2 -> crisp_4k_cc"
    assert "none:" not in vf_obj_snip, "Separate 'none' card must not appear in VIDEO_FILTERS"
    for marker in [
        'data-vf-toggle="',
        'data-vf-focus="',
        'data-vf-en="custom"',
        'data-vf-en="anamorphic_glow"',
        'data-vf-en="deep_glow_2"',
        'data-vf-en="crisp_4k_cc"',
        'data-act="vfcompare"',
        'data-act="vfclear"',
        'data-act="vfreset"',
        'data-act="vfshuffle"',
        "A. Tone & Dynamic Range",
        "B. Color Balance",
        "C. Detail & Optics",
        "A. Two-Stage Sharpening & Clarity",
        "B. Anamorphic Horizontal Glow",
        "C. Tonal & Polish",
        "Style — Gamma & Aspect Ratio",
        "Style — Chromatic Aberration",
        "Style — Tone Mapping",
        "Quality & Output",
        "Shuffle Channels",
        "Reset Deep Glow 2",
        "Reset 4K Crisp CC",
        "A. Oversharpen Detail",
        "B. Lumetri Exposure & Tonal Balance",
        "C. Subtle Polish Glow",
        "D. CC Vignette",
        "const VF_FS_CUSTOM =",
        "const VF_FS_DG_INPUT =",
        "const VF_FS_DG_DOWN =",
        "const VF_FS_DG_BLUR =",
        "const VF_FS_DG_COMP =",
        "const VF_FS_CRISP_GRADE =",
        "const VF_FS_CRISP_COMP =",
        "EXT_color_buffer_float",
        "RGBA16F",
        "HALF_FLOAT",
        "uSqrtEncode",
        "sampleTent",
        "ignNoise",
        "applyDither",
        "fPing",
        "fPong",
        "dgThr",
        "dgO",
        "function vfRenderWebGL(",
        "function vfRender2DFallback(",
        "S.vfThumbCache",
    ]:
        assert marker in html, f"Missing stackable Filter UI/WebGL marker: {marker}"

    # Verify FFmpeg Deep Glow 2 & 4K Crisp CC filter graphs use 16-bit gbrp16le, steps=4, flags=bicubic, and sws_dither=ed
    ff_dg2 = video_filters.build_ffmpeg_filter(
        {"active": ["deep_glow_2"], "configs": {"deep_glow_2": {"radius": 260, "exposure": 0.85, "threshold": 60}}},
        "v0", "vf0", 1080, 1920,
    )
    for ff_marker in ("format=gbrp16le", "steps=4", "flags=bicubic", "sws_dither=ed", "format=yuv420p"):
        assert ff_marker in ff_dg2, f"Missing 16-bit anti-banding FFmpeg marker in Deep Glow 2 graph: {ff_marker}"
    ff_cc = video_filters.build_ffmpeg_filter({"active": ["crisp_4k_cc"]}, "v0", "vf0", 1080, 1920)
    for ff_marker in ("unsharp=5:5:", "format=gbrp16le", "steps=4", "flags=bicubic", "sws_dither=ed", "vignette=angle=", "dither=1"):
        assert ff_marker in ff_cc, f"Missing 4K Crisp CC FFmpeg marker: {ff_marker}"

    # Verify zero bloat in Deep Glow 2 UI block
    dg_ui_start = html.index('else if (focusId === "deep_glow_2")')
    dg_ui_end = html.index('else if (focusId === "crisp_4k_cc")', dg_ui_start)
    dg_ui_block = html[dg_ui_start:dg_ui_end]
    for bloat in ("Lens Dirt", "Input Masking", "Unmult", "Half Float", "Buffer Expansion", "About & Support", "glowTint"):
        assert bloat not in dg_ui_block, f"Forbidden bloat found in Deep Glow 2 UI panel: {bloat}"

    # 5. Python <-> JS 1:1 config, stacking, legacy hydration & no-op parity via Node
    m_start = js.index("const VIDEO_FILTERS =")
    m_end = js.index("// Shared multi-pass WebGL")
    snippet = js[m_start:m_end]
    probe_stack = {
        "active": ["custom", "anamorphic_glow", "deep_glow_2", "crisp_4k_cc", "custom"],
        "configs": {
            "custom": {
                "master_strength": 85,
                "exposure": 0.65,
                "brightness": 8,
                "contrast": 14,
                "saturation": 12,
                "vibrance": 10,
                "highlights": -15,
                "shadows": 20,
                "whites": 5,
                "blacks": -10,
                "gamma": 1.12,
                "fade_lift": 8,
                "temperature": 15,
                "tint": -6,
                "hue_shift": 18,
                "sharpness": 35,
                "clarity": -10,
                "vignette": 22,
            },
            "anamorphicGlow": {
                "master_strength": 82,
                "sharpness": 120,
                "glow_intensity": 95,
                "blend_mode": "add",
                "glow_tint_color": "#cfe8ff",
                "glow_tint_strength": 25,
            },
            "deepGlow2": {
                "master_strength": 92,
                "glow_mode": "inverse_square",
                "blend_mode": "add",
                "radius": 310,
                "exposure": 1.35,
                "threshold": 58,
                "threshold_smooth": 25,
                "saturation_bias": 30,
                "scene_gamma": 2.4,
                "aspect_ratio": 1.65,
                "enable_angle": True,
                "angle": -35,
                "enable_pixel_aberration": True,
                "aberration_channels": "red_green",
                "pixel_offset": 4.4,
                "enable_glow_aberration": True,
                "multiply_red": 65,
                "multiply_green": 100,
                "multiply_blue": 145,
                "tone_mapping": "aces_filmic",
                "tone_mapping_mix": 75,
                "quality_preset": "high",
                "view": "glow_only",
                "source_opacity": 90,
            },
            "crisp4kCc": {
                "master_strength": 95,
                "sharpen_amount": 14,
                "unsharp_amount": 32,
                "brightness": 45,
                "contrast": 30,
                "saturation": 22,
                "vibrance": 28,
                "unsharp_radius": 12.5,
                "exposure": 0.25,
                "shadows_tone": -5,
                "midtones_tone": 4,
                "highlights_tone": 6,
                "color_temp": -4,
                "glow_radius": 85,
                "glow_intensity": 0.14,
                "vignette_amount": 70,
                "angle_of_view": 22,
            },
        },
    }
    probe_legacy = {"id": "anamorphic_glow", "configs": {"anamorphic_glow": {"glowIntensity": 90}}}
    node_code = (
        "const S = {};\n"
        + snippet
        + "\nconsole.log(JSON.stringify({"
        + "def: defaultVideoFilterConfig(), "
        + f"stack: cleanVideoFilterConfig({json.dumps(probe_stack)}), "
        + f"legacy: cleanVideoFilterConfig({json.dumps(probe_legacy)}), "
        + "noopCustomDef: vfIsFilterNoop('custom', defaultCustomFilterConfig()), "
        + "noopCustomExp: vfIsFilterNoop('custom', {exposure: 0.5}), "
        + "noopAgDef: vfIsFilterNoop('anamorphic_glow', defaultAnamorphicGlowConfig()), "
        + "noopDgDef: vfIsFilterNoop('deep_glow_2', defaultDeepGlow2Config()), "
        + "noopDgZero: vfIsFilterNoop('deep_glow_2', {masterStrength: 0}), "
        + "noopDgExpZero: vfIsFilterNoop('deep_glow_2', {exposure: 0, sourceOpacity: 100}), "
        + "noopCcDef: vfIsFilterNoop('crisp_4k_cc', defaultCrisp4kCcConfig()), "
        + "noopCcZero: vfIsFilterNoop('crisp_4k_cc', {masterStrength: 0}), "
        + "noopCcNeutral: vfIsFilterNoop('crisp_4k_cc', {sharpenAmount:0,unsharpAmount:0,brightness:0,contrast:0,exposure:0,saturation:0,vibrance:0,shadowsTone:0,midtonesTone:0,highlightsTone:0,colorTemp:0,glowIntensity:0,vignetteAmount:0}), "
        + "keys: Object.keys(VIDEO_FILTERS)"
        + "}));\n"
    )
    p = subprocess.run(["node", "-e", node_code], capture_output=True, text=True, check=True)
    js_out = json.loads(p.stdout)
    assert js_out["keys"] == ["custom", "anamorphic_glow", "deep_glow_2", "crisp_4k_cc"]
    assert js_out["def"] == video_filters.default_config(), "JS/Python default_config mismatch"
    assert js_out["stack"] == video_filters.clean_config(probe_stack), "JS/Python stack clean_config mismatch"
    assert js_out["legacy"] == video_filters.clean_config(probe_legacy), "JS/Python legacy clean_config mismatch"
    assert js_out["noopCustomDef"] is True
    assert js_out["noopCustomExp"] is False
    assert js_out["noopAgDef"] is False
    assert js_out["noopDgDef"] is False
    assert js_out["noopDgZero"] is True
    assert js_out["noopDgExpZero"] is True
    assert js_out["noopCcDef"] is False
    assert js_out["noopCcZero"] is True
    assert js_out["noopCcNeutral"] is True
    print("PASS: test_frontend_syntax_light_sweep_fonts_and_stackable_parity")


def test_real_ffmpeg_merged_stack_pixel_proofs():
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        src = tmp / "src.mp4"
        # 1.0s 16:9 synthetic source with:
        # - Dark background (#0E121A)
        # - Bright white 24x24 hotspot at center (for anamorphic horizontal vs vertical flare proof)
        # - Midtone gray blocks below center (for exposure brightness + sharpening edge contrast proofs)
        subprocess.run(
            [
                "ffmpeg", "-y", "-v", "error",
                "-f", "lavfi", "-i",
                (
                    "color=c=0x0E121A:s=640x360:d=1.0:r=24,"
                    "drawbox=x=308:y=168:w=24:h=24:color=0xFFFFFF@1.0:t=fill,"
                    "drawbox=x=240:y=230:w=70:h=50:color=0x58606E@1.0:t=fill,"
                    "drawbox=x=310:y=230:w=70:h=50:color=0x788090@1.0:t=fill"
                ),
                "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo:d=1.0",
                "-shortest", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
                str(src),
            ],
            check=True,
        )

        # 1. Raw baseline render (active: [])
        out_raw = tmp / "out_raw"
        out_raw.mkdir()
        look_raw = templates.clean_look({
            "layout": "crop",
            "hook": {"show": False},
            "cap": {"show": False},
            "videoFilter": {"active": []},
        })
        buf_raw = io.StringIO()
        with contextlib.redirect_stdout(buf_raw):
            res_raw = render.render_clip(
                src, out_raw, "clip_raw",
                {"start": 0.0, "end": 0.8, "hook": "", "look": look_raw},
                [], 640, 360,
            )
        assert "[PeakCut] Video filter" not in buf_raw.getvalue()
        mp4_raw = out_raw / res_raw["file"]
        assert mp4_raw.is_file() and mp4_raw.stat().st_size > 1000

        # 2. Anamorphic Glow alone
        ag_cfg = {
            "masterStrength": 100,
            "sharpness": 110,
            "clarity": 35,
            "glowIntensity": 120,
            "glowThreshold": 72,
            "glowSmooth": 16,
            "glowRadiusX": 140,
            "glowRadiusY": 4,
            "roundBloomMix": 0,
            "blendMode": "screen",
            "contrast": 16,
            "vibrance": 15,
            "vignette": 0,
        }
        out_ag = tmp / "out_ag"
        out_ag.mkdir()
        look_ag = templates.clean_look({
            "layout": "crop",
            "hook": {"show": False},
            "cap": {"show": False},
            "videoFilter": {
                "active": ["anamorphic_glow"],
                "configs": {"anamorphic_glow": ag_cfg},
            },
        })
        buf_ag = io.StringIO()
        with contextlib.redirect_stdout(buf_ag):
            res_ag = render.render_clip(
                src, out_ag, "clip_ag",
                {"start": 0.0, "end": 0.8, "hook": "", "look": look_ag},
                [], 640, 360,
            )
        assert "[PeakCut] Video filters: active=[anamorphic_glow]" in buf_ag.getvalue(), (
            f"Expected single-filter log line, got: {buf_ag.getvalue()!r}"
        )
        mp4_ag = out_ag / res_ag["file"]
        assert mp4_ag.is_file() and mp4_ag.stat().st_size > 1000

        # 3. Merged stack: ["custom", "anamorphic_glow"] with custom.exposure = +0.80
        out_merged = tmp / "out_merged"
        out_merged.mkdir()
        look_merged = templates.clean_look({
            "layout": "crop",
            "hook": {"show": False},
            "cap": {"show": False},
            "videoFilter": {
                "active": ["custom", "anamorphic_glow"],
                "configs": {
                    "custom": {"exposure": 0.80},
                    "anamorphic_glow": ag_cfg,
                },
            },
        })
        buf_merged = io.StringIO()
        with contextlib.redirect_stdout(buf_merged):
            res_merged = render.render_clip(
                src, out_merged, "clip_merged",
                {"start": 0.0, "end": 0.8, "hook": "", "look": look_merged},
                [], 640, 360,
            )
        assert "[PeakCut] Video filters: active=[custom, anamorphic_glow] (custom: exp=+0.80," in buf_merged.getvalue(), (
            f"Expected merged log line, got: {buf_merged.getvalue()!r}"
        )
        mp4_merged = out_merged / res_merged["file"]
        assert mp4_merged.is_file() and mp4_merged.stat().st_size > 1000

        # Inspect 540x960 frames from all 3 renders
        fw, fh = 540, 960
        f_raw = _read_frame_rgb(mp4_raw, fw, fh, t=0.35)
        f_ag = _read_frame_rgb(mp4_ag, fw, fh, t=0.35)
        f_merged = _read_frame_rgb(mp4_merged, fw, fh, t=0.35)

        # Proof A: Anamorphic Glow horizontal flare >> vertical flare & clean shadows & sharpening boost
        h_raw = _rect_mean_luma(f_raw, fw, 335, 474, 375, 486)
        h_ag = _rect_mean_luma(f_ag, fw, 335, 474, 375, 486)
        v_raw = _rect_mean_luma(f_raw, fw, 264, 545, 276, 585)
        v_ag = _rect_mean_luma(f_ag, fw, 264, 545, 276, 585)
        h_gain = h_ag - h_raw
        v_gain = v_ag - v_raw
        assert h_gain > 12.0, f"Expected strong horizontal glow streak, got h_gain={h_gain:.2f}"
        assert h_gain > v_gain * 2.5, f"Horizontal glow must spread wider than vertical (h={h_gain:.2f}, v={v_gain:.2f})"
        sh_ag = _rect_mean_luma(f_ag, fw, 20, 20, 90, 90)
        assert sh_ag < 26.0, f"Dark shadow got milky: luma={sh_ag:.2f}"

        def max_h_grad(buf):
            best = 0.0
            for y in range(640, 710, 4):
                row = y * fw * 3
                for x in range(160, 360):
                    i1 = row + (x - 2) * 3
                    i2 = row + (x + 2) * 3
                    l1 = 0.2126 * buf[i1] + 0.7152 * buf[i1 + 1] + 0.0722 * buf[i1 + 2]
                    l2 = 0.2126 * buf[i2] + 0.7152 * buf[i2 + 1] + 0.0722 * buf[i2 + 2]
                    best = max(best, abs(l2 - l1))
            return best

        grad_raw = max_h_grad(f_raw)
        grad_ag = max_h_grad(f_ag)
        assert grad_ag > grad_raw * 1.15, f"Expected sharpening boost (raw={grad_raw:.2f}, ag={grad_ag:.2f})"

        # Proof B: Merged ["custom" (exp=+0.80), "anamorphic_glow"] is measurably brighter than Anamorphic Glow alone
        # while STILL preserving strong directional horizontal glow spread!
        mid_ag = _rect_mean_luma(f_ag, fw, 170, 645, 230, 705)
        mid_merged = _rect_mean_luma(f_merged, fw, 170, 645, 230, 705)
        assert mid_merged > mid_ag + 30.0, (
            f"Merged Custom(exp=+0.80)+AnamorphicGlow must be measurably brighter than AG alone "
            f"(ag={mid_ag:.1f}, merged={mid_merged:.1f})"
        )
        h_merged = _rect_mean_luma(f_merged, fw, 335, 474, 375, 486)
        v_merged = _rect_mean_luma(f_merged, fw, 264, 545, 276, 585)
        assert h_merged > v_merged + 20.0, (
            f"Merged stack must preserve directional horizontal glow spread (h={h_merged:.1f}, v={v_merged:.1f})"
        )

        # 4. Z-order proof: 4:5 Split Bar + Merged Filters (Custom + Anamorphic Glow) + Captions + Persistent Text
        out_z = tmp / "out_z"
        out_z.mkdir()
        look_z_raw = {
            "layout": "framed_split",
            "framedSplitConfig": {
                "cornerRadius": 0,
                "separator": {"enabled": True, "style": "solid"},
            },
            "hook": {"show": True, "font": "Poppins ExtraBold"},
            "cap": {"show": True, "anim": "pop", "font": "Poppins ExtraBold"},
            "textOverlay": {
                "show": True,
                "text": "@peakcut_test",
                "color": "00FF66",
                "x": 50,
                "y": 90,
            },
            "videoFilter": {
                "active": ["custom", "anamorphic_glow"],
                "configs": {
                    "custom": {"exposure": 0.35, "temperature": 12, "masterStrength": 80},
                    "anamorphic_glow": {"masterStrength": 90, "vignette": 20, "glowIntensity": 70},
                },
            },
        }
        look_z_full = templates.clean_look(look_z_raw)
        assert look_z_full["textOverlay"]["show"] is True
        assert look_z_full["videoFilter"]["active"] == ["custom", "anamorphic_glow"]
        look_z = look_z_full if HAS_FULL_ENV else {**look_z_full, "textOverlay": {**look_z_full["textOverlay"], "show": False}}
        words = [{"w": "CLUTCH", "s": 0.05, "e": 0.35}, {"w": "PLAY", "s": 0.36, "e": 0.70}]
        res_z = render.render_clip(
            src, out_z, "clip_z",
            {"start": 0.0, "end": 0.8, "hook": "INSANE CLIP", "look": look_z},
            words, 640, 360,
        )
        assert (out_z / res_z["file"]).is_file() and (out_z / res_z["file"]).stat().st_size > 1000
        render_src = (ROOT / "studio" / "render.py").read_text(encoding="utf-8")
        idx_vf = render_src.index("video_filters.build_ffmpeg_filter(")
        idx_logo = render_src.index("logo = extras.get(\"logo\")")
        idx_ass = render_src.index("ass={name}.ass:fontsdir=f")
        idx_txt = render_src.index("[vtxt]")
        assert idx_vf < idx_logo < idx_ass < idx_txt, (
            "Z-order violation: videoFilter must run strictly before logo, captions/heading, and Text overlay"
        )
        print(
            f"PASS: test_real_ffmpeg_merged_stack_pixel_proofs "
            f"(ag h_gain={h_gain:.1f} vs v_gain={v_gain:.1f}, shadow={sh_ag:.1f}, "
            f"edge={grad_raw:.1f}->{grad_ag:.1f}, merged midtone={mid_ag:.1f}->{mid_merged:.1f}, "
            f"merged h={h_merged:.1f} vs v={v_merged:.1f})"
        )


def test_real_ffmpeg_deep_glow_2_pixel_proofs():
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        src = tmp / "src_dg2.mp4"
        # 1.0s 16:9 synthetic source with dark background, bright white 24x24 hotspot, and midtone swatch below
        subprocess.run(
            [
                "ffmpeg", "-y", "-v", "error",
                "-f", "lavfi", "-i",
                (
                    "color=c=0x0E121A:s=640x360:d=1.0:r=24,"
                    "drawbox=x=308:y=168:w=24:h=24:color=0xFFFFFF@1.0:t=fill,"
                    "drawbox=x=240:y=245:w=120:h=45:color=0x606878@1.0:t=fill"
                ),
                "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo:d=1.0",
                "-shortest", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
                str(src),
            ],
            check=True,
        )

        fw, fh = 540, 960

        def _render_variant(name: str, vf_cfg: dict) -> tuple[bytes, str]:
            out_dir = tmp / name
            out_dir.mkdir()
            look = templates.clean_look({
                "layout": "crop",
                "hook": {"show": False},
                "cap": {"show": False},
                "videoFilter": vf_cfg,
            })
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                res = render.render_clip(
                    src, out_dir, name,
                    {"start": 0.0, "end": 0.8, "hook": "", "look": look},
                    [], 640, 360,
                )
            mp4 = out_dir / res["file"]
            assert mp4.is_file() and mp4.stat().st_size > 1000, f"Empty output for {name}"
            return _read_frame_rgb(mp4, fw, fh, t=0.35), buf.getvalue()

        # 1. Raw baseline
        f_raw, _ = _render_variant("dg_raw", {"active": []})

        # 2. Deep Glow 2 Exponential (default threshold=65%)
        dg_base_cfg = {
            "masterStrength": 100,
            "glowMode": "exponential",
            "blendMode": "screen",
            "radius": 260,
            "exposure": 1.15,
            "threshold": 65,
            "thresholdSmooth": 20,
            "sceneGamma": 2.2,
            "qualityPreset": "medium",
            "enableGlowAberration": False,
        }
        f_dg, log_dg = _render_variant("dg_exp", {"active": ["deep_glow_2"], "configs": {"deep_glow_2": dg_base_cfg}})
        assert "[PeakCut] Video filters: active=[deep_glow_2]" in log_dg, f"Missing Deep Glow 2 log: {log_dg!r}"

        # Proof 1: Strong smooth Exponential halo around hotspot while dark background stays clean at Threshold=65%
        halo_raw = _rect_mean_luma(f_raw, fw, 325, 465, 365, 495)
        halo_dg = _rect_mean_luma(f_dg, fw, 325, 465, 365, 495)
        halo_gain = halo_dg - halo_raw
        bg_dg = _rect_mean_luma(f_dg, fw, 20, 20, 90, 90)
        assert halo_gain > 12.0, f"Expected clear Deep Glow 2 Exponential halo, got gain={halo_gain:.2f}"
        assert bg_dg < 24.0, f"Dark background should stay clean at Threshold=65%, got luma={bg_dg:.2f}"

        # 3. Deep Glow 2 with Glow Aberration ON (multiplyRed=60, multiplyGreen=100, multiplyBlue=150)
        dg_ga_cfg = {
            **dg_base_cfg,
            "enableGlowAberration": True,
            "multiplyRed": 60,
            "multiplyGreen": 100,
            "multiplyBlue": 150,
        }
        f_ga, _ = _render_variant("dg_ga", {"active": ["deep_glow_2"], "configs": {"deep_glow_2": dg_ga_cfg}})
        # Proof 2: Outer halo has measurably higher Blue - Red dispersion with Glow Aberration ON vs OFF
        r_off, _, b_off = _rect_mean_rgb(f_dg, fw, 355, 465, 410, 495)
        r_on, _, b_on = _rect_mean_rgb(f_ga, fw, 355, 465, 410, 495)
        diff_off = b_off - r_off
        diff_on = b_on - r_on
        assert diff_on > diff_off + 6.0, (
            f"Expected measurable radial Blue > Red outer halo separation with Glow Aberration ON "
            f"(off b-r={diff_off:.2f}, on b-r={diff_on:.2f})"
        )

        # 4. Deep Glow 2 with Angle + Aspect Ratio + Pixel Aberration + ACES Tone Mapping
        dg_adv_cfg = {
            **dg_base_cfg,
            "aspectRatio": 2.2,
            "enableAngle": True,
            "angle": 35,
            "enablePixelAberration": True,
            "aberrationChannels": "red_blue",
            "pixelOffset": 6.0,
            "toneMapping": "aces",
            "toneMappingMix": 80,
            "view": "input_threshold",  # Must still export final result!
        }
        f_adv, _ = _render_variant("dg_adv", {"active": ["deep_glow_2"], "configs": {"deep_glow_2": dg_adv_cfg}})
        # Proof that view="input_threshold" is ignored on export: midtone block remains visible (not blacked out)
        mid_adv = _rect_mean_luma(f_adv, fw, 200, 695, 340, 740)
        assert mid_adv > 60.0, f"Export must always render Final Result even if view=input_threshold (mid={mid_adv:.1f})"

        # 5. Merged Stack: ["custom", "deep_glow_2"] with Custom Exposure=+0.75
        f_merged, log_merged = _render_variant(
            "dg_merged",
            {
                "active": ["custom", "deep_glow_2"],
                "configs": {
                    "custom": {"exposure": 0.75},
                    "deep_glow_2": dg_base_cfg,
                },
            },
        )
        assert "[PeakCut] Video filters: active=[custom, deep_glow_2] (custom: exp=+0.75, deep_glow_2:" in log_merged, (
            f"Unexpected merged Custom+DeepGlow2 log: {log_merged!r}"
        )
        mid_dg = _rect_mean_luma(f_dg, fw, 200, 695, 340, 740)
        mid_merged = _rect_mean_luma(f_merged, fw, 200, 695, 340, 740)
        assert mid_merged > mid_dg + 30.0, (
            f"Merged Custom(exp=+0.75)+DeepGlow2 must brighten midtones (dg={mid_dg:.1f}, merged={mid_merged:.1f})"
        )
        halo_merged = _rect_mean_luma(f_merged, fw, 325, 465, 365, 495)
        assert halo_merged > halo_raw + 15.0, (
            f"Merged stack must preserve Deep Glow 2 highlight halo (raw={halo_raw:.1f}, merged={halo_merged:.1f})"
        )

        print(
            f"PASS: test_real_ffmpeg_deep_glow_2_pixel_proofs "
            f"(exp halo_gain={halo_gain:.1f}, bg={bg_dg:.1f}, "
            f"glow_aberration b-r={diff_off:.1f}->{diff_on:.1f}, "
            f"merged mid={mid_dg:.1f}->{mid_merged:.1f}, merged halo={halo_merged:.1f})"
        )


def test_deep_glow_2_anti_banding_and_smooth_halo():
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        src = tmp / "src_banding.mp4"
        # Dark brown background (0x1A1410, luma ~21.4) + bright centered white/yellow text-like block (0xFFF4CC)
        subprocess.run(
            [
                "ffmpeg", "-y", "-v", "error",
                "-f", "lavfi", "-i",
                (
                    "color=c=0x1A1410:s=640x360:d=1.0:r=24,"
                    "drawbox=x=290:y=166:w=60:h=28:color=0xFFF4CC@1.0:t=fill"
                ),
                "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo:d=1.0",
                "-shortest", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
                str(src),
            ],
            check=True,
        )

        out_dir = tmp / "dg2_smooth"
        out_dir.mkdir()
        look = templates.clean_look({
            "layout": "crop",
            "hook": {"show": False},
            "cap": {"show": False},
            "videoFilter": {
                "active": ["deep_glow_2"],
                "configs": {
                    "deep_glow_2": {
                        "masterStrength": 100,
                        "glowMode": "exponential",
                        "blendMode": "screen",
                        "radius": 260,
                        "exposure": 0.85,
                        "threshold": 60,
                        "thresholdSmooth": 20,
                        "sceneGamma": 2.2,
                        "qualityPreset": "medium",
                    }
                },
            },
        })
        res = render.render_clip(
            src, out_dir, "dg2_smooth",
            {"start": 0.0, "end": 0.8, "hook": "", "look": look},
            [], 640, 360,
        )
        mp4 = out_dir / res["file"]
        assert mp4.is_file() and mp4.stat().st_size > 1000

        fw, fh = 540, 960
        frame = _read_frame_rgb(mp4, fw, fh, t=0.35)

        def _px_luma(x: int, y: int) -> float:
            i = (y * fw + x) * 3
            return 0.2126 * frame[i] + 0.7152 * frame[i + 1] + 0.0722 * frame[i + 2]

        # Source 640x360 cropped to 9:16 centers at x=270, y=480; 60x28 box scales by 960/360 = 2.667x -> ~160x75 px
        # So the bright block spans roughly x=190..350, y=443..517.
        # Sample 1D horizontal radial profile outward from right outside the bright block edge (x=360 -> 536) at y=480.
        h_single = [_px_luma(x, 480) for x in range(360, 537)]
        h_band5 = [sum(_px_luma(x, y) for y in range(478, 483)) / 5.0 for x in range(360, 537)]

        # Also sample a 45-degree diagonal outward and full 415px vertical radial profile (y=430 -> 15)
        diag_single = [_px_luma(360 + d, 435 - d) for d in range(0, 170)]
        v_band5 = [sum(_px_luma(x, y) for x in range(268, 273)) / 5.0 for y in range(430, 14, -1)]

        def _max_tail_jump(prof: list[float]) -> tuple[float, int]:
            max_j = 0.0
            tail_pts = 0
            for a, b in zip(prof, prof[1:]):
                if 20.0 <= a <= 110.0 and 20.0 <= b <= 110.0:
                    tail_pts += 1
                    d = abs(b - a)
                    if d > max_j:
                        max_j = d
            return max_j, tail_pts

        max_j_h, tail_h = _max_tail_jump(h_single)
        max_j_h5, _ = _max_tail_jump(h_band5)
        max_j_v5, tail_v = _max_tail_jump(v_band5)
        max_j_diag, tail_diag = _max_tail_jump(diag_single)

        assert tail_h >= 40, f"Expected a broad smooth outer glow tail in [20..110], got only {tail_h} pixels"
        assert tail_v >= 120, f"Expected a broad smooth vertical glow tail in [20..110], got only {tail_v} pixels"
        assert tail_diag >= 40, f"Expected a broad smooth diagonal glow tail in [20..110], got only {tail_diag} pixels"
        assert max_j_h <= 6.0, f"Visible banding/box step detected on horizontal profile: max_jump={max_j_h:.2f} (> 6.0)"
        assert max_j_h5 <= 6.0, f"Visible banding/box step detected on 5px horizontal band: max_jump={max_j_h5:.2f} (> 6.0)"
        assert max_j_v5 <= 6.0, f"Visible banding/box step detected on 5px vertical band: max_jump={max_j_v5:.2f} (> 6.0)"
        assert max_j_diag <= 6.0, f"Visible banding/box step detected on diagonal profile: max_jump={max_j_diag:.2f} (> 6.0)"

        # Verify glow decays smoothly from near the text edge all the way into the dark brown background (luma ~21.4)
        near_luma = sum(h_band5[:5]) / 5.0
        far_h_luma = sum(h_band5[-10:]) / 10.0
        far_v_luma = sum(v_band5[-20:]) / 20.0
        assert near_luma > 55.0, f"Expected bright glow near text edge, got {near_luma:.2f}"
        assert far_v_luma < 24.0, f"Expected glow to decay smoothly to dark brown background (~21.4), got {far_v_luma:.2f}"
        assert near_luma - far_h_luma > 30.0, f"Expected smooth outward horizontal decay, got near={near_luma:.2f}, far_h={far_h_luma:.2f}"

        # Also check zero hard cliff past the initial 12px falloff all the way to the dark background
        max_outer_h = max(abs(b - a) for a, b in zip(h_band5[12:], h_band5[13:]))
        max_outer_v = max(abs(b - a) for a, b in zip(v_band5[12:], v_band5[13:]))
        assert max_outer_h <= 6.0, f"Hard cutoff step detected in horizontal outer halo: max_step={max_outer_h:.2f}"
        assert max_outer_v <= 6.0, f"Hard cutoff step detected in vertical outer halo: max_step={max_outer_v:.2f}"

        print(
            f"PASS: test_deep_glow_2_anti_banding_and_smooth_halo "
            f"(near={near_luma:.1f} -> far_h={far_h_luma:.1f} / far_v={far_v_luma:.1f}, "
            f"max_jump_h={max_j_h:.2f}, max_jump_h5={max_j_h5:.2f}, max_jump_v5={max_j_v5:.2f}, "
            f"max_jump_diag={max_j_diag:.2f}, tail_v_px={tail_v})"
        )


def test_real_ffmpeg_crisp_4k_cc_pixel_proofs():
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        src = tmp / "src_crisp4k.mp4"
        # Synthetic 1.0s 16:9 clip with:
        # - Uniform midtone background (0x70747C, luma ~116) covering center & corners (for Brightness/Contrast + CC Vignette proofs)
        # - Sharp vertical bar texture near center (0x586070 vs 0x8890A0) for dual oversharpen edge variance proof
        # - Deep black patch (0x0A0A0C, luma ~10) below center to prove modern AE B&C keeps blacks deep (no milky washout)
        subprocess.run(
            [
                "ffmpeg", "-y", "-v", "error",
                "-f", "lavfi", "-i",
                (
                    "color=c=0x70747C:s=640x360:d=1.0:r=24,"
                    "drawbox=x=280:y=155:w=40:h=50:color=0x586070@1.0:t=fill,"
                    "drawbox=x=320:y=155:w=40:h=50:color=0x8890A0@1.0:t=fill,"
                    "drawbox=x=295:y=235:w=50:h=40:color=0x0A0A0C@1.0:t=fill"
                ),
                "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo:d=1.0",
                "-shortest", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
                str(src),
            ],
            check=True,
        )

        fw, fh = 540, 960

        def _render_variant(name: str, vf_cfg: dict) -> tuple[bytes, str]:
            out_dir = tmp / name
            out_dir.mkdir()
            look = templates.clean_look({
                "layout": "crop",
                "hook": {"show": False},
                "cap": {"show": False},
                "videoFilter": vf_cfg,
            })
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                res = render.render_clip(
                    src, out_dir, name,
                    {"start": 0.0, "end": 0.8, "hook": "", "look": look},
                    [], 640, 360,
                )
            mp4 = out_dir / res["file"]
            assert mp4.is_file() and mp4.stat().st_size > 1000, f"Empty output for {name}"
            return _read_frame_rgb(mp4, fw, fh, t=0.35), buf.getvalue()

        f_raw, _ = _render_variant("cc_raw", {"active": []})
        f_cc, log_cc = _render_variant("cc_def", {"active": ["crisp_4k_cc"]})
        assert (
            "[PeakCut] Video filters: active=[crisp_4k_cc] "
            "(crisp_4k_cc: sharp=10 usm=25@10px bc=40/25 exp=+0.20 vib=+25 glow=0.10@75px vig=75@16)"
            in log_cc
        ), f"Unexpected 4K Crisp CC terminal log: {log_cc!r}"

        # Proof 1: Sharpening edge contrast boost across the vertical bar boundary at x=270, y=450..510
        def _edge_grad(buf: bytes) -> float:
            vals = []
            for y in range(450, 510):
                row = y * fw * 3
                for x in range(264, 276):
                    i0 = row + x * 3
                    i1 = row + (x + 1) * 3
                    l0 = 0.2126 * buf[i0] + 0.7152 * buf[i0 + 1] + 0.0722 * buf[i0 + 2]
                    l1 = 0.2126 * buf[i1] + 0.7152 * buf[i1 + 1] + 0.0722 * buf[i1 + 2]
                    vals.append(abs(l1 - l0))
            return max(vals)

        grad_raw = _edge_grad(f_raw)
        grad_cc = _edge_grad(f_cc)
        assert grad_cc > grad_raw * 1.18, (
            f"Expected 4K Crisp CC dual oversharpen to measurably increase local edge gradient "
            f"(raw={grad_raw:.1f}, crisp={grad_cc:.1f})"
        )

        # Proof 2: Brightness & Contrast pop lifts center midtones while keeping deep blacks dark (NOT milky grey)
        mid_raw = _rect_mean_luma(f_raw, fw, 230, 320, 310, 380)
        mid_cc = _rect_mean_luma(f_cc, fw, 230, 320, 310, 380)
        blk_raw = _rect_mean_luma(f_raw, fw, 225, 650, 315, 710)
        blk_cc = _rect_mean_luma(f_cc, fw, 225, 650, 315, 710)
        assert mid_cc > mid_raw + 15.0, (
            f"Expected brighter center midtones under default 4K Crisp CC (raw={mid_raw:.1f}, crisp={mid_cc:.1f})"
        )
        assert blk_cc < 24.0, (
            f"Deep blacks must stay deep/punchy under modern AE B&C (raw={blk_raw:.1f}, crisp={blk_cc:.1f})"
        )

        # Proof 3: CC Vignette frames outer corners measurably darker relative to center midtones
        corner_raw = _rect_mean_luma(f_raw, fw, 12, 12, 62, 62)
        corner_cc = _rect_mean_luma(f_cc, fw, 12, 12, 62, 62)
        ratio_raw = corner_raw / max(1.0, mid_raw)
        ratio_cc = corner_cc / max(1.0, mid_cc)
        assert ratio_cc < ratio_raw - 0.18, (
            f"Expected CC Vignette to frame corners significantly darker than center "
            f"(raw corner/mid={ratio_raw:.2f}, crisp corner/mid={ratio_cc:.2f})"
        )

        # Proof 4: Stackable merging ["custom", "crisp_4k_cc"] exports cleanly without FFmpeg errors
        f_merged, log_merged = _render_variant(
            "cc_merged",
            {
                "active": ["custom", "crisp_4k_cc"],
                "configs": {
                    "custom": {"temperature": 15, "exposure": 0.25},
                },
            },
        )
        assert "[PeakCut] Video filters: active=[custom, crisp_4k_cc] (custom:" in log_merged, (
            f"Unexpected merged Custom+4KCrispCC log: {log_merged!r}"
        )
        mid_merged = _rect_mean_luma(f_merged, fw, 230, 320, 310, 380)
        assert mid_merged > mid_cc + 5.0, (
            f"Merged Custom(exp=+0.25)+4KCrispCC should brighten midtones beyond 4KCrispCC alone "
            f"(cc={mid_cc:.1f}, merged={mid_merged:.1f})"
        )

        print(
            f"PASS: test_real_ffmpeg_crisp_4k_cc_pixel_proofs "
            f"(edge={grad_raw:.1f}->{grad_cc:.1f}, mid={mid_raw:.1f}->{mid_cc:.1f}, "
            f"black={blk_raw:.1f}->{blk_cc:.1f}, corner/mid={ratio_raw:.2f}->{ratio_cc:.2f}, "
            f"merged_mid={mid_merged:.1f})"
        )


if __name__ == "__main__":
    test_registry_stacking_noop_and_legacy_hydration()
    test_font_and_feature_preservation_audit()
    test_frontend_syntax_light_sweep_fonts_and_stackable_parity()
    test_real_ffmpeg_merged_stack_pixel_proofs()
    test_real_ffmpeg_deep_glow_2_pixel_proofs()
    test_deep_glow_2_anti_banding_and_smooth_halo()
    test_real_ffmpeg_crisp_4k_cc_pixel_proofs()
    print("ALL VIDEO FILTERS TESTS PASSED")
