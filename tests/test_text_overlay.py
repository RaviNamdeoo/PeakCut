"""End-to-end verification tests for the 4th Style Editor section: Text (Persistent Full-Video Overlay).

Covers:
  1. Font Preservation Audit (exact 22 keys in templates.FONTS, all files present, light_sweep._all_bundled intact).
  2. Defaults (show=False zero-regression), zero key pollution on existing styles, clamping,
     camelCase/snake_case hydration, 1-pixel X/Y precision round-trip, custom local font resolution.
  3. web/index.html JS syntax validation (node --check), UI controls presence, and Python <-> JS parity via Node.
  4. Real PNG + real render.render_clip() FFmpeg pixel-level proof (Windows-safe path escaping):
     - Persistent text visible at both t=0.20s (start) and t=2.80s (end) of a 3s exported clip + terminal log.
     - Deep Glow ON produces wider multi-octave bloom halo than OFF with zero rectangular edge clipping.
     - Glow-pass Chromatic Aberration ON (Red & Blue) produces measurable R/B channel separation vs OFF.
     - Shadow, Outline, and Background Box render visibly and sit cleanly ON TOP of 4:5 Split Bar dividers.
  5. NVIDIA RTX 2060 hardware encoder & decoder fallback chain (nvenc_cuda -> nvenc -> qsv -> libx264 / CPU).
"""
import contextlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# Isolated temporary PEAKCUT_DATA before importing studio modules
_TMP_ROOT = Path(tempfile.mkdtemp(prefix="pk_txt_test_"))
os.environ["PEAKCUT_DATA"] = str(_TMP_ROOT / "data")
os.environ["DATABASE_URL"] = ""

from studio import light_sweep, text_overlay  # noqa: E402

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

from studio import config, framed_split, media, render, templates  # noqa: E402


EXPECTED_FONTS_KEYS = [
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
    "Akira Expanded Super Bold",
    "Authentica",
    "Autography",
    "Bebas Kai",
    "C059 Bold",
    "C059 Roman",
    "Clust",
    "Cluts PERSONAL USED",
    "Handwind",
    "Sharpen",
    "Sign Style DEMO",
]


def _extract_rgb24(video_path: Path, t_sec: float, w: int = 1080, h: int = 1920) -> bytes:
    cmd = [
        "ffmpeg", "-v", "error", "-ss", f"{t_sec:.2f}", "-i", str(video_path),
        "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1",
    ]
    out = subprocess.check_output(cmd, timeout=60)
    assert len(out) == w * h * 3, f"Expected {w * h * 3} RGB bytes, got {len(out)}"
    return out


def _extract_rgba_png(png_path: Path, w: int, h: int) -> bytes:
    cmd = [
        "ffmpeg", "-v", "error", "-i", str(png_path),
        "-f", "rawvideo", "-pix_fmt", "rgba", "pipe:1",
    ]
    out = subprocess.check_output(cmd, timeout=60)
    assert len(out) == w * h * 4, f"Expected {w * h * 4} RGBA bytes, got {len(out)}"
    return out


def _region_stats_rgb(buf: bytes, w: int, x0: int, y0: int, x1: int, y1: int):
    n = 0
    sr = sg = sb = 0
    bright = 0
    rb_sum = 0
    rb_sep = 0
    for y in range(y0, y1):
        row = y * w * 3
        for x in range(x0, x1):
            i = row + x * 3
            r, g, b = buf[i], buf[i + 1], buf[i + 2]
            sr += r
            sg += g
            sb += b
            if max(r, g, b) > 150:
                bright += 1
            d = abs(r - b)
            rb_sum += d
            if d > 15:
                rb_sep += 1
            n += 1
    assert n > 0
    return {
        "n": n,
        "r": sr / n,
        "g": sg / n,
        "b": sb / n,
        "bright": bright,
        "rb_sum": rb_sum,
        "rb_sep": rb_sep,
    }


def _make_source_video(dst: Path, dur: float = 3.0, color: str = "0x10141C"):
    cmd = [
        "ffmpeg", "-y", "-v", "error",
        "-f", "lavfi", "-i", f"color=c={color}:s=1280x720:r=25:d={dur:.2f}",
        "-f", "lavfi", "-i", f"anullsrc=r=44100:cl=stereo:d={dur:.2f}",
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-shortest", str(dst),
    ]
    subprocess.run(cmd, check=True, capture_output=True, timeout=60)


# ---------------------------------------------------------------------------
# 1. Font Preservation Audit
# ---------------------------------------------------------------------------
def test_font_preservation_audit():
    actual_keys = list(templates.FONTS.keys())
    assert actual_keys == EXPECTED_FONTS_KEYS, (
        f"FONTS dictionary changed!\nExpected ({len(EXPECTED_FONTS_KEYS)}): {EXPECTED_FONTS_KEYS}\n"
        f"Actual ({len(actual_keys)}): {actual_keys}"
    )
    assert len(actual_keys) == 22
    fonts_dir = ROOT / "studio" / "fonts"
    for name, fname in templates.FONTS.items():
        fp = fonts_dir / fname
        assert fp.is_file(), f"Missing font file for {name}: {fp}"

    # light_sweep._all_bundled() must still include all bundled/custom fonts untouched
    bundled = light_sweep._all_bundled()
    for name in EXPECTED_FONTS_KEYS:
        assert name in bundled, f"light_sweep._all_bundled() missing {name}"
        assert (fonts_dir / bundled[name]).is_file()
    print("[PASS] 1. Font Preservation Audit (22/22 fonts intact, _all_bundled() untouched)")


