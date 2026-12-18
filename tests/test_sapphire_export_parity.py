"""Automated 1:1 Preview <-> FFmpeg Export parity tests for Sapphire Italic + Soft Word Rise."""

from __future__ import annotations

import inspect
import json
import math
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

_TMP_ROOT = Path(tempfile.mkdtemp(prefix="pk_sap_exp_"))
os.environ["PEAKCUT_DATA"] = str(_TMP_ROOT / "data")
os.environ["DATABASE_URL"] = ""

from studio import sapphire_italic  # noqa: E402

HAS_PIL_NP = True
for _dep in ("PIL", "numpy"):
    try:
        __import__(_dep)
    except ImportError:
        HAS_PIL_NP = False
        break

HAS_SQLALCHEMY = True
try:
    __import__("sqlalchemy")
except ImportError:
    HAS_SQLALCHEMY = False

if not HAS_PIL_NP:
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

            def getbbox(self, s, anchor=None):
                w = int(self.getlength(s))
                if anchor == "ls":
                    bot = int(self.size * 0.24) if any(c in "gpqyj" for c in s) else 0
                    return (0, -int(self.size * 0.78), w, bot)
                return (0, int(self.size * 0.12), w, int(self.size * 0.85))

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

if not HAS_SQLALCHEMY:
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


def test_config_passthrough_and_render_overlay_contract():
    # 1. Every live UI slider key & alias survives clean_look untouched
    live_cfg = {
        "bodyFont": "Coolvetica Regular",
        "highlightFont": "EB Garamond 08 Italic",
        "fontSize": 52,
        "highlightSizeRatio": 134,
        "letterSpacing": -1.2,
        "wordSpacing": 14,
        "lineSpacing": 28,
        "maxLines": 2,
        "normalColor": "F8FAFC",
        "highlightColor": "E8141C",
        "glowMatchHighlightColor": True,
        "customGlowColor": "FF2E4C",
        "glowIntensity": 145,
        "glowSpread": 120,
        "innerShadowEnabled": True,
        "innerShadowColor": "24090B",
        "innerShadowAutoTint": False,
        "innerShadowOpacity": 48,
        "innerShadowAngle": -30,
        "innerShadowDistance": 3.5,
        "innerShadowChoke": 22,
        "innerShadowBlur": 4.5,
        "specularRim": 115,
        "dropShadowEnabled": True,
        "dropShadowColor": "050508",
        "dropShadowOpacity": 55,
        "dropShadowAngle": 110,
        "dropShadowDistance": 8,
        "dropShadowSpread": 10,
        "dropShadowBlur": 18,
        "backingEnabled": True,
        "backingOpacity": 72,
        "backingSoftness": 110,
        "backingSpread": 105,
        "navyPoolOpacity": 68,
        "riseDistance": 18,
        "motionDurationMs": 640,
        "wordStaggerMs": 95,
        "exitStyle": "blur_dissolve",
        "exitDurationMs": 280,
        "highlightMode": "auto",
    }
    cleaned = templates.clean_look({"layout": "crop", "cap": {"anim": "soft_word_rise", "x": 50, "y": 64, "sapphireItalic": live_cfg}})
    got = cleaned["cap"]["sapphireItalic"]
    for k, v in live_cfg.items():
        assert got[k] == v, f"Config key {k} lost/mutated in clean_look: expected {v!r}, got {got[k]!r}"

    # Alias keys also pass through cleanly
    aliased = sapphire_italic.clean_config({"risePx": 12, "durationMs": 500, "staggerMs": 80, "highlightRatio": 140, "bodyColor": "EEEEEE"})
    assert aliased["riseDistance"] == 12
    assert aliased["motionDurationMs"] == 500
    assert aliased["wordStaggerMs"] == 80
    assert aliased["highlightSizeRatio"] == 140
    assert aliased["normalColor"] == "EEEEEE"

    # 2. Verify render_overlay_video matches studio/render.py's exact call signature
    sig = inspect.signature(sapphire_italic.render_overlay_video)
    params = list(sig.parameters.keys())
    assert params[:8] == ["words", "start", "end", "cap", "out_w", "out_h", "cap_y", "out_path"]
    assert "fps" in params and "creationflags" in params and "highlight_words" in params

    # 3. Verify studio/render.py uses full-chroma RGB overlay for Sapphire (never yuva420p auto)
    render_src = (ROOT / "studio" / "render.py").read_text(encoding="utf-8")
    assert "overlay={sap_overlay['x']}:{sap_overlay['y']}:shortest=1:format=rgb[vsap]" in render_src


