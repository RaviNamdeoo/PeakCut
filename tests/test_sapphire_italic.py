"""Tests for Sapphire Italic + Soft Word Rise (optical fidelity, expanded bounds, Shadow, 4 Exit Styles, UI & JS parity)."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

_TMP_ROOT = Path(tempfile.mkdtemp(prefix="pk_sap_test_"))
os.environ["PEAKCUT_DATA"] = str(_TMP_ROOT / "data")
os.environ["DATABASE_URL"] = ""

from studio import sapphire_italic  # noqa: E402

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
        media_stub.run = None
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

from studio import render, templates  # noqa: E402


def test_builtin_calibrated_defaults():
    assert "soft_word_rise" in templates.ANIMS
    assert templates.ANIMS["soft_word_rise"] == "Soft Word Rise"

    sap_tpl = next(t for t in templates.BUILTIN if t["id"] == "b-sapphire-italic")
    assert sap_tpl["name"] == "Sapphire Italic"
    cap = sap_tpl["look"]["cap"]
    assert cap["anim"] == "soft_word_rise"
    assert cap["x"] == 50.0 and cap["y"] == 62.0

    cfg = cap["sapphireItalic"]
    assert cfg["bodyFont"] == "Coolvetica Regular"
    assert cfg["highlightFont"] == "EB Garamond 08 Italic"
    assert cfg["fontSize"] == 47
    assert cfg["highlightSizeRatio"] == 129
    assert cfg["letterSpacing"] == -0.7
    assert cfg["wordSpacing"] == 10
    assert cfg["lineSpacing"] == 40
    assert cfg["maxLines"] == 2
    assert cfg["normalColor"] == "FAFAFC"
    assert cfg["highlightColor"] == "407CEC"
    assert cfg["glowMatchHighlightColor"] is True
    assert cfg["customGlowColor"] == "205BFF"
    assert cfg["glowIntensity"] == 100
    assert cfg["glowSpread"] == 100

    # Photoshop-style Shadow defaults (A. Inner, B. Drop, C. Ambient Backing)
    assert cfg["innerShadowEnabled"] is True
    assert cfg["innerShadowColor"] == "152553"
    assert cfg["innerShadowAutoTint"] is True
    assert cfg["innerShadowOpacity"] == 35
    assert cfg["innerShadowAngle"] == 0
    assert cfg["innerShadowDistance"] == 2.0
    assert cfg["innerShadowChoke"] == 15
    assert cfg["innerShadowBlur"] == 3.0
    assert cfg["specularRim"] == 100

    assert cfg["dropShadowEnabled"] is False
    assert cfg["dropShadowColor"] == "000000"
    assert cfg["dropShadowOpacity"] == 65
    assert cfg["dropShadowAngle"] == 90
    assert cfg["dropShadowDistance"] == 6
    assert cfg["dropShadowSpread"] == 0
    assert cfg["dropShadowBlur"] == 14

    assert cfg["backingEnabled"] is True
    assert cfg["backingOpacity"] == 67
    assert cfg["backingSoftness"] == 100
    assert cfg["backingSpread"] == 100
    assert cfg["navyPoolOpacity"] == 63

    # Animation + Exit defaults
    assert cfg["riseDistance"] == 55
    assert cfg["motionDurationMs"] == 825
    assert cfg["wordStaggerMs"] == 142
    assert cfg["exitStyle"] == "cut"
    assert cfg["exitDurationMs"] == 240
    assert cfg["highlightMode"] == "auto"

    # Optical constants match HTML reference reconstruction
    assert sapphire_italic.OPTICAL_WEIGHT_PX == 0.8
    assert sapphire_italic.CAPITAL_HEIGHT_SCALE == 1.11
    assert len(sapphire_italic.GLOW_BANDS_NORMAL) == 4
    assert len(sapphire_italic.GLOW_BANDS_HIGHLIGHT) == 5
    assert sapphire_italic.GLOW_BANDS_HIGHLIGHT[-1] == (45.0, 0.050)


def test_expanded_slider_bounds_and_backward_compat():
    # Expanded values survive clean_look without snapping back
    raw_look = {
        "layout": "crop",
        "cap": {
            "anim": "Sapphire Italic",
            "x": 48.5,
            "y": 71.25,
            "sapphire_italic": {
                "font_size": 120,
                "highlight_size_ratio": 185,
                "letter_spacing": -8.5,
                "word_spacing": -10,
                "line_spacing": -10,
                "glow_intensity": 280,
                "glow_spread": 0,
                "inner_shadow_enabled": True,
                "inner_shadow_auto_tint": False,
                "inner_shadow_color": "#0b1020",
                "inner_shadow_opacity": 80,
                "inner_shadow_angle": -45,
                "inner_shadow_distance": 12.5,
                "inner_shadow_choke": 40,
                "inner_shadow_blur": 9.5,
                "specular_rim": 135,
                "drop_shadow_enabled": True,
                "drop_shadow_color": "#111827",
                "drop_shadow_opacity": 72,
                "drop_shadow_angle": 120,
                "drop_shadow_distance": 18,
                "drop_shadow_spread": 25,
                "drop_shadow_blur": 32,
                "backing_enabled": True,
                "backing_opacity": 80,
                "backing_softness": 165,
                "backing_spread": 180,
                "navy_pool_opacity": 90,
                "rise_distance": 180,
                "motion_duration_ms": 1750,
                "word_stagger_ms": 0,
                "exit_style": "silk_sink",
                "exit_duration_ms": 480,
                "highlight_mode": "active",
            },
        },
    }
    cleaned = templates.clean_look(raw_look)
    cap = cleaned["cap"]
    assert cap["anim"] == "soft_word_rise"
    assert cap["size"] == 120
    cfg = cap["sapphireItalic"]
    assert cfg["fontSize"] == 120
    assert cfg["highlightSizeRatio"] == 185
    assert cfg["letterSpacing"] == -8.5
    assert cfg["wordSpacing"] == -10
    assert cfg["lineSpacing"] == -10
    assert cfg["glowIntensity"] == 280
    assert cfg["glowSpread"] == 0
    assert cfg["innerShadowAutoTint"] is False
    assert cfg["innerShadowColor"] == "0B1020"
    assert cfg["innerShadowAngle"] == -45
    assert cfg["innerShadowDistance"] == 12.5
    assert cfg["specularRim"] == 135
    assert cfg["dropShadowEnabled"] is True
    assert cfg["dropShadowDistance"] == 18
    assert cfg["backingSoftness"] == 165
    assert cfg["backingSpread"] == 180
    assert cfg["navyPoolOpacity"] == 90
    assert cfg["riseDistance"] == 180
    assert cfg["motionDurationMs"] == 1750
    assert cfg["wordStaggerMs"] == 0
    assert cfg["exitStyle"] == "silk_sink"
    assert cfg["exitDurationMs"] == 480

    # Negative lineSpacing genuinely produces tighter step than 0 and +40
    step_neg = sapphire_italic.compute_line_step(47.0, -10, 1.0)
    step_zero = sapphire_italic.compute_line_step(47.0, 0, 1.0)
    step_def = sapphire_italic.compute_line_step(47.0, 40, 1.0)
    assert step_neg < step_zero < step_def

    # Backward compatibility with legacy innerRelief & backingOpacity=0
    legacy = sapphire_italic.clean_config({"innerRelief": 42, "backingOpacity": 0})
    assert legacy["specularRim"] == 42
    assert legacy["backingEnabled"] is False

    # Extreme bounds clamping
    lo = sapphire_italic.clean_config({
        "fontSize": 1, "highlightSizeRatio": 10, "letterSpacing": -99, "wordSpacing": -99,
        "lineSpacing": -99, "glowIntensity": -5, "glowSpread": -5, "specularRim": -5,
        "riseDistance": -5, "motionDurationMs": 10, "wordStaggerMs": -10, "exitDurationMs": 5,
        "exitStyle": "bogus",
    })
    assert lo["fontSize"] == 16 and lo["highlightSizeRatio"] == 60
    assert lo["letterSpacing"] == -10.0 and lo["wordSpacing"] == -10 and lo["lineSpacing"] == -10
    assert lo["glowIntensity"] == 0 and lo["glowSpread"] == 0 and lo["specularRim"] == 0
    assert lo["riseDistance"] == 0 and lo["motionDurationMs"] == 100 and lo["wordStaggerMs"] == 0
    assert lo["exitDurationMs"] == 80 and lo["exitStyle"] == "cut"

    hi = sapphire_italic.clean_config({
        "fontSize": 999, "highlightSizeRatio": 999, "letterSpacing": 99, "wordSpacing": 999,
        "lineSpacing": 999, "glowIntensity": 999, "glowSpread": 999, "specularRim": 999,
        "backingSoftness": 999, "backingSpread": 999,
        "riseDistance": 999, "motionDurationMs": 9999, "wordStaggerMs": 9999, "exitDurationMs": 9999,
    })
    assert hi["fontSize"] == 140 and hi["highlightSizeRatio"] == 200
    assert hi["letterSpacing"] == 30.0 and hi["wordSpacing"] == 60 and hi["lineSpacing"] == 120
    assert hi["glowIntensity"] == 300 and hi["glowSpread"] == 300 and hi["specularRim"] == 150
    assert hi["backingSoftness"] == 200 and hi["backingSpread"] == 200
    assert hi["riseDistance"] == 220 and hi["motionDurationMs"] == 2000 and hi["wordStaggerMs"] == 500
    assert hi["exitDurationMs"] == 700


def test_adaptive_colors_and_reference_sapphire_palette():
    # Exact calibrated HTML reference palette for default #407CEC
    col_blue = sapphire_italic.effective_highlight_colors(sapphire_italic.default_config())
    assert col_blue["hiHex"] == "407CEC"
    assert col_blue["glowHex"] == "205BFF"
    assert col_blue["rimRgb"] == (151, 202, 255)   # #97CAFF
    assert col_blue["shadeRgb"] == (21, 53, 173)   # #1535AD
    assert col_blue["poolRgb"] == (7, 19, 72)      # #071348
    assert col_blue["innerShadowRgb"] == (21, 37, 83)

    # Custom highlight color (rose) smoothly adapts glow, rim, shade, pool & auto inner shadow
    col_rose = sapphire_italic.effective_highlight_colors(
        sapphire_italic.clean_config({"highlightColor": "F43F5E", "glowMatchHighlightColor": True})
    )
    assert col_rose["hiHex"] == "F43F5E"
    assert col_rose["glowRgb"][0] > col_rose["glowRgb"][2]
    assert col_rose["rimRgb"][0] > col_rose["shadeRgb"][0]
    assert col_rose["poolRgb"][0] > col_rose["poolRgb"][2]

    # Match OFF respects customGlowColor
    col_custom = sapphire_italic.effective_highlight_colors(
        sapphire_italic.clean_config({
            "highlightColor": "F43F5E",
            "glowMatchHighlightColor": False,
            "customGlowColor": "22C55E",
            "innerShadowAutoTint": False,
            "innerShadowColor": "000000",
        })
    )
    assert col_custom["glowHex"] == "22C55E"
    assert col_custom["innerShadowRgb"] == (0, 0, 0)


def test_all_four_exit_styles_and_short_cue_clamp():
    # Short cue clamping: exitDurationMs=700 on a 400ms cue clamps to 45% = 180ms
    cfg_long_exit = sapphire_italic.clean_config({"exitStyle": "soft_fade", "exitDurationMs": 700})
    assert abs(sapphire_italic.effective_exit_ms(400.0, cfg_long_exit) - 180.0) < 1e-4

    # 1. Cut
    cfg_cut = sapphire_italic.default_config()
    assert sapphire_italic.eval_word_motion(1990, 825, 1990, 2000, cfg_cut)[1] == 1.0
    assert sapphire_italic.eval_word_motion(2005, 825, 2005, 2000, cfg_cut)[1] == 0.0

    # 2. Soft Fade (240ms default)
    cfg_fade = sapphire_italic.clean_config({"exitStyle": "soft_fade", "exitDurationMs": 240})
    r_f, op_f, acc_f, sink_f, blur_f, bloom_f = sapphire_italic.eval_word_motion(1880, 825, 1880, 2000, cfg_fade)
    assert 0.45 < op_f < 0.55 and sink_f == 0.0 and blur_f == 0.0 and bloom_f == 1.0

    # 3. Blur Dissolve: blurFrac ramps 0->1, glow blooms > 1.0 mid-dissolve, opacity eases to 0
    cfg_bd = sapphire_italic.clean_config({"exitStyle": "blur_dissolve", "exitDurationMs": 300})
    _, op_b, _, sink_b, blur_b, bloom_b = sapphire_italic.eval_word_motion(1850, 825, 1850, 2000, cfg_bd)
    assert 0.4 < op_b < 0.6
    assert 0.3 < blur_b < 0.8
    assert bloom_b > 1.15
    assert sink_b == 0.0

    # 4. Silk Sink: downward travel > 0, cascading stagger (word 0 sinks ahead of word 4), accent dims faster than opacity
    cfg_ss = sapphire_italic.clean_config({"exitStyle": "silk_sink", "exitDurationMs": 320})
    _, op0, acc0, sink0, _, _ = sapphire_italic.eval_word_motion(1820, 825, 1820, 2000, cfg_ss, word_index=0, word_count=5)
    _, op4, acc4, sink4, _, _ = sapphire_italic.eval_word_motion(1820, 825, 1820, 2000, cfg_ss, word_index=4, word_count=5)
    assert sink0 > sink4 >= 0.0
    assert sink0 > 2.0
    assert acc0 < op0


def test_ass_fallback_and_skip_flag():
    words = [
        {"w": "I", "s": 0.0, "e": 0.14},
        {"w": "would", "s": 0.14, "e": 0.28},
        {"w": "start", "s": 0.28, "e": 0.42},
        {"w": "a", "s": 0.42, "e": 0.56},
        {"w": "Instagram", "s": 0.56, "e": 0.85},
        {"w": "page", "s": 0.85, "e": 1.15},
    ]
    look = templates.clean_look(next(t["look"] for t in templates.BUILTIN if t["id"] == "b-sapphire-italic"))
    ass_text = render.build_ass(words, 0.0, 2.0, "", look["cap"], set(), 240, 1190, show_hook=False, skip_sap_ass=False)
    assert "Dialogue:" in ass_text and "Instagram" in ass_text
    ass_skipped = render.build_ass(words, 0.0, 2.0, "", look["cap"], set(), 240, 1190, show_hook=False, skip_sap_ass=True)
    assert "Instagram" not in ass_skipped


def test_web_index_syntax_ui_structure_and_python_js_parity():
    html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
    scripts = re.findall(r"<script(?:\s[^>]*)?>(.*?)</script>", html, flags=re.S | re.I)
    assert scripts
    main_js = max(scripts, key=len)

    # 1. Valid JS syntax
    with tempfile.NamedTemporaryFile("w", suffix=".js", encoding="utf-8", delete=False) as tf:
        tf.write(main_js)
        js_path = Path(tf.name)
    try:
        res = subprocess.run(["node", "--check", str(js_path)], capture_output=True, text=True)
        assert res.returncode == 0, f"node --check failed:\n{res.stderr}"
    finally:
        js_path.unlink(missing_ok=True)

    # 2. Verify 4 clean collapsible groups, Photoshop Shadow sub-groups, 4 Exit Styles, Place overflow fix, NO bloat
    assert "<summary>Typography &amp; Spacing</summary>" in html
    assert "<summary>Colors &amp; Deep Glow</summary>" in html
    assert "<summary>Shadow</summary>" in html
    assert "<summary>Animation (Soft Word Rise)</summary>" in html
    assert '<div class="sap-sub-h">Inner Shadow</div>' in html
    assert '<div class="sap-sub-h">Drop Shadow</div>' in html
    assert '<div class="sap-sub-h">Ambient Dark Backing</div>' in html
    assert "Specular Rim Highlight" in html
    assert "Blur Dissolve" in html and "Silk Sink" in html and "Exit Duration" in html
    assert 'font-family:"sapphire-body"' in html and 'font-family:"sapphire-accent"' in html
    assert "flex-wrap:wrap" in html[html.index(".tpe-place{"):html.index(".tpe-place{") + 140]

    sap_ctl_idx = html.index("let sapCtl = ")
    sap_ctl_end = html.index("box.innerHTML =", sap_ctl_idx)
    sap_ctl_block = html[sap_ctl_idx:sap_ctl_end]
    assert "<textarea" not in sap_ctl_block
    assert "-1f" not in sap_ctl_block and "+1f" not in sap_ctl_block
    assert "Apply style + motion" not in sap_ctl_block

    # 3. Verify 60 FPS sprite cache architecture (no ctx.shadowBlur or ctx.filter in draw loop)
    render_idx = html.index("function sapRenderCanvas(")
    render_end = html.index("function sapPaintAll(", render_idx)
    render_body = html[render_idx:render_end]
    assert "drawImage(" in render_body
    assert "shadowBlur" not in render_body
    assert ".filter" not in render_body
    assert "getImageData" not in render_body

    # 4. Exact Python <-> JS parity via Node
    ls_helpers_start = html.index("function lsHex(")
    ls_helpers_end = html.index("function lsNormAnim(", ls_helpers_start)
    ls_helpers_js = html[ls_helpers_start:ls_helpers_end]
    sap_start = html.index("const SAP_BODY_DEFAULT_FONT =")
    sap_end = html.index("function sapPaintAll(", sap_start)
    sap_js = html[sap_start:sap_end]
    probe = f"""