# ---------------------------------------------------------------------------
# 2. Defaults, Zero Regression, Clamping, 1-Pixel X/Y Precision, Custom Fonts
# ---------------------------------------------------------------------------
def test_config_and_precision():
    d = text_overlay.default_config()
    assert d["show"] is False
    assert d["text"] == ""
    assert d["x"] == 50.0 and d["y"] == 90.0
    assert d["glowEnabled"] is False
    assert d["glowRadius"] == 220 and d["glowExposure"] == 0.35
    assert d["glowThreshold"] == 0 and d["glowThresholdSmooth"] == 25
    assert d["glowBlendMode"] == "screen"
    assert d["glowGamma"] == 2.2
    assert d["glowAspectRatio"] == 1.0
    assert d["glowCaEnabled"] is False and d["glowCaChannels"] == "rb" and d["glowCaAmount"] == 0.25
    assert d["glowTintEnabled"] is False and d["glowTintStrength"] == 50
    assert d["glowQuality"] == "balanced" and d["glowDither"] is True
    assert d["glowView"] == "final" and d["glowSourceOpacity"] == 100
    assert d["shadowEnabled"] is False and d["shadowOpacity"] == 70 and d["shadowBlur"] == 14
    assert d["shadowDistance"] == 3 and d["shadowAngle"] == 90
    assert d["outlineEnabled"] is False and d["outlineWidth"] == 3
    assert d["boxEnabled"] is False and d["boxOpacity"] == 55 and d["boxPadding"] == 14 and d["boxRadius"] == 14
    assert d["opacity"] == 85 and d["size"] == 44 and d["letterSpacing"] == 1

    # Zero regression: existing built-in styles do not get polluted with textOverlay
    for b in templates.BUILTIN:
        cleaned = templates.clean_look(b["look"])
        assert "textOverlay" not in cleaned, f"Built-in {b['id']} polluted with textOverlay"

    # Clamping & snake_case/camelCase hydration
    dirty = {
        "show": True,
        "text": "  @MyHandle \r\n#PeakCut  ",
        "glow_enabled": True,
        "glow_radius": 9999,
        "glow_exposure": 9.5,
        "glow_threshold": -20,
        "glow_threshold_smooth": 500,
        "glow_blend_mode": "INVALID",
        "glow_gamma": 0.2,
        "glow_aspect_ratio": 99.0,
        "glow_ca_enabled": True,
        "glow_ca_channels": "rg",
        "glow_ca_amount": 99.0,
        "glow_tint_enabled": True,
        "glow_tint_color": "#00ffaa",
        "glow_tint_strength": 150,
        "glow_quality": "high",
        "glow_dither": False,
        "glow_view": "glow_only",
        "glow_source_opacity": -5,
        "shadow_enabled": True,
        "shadow_color": "badhex",
        "shadow_opacity": 200,
        "shadow_blur": 999,
        "shadow_distance": 999,
        "shadow_angle": 450,
        "outline_enabled": True,
        "outline_width": 99,
        "box_enabled": True,
        "box_opacity": 200,
        "box_padding": 200,
        "box_radius": 200,
        "font": "Akira Expanded Super Bold",
        "size": 500,
        "color": "#ff0055",
        "opacity": 150,
        "letter_spacing": 50,
        "text_case": "upper",
        "align": "right",
        "line_height": 5.0,
        "italic": True,
        "rotation": 99,
        "x": 120.0,
        "y": -5.0,
    }
    c = text_overlay.clean_config(dirty)
    assert c["show"] is True
    assert "\r" not in c["text"] and "@MyHandle" in c["text"]
    assert c["glowRadius"] == 500
    assert c["glowExposure"] == 3.0
    assert c["glowThreshold"] == 0 and c["glowThresholdSmooth"] == 100
    assert c["glowBlendMode"] == "screen"
    assert c["glowGamma"] == 1.0
    assert c["glowAspectRatio"] == 4.0
    assert c["glowCaEnabled"] is True and c["glowCaChannels"] == "rg" and c["glowCaAmount"] == 5.0
    assert c["glowTintColor"] == "00FFAA" and c["glowTintStrength"] == 100
    assert c["glowQuality"] == "high" and c["glowDither"] is False
    assert c["glowView"] == "glow_only" and c["glowSourceOpacity"] == 0
    assert c["shadowColor"] == "000000" and c["shadowOpacity"] == 100
    assert c["shadowBlur"] == 45 and c["shadowDistance"] == 30 and c["shadowAngle"] == 360
    assert c["outlineWidth"] == 16
    assert c["boxOpacity"] == 100 and c["boxPadding"] == 40 and c["boxRadius"] == 50
    assert c["font"] == "Akira Expanded Super Bold"
    assert c["size"] == 160 and c["color"] == "FF0055" and c["opacity"] == 100
    assert c["letterSpacing"] == 24 and c["textCase"] == "upper" and c["align"] == "right"
    assert c["lineHeight"] == 2.0 and c["italic"] is True and c["rotation"] == 45
    assert c["x"] == 100.0 and c["y"] == 0.0

    # clean_look preserves enabled textOverlay cleanly
    look_with_txt = templates.clean_look({"layout": "crop", "textOverlay": {"show": True, "text": "@demo", "x": 33.426, "y": 87.656}})
    assert "textOverlay" in look_with_txt
    assert look_with_txt["textOverlay"]["show"] is True
    assert look_with_txt["textOverlay"]["x"] == 33.426
    assert look_with_txt["textOverlay"]["y"] == 87.656

    # 1-pixel X/Y round-trip precision across ALL 1080 X pixels and 1920 Y pixels
    for px in range(0, 1081):
        pct = round(px / 1080.0 * 100.0, 3)
        cc = text_overlay.clean_config({"x": pct})
        assert round(cc["x"] / 100.0 * 1080.0) == px, f"X 1px mismatch at {px}"
    for py in range(0, 1921):
        pct = round(py / 1920.0 * 100.0, 3)
        cc = text_overlay.clean_config({"y": pct})
        assert round(cc["y"] / 100.0 * 1920.0) == py, f"Y 1px mismatch at {py}"

    # Every font in templates.FONTS resolves cleanly; unknown falls back
    for fname in EXPECTED_FONTS_KEYS:
        assert text_overlay.clean_config({"font": fname})["font"] == fname
        fp = text_overlay.resolve_font_path(fname)
        assert fp.is_file()
    assert text_overlay.clean_config({"font": "Nonexistent Font 123"})["font"] == "Poppins ExtraBold"

    # Log line format verification
    log_s = text_overlay.format_log_line(
        {"show": True, "text": "@PeakCut", "font": "Bebas Kai", "glowEnabled": True,
         "glowCaEnabled": True, "shadowEnabled": True, "x": 50.0, "y": 90.0},
        1080, 1920,
    )
    assert log_s == "[PeakCut] Text overlay: text='@PeakCut' font=Bebas Kai glow=on ca=on shadow=on pos=(540px,1728px)", log_s
    print("[PASS] 2. Defaults, zero-regression, clamping, 1-pixel X/Y precision, and custom font lookup")