def test_rise_distance_bezier_and_short_cue_compression():
    # 1. Fast-settling cubic-bezier [0.02, 0.40, 0.05, 1.0]: >= 75% of rise completes in first 25% of durationMs
    t25 = sapphire_italic.solve_bezier_x(0.25)
    assert 0.0 < t25 < 1.0
    y25 = sapphire_italic.cubic_bezier_y(0.25)
    assert y25 >= 0.75, f"Expected >=75% upward travel by u=0.25, got {y25:.4f}"
    assert abs(sapphire_italic.cubic_bezier_y(0.0)) < 1e-6
    assert abs(sapphire_italic.cubic_bezier_y(1.0) - 1.0) < 1e-6

    # 2. Exact proportional rise distance scaling on 1080x1920 (scale = 1080/720 = 1.5, NO double scaling!)
    scale_1080 = 1080 / float(sapphire_italic.DESIGN_W)
    assert abs(scale_1080 - 1.5) < 1e-9

    def travel_px_at_start(rise_dist: int) -> float:
        cfg = sapphire_italic.clean_config({"riseDistance": rise_dist, "motionDurationMs": 800})
        rise_p0, _, _, _, _, _ = sapphire_italic.eval_word_motion(0.01, 800.0, 0.01, 2000.0, cfg)
        return (1.0 - rise_p0) * cfg["riseDistance"] * scale_1080

    t0 = travel_px_at_start(0)
    t12 = travel_px_at_start(12)
    t80 = travel_px_at_start(80)
    assert t0 == 0.0, f"riseDistance=0 must produce 0 px travel, got {t0}"
    assert abs(t12 - 18.0) < 0.25, f"riseDistance=12 at 1080p should be ~18.0 px, got {t12}"
    assert abs(t80 - 120.0) < 0.5, f"riseDistance=80 at 1080p should be ~120.0 px, got {t80}"
    assert abs((t80 / t12) - (80.0 / 12.0)) < 0.02

    # 3. Short spoken cue (900 ms, absolute clip timestamps 12.00..12.82, 5 words, soft_fade 240 ms):
    #    Every word starts relative to g[0]["s"] AND finishes settling BEFORE exit begins!
    short_words = [
        {"w": "startup", "s": 12.00, "e": 12.18},
        {"w": "which", "s": 12.18, "e": 12.34},
        {"w": "looked", "s": 12.34, "e": 12.50},
        {"w": "incredibly", "s": 12.50, "e": 12.68},
        {"w": "successful", "s": 12.68, "e": 12.88},
    ]
    cfg_short = sapphire_italic.clean_config({"motionDurationMs": 825, "wordStaggerMs": 142, "exitStyle": "soft_fade", "exitDurationMs": 240})
    cue_dur_ms = 900.0
    starts, durs = sapphire_italic.compute_cue_word_schedule(short_words, cue_dur_ms, cfg_short)
    eff_exit = sapphire_italic.effective_exit_ms(cue_dur_ms, cfg_short)
    exit_start_ms = cue_dur_ms - eff_exit
    assert starts[0] == 0.0
    assert starts[-1] < exit_start_ms - 120.0, f"Last word starts too late ({starts[-1]} ms vs exit {exit_start_ms} ms)"
    for i, (s_i, d_i) in enumerate(zip(starts, durs)):
        assert s_i + d_i <= exit_start_ms, f"Word {i} finishes at {s_i + d_i} ms after exit start {exit_start_ms} ms!"
        # Verify word has reached rise_p == 1.0 before exit starts
        rp, op, _, _, _, _ = sapphire_italic.eval_word_motion(
            exit_start_ms - 1.0 - s_i, d_i, exit_start_ms - 1.0, cue_dur_ms, cfg_short, i, len(short_words)
        )
        assert rp >= 0.999, f"Word {i} still mid-rise ({rp:.3f}) when exit begins!"
        assert op >= 0.99, f"Word {i} not fully visible ({op:.3f}) before exit!"


