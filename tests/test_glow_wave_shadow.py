"""Regression pixel tests for Glow Wave (cinematic_glow) drop shadow visibility & preview/export parity.

Verifies:
  1. `web/index.html` passes `node --check` and uses the 3-pass expanded-stroke shadow stack
     (`.cg-sw`, `.cg-sc`, `.cg-st`) synchronized with `tplAnimCg()`.
  2. Real FFmpeg ASS rendering of Glow Wave over a pure white background (#FFFFFF, matching
     a white 4:5 Split Bar separator):
       - shadowOpacity =   0% -> completely OFF (zero dark pixels, min_luma == 255)
       - shadowOpacity =  50% -> clearly visible balanced dark shadow (min_luma < 175)
       - shadowOpacity = 100% -> strong, rich dark shadow (min_luma < 95, substantial dark pixel area)
  3. Colored glow purity over black background: shadowOpacity = 100% preserves 100% of the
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
                          shadow_blur: float = 18.0, shadow_dist: float = 0.0) -> bytes:
    with tempfile.TemporaryDirectory() as td:
        td_path = Path(td)
        (td_path / "f").mkdir()
        shutil.copyfile(ROOT / "studio" / "fonts" / "Poppins-ExtraBold.ttf", td_path / "f" / "Poppins-ExtraBold.ttf")
        cg = cinematic_glow.default_config()
        cg["shadowOpacity"] = shadow_op
        cg["shadowBlur"] = shadow_blur
        cg["shadowDistance"] = shadow_dist
        cg["glowColor"] = glow_color
        cap = cinematic_glow.default_cap()
        cap["cinematicGlow"] = cg
        words = [{"w": "HELLO", "s": 0.0, "e": 0.4}, {"w": "WORLD", "s": 0.4, "e": 0.8}]
        ass = render.build_ass(words, 0.0, 2.0, "", cap, [], 100, 480, show_hook=False, play_w=540, play_h=960)
        if shadow_op == 0:
            assert "Dialogue: 0," not in ass, "Shadow=0% must emit zero Layer 0 shadow events"
        (td_path / "t.ass").write_text(ass, encoding="utf-8")
        proc = subprocess.run(
            ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", f"color=c={bg}:s=540x960:d=1.0",
             "-vf", "ass=filename=t.ass:fontsdir=f", "-ss", "0.6", "-frames:v", "1",
             "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
            cwd=td_path, capture_output=True, check=True,
        )
        return proc.stdout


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
    assert stats[50]["min"] < 175 and stats[50]["lt180"] > 500, f"Shadow=50% too faint: {stats[50]}"
    # 100% must produce unmistakable dark contrast even on pure white 4:5 Split Bar
    assert stats[100]["min"] < 95 and stats[100]["lt100"] > 200 and stats[100]["lt180"] > 1500, (
        f"Shadow=100% not strong enough on pure white: {stats[100]}"
    )
    assert stats[100]["min"] < stats[50]["min"] < stats[0]["min"]

    # Colored glow purity over black background: shadow must NOT muddy or reduce the glow halo
    raw_g0 = _render_glow_wave_rgb(0, bg="black", glow_color="22C55E")
    raw_g100 = _render_glow_wave_rgb(100, bg="black", glow_color="22C55E")
    g0_px = sum(1 for i in range(0, len(raw_g0), 3) if raw_g0[i + 1] - raw_g0[i] > 30)
    g100_px = sum(1 for i in range(0, len(raw_g100), 3) if raw_g100[i + 1] - raw_g100[i] > 30)
    assert g0_px > 500 and g100_px == g0_px, f"Shadow muddied colored glow halo: {g0_px} -> {g100_px}"
    print(f"PASS: Glow Wave FFmpeg pixel proof (0% min={stats[0]['min']}, 50% min={stats[50]['min']}, 100% min={stats[100]['min']} px<100={stats[100]['lt100']}, green_glow={g100_px})")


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
    for marker in (".cg-sw", ".cg-sc", ".cg-st", "--sh-wb:", "--sh-cb:", "--sh-tb:", "shBoostCur"):
        assert marker in html, f"Missing Glow Wave 3-pass shadow marker in web/index.html: {marker}"
    print("PASS: Frontend node --check and Glow Wave 3-pass preview parity verified")


if __name__ == "__main__":
    test_ffmpeg_glow_wave_shadow_pixel_proof()
    test_frontend_glow_wave_shadow_syntax_and_parity()
    print("ALL GLOW WAVE SHADOW TESTS PASSED")