# ---------------------------------------------------------------------------
# 3. web/index.html JS Syntax, UI Structure, & Python <-> JS Parity via Node
# ---------------------------------------------------------------------------
def test_frontend_syntax_and_parity():
    html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
    scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>([\s\S]*?)</script>", html)
    assert len(scripts) >= 1, "Expected inline script in web/index.html"

    # Check UI markers
    for marker in (
        '["text", "Text"]',
        "Show persistent text",
        "Deep Glow",
        "Chromatic Aberration",
        "Anti-Banding Dither",
        "Source Opacity",
        "Outline / Stroke",
        "Background Box",
        "Typography &amp; Look",
        "Precise Placement",
        'data-drag="txt"',
        'data-act="txtposcenter"',
        'data-act="txtreset"',
    ):
        assert marker in html, f"Missing UI marker in web/index.html: {marker}"

    js = scripts[0]
    with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as f:
        f.write(js)
        tmp_js = Path(f.name)
    try:
        r = subprocess.run(["node", "--check", str(tmp_js)], capture_output=True, text=True)
        assert r.returncode == 0, f"node --check failed:\n{r.stderr}"
    finally:
        tmp_js.unlink(missing_ok=True)

    # Extract pure Text Overlay JS constants + functions and run Node parity check against Python
    start_m = js.index("const TXT_DEFAULT_FONT")
    end_m = js.index("function txtGetCfg(")
    snippet = js[start_m:end_m]
    probe_js = f"""
const S = {{ tpl: {{ fonts: {json.dumps(dict(templates.FONTS))} }} }};
{snippet}
const res = {{
  def: defaultTextOverlayConfig(),
  clean: cleanTextOverlayConfig({{
    show: true, text: "@Test\\nLine2", glowEnabled: true, glowRadius: 999,
    glowExposure: 1.25, glowCaEnabled: true, glowCaChannels: "gb", glowCaAmount: 2.35,
    glowTintEnabled: true, glowTintColor: "#00ccff", glowTintStrength: 75,
    font: "Sign Style DEMO", x: 33.426, y: 87.656, rotation: -12, italic: true
  }}),
  sh: txtShadowOffset(10, 45),
  ar: txtAspectRadii(220, 2.0),
  c_up: txtApplyCase("hello @World", "upper"),
  c_lo: txtApplyCase("Hello @WORLD", "lower"),
}};
console.log(JSON.stringify(res));
"""
    out = subprocess.check_output(["node", "-e", probe_js], text=True, timeout=30)
    js_res = json.loads(out)

    py_def = text_overlay.default_config()
    assert js_res["def"] == py_def, f"Default config mismatch:\nJS: {js_res['def']}\nPY: {py_def}"

    py_clean = text_overlay.clean_config({
        "show": True, "text": "@Test\nLine2", "glowEnabled": True, "glowRadius": 999,
        "glowExposure": 1.25, "glowCaEnabled": True, "glowCaChannels": "gb", "glowCaAmount": 2.35,
        "glowTintEnabled": True, "glowTintColor": "#00ccff", "glowTintStrength": 75,
        "font": "Sign Style DEMO", "x": 33.426, "y": 87.656, "rotation": -12, "italic": True,
    })
    assert js_res["clean"] == py_clean, f"Clean config mismatch:\nJS: {js_res['clean']}\nPY: {py_clean}"

    py_sh = text_overlay.shadow_offset(10, 45)
    assert abs(js_res["sh"][0] - py_sh[0]) < 1e-6 and abs(js_res["sh"][1] - py_sh[1]) < 1e-6
    py_ar = text_overlay.aspect_radii(220, 2.0)
    assert abs(js_res["ar"][0] - py_ar[0]) < 1e-6 and abs(js_res["ar"][1] - py_ar[1]) < 1e-6
    assert js_res["c_up"] == text_overlay.apply_case("hello @World", "upper")
    assert js_res["c_lo"] == text_overlay.apply_case("Hello @WORLD", "lower")
    print("[PASS] 3. web/index.html JS syntax (node --check), UI markers, and Python <-> JS parity")