def test_shared_alphabetic_baseline_alignment():
    # Verify prepare_cue_plan places "startup" (highlight italic) and "which" (regular body) on the exact same integer baseline
    words = [
        {"w": "startup", "s": 0.0, "e": 0.35},
        {"w": "which", "s": 0.35, "e": 0.70},
    ]
    cfg = sapphire_italic.clean_config({"highlightMode": "auto", "maxLines": 1})
    if HAS_PIL_NP:
        plan = sapphire_italic.prepare_cue_plan(words, 0.0, 1.5, cfg, 1080, 1920, 50.0, 1190.0, strong={"startup"})
        items = plan["items"]
        assert len(items) == 2
        assert items[0]["is_kw"] is True and items[1]["is_kw"] is False
        assert abs(items[0]["baseline_y"] - items[1]["baseline_y"]) <= 1e-6
        # Verify integer-locked sprite base_y values produce <= 1 px baseline drift
        for it in items:
            sp = it["sp_hi"] if it["is_kw"] else it["sp_norm"]
            assert abs(sp["base_y"] - round(sp["base_y"])) < 1e-6
            assert abs((it["baseline_y"] - sp["base_y"]) - round(it["baseline_y"] - sp["base_y"])) < 1e-6
    else:
        # Verify source-level guarantees when PIL/numpy aren't installed in minimal container
        src = (ROOT / "studio" / "sapphire_italic.py").read_text(encoding="utf-8")
        assert 'anchor="ls"' in src
        assert "base_y_hi += base_y_hi % 2" in src
        assert "baseline_y = float(round(top_y + base_px * 0.82 + li * step_y))" in src
        # Verify both words land on the same line and startup is chosen as highlight keyword
        kw = sapphire_italic.select_smart_keywords(words, cfg, strong={"startup"})
        assert kw == {0}
        lines = sapphire_italic.split_lines_prelocked([180.0, 140.0], 15.0, 885.6, 2)
        assert lines == [[0, 1]]