const S = {{ tpl: {{ fonts: {{ "Poppins ExtraBold": "Poppins-ExtraBold.ttf" }} }} }};
{ls_helpers_js}
{sap_js}
const cfgDef = cleanSapphireItalicConfig({{}});
const colsBlue = sapEffectiveHighlightColors(cfgDef);
const colsRose = sapEffectiveHighlightColors(cleanSapphireItalicConfig({{ highlightColor: "F43F5E", glowMatchHighlightColor: true }}));
const kw = [...sapSelectSmartKeywords(["I", "would", "start", "a", "Instagram", "page"], cfgDef)];
const stepNeg = sapComputeLineStep(47, -10, 1);
const stepDef = sapComputeLineStep(47, 40, 1);
const motRise = sapEvalWordMotion(110, 110, 2000, cfgDef, 0, 6);
const motFade = sapEvalWordMotion(1880, 1880, 2000, cleanSapphireItalicConfig({{ exitStyle: "soft_fade", exitDurationMs: 240 }}), 0, 6);
const motBD = sapEvalWordMotion(1850, 1850, 2000, cleanSapphireItalicConfig({{ exitStyle: "blur_dissolve", exitDurationMs: 300 }}), 0, 6);
const motSS0 = sapEvalWordMotion(1820, 1820, 2000, cleanSapphireItalicConfig({{ exitStyle: "silk_sink", exitDurationMs: 320 }}), 0, 5);
const motSS4 = sapEvalWordMotion(1820, 1820, 2000, cleanSapphireItalicConfig({{ exitStyle: "silk_sink", exitDurationMs: 320 }}), 4, 5);
const shortClamp = sapEffectiveExitMs(400, cleanSapphireItalicConfig({{ exitStyle: "blur_dissolve", exitDurationMs: 700 }}));
console.log(JSON.stringify({{ cfgDef, colsBlue, colsRose, kw, stepNeg, stepDef, motRise, motFade, motBD, motSS0, motSS4, shortClamp }}));
"""
    out = subprocess.run(["node", "-e", probe], capture_output=True, text=True, check=True)
    data = json.loads(out.stdout)

    assert data["cfgDef"]["fontSize"] == 47
    assert data["colsBlue"]["glowHex"] == "205BFF"
    assert data["colsBlue"]["rimRgb"] == [151, 202, 255]
    assert data["colsBlue"]["shadeRgb"] == [21, 53, 173]
    assert data["colsBlue"]["poolRgb"] == [7, 19, 72]
    assert data["kw"] == [4]
    assert abs(data["stepNeg"] - sapphire_italic.compute_line_step(47.0, -10, 1.0)) < 1e-4
    assert abs(data["stepDef"] - sapphire_italic.compute_line_step(47.0, 40, 1.0)) < 1e-4
    assert abs(data["shortClamp"] - 180.0) < 1e-4

    # Check exact 6-tuple parity across rise + all exit styles
    cases = [
        (data["motRise"], sapphire_italic.eval_word_motion(110, 825, 110, 2000, sapphire_italic.default_config(), 0, 6)),
        (data["motFade"], sapphire_italic.eval_word_motion(1880, 825, 1880, 2000, sapphire_italic.clean_config({"exitStyle": "soft_fade", "exitDurationMs": 240}), 0, 6)),
        (data["motBD"], sapphire_italic.eval_word_motion(1850, 825, 1850, 2000, sapphire_italic.clean_config({"exitStyle": "blur_dissolve", "exitDurationMs": 300}), 0, 6)),
        (data["motSS0"], sapphire_italic.eval_word_motion(1820, 825, 1820, 2000, sapphire_italic.clean_config({"exitStyle": "silk_sink", "exitDurationMs": 320}), 0, 5)),
        (data["motSS4"], sapphire_italic.eval_word_motion(1820, 825, 1820, 2000, sapphire_italic.clean_config({"exitStyle": "silk_sink", "exitDurationMs": 320}), 4, 5)),
    ]
    for js_t, py_t in cases:
        for jv, pv in zip(js_t, py_t):
            assert abs(jv - pv) < 1e-4, f"Parity mismatch: js={js_t}, py={py_t}"


def test_iec_srgb_transfer_ign_dither_and_kernel_zero_taper():
    # 1. Python IEC 61966-2-1 linear_to_srgb & srgb_to_linear (eliminates gamma-cliff at x -> 0)
    # At x = 0.0005, old x^(1/2.2) gave 0.0315 (~8/255 cliff); exact IEC gives 12.92 * 0.0005 = 0.00646 (<2/255)
    assert abs(sapphire_italic.linear_to_srgb(0.0005) - 12.92 * 0.0005) < 1e-9
    assert sapphire_italic.linear_to_srgb(0.0005) * 255.0 < 2.0
    assert sapphire_italic.linear_to_srgb(0.0) == 0.0
    assert abs(sapphire_italic.linear_to_srgb(1.0) - 1.0) < 1e-9
    for v in (0.0, 0.0001, 0.0005, 0.0031308, 0.01, 0.18, 0.5, 0.85, 1.0):
        rt = sapphire_italic.srgb_to_linear(sapphire_italic.linear_to_srgb(v))
        assert abs(rt - v) < 1e-6, f"Round-trip failed for {v}: got {rt}"

    # 2. Separable 1D Gaussian kernel: half-width >= ceil(3.5*sigma), normalized, exact 0.0 boundary tail
    for sig in (1.6, 4.0, 10.0, 25.0, 45.0):
        k = sapphire_italic.gaussian_kernel_1d(sig)
        rad = (len(k) - 1) // 2
        assert rad >= int(sapphire_italic.math.ceil(3.5 * sig))
        assert abs(sum(k) - 1.0) < 1e-6
        assert k[0] == 0.0 and k[-1] == 0.0, f"Kernel edge not zero-tapered for sigma={sig}: {k[0]}"

    # 3. IGN dithering bounds & zero-mean property
    vals = [sapphire_italic.ign_dither_scalar(x, y) for y in range(32) for x in range(32)]
    assert min(vals) >= -(0.6 / 255.0) - 1e-9
    assert max(vals) <= +(0.6 / 255.0) + 1e-9
    assert abs(sum(vals) / len(vals)) < 0.05 / 255.0

    # 4. Ensure no raw 1/2.2 gamma power remains in Sapphire renderer (Python or JS)
    py_src = (ROOT / "studio" / "sapphire_italic.py").read_text(encoding="utf-8")
    assert "1.0 / 2.2" not in py_src and "1 / 2.2" not in py_src and "1/2.2" not in py_src
    html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
    sap_start = html.index("const SAP_BODY_DEFAULT_FONT =")
    sap_end = html.index("function sapPaintAll(", sap_start)
    sap_js = html[sap_start:sap_end]
    assert "1 / 2.2" not in sap_js and "1/2.2" not in sap_js and ", 2.2)" not in sap_js


def test_pixel_smooth_falloff_no_banding_and_no_overlap_double_darkening():
    """Run real 2D float-buffer glow + unified backing renders using the actual JS code from web/index.html."""
    html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
    ls_helpers_start = html.index("function lsHex(")
    ls_helpers_end = html.index("function lsNormAnim(", ls_helpers_start)
    ls_helpers_js = html[ls_helpers_start:ls_helpers_end]
    sap_start = html.index("const SAP_BODY_DEFAULT_FONT =")
    sap_end = html.index("function sapPaintAll(", sap_start)
    sap_js = html[sap_start:sap_end]

    probe = f"""