# ---------------------------------------------------------------------------
# 4. Real PNG + Real render.render_clip() FFmpeg Export & Pixel-Level Proof
# ---------------------------------------------------------------------------
def test_real_ffmpeg_export_and_pixels():
    work = _TMP_ROOT / "export_tests"
    work.mkdir(parents=True, exist_ok=True)
    src = work / "src.mp4"
    _make_source_video(src, dur=3.0, color="0x10141C")

    # 4a. Persistent visibility at both t=0.20s (start) and t=2.80s (end) + log line
    look_persist = {
        "layout": "crop",
        "cap": {"show": False, "anim": "pop", "font": "Poppins ExtraBold", "size": 90,
                "color": "FFFFFF", "hi": "FFE500", "outline": 0, "shadow": False, "upper": False, "y": 80, "per": 3},
        "hook": {"show": False},
        "textOverlay": {
            "show": True,
            "text": "@PEAKCUT",
            "font": "Anton",
            "size": 96,
            "color": "FFFFFF",
            "opacity": 100,
            "glowEnabled": False,
            "x": 50.0,
            "y": 50.0,
        },
    }
    log_buf = io.StringIO()
    with contextlib.redirect_stdout(log_buf):
        res_p = render.render_clip(src, work, "persist", {"start": 0.0, "end": 3.0, "look": look_persist}, [], 1280, 720)
    logs = log_buf.getvalue()
    assert "[PeakCut] Text overlay: text='@PEAKCUT' font=Anton glow=off ca=off shadow=off pos=(540px,960px)" in logs, logs
    out_persist = work / res_p["file"]
    assert out_persist.is_file() and out_persist.stat().st_size > 1000

    frame_start = _extract_rgb24(out_persist, 0.20)
    frame_end = _extract_rgb24(out_persist, 2.80)
    st_start = _region_stats_rgb(frame_start, 1080, 260, 860, 820, 1060)
    st_end = _region_stats_rgb(frame_end, 1080, 260, 860, 820, 1060)
    st_bg = _region_stats_rgb(frame_start, 1080, 40, 40, 240, 240)
    assert st_start["bright"] > 2000, f"Text not visible at start t=0.20s: {st_start}"
    assert st_end["bright"] > 2000, f"Text not visible at end t=2.80s: {st_end}"
    assert st_bg["bright"] == 0, f"Unexpected bright pixels in clean background: {st_bg}"

    # Verify disabled (show=False) renders zero text pixels
    look_off = dict(look_persist, textOverlay={"show": False, "text": "@HIDDEN", "x": 50.0, "y": 50.0})
    res_off = render.render_clip(src, work, "disabled", {"start": 0.0, "end": 3.0, "look": look_off}, [], 1280, 720)
    frame_off = _extract_rgb24(work / res_off["file"], 1.0)
    st_off_mid = _region_stats_rgb(frame_off, 1080, 260, 860, 820, 1060)
    assert st_off_mid["bright"] == 0, f"Disabled textOverlay should draw nothing: {st_off_mid}"

    # 4b. Deep Glow ON vs OFF wider multi-octave bloom halo & zero rectangular edge clipping
    png_no_glow = work / "no_glow.png"
    png_glow = work / "with_glow.png"
    base_txt = {
        "show": True, "text": "@GLOW", "font": "Akira Expanded Super Bold",
        "size": 84, "color": "FFFFFF", "opacity": 100, "x": 50.0, "y": 50.0,
    }
    meta_no = text_overlay.render_overlay_png({**base_txt, "glowEnabled": False}, 1080, 1920, png_no_glow)
    meta_gl = text_overlay.render_overlay_png(
        {**base_txt, "glowEnabled": True, "glowRadius": 220, "glowExposure": 0.75, "glowQuality": "balanced"},
        1080, 1920, png_glow,
    )
    assert meta_gl["w"] > meta_no["w"] + 200 and meta_gl["h"] > meta_no["h"] + 200, (meta_no, meta_gl)

    raw_no = _extract_rgba_png(png_no_glow, meta_no["w"], meta_no["h"])
    raw_gl = _extract_rgba_png(png_glow, meta_gl["w"], meta_gl["h"])
    vis_no = sum(1 for i in range(3, len(raw_no), 4) if raw_no[i] > 10)
    vis_gl = sum(1 for i in range(3, len(raw_gl), 4) if raw_gl[i] > 10)
    assert vis_gl > vis_no * 2.5, f"Deep Glow ON should have much wider bloom halo: no={vis_no}, glow={vis_gl}"

    # Zero rectangular edge clipping: check outer 1px border of centered glow PNG decays smoothly
    gw, gh = meta_gl["w"], meta_gl["h"]
    top_max = max(raw_gl[(x * 4) + 3] for x in range(gw))
    bot_max = max(raw_gl[((gh - 1) * gw + x) * 4 + 3] for x in range(gw))
    left_max = max(raw_gl[(y * gw) * 4 + 3] for y in range(gh))
    right_max = max(raw_gl[(y * gw + (gw - 1)) * 4 + 3] for y in range(gh))
    assert max(top_max, bot_max, left_max, right_max) < 30, (
        f"Hard edge clipping detected on glow border: top={top_max}, bot={bot_max}, left={left_max}, right={right_max}"
    )

    # 4c. Glow-Pass Chromatic Aberration ON (Red & Blue) vs OFF on exported MP4
    look_ca_off = dict(look_persist, textOverlay={
        **base_txt, "glowEnabled": True, "glowRadius": 220, "glowExposure": 0.75,
        "glowCaEnabled": False,
    })
    look_ca_on = dict(look_persist, textOverlay={
        **base_txt, "glowEnabled": True, "glowRadius": 220, "glowExposure": 0.75,
        "glowCaEnabled": True, "glowCaChannels": "rb", "glowCaAmount": 1.25,
    })
    res_ca_off = render.render_clip(src, work, "ca_off", {"start": 0.0, "end": 3.0, "look": look_ca_off}, [], 1280, 720)
    res_ca_on = render.render_clip(src, work, "ca_on", {"start": 0.0, "end": 3.0, "look": look_ca_on}, [], 1280, 720)

    f_ca_off = _extract_rgb24(work / res_ca_off["file"], 1.0)
    f_ca_on = _extract_rgb24(work / res_ca_on["file"], 1.0)
    st_ca_off = _region_stats_rgb(f_ca_off, 1080, 120, 740, 960, 1180)
    st_ca_on = _region_stats_rgb(f_ca_on, 1080, 120, 740, 960, 1180)
    assert st_ca_on["rb_sep"] > st_ca_off["rb_sep"] + 500, (
        f"Expected measurable R/B Chromatic Aberration fringe: OFF={st_ca_off}, ON={st_ca_on}"
    )

    # 4d. Shadow, Outline, Background Box ON TOP of 4:5 Split Bar white divider (y=960)
    fs_cfg = framed_split.default_config()
    fs_cfg["separator"]["show"] = True
    fs_cfg["separator"]["thickness"] = 18
    fs_cfg["separator"]["color"] = "FFFFFF"
    fs_cfg["separator"]["opacity"] = 100
    fs_cfg["separator"]["widthPct"] = 100
    look_fs = {
        "layout": "framed_split",
        "framedSplitConfig": fs_cfg,
        "cap": look_persist["cap"],
        "hook": {"show": False},
        "textOverlay": {
            "show": True,
            "text": "@TOPMOST",
            "font": "Bebas Kai",
            "size": 88,
            "color": "00FFCC",
            "opacity": 100,
            "glowEnabled": True,
            "glowRadius": 160,
            "glowExposure": 0.45,
            "shadowEnabled": True,
            "shadowColor": "000000",
            "shadowOpacity": 85,
            "shadowBlur": 12,
            "shadowDistance": 6,
            "shadowAngle": 90,
            "outlineEnabled": True,
            "outlineColor": "FF2222",
            "outlineWidth": 6,
            "boxEnabled": True,
            "boxColor": "142850",
            "boxOpacity": 95,
            "boxPadding": 26,
            "boxRadius": 16,
            "x": 50.0,
            "y": 50.0,
        },
    }
    res_fs = render.render_clip(src, work, "topmost_fs", {"start": 0.0, "end": 3.0, "look": look_fs}, [], 1280, 720)
    f_fs = _extract_rgb24(work / res_fs["file"], 1.0)
    # On the far left of the separator line (y=960, x=20..80), white separator bar is visible
    st_sep_edge = _region_stats_rgb(f_fs, 1080, 20, 956, 80, 964)
    assert st_sep_edge["r"] > 220 and st_sep_edge["g"] > 220 and st_sep_edge["b"] > 220, (
        f"Expected white 4:5 Split Bar separator outside text box: {st_sep_edge}"
    )
    # In the center right over y=960 (x=420..660), the colored Box + Outline + Text MUST sit ON TOP of the white bar
    st_sep_mid = _region_stats_rgb(f_fs, 1080, 420, 954, 660, 966)
    assert st_sep_mid["r"] < 180, (
        f"Expected Text overlay (blue box / cyan text / red outline) ON TOP of white 4:5 divider: {st_sep_mid}"
    )
    print("[PASS] 4. Real FFmpeg export & pixel-level proof (start+end, Deep Glow, CA R/B fringe, topmost over 4:5 Split Bar)")


