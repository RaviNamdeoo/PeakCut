"""Regression pixel tests for Glow Wave (cinematic_glow) drop shadow visibility & 1:1 preview/export glow parity.

Verifies:
  1. `web/index.html` passes `node --check`, scales all Glow Wave blur/shadow radii proportionally via
     `tplPx(...)` (`previewWidth / 1080`), uses `CG_BLUR_SIG = Math.SQRT1_2` matching libass's Gaussian
     sigma (`blur / sqrt(2)`), and keeps the 3-pass shadow stack (`.cg-sw`, `.cg-sc`, `.cg-st`).
  2. Real FFmpeg ASS rendering of Glow Wave over pure white (#FFFFFF) AND mid-gray (#808080):
       - shadowOpacity =   0% -> completely OFF (zero dark pixels)
       - shadowOpacity =  52% -> clearly visible dark drop shadow behind BOTH active glowing words
         AND dimmed wave words (never washed out or buried under glow layers)
       - shadowOpacity = 100% -> strong, rich dark shadow
  3. Controlled glow parity proof at 1080x1920:
       - Layer 1 & Layer 2 glow events use `\\bord0` (matching CSS `.cg-o` / `.cg-i` 1:1) and do not
         double-count overflow passes when raw strength <= 1.0
       - glowIntensity = 0% produces zero halo pixels
       - glowIntensity = 50% -> 100% -> 150% scales smoothly and monotonically
       - At default glowIntensity = 100%, outer glow decays cleanly (> 40 px away stays <= 6 luma,
         never blowing out into a giant bright fog halo)
  4. Colored glow purity over black background: shadowOpacity = 100% preserves 100% of the
     bright colored glow halo with zero muddying.
"""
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

for _opt in ("numpy", "soundfile"):
    if _opt not in sys.modules:
        try:
            __import__(_opt)
        except ImportError:
            _m = types.ModuleType(_opt)
            if _opt == "numpy":
                _m.ndarray = object
            sys.modules[_opt] = _m

from studio import cinematic_glow, render  # noqa: E402


def _render_glow_wave_rgb(shadow_op: int, bg: str = "white", glow_color: str = "FFFFFF",
                          shadow_blur: float = 18.0, shadow_dist: float = 0.0,
                          glow_int: int = 100, ss: str = "0.6",
                          play_w: int = 540, play_h: int = 960,
                          words=None, return_ass: bool = False):
    with tempfile.TemporaryDirectory() as td:
        td_path = Path(td)
        (td_path / "f").mkdir()
        shutil.copyfile(ROOT / "studio" / "fonts" / "Poppins-ExtraBold.ttf", td_path / "f" / "Poppins-ExtraBold.ttf")
        cg = cinematic_glow.default_config()
        cg["shadowOpacity"] = shadow_op
        cg["shadowBlur"] = shadow_blur
        cg["shadowDistance"] = shadow_dist
        cg["glowColor"] = glow_color
        cg["glowIntensity"] = glow_int
        cap = cinematic_glow.default_cap()
        cap["cinematicGlow"] = cg
        if words is None:
            words = [{"w": "HELLO", "s": 0.0, "e": 0.4}, {"w": "WORLD", "s": 0.4, "e": 0.8}]
        ass = render.build_ass(
            words, 0.0, 2.0, "", cap, [], 100, play_h // 2,
            show_hook=False, play_w=play_w, play_h=play_h,
        )
        if shadow_op == 0:
            assert "Dialogue: 0," not in ass, "Shadow=0% must emit zero Layer 0 shadow events"
        if glow_int == 0:
            assert "Dialogue: 1," not in ass and "Dialogue: 2," not in ass, "Glow=0% must emit zero glow events"
        (td_path / "t.ass").write_text(ass, encoding="utf-8")
        proc = subprocess.run(
            ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", f"color=c={bg}:s={play_w}x{play_h}:d=1.2",
             "-vf", "ass=filename=t.ass:fontsdir=f", "-ss", ss, "-frames:v", "1",
             "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
            cwd=td_path, capture_output=True, check=True,
        )
        return (proc.stdout, ass) if return_ass else proc.stdout