const S = {{ tpl: {{ fonts: {{ "Poppins ExtraBold": "Poppins-ExtraBold.ttf" }} }} }};
{ls_helpers_js}
{sap_js}

// A. Verify JS <-> Python parity for IEC sRGB, IGN dither, and 3.5-sigma kernel
const srgbSamples = [0, 0.0001, 0.0005, 0.0031308, 0.01, 0.18, 0.5, 1.0].map(v => [v, sapLinearToSrgb(v), sapSrgbToLinear(sapLinearToSrgb(v))]);
const k10 = Array.from(sapGaussianKernel1D(10));
const ignSamples = [[0,0],[7,13],[31,19],[100,200]].map(([x,y]) => sapIgnDither(x, y));

// B. Real 2D 5-band Deep Glow radial falloff test (highlight sapphire blue #205BFF)
const gw = 520, gh = 460;
const mask = new Float32Array(gw * gh);
const gx0 = 225, gx1 = 295, gy0 = 205, gy1 = 255;
for (let y = gy0; y < gy1; y++) {{
  for (let x = gx0; x < gx1; x++) mask[y * gw + x] = 1.0;
}}
const tint = [32, 91, 255];
const lr = sapSrgbToLinear(tint[0] / 255);
const lg = sapSrgbToLinear(tint[1] / 255);
const lb = sapSrgbToLinear(tint[2] / 255);
const energy = new Float32Array(gw * gh);
for (const [sigD, gain] of SAP_GLOW_BANDS_HIGHLIGHT) {{
  const b = _sapGaussianBlurF32(mask, gw, gh, sigD);
  for (let i = 0; i < gw * gh; i++) energy[i] += b[i] * gain;
}}
// Quantize blue channel exactly as _sapBakeWordSprite does (IEC sRGB + IGN dither, zero noise floor)
const cy = 230;
const glowScan = [];
let bgNonZero = 0;
for (let x = gx1; x < gw; x++) {{
  const idx = cy * gw + x;
  const e = energy[idx];
  let b8 = 0;
  if (e > 1e-6) {{
    const sb0 = sapLinearToSrgb(1 - Math.exp(-e * lb * 1.15));
    if (sb0 > 0.0002) {{
      const sb = Math.max(0, Math.min(1, sb0 + sapIgnDither(x, cy)));
      b8 = Math.min(255, Math.round(sb * 255));
    }}
  }}
  if (e <= 1e-6 && b8 !== 0) bgNonZero++;
  glowScan.push(b8);
}}