# ---------------------------------------------------------------------------
# 5. Hardware Encoder & Decoder Fallback Chain (NVENC CUDA -> NVENC -> QSV -> libx264)
# ---------------------------------------------------------------------------
def test_nvenc_and_decoder_fallback():
    orig_nv = render._nvenc_ok
    orig_qsv = render._qsv_ok
    orig_sub_run = subprocess.run
    try:
        render._nvenc_ok = None
        render._qsv_ok = None
        attempts = render._build_render_attempts(allow_cuda_decode=True)
        tags = [a[0] for a in attempts]
        assert tags == ["nvenc_cuda", "nvenc", "qsv", "x264"], f"Unexpected attempt order: {tags}"
        assert attempts[0][1] == ["-hwaccel", "cuda"]
        assert "h264_nvenc" in attempts[0][2]
        assert "-preset" in attempts[0][2] and "p4" in attempts[0][2]
        assert "-cq" in attempts[0][2] and "21" in attempts[0][2]
        assert attempts[1][1] == [] and "h264_nvenc" in attempts[1][2]

        # Simulate unavailable NVENC & QSV -> must fall back cleanly to libx264 without crashing
        seen_encoders = []

        def _fake_sub_run(cmd, *args, **kwargs):
            if isinstance(cmd, (list, tuple)):
                if "h264_nvenc" in cmd:
                    seen_encoders.append("nvenc_cuda" if "-hwaccel" in cmd else "nvenc")
                    return subprocess.CompletedProcess(
                        cmd, 1, stdout="",
                        stderr="Cannot load nvcuda.dll\nNo NVENC capable devices found",
                    )
                if "h264_qsv" in cmd:
                    seen_encoders.append("qsv")
                    return subprocess.CompletedProcess(
                        cmd, 1, stdout="", stderr="Error initializing MFX session",
                    )
                if "libx264" in cmd:
                    seen_encoders.append("x264")
            return orig_sub_run(cmd, *args, **kwargs)

        work = _TMP_ROOT / "hw_fallback"
        work.mkdir(parents=True, exist_ok=True)
        src = work / "src.mp4"
        _make_source_video(src, dur=1.2)

        subprocess.run = _fake_sub_run
        res = render.render_clip(src, work, "fallback_out", {
            "start": 0.0, "end": 1.2, "look": {
                "layout": "crop",
                "cap": {"show": False, "anim": "pop", "font": "Poppins ExtraBold", "size": 90,
                        "color": "FFFFFF", "hi": "FFE500", "outline": 0, "shadow": False, "upper": False, "y": 80, "per": 3},
                "hook": {"show": False},
            },
        }, [], 1280, 720)
        out = work / res["file"]
        assert out.is_file() and out.stat().st_size > 1000
        assert render._nvenc_ok is False, "Expected _nvenc_ok cached to False after NVENC unavailable error"
        assert render._qsv_ok is False, "Expected _qsv_ok cached to False after QSV error"
        assert seen_encoders == ["nvenc_cuda", "qsv", "x264"], f"Unexpected fallback sequence: {seen_encoders}"

        # Also test encode_sample() fallback cleanly from CUDA/NVENC to libx264
        render._nvenc_ok = None
        seen_encoders.clear()
        sample_out = work / "sample_out.mp4"
        render.encode_sample(["-i", str(src)], sample_out, allow_cuda_decode=True)
        assert sample_out.is_file() and sample_out.stat().st_size > 1000
        assert seen_encoders == ["nvenc_cuda", "x264"], f"Unexpected encode_sample fallback: {seen_encoders}"
    finally:
        subprocess.run = orig_sub_run
        render._nvenc_ok = orig_nv
        render._qsv_ok = orig_qsv
    print("[PASS] 5. Hardware encoder & decoder fallback chain (nvenc_cuda -> nvenc -> qsv -> libx264)")


# ---------------------------------------------------------------------------
# 6. Anti-Banding, Zero-Grey-Fog Pixel Proof & Smooth Constant Export FPS Proof
# ---------------------------------------------------------------------------
def _parse_frac(s: str) -> float:
    if "/" in s:
        num, den = s.split("/", 1)
        return float(num) / max(1.0, float(den))
    return float(s)