def test_ffmpeg_glow_wave_shadow_pixel_proof():
    stats = {}
    for op in (0, 50, 100):
        raw = _render_glow_wave_rgb(op, bg="white")
        lumas = [int(0.299 * raw[i] + 0.587 * raw[i + 1] + 0.114 * raw[i + 2]) for i in range(0, len(raw), 3)]
        stats[op] = {
            "min": min(lumas),
            "lt180": sum(1 for x in lumas if x < 180),
            "lt100": sum(1 for x in lumas if x < 100),
        }

    # 0% must be completely off
    assert stats[0]["min"] == 255 and stats[0]["lt180"] == 0, f"Shadow=0% leaked dark pixels: {stats[0]}"
    # 50% must be clearly visible
    assert stats[50]["min"] < 140 and stats[50]["lt180"] > 1500, f"Shadow=50% too faint: {stats[50]}"
    # 100% must produce unmistakable dark contrast even on pure white 4:5 Split Bar
    assert stats[100]["min"] < 60 and stats[100]["lt100"] > 1000 and stats[100]["lt180"] > 3000, (
        f"Shadow=100% not strong enough on pure white: {stats[100]}"
    )
    assert stats[100]["min"] < stats[50]["min"] < stats[0]["min"]

    # Mid-gray (#808080, bg=128) proof at full 1080x1920 for BOTH active glowing words AND dimmed wave words
    def _gray_shadow_stats(raw_bytes):
        w, h = 1080, 1920
        mn, dark, vdark = 255, 0, 0
        for y in range(800, 1120):
            row = y * w * 3
            for x in range(150, 930):
                i = row + x * 3
                L = int(0.299 * raw_bytes[i] + 0.587 * raw_bytes[i + 1] + 0.114 * raw_bytes[i + 2])
                if L < mn:
                    mn = L
                if L < 116:   # bg - 12
                    dark += 1
                if L < 93:    # bg - 35
                    vdark += 1
        return mn, dark, vdark

    raw_g_off = _render_glow_wave_rgb(0, bg="0x808080", glow_int=100, ss="0.65", play_w=1080, play_h=1920)
    raw_g_act = _render_glow_wave_rgb(52, bg="0x808080", glow_int=100, ss="0.65", play_w=1080, play_h=1920)
    raw_g_dim = _render_glow_wave_rgb(52, bg="0x808080", glow_int=100, ss="0.46", play_w=1080, play_h=1920)
    raw_g_off_dist = _render_glow_wave_rgb(52, bg="0x808080", glow_int=100, shadow_dist=8.0, ss="0.65", play_w=1080, play_h=1920)

    mn0, d0, vd0 = _gray_shadow_stats(raw_g_off)
    mn_a, d_a, vd_a = _gray_shadow_stats(raw_g_act)
    mn_d, d_d, vd_d = _gray_shadow_stats(raw_g_dim)
    mn_o, d_o, vd_o = _gray_shadow_stats(raw_g_off_dist)

    assert d0 == 0 and vd0 == 0, f"Mid-gray Shadow=0% leaked dark pixels: min={mn0} d={d0}"
    assert mn_a <= 80 and vd_a >= 3000, f"Active glowing word shadow washed out on mid-gray: min={mn_a} d={d_a} vd={vd_a}"
    assert mn_d <= 85 and vd_d >= 1500, f"Dimmed wave word shadow missing on mid-gray: min={mn_d} d={d_d} vd={vd_d}"
    assert mn_o <= 75 and vd_o >= 3000, f"Offset drop shadow (dist=8px) weak on mid-gray: min={mn_o} d={d_o} vd={vd_o}"

    # Colored glow purity over black background: shadow must NOT muddy or reduce the glow halo
    raw_g0 = _render_glow_wave_rgb(0, bg="black", glow_color="22C55E")
    raw_g100 = _render_glow_wave_rgb(100, bg="black", glow_color="22C55E")
    g0_px = sum(1 for i in range(0, len(raw_g0), 3) if raw_g0[i + 1] - raw_g0[i] > 30)
    g100_px = sum(1 for i in range(0, len(raw_g100), 3) if raw_g100[i + 1] - raw_g100[i] > 30)
    assert g0_px > 500 and g100_px == g0_px, f"Shadow muddied colored glow halo: {g0_px} -> {g100_px}"
    print(
        f"PASS: Glow Wave shadow pixel proof (white 0/50/100 min={stats[0]['min']}/{stats[50]['min']}/{stats[100]['min']}, "
        f"mid-gray active min={mn_a} vdark={vd_a}, dimmed min={mn_d} vdark={vd_d}, green_glow={g100_px})"
    )