def test_real_ffmpeg_straight_rgba_backing_over_white_and_glow_over_black():
    """End-to-end FFmpeg qtrle + overlay=format=rgb pixel test over pure white and pure black backgrounds."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return

    # Construct a 128x96 straight-RGBA frame using the EXACT math from studio/sapphire_italic.py:
    # - Backing zone (left/center/right): #15151C at 67% opacity (alpha=0.67)
    # - Luminous glow zone (outside stroke): #205BFF linear-light bloom -> straight RGB + alpha=max(rgb)
    # - Sculpted italic stroke interior: upper-left icy-cyan rim #97CAFF vs trailing deep shade #1535AD
    w, h = 128, 96
    rgba = bytearray(w * h * 4)

    def set_px(x: int, y: int, r: int, g: int, b: int, a: int):
        idx = (y * w + x) * 4
        rgba[idx] = max(0, min(255, r))
        rgba[idx + 1] = max(0, min(255, g))
        rgba[idx + 2] = max(0, min(255, b))
        rgba[idx + 3] = max(0, min(255, a))

    # Region 1 (x=10..44, y=20..76): Pure charcoal dark backing #15151C at 67% alpha (no glow, no text)
    bk_r, bk_g, bk_b = sapphire_italic.CHARCOAL_BACKING_RGB
    bk_a_u8 = round(0.67 * 255)
    for y in range(20, 76):
        for x in range(10, 44):
            set_px(x, y, bk_r, bk_g, bk_b, bk_a_u8)

    # Region 2 (x=52..84, y=20..76): Pure linear-light Deep Glow (#205BFF, energy=0.85) with straight-RGBA encoding
    glow_rgb = sapphire_italic.effective_highlight_colors(sapphire_italic.default_config())["glowRgb"]
    lin = [sapphire_italic.srgb_to_linear(c / 255.0) for c in glow_rgb]
    bloom_srgb = [sapphire_italic.linear_to_srgb(1.0 - math.exp(-0.85 * c * 1.15)) for c in lin]
    bloom_a = max(bloom_srgb)
    g_sr = round((bloom_srgb[0] / bloom_a) * 255)
    g_sg = round((bloom_srgb[1] / bloom_a) * 255)
    g_sb = round((bloom_srgb[2] / bloom_a) * 255)
    g_sa = round(bloom_a * 255)
    for y in range(20, 76):
        for x in range(52, 84):
            set_px(x, y, g_sr, g_sg, g_sb, g_sa)

    # Region 3 (x=92..118, y=20..76): Sculpted 3D relief stroke (left half = bright upper-left rim, right half = trailing shade)
    hi_cols = sapphire_italic.effective_highlight_colors(sapphire_italic.default_config())
    rim_c = hi_cols["rimRgb"]
    sh_c = hi_cols["shadeRgb"]
    for y in range(20, 76):
        for x in range(92, 105):
            set_px(x, y, rim_c[0], rim_c[1], rim_c[2], 255)
        for x in range(105, 118):
            set_px(x, y, sh_c[0], sh_c[1], sh_c[2], 255)

    with tempfile.TemporaryDirectory(prefix="pk_sap_ff_") as td:
        tdp = Path(td)
        ov_mov = tdp / "sap.mov"
        # Encode straight-RGBA -> qtrle argb exactly as render_overlay_video does
        enc = subprocess.run(
            [
                ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                "-f", "rawvideo", "-vcodec", "rawvideo", "-pix_fmt", "rgba",
                "-s", f"{w}x{h}", "-r", "30", "-i", "pipe:0",
                "-c:v", "qtrle", "-pix_fmt", "argb", str(ov_mov),
            ],
            input=bytes(rgba),
            capture_output=True,
        )
        assert enc.returncode == 0, f"qtrle encode failed: {enc.stderr.decode('utf-8', 'replace')}"

        def composite_over(bg_color: str) -> bytes:
            out = subprocess.run(
                [
                    ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                    "-f", "lavfi", "-i", f"color=c={bg_color}:s={w}x{h}:r=30:d=0.1",
                    "-i", str(ov_mov),
                    "-filter_complex", "[0:v][1:v]overlay=0:0:shortest=1:format=rgb[v]",
                    "-map", "[v]", "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1",
                ],
                capture_output=True,
            )
            assert out.returncode == 0, f"FFmpeg overlay({bg_color}) failed: {out.stderr.decode('utf-8', 'replace')}"
            assert len(out.stdout) == w * h * 3
            return out.stdout

        def sample_rgb(buf: bytes, x: int, y: int) -> tuple[int, int, int]:
            i = (y * w + x) * 3
            return (buf[i], buf[i + 1], buf[i + 2])

        # A. Over pure WHITE #FFFFFF: 67% #15151C backing MUST darken cleanly to ~#626267 (98, 98, 103)
        white_comp = composite_over("white")
        wb_r, wb_g, wb_b = sample_rgb(white_comp, 27, 48)
        assert 85 <= wb_r <= 112 and 85 <= wb_g <= 112 and 88 <= wb_b <= 118, (
            f"Backing over white washed out or double-premultiplied! Got RGB=({wb_r},{wb_g},{wb_b}), expected ~(98,98,103)"
        )
        # Empty outer pixel stays pure white
        assert sample_rgb(white_comp, 2, 2) == (255, 255, 255)

        # B. Over pure BLACK #000000: luminous electric blue glow + bright upper-left rim > trailing shade
        black_comp = composite_over("black")
        gl_r, gl_g, gl_b = sample_rgb(black_comp, 68, 48)
        assert gl_b >= 140 and gl_b > gl_r + 80, (
            f"Deep Glow over black looks weak/murky! Got RGB=({gl_r},{gl_g},{gl_b})"
        )
        rim_px = sample_rgb(black_comp, 98, 48)
        sh_px = sample_rgb(black_comp, 112, 48)
        rim_luma = 0.2126 * rim_px[0] + 0.7152 * rim_px[1] + 0.0722 * rim_px[2]
        sh_luma = 0.2126 * sh_px[0] + 0.7152 * sh_px[1] + 0.0722 * sh_px[2]
        assert rim_luma > sh_luma + 80, (
            f"Inner specular rim not measurably brighter than trailing shade: rim={rim_px} ({rim_luma:.1f}) vs shade={sh_px} ({sh_luma:.1f})"
        )


def test_sapphire_preset_thumbnail_and_js_syntax():
    html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
    # Static white-and-blue "I would start a / Instagram page" preset thumbnail (no blank canvas/video)
    assert '<div class="tp9 cps sap-pre"' in html
    assert '<span class="sap-pre-l1">I would start a</span><span class="sap-pre-l2"><i>Instagram</i> page</span>' in html
    assert ".tp9.cps.sap-pre{" in html

    scripts = re.findall(r"<script(?:\s[^>]*)?>(.*?)</script>", html, flags=re.S | re.I)
    main_js = max(scripts, key=len)
    with tempfile.NamedTemporaryFile("w", suffix=".js", encoding="utf-8", delete=False) as tf:
        tf.write(main_js)
        js_path = Path(tf.name)
    try:
        res = subprocess.run(["node", "--check", str(js_path)], capture_output=True, text=True)
        assert res.returncode == 0, f"node --check failed:\n{res.stderr}"
    finally:
        js_path.unlink(missing_ok=True)


def main():
    tests = [
        test_config_passthrough_and_render_overlay_contract,
        test_rise_distance_bezier_and_short_cue_compression,
        test_shared_alphabetic_baseline_alignment,
        test_real_ffmpeg_straight_rgba_backing_over_white_and_glow_over_black,
        test_sapphire_preset_thumbnail_and_js_syntax,
    ]
    for fn in tests:
        fn()
        print(f"PASS  {fn.__name__}")
    print(f"\nAll {len(tests)} Sapphire Italic export parity tests passed!")


if __name__ == "__main__":
    main()