def test_anti_banding_zero_grey_fog_and_smooth_fps():
    work = _TMP_ROOT / "quality_fps"
    work.mkdir(parents=True, exist_ok=True)

    # 6a. Verify render.py uses single-frame repeat without -loop 1 for txt_overlay
    render_src = (ROOT / "studio" / "render.py").read_text(encoding="utf-8")
    m_txt = re.search(r"if txt_overlay and Path\(txt_overlay\[\"path\"\]\)\.is_file\(\):[\s\S]{0,420}", render_src)
    assert m_txt, "Could not locate txt_overlay compositing block in studio/render.py"
    txt_block = m_txt.group(0)
    assert "-loop" not in txt_block, f"txt_overlay must NOT use -loop 1:\n{txt_block}"
    assert "eof_action=repeat:repeatlast=1:shortest=0:eval=init" in txt_block, (
        f"txt_overlay must use eof_action=repeat:repeatlast=1:shortest=0:eval=init:\n{txt_block}"
    )

    # 6b. Anti-banding + Zero-Grey-Fog Pixel Proof at Radius=467, Exposure=0.63, Gamma=2.2, AR=1.45, Box=ON
    for blend_mode in ("lighten", "screen"):
        png_p = work / f"grandclips_{blend_mode}.png"
        cfg = {
            "show": True,
            "text": "@grandclips_vi",
            "font": "Poppins ExtraBold",
            "size": 52,
            "color": "FFFFFF",
            "opacity": 100,
            "glowEnabled": True,
            "glowRadius": 467,
            "glowExposure": 0.63,
            "glowGamma": 2.2,
            "glowAspectRatio": 1.45,
            "glowBlendMode": blend_mode,
            "glowQuality": "balanced",
            "glowDither": True,
            "boxEnabled": True,
            "boxColor": "000000",
            "boxOpacity": 55,
            "boxPadding": 14,
            "boxRadius": 14,
            "x": 50.0,
            "y": 50.0,
        }
        t0 = time.perf_counter()
        meta = text_overlay.render_overlay_png(cfg, 1080, 1920, png_p)
        dt = time.perf_counter() - t0
        assert meta is not None and png_p.is_file()
        max_time = 1.5 if text_overlay.has_pil_numpy() else 3.0
        assert dt < max_time, f"Radius=467 PNG generation too slow ({dt:.2f}s >= {max_time}s)"

        w, h = meta["w"], meta["h"]
        raw = _extract_rgba_png(png_p, w, h)
        # Sample a 1D radial profile outward along the vertical center line from the outer glow above the box
        # (starting well above the dark box top edge so we inspect pure outer atmospheric glow!)
        cx = w // 2
        cy = h // 2
        # Move upward from box boundary (~cy - 70) to top of PNG (y=0)
        start_y = max(0, cy - 85)
        alphas = []
        outer_rgbs = []
        for y in range(start_y, -1, -1):
            idx = (y * w + cx) * 4
            r, g, b, a = raw[idx], raw[idx + 1], raw[idx + 2], raw[idx + 3]
            alphas.append(a)
            if 15 <= a <= 100:
                outer_rgbs.append((r, g, b, a))

        # Must have genuine outer glow samples in [15..100] alpha range
        assert len(outer_rgbs) >= 15, f"[{blend_mode}] Expected smooth outer glow tail samples, got {len(outer_rgbs)}"

        # 1) Smooth outer alpha falloff: max pixel-to-pixel step <= 6 where alpha < 120 (zero 0->20 contour cliffs!)
        max_step = 0
        for i in range(1, len(alphas)):
            a0, a1 = alphas[i - 1], alphas[i]
            if a0 < 120 and a1 < 120:
                max_step = max(max_step, abs(a1 - a0))
        assert max_step <= 6, (
            f"[{blend_mode}] Banding cliff detected in outer radial profile: max_step={max_step}, tail={alphas[:40]}"
        )

        # 2) Pure luminous white glow: outside the box where 15 <= alpha <= 100, min(R,G,B) > 200 (zero muddy grey fog!)
        min_ch = min(min(r, g, b) for r, g, b, _ in outer_rgbs)
        assert min_ch > 200, (
            f"[{blend_mode}] Muddy grey fog detected in outer white glow: min(R,G,B)={min_ch}, sample={outer_rgbs[:8]}"
        )

    # 6c. Verify JS Float32Array 3-pass sliding-box blur + dirty-key cache (excluding x/y) in Node
    html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
    js = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>([\s\S]*?)</script>", html)[0]
    i0 = js.index("const TXT_OCTAVE_FRACS")
    i1 = js.index("function txtApplyDeepGlow(")
    k0 = js.index("function txtVisualKey(")
    k1 = js.index("function txtBlitCached(")
    node_probe = f"""
{js[i0:i1]}
{js[k0:k1]}
const radiiPyCheck = [1.5, 12.0, 45.0, 180.0].map(s => txtBoxRadiiForSigma(s, 3));
// Check dirty key explicitly excludes x and y
const cfgA = {{
  text: "@grandclips_vi", font: "Poppins ExtraBold", size: 52, color: "FFFFFF", opacity: 100,
  letterSpacing: 1, textCase: "as_typed", align: "center", lineHeight: 1.2, italic: false, rotation: 0,
  glowEnabled: true, glowRadius: 467, glowExposure: 0.63, glowThreshold: 0, glowThresholdSmooth: 25,
  glowBlendMode: "lighten", glowGamma: 2.2, glowAspectRatio: 1.45,
  glowCaEnabled: false, glowCaChannels: "rb", glowCaAmount: 0.25,
  glowTintEnabled: false, glowTintColor: "FF8B33", glowTintStrength: 50,
  glowQuality: "balanced", glowDither: true, glowView: "final", glowSourceOpacity: 100,
  shadowEnabled: false, shadowColor: "000000", shadowOpacity: 70, shadowBlur: 14, shadowDistance: 3, shadowAngle: 90,
  outlineEnabled: false, outlineColor: "000000", outlineWidth: 3,
  boxEnabled: true, boxColor: "000000", boxOpacity: 55, boxPadding: 14, boxRadius: 14,
  x: 12.345, y: 20.000,
}};
const cfgB = {{...cfgA, x: 88.765, y: 91.234}};
const cfgC = {{...cfgA, glowRadius: 300}};
const sameXY = txtVisualKey(cfgA, 1080, 1920, false, false) === txtVisualKey(cfgB, 1080, 1920, false, false);
const diffVisual = txtVisualKey(cfgA, 1080, 1920, false, false) !== txtVisualKey(cfgC, 1080, 1920, false, false);

// Run Float32Array 3-pass sliding-box blur on a 160x160 impulse and verify smooth radial decay
const W = 160, H = 160, N = W * H;
const src = new Float32Array(N), tmpA = new Float32Array(N), tmpB = new Float32Array(N);
for (let y = 72; y < 88; y++) for (let x = 60; x < 100; x++) src[y * W + x] = 1.0;
const bl = txtBlur2DAnisoF32(src, tmpA, tmpB, W, H, 28, 20);
let maxStep = 0;
let prevA = 0;
for (let y = 0; y < 70; y++) {{
  const g = Math.pow(Math.min(1, bl[y * W + 80] * 1.8), 1 / 2.2);
  const a8 = Math.round(g * 255);
  if (y > 0 && prevA < 120 && a8 < 120) maxStep = Math.max(maxStep, Math.abs(a8 - prevA));
  prevA = a8;
}}
console.log(JSON.stringify({{radiiPyCheck, sameXY, diffVisual, maxStep}}));
"""
    js_out = json.loads(subprocess.check_output(["node", "-e", node_probe], text=True, timeout=30))
    for sig, js_r in zip((1.5, 12.0, 45.0, 180.0), js_out["radiiPyCheck"]):
        assert js_r == text_overlay._box_radii_for_sigma(sig, 3), f"Box radii mismatch at sigma={sig}"
    assert js_out["sameXY"] is True, "txtVisualKey MUST ignore x and y for 60 FPS drag caching!"
    assert js_out["diffVisual"] is True, "txtVisualKey MUST change when visual glow props change!"
    assert js_out["maxStep"] <= 6, f"JS Float32Array radial blur step too steep: {js_out['maxStep']}"

    # 6d. Smooth Constant Export FPS Proof via ffprobe on 3.0s clip with Deep Glow Radius=467
    src = work / "src_fps.mp4"
    _make_source_video(src, dur=3.0, color="0x121620")
    look_467 = {
        "layout": "crop",
        "cap": {"show": False, "anim": "pop", "font": "Poppins ExtraBold", "size": 90,
                "color": "FFFFFF", "hi": "FFE500", "outline": 0, "shadow": False, "upper": False, "y": 80, "per": 3},
        "hook": {"show": False},
        "textOverlay": {
            "show": True,
            "text": "@grandclips_vi",
            "font": "Poppins ExtraBold",
            "size": 52,
            "color": "FFFFFF",
            "opacity": 100,
            "glowEnabled": True,
            "glowRadius": 467,
            "glowExposure": 0.63,
            "glowGamma": 2.2,
            "glowAspectRatio": 1.45,
            "glowBlendMode": "lighten",
            "boxEnabled": True,
            "boxColor": "000000",
            "boxOpacity": 55,
            "x": 50.0,
            "y": 50.0,
        },
    }
    res_fps = render.render_clip(src, work, "smooth_467", {"start": 0.0, "end": 3.0, "look": look_467}, [], 1280, 720)
    mp4_path = work / res_fps["file"]
    probe_out = subprocess.check_output([
        "ffprobe", "-v", "error", "-select_streams", "v:0",
        "-show_entries", "stream=r_frame_rate,avg_frame_rate,nb_frames",
        "-of", "json", str(mp4_path),
    ], text=True, timeout=30)
    st = json.loads(probe_out)["streams"][0]
    r_fps = _parse_frac(st["r_frame_rate"])
    avg_fps = _parse_frac(st["avg_frame_rate"])
    nb_frames = int(st["nb_frames"])
    expected_fps = float(config.OUT_FPS)
    expected_frames = int(round(3.0 * expected_fps))
    assert abs(r_fps - expected_fps) < 0.05, f"r_frame_rate mismatch: {r_fps} != {expected_fps}"
    assert abs(avg_fps - expected_fps) < 0.25, f"avg_frame_rate mismatch (VFR/stutter): {avg_fps} != {expected_fps}"
    assert abs(nb_frames - expected_frames) <= 1, (
        f"Frame count mismatch (dropped/duplicated frames): got {nb_frames}, expected {expected_frames}"
    )
    print(
        f"[PASS] 6. Anti-banding (max_step<=6), zero grey fog (min_RGB>200), JS Float32Array/cache, "
        f"and smooth constant export FPS ({avg_fps:.2f} fps, {nb_frames}/{expected_frames} frames)"
    )