def test_controlled_glow_intensity_and_parity():
    single = [{"w": "HELLO", "s": 0.0, "e": 0.8}]

    def _halo_profile(glow_int: int, glow_color: str = "FFFFFF"):
        raw, ass = _render_glow_wave_rgb(
            0, bg="black", glow_color=glow_color, glow_int=glow_int, ss="0.5",
            play_w=1080, play_h=1920, words=single, return_ass=True,
        )
        # Verify ASS glow layers use \bord0 (never bloated fat borders)
        glow_lines = [ln for ln in ass.splitlines() if ln.startswith(("Dialogue: 1,", "Dialogue: 2,"))]
        if glow_int == 0:
            assert not glow_lines
        else:
            assert glow_lines and all("\\bord0\\" in ln for ln in glow_lines), "Glow ASS layers must use \\bord0"
        if glow_int == 150:
            # At 150%: outer_raw = 0.38 * 1.5 = 0.57 <= 1.0 (must emit ONLY 1 Layer 1 pass, no double-counting)
            l1 = [ln for ln in ass.splitlines() if ln.startswith("Dialogue: 1,")]
            assert len(l1) == 1, f"Expected 1 Layer 1 outer bloom pass at 150% (outer_raw=0.57), got {len(l1)}"

        # Locate bottom edge of crisp white core
        y_max = 0
        for y in range(880, 1040):
            row = y * 1080 * 3
            for x in range(380, 700):
                i = row + x * 3
                if raw[i] >= 245 and raw[i + 1] >= 245 and raw[i + 2] >= 245:
                    if y > y_max:
                        y_max = y
        assert y_max > 0, "Core text failed to render"

        out = {}
        for d in (4, 12, 42):
            row = (y_max + d) * 1080 * 3
            out[d] = max(int(0.299 * raw[row + x * 3] + 0.587 * raw[row + x * 3 + 1] + 0.114 * raw[row + x * 3 + 2])
                         for x in range(380, 700))
        return out

    p0 = _halo_profile(0)
    p50 = _halo_profile(50)
    p100 = _halo_profile(100)
    p150 = _halo_profile(150)
    p_yel = _halo_profile(100, glow_color="FACC15")

    assert p0[4] == 0 and p0[12] == 0 and p0[42] == 0, f"Glow=0% emitted halo pixels: {p0}"
    assert 0 < p50[4] < p100[4] < p150[4], f"Glow intensity not strictly monotonic: {p50} / {p100} / {p150}"
    assert 20 <= p100[4] <= 70, f"Default Glow=100% near-edge glow out of calibrated range: {p100}"
    assert p100[42] <= 6, f"Default Glow=100% blew out into oversized fog (>40px away): {p100}"
    assert 20 <= p_yel[4] <= 75 and p_yel[42] <= 6, f"Yellow Glow=100% out of calibrated range: {p_yel}"
    print(f"PASS: Controlled glow parity proof (0%={p0[4]}, 50%={p50[4]}, 100%={p100[4]}/far={p100[42]}, 150%={p150[4]}, yellow={p_yel[4]}/far={p_yel[42]})")


def test_frontend_glow_wave_shadow_syntax_and_parity():
    html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
    scripts = re.findall(r"<script(?:\s[^>]*)?>([\s\S]*?)</script>", html)
    for idx, sc in enumerate(scripts):
        if not sc.strip():
            continue
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as tf:
            tf.write(sc)
            p = tf.name
        try:
            r = subprocess.run(["node", "--check", p], capture_output=True, text=True)
            assert r.returncode == 0, f"JS syntax error in script #{idx}: {r.stderr}"
        finally:
            os.unlink(p)
    for marker in (
        ".cg-sw", ".cg-sc", ".cg-st", "--sh-wb:", "--sh-cb:", "--sh-tb:", "shBoostCur",
        "const tplPx = v => (v / 10.8)",
        "CG_BLUR_SIG = Math.SQRT1_2",
        "outerBloomRadius * CG_BLUR_SIG",
        "innerGlowRadius * CG_BLUR_SIG",
    ):
        assert marker in html, f"Missing Glow Wave preview parity marker in web/index.html: {marker}"
    print("PASS: Frontend node --check and Glow Wave preview/export formula parity verified")


if __name__ == "__main__":
    test_ffmpeg_glow_wave_shadow_pixel_proof()
    test_controlled_glow_intensity_and_parity()
    test_frontend_glow_wave_shadow_syntax_and_parity()
    print("ALL GLOW WAVE SHADOW & GLOW PARITY TESTS PASSED")