// C. Real 2D Unified Backing overlap & navy-over-charcoal non-stacking test (qDiv=4, fSig=30/4=7.5)
const cw = 720, ch = 540, qDiv = 4, qW = cw / qDiv, qH = ch / qDiv, qScale = 1 / qDiv;
const charBuf = new Float32Array(qW * qH);
const navyBuf = new Float32Array(qW * qH);
// Stamp 3 adjacent words ("Build", "a", "quiet") + highlight word ("brand") with realistic overlap
const pills = [
  {{ xc: 230, yc: 235, rx: 85, ry: 52, hi: false }},
  {{ xc: 330, yc: 235, rx: 52, ry: 52, hi: false }},
  {{ xc: 440, yc: 235, rx: 90, ry: 52, hi: false }},
  {{ xc: 360, yc: 315, rx: 110, ry: 56, hi: true }},
];
for (const p of pills) {{
  _sapStampUnionPill(charBuf, qW, qH, p.xc, p.yc, p.rx, p.ry, 1.0, qScale);
  if (p.hi) _sapStampUnionPill(navyBuf, qW, qH, p.xc, p.yc, p.rx * 1.06, p.ry * 1.08, 1.0, qScale);
}}
const fSig = SAP_BACKING_FEATHER_SIGMA * qScale;
const cBlur = _sapBlurSep1D(charBuf, qW, qH, fSig);
const nBlur = _sapBlurSep1D(navyBuf, qW, qH, fSig * 1.05);
const cOp = 0.67, nOp = 0.63;
const cr = SAP_CHARCOAL_RGB[0], cg = SAP_CHARCOAL_RGB[1], cb = SAP_CHARCOAL_RGB[2];
const nr = 7, ng = 19, nb = 72;
let maxAlpha = 0, hiAlpha = 0, hiR = 0, hiB = 0;
const bkA = new Uint8Array(qW * qH);
for (let y = 0; y < qH; y++) {{
  for (let x = 0; x < qW; x++) {{
    const i = y * qW + x;
    const ca = Math.min(1, cBlur[i] * cOp);
    const na = Math.min(1, nBlur[i] * nOp);
    const outA = Math.max(ca, na);
    if (outA <= 0.0002) continue;
    const navyMix = Math.min(1, na / Math.max(outA, 1e-6));
    const d = sapIgnDither(x, y);
    const qa = Math.max(0, Math.min(255, Math.round((outA + d) * 255)));
    bkA[i] = qa;
    if (qa > maxAlpha) maxAlpha = qa;
    if (x === Math.round(360 * qScale) && y === Math.round(315 * qScale)) {{
      hiAlpha = qa;
      hiR = Math.round(cr * (1 - navyMix) + nr * navyMix);
      hiB = Math.round(cb * (1 - navyMix) + nb * navyMix);
    }}
  }}
}}
// Upsample backing alpha back to full-res (720x540) to inspect 1-pixel outward radial falloff above top line
const bkAF32 = new Float32Array(qW * qH);
for (let i = 0; i < qW * qH; i++) bkAF32[i] = bkA[i];
const bkFull = _sapResampleBilinear(bkAF32, qW, qH, cw, ch);
const bkTopScan = [];
for (let y = 235 - 52; y >= 0; y--) {{
  bkTopScan.push(Math.round(bkFull[y * cw + 330]));
}}
console.log(JSON.stringify({{ srgbSamples, k10Edge: [k10[0], k10[k10.length - 1]], k10Len: k10.length, ignSamples, glowScan, bgNonZero, maxAlpha, hiAlpha, hiR, hiB, bkTopScan }}));
"""
    out = subprocess.run(["node", "-e", probe], capture_output=True, text=True, check=True)
    res = json.loads(out.stdout)

    # 1. JS <-> Python parity checks
    for v, js_srgb, js_rt in res["srgbSamples"]:
        py_srgb = sapphire_italic.linear_to_srgb(v)
        assert abs(js_srgb - py_srgb) < 1e-6, f"IEC sRGB mismatch at {v}: js={js_srgb}, py={py_srgb}"
        assert abs(js_rt - v) < 1e-6
    assert res["k10Edge"] == [0.0, 0.0]
    assert res["k10Len"] == len(sapphire_italic.gaussian_kernel_1d(10.0))
    for (x, y), js_d in zip([(0, 0), (7, 13), (31, 19), (100, 200)], res["ignSamples"]):
        assert abs(js_d - sapphire_italic.ign_dither_scalar(x, y)) < 1e-6

    # 2. Deep Glow radial falloff > 10 px from glyph: smooth < 5/255 per-pixel step, decays cleanly to 0, zero noise floor
    glow_scan = res["glowScan"]
    assert res["bgNonZero"] == 0
    assert glow_scan[0] > 100, f"Expected strong inner glow near glyph, got {glow_scan[0]}"
    assert glow_scan[-1] == 0, f"Expected outer glow to reach exact 0 before sprite edge, got {glow_scan[-1]}"
    max_glow_step = max(abs(glow_scan[i] - glow_scan[i - 1]) for i in range(11, len(glow_scan)))
    assert max_glow_step < 5, f"Glow banding/cliff detected (>10px from glyph): max step = {max_glow_step}/255"
    # Monotonic decay (allowing at most +2/255 from zero-mean IGN dither)
    for i in range(11, len(glow_scan)):
        assert glow_scan[i] - glow_scan[i - 1] <= 2, f"Non-monotonic glow bump at d={i}: {glow_scan[i-1]}->{glow_scan[i]}"

    # 3. Unified backing: NO double-darkening in overlap or under highlight word, smooth radial falloff to 0
    # 67% = 170.85 -> with IGN dither at most 172 (old stacking produced 0.88 = 224!)
    assert res["maxAlpha"] <= 173, f"Double-darkening detected in overlapping backing: maxAlpha={res['maxAlpha']}/255"
    assert res["hiAlpha"] <= 173, f"Navy pool stacked over charcoal: hiAlpha={res['hiAlpha']}/255"
    assert res["hiB"] > res["hiR"] + 25, f"Expected midnight-navy tint behind highlight word: R={res['hiR']}, B={res['hiB']}"

    bk_scan = res["bkTopScan"]
    assert res["maxAlpha"] > 150, f"Expected solid backing inside pill center, got {res['maxAlpha']}"
    assert bk_scan[0] > 70, f"Expected ~50% feathered backing at pill edge, got {bk_scan[0]}"
    assert bk_scan[-1] == 0, f"Expected feathered backing to decay cleanly to 0 before canvas edge, got {bk_scan[-1]}"
    max_bk_step = max(abs(bk_scan[i] - bk_scan[i - 1]) for i in range(11, len(bk_scan)))
    assert max_bk_step < 5, f"Backing banding/cliff detected (>10px from pill): max step = {max_bk_step}/255"


def main():
    tests = [
        test_builtin_calibrated_defaults,
        test_expanded_slider_bounds_and_backward_compat,
        test_adaptive_colors_and_reference_sapphire_palette,
        test_all_four_exit_styles_and_short_cue_clamp,
        test_ass_fallback_and_skip_flag,
        test_web_index_syntax_ui_structure_and_python_js_parity,
        test_iec_srgb_transfer_ign_dither_and_kernel_zero_taper,
        test_pixel_smooth_falloff_no_banding_and_no_overlap_double_darkening,
    ]
    for fn in tests:
        fn()
        print(f"PASS  {fn.__name__}")
    print(f"\nAll {len(tests)} Sapphire Italic + Soft Word Rise tests passed!")


if __name__ == "__main__":
    main()