# ---------------------------------------------------------------------------
# 7. Short Text (1-3 Chars) & Small Font (16px) Isotropic Aspect-Ratio Regression
# ---------------------------------------------------------------------------
def _opaque_bbox(raw_rgba: bytes, w: int, h: int, alpha_thresh: int = 180) -> tuple[int, int, int, int]:
    """Return (min_x, min_y, max_x, max_y) of crisp core glyph pixels (alpha >= alpha_thresh)."""
    min_x, min_y, max_x, max_y = w, h, -1, -1
    for y in range(h):
        row = y * w * 4
        for x in range(w):
            if raw_rgba[row + x * 4 + 3] >= alpha_thresh:
                if x < min_x:
                    min_x = x
                if x > max_x:
                    max_x = x
                if y < min_y:
                    min_y = y
                if y > max_y:
                    max_y = y
    assert max_x >= min_x and max_y >= min_y, f"No glyph pixels found with alpha >= {alpha_thresh}"
    return min_x, min_y, max_x, max_y


def test_short_text_and_small_font_isotropic_aspect_ratio():
    work = _TMP_ROOT / "t7_aspect"
    work.mkdir(parents=True, exist_ok=True)

    # 7a. Python Export Proof: "2" (1 char) & "@grandclips_vi" (16px), Glow OFF and ON
    # Verify "2" keeps natural portrait glyph proportions (not horizontally stretched) and
    # 16px text stays crisp & proportional to 56px text (not vertically stretched).
    cases = [
        ("two_off", "2", 56, False),
        ("two_on", "2", 56, True),
        ("small16_off", "@grandclips_vi", 16, False),
        ("small16_on", "@grandclips_vi", 16, True),
        ("ref56_off", "@grandclips_vi", 56, False),
    ]
    bboxes = {}
    for name, txt, sz, gl_on in cases:
        png = work / f"{name}.png"
        meta = text_overlay.render_overlay_png({
            "show": True,
            "text": txt,
            "font": "Poppins ExtraBold",
            "size": sz,
            "color": "FFFFFF",
            "opacity": 100,
            "glowEnabled": gl_on,
            "glowRadius": 220,
            "glowExposure": 0.65,
            "glowGamma": 2.2,
            "glowAspectRatio": 1.0,
            "glowBlendMode": "screen",
            "x": 50.0,
            "y": 50.0,
        }, 1080, 1920, png)
        assert meta is not None and png.exists()
        raw = _extract_rgba_png(png, meta["w"], meta["h"])
        # Use alpha >= 245 for crisp core glyph bounds (excludes outer translucent glow halo)
        x0, y0, x1, y1 = _opaque_bbox(raw, meta["w"], meta["h"], alpha_thresh=245 if gl_on else 180)
        bboxes[name] = (x1 - x0 + 1, y1 - y0 + 1)

    # 1-char "2" MUST keep true portrait numeral aspect ratio (width/height between 0.45 and 1.05, NEVER stretched > 1.5!)
    for tag in ("two_off", "two_on"):
        bw, bh = bboxes[tag]
        ratio = bw / float(bh)
        assert 0.45 <= ratio <= 1.05, f"[{tag}] Single char '2' distorted! bbox={bw}x{bh} ratio={ratio:.3f}"

    # 16px "@grandclips_vi" MUST NOT stretch vertically — height must scale proportionally (~16/56 = 0.286)
    w56, h56 = bboxes["ref56_off"]
    for tag in ("small16_off", "small16_on"):
        bw, bh = bboxes[tag]
        h_ratio = bh / float(h56)
        w_ratio = bw / float(w56)
        assert 0.20 <= h_ratio <= 0.42, (
            f"[{tag}] 16px text vertically distorted! 16px={bw}x{bh} vs 56px={w56}x{h56} h_ratio={h_ratio:.3f}"
        )
        assert 0.20 <= w_ratio <= 0.42, (
            f"[{tag}] 16px text horizontally distorted! 16px={bw}x{bh} vs 56px={w56}x{h56} w_ratio={w_ratio:.3f}"
        )
        # Aspect ratio of 16px string must closely match 56px string (isotropic scaling!)
        ar16 = bw / float(bh)
        ar56 = w56 / float(h56)
        assert abs(ar16 - ar56) / ar56 < 0.20, (
            f"[{tag}] 16px aspect ratio drifted from 56px! ar16={ar16:.2f} vs ar56={ar56:.2f}"
        )

    # 7b. Frontend CSS & JS Preview Proof (web/index.html)
    html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
    # CSS MUST NOT clamp .tp9-txt with % min-width/min-height that stretches .txt-cv
    assert "min-width:8%;min-height:2.5%" not in html, "Legacy stretching min-width:8%;min-height:2.5% still in CSS!"
    assert ".tp9-txt{position:absolute;transform:translate(-50%,-50%);z-index:5;pointer-events:none;display:flex;align-items:center;justify-content:center;overflow:visible}" in html
    assert ".tp9-txt .txt-cv{position:relative;flex:none;max-width:none;max-height:none;pointer-events:none;display:block}" in html

    # Execute actual JS txtComputeCanvasLayout across short text ("1", "2", "22", "2222") & 16px, Glow OFF/ON, mini/main/fast
    script = html.split("<script>", 1)[1].rsplit("</script>", 1)[0]
    i_start = script.index("function txtComputeCanvasLayout(")
    i_end = script.index("function txtRenderOverlayEl(")
    layout_js = script[i_start:i_end]

    node_probe = f"""
{layout_js}
const testCases = [
  // [label, refRotW, refRotH, refPadX, refPadY]
  ["char1_56_off", 22, 58.8, 18, 18],
  ["char2_56_off", 34, 58.8, 18, 18],
  ["char2_56_glow467", 34, 58.8, 1050, 1050],
  ["char22_56_off", 68, 58.8, 18, 18],
  ["char2222_56_off", 136, 58.8, 18, 18],
  ["handle_16_off", 125, 16.8, 18, 18],
  ["handle_16_glow220", 125, 16.8, 341, 341],
  ["char1_16_off", 7, 16.8, 18, 18],
  ["char1_16_glow467", 7, 16.8, 1050, 1050],
];
const failures = [];
for (const [label, rotW, rotH, padX, padY] of testCases) {{
  for (const mini of [false, true]) {{
    for (const fastMode of [false, true]) {{
      const r = txtComputeCanvasLayout(rotW, rotH, padX, padY, 1080, 1920, mini, fastMode);
      if (!r.cvW.endsWith("cqw") || !r.cvH.endsWith("cqw")) {{
        failures.push(label + ": canvas must use uniform cqw units, got " + r.cvW + " x " + r.cvH);
      }}
      const cssW = parseFloat(r.cvW);
      const cssH = parseFloat(r.cvH);
      const cssRatio = cssW / cssH;
      const bufRatio = r.rw / r.rh;
      if (Math.abs(cssRatio - bufRatio) / bufRatio > 1e-3) {{
        failures.push(`${{label}} (mini=${{mini}},fast=${{fastMode}}): aspect mismatch cssRatio=${{cssRatio}} vs bufRatio=${{bufRatio}}`);
      }}
      // Also verify logical backing buffer scales isotropically from scaleX === scaleY
      const sx = r.rw / r.logicalW;
      const sy = r.rh / r.logicalH;
      if (Math.abs(sx - sy) > 1e-6) {{
        failures.push(`${{label}}: non-isotropic scale sx=${{sx}} sy=${{sy}}`);
      }}
    }}
  }}
}}
console.log(JSON.stringify({{ok: failures.length === 0, failures, count: testCases.length * 4}}));
"""
    js_res = json.loads(subprocess.check_output(["node", "-e", node_probe], text=True, timeout=30))
    assert js_res["ok"], f"JS isotropic layout test failed: {js_res['failures']}"
    print(
        f"[PASS] 7. Short text ('2': {bboxes['two_off'][0]}x{bboxes['two_off'][1]}) & 16px small font "
        f"({bboxes['small16_off'][0]}x{bboxes['small16_off'][1]} vs 56px {w56}x{h56}) "
        f"isotropic 1:1 aspect ratio verified across Python + {js_res['count']} JS/CSS preview cases"
    )


def main():
    try:
        test_font_preservation_audit()
        test_config_and_precision()
        test_frontend_syntax_and_parity()
        test_real_ffmpeg_export_and_pixels()
        test_nvenc_and_decoder_fallback()
        test_anti_banding_zero_grey_fog_and_smooth_fps()
        test_short_text_and_small_font_isotropic_aspect_ratio()
        print("\nALL TEXT OVERLAY VERIFICATION TESTS PASSED.")
    finally:
        shutil.rmtree(_TMP_ROOT, ignore_errors=True)


if __name__ == "__main__":
    main()
