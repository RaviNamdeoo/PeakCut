"""Regression tests for Styles page grid performance optimizations:
- Cached low-res grid proxy video (sample_thumb: <=320px wide, no audio, smaller than full-res, cached & invalidated)
- Cached lightweight poster frame (sample_poster: <=360px wide, cached & invalidated)
- Backend /api/templates/sample.{ext} query params (?thumb=1, ?poster=1) preserving full-res Style Editor video
- Frontend web/index.html static posters at rest, strict 1-video hover-to-play with cleanup,
  zero WebGL contexts on Styles grid, paused idle loops, CSS containment, and full-res Style Editor preservation.
"""
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import types
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def _ensure_optional_stubs():
    """Allow importing studio.templates in minimal environments lacking optional runtime deps."""
    for mod_name in ("PIL", "PIL.Image", "PIL.ImageDraw", "PIL.ImageFont", "PIL.ImageFilter", "PIL.ImageChops", "numpy", "soundfile"):
        if mod_name not in sys.modules:
            try:
                __import__(mod_name)
            except Exception:
                m = types.ModuleType(mod_name)
                if mod_name == "numpy":
                    m.ndarray = object
                sys.modules[mod_name] = m


def _ffprobe_json(path: Path) -> dict:
    res = subprocess.run(
        ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)],
        capture_output=True, text=True, check=True, timeout=30,
    )
    return json.loads(res.stdout)


def test_backend_proxy_and_poster_generation_and_invalidation():
    _ensure_optional_stubs()
    from studio import config, templates

    with tempfile.TemporaryDirectory() as td:
        udir = Path(td)
        full_mp4 = udir / "style-sample.mp4"
        full_jpg = udir / "style-sample.jpg"
        blur_jpg = udir / "style-sample-blur.jpg"
        made_txt = udir / "style-sample.txt"

        # Generate a realistic 720p sample video with an audio track to verify downscale + audio strip
        subprocess.run(
            [
                "ffmpeg", "-y", "-v", "error",
                "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=30:duration=2",
                "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
                "-c:v", "libx264", "-preset", "ultrafast", "-crf", "20", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-b:a", "96k", str(full_mp4),
            ],
            check=True, capture_output=True, timeout=60,
        )
        subprocess.run(
            ["ffmpeg", "-y", "-v", "error", "-ss", "0", "-i", str(full_mp4), "-frames:v", "1", "-q:v", "3", str(full_jpg)],
            check=True, capture_output=True, timeout=30,
        )
        blur_jpg.write_bytes(full_jpg.read_bytes())
        made_txt.write_text("colours", encoding="utf-8")

        with mock.patch.object(config, "user_dir", return_value=udir), \
             mock.patch.object(templates, "sample", return_value=(full_mp4, full_jpg)):
            # 1. Poster frame: scaled down <=360px wide, cached on second call
            poster1 = templates.sample_poster()
            assert poster1.name == "style-sample-poster.jpg" and poster1.is_file()
            p_info = _ffprobe_json(poster1)
            pv = next(s for s in p_info["streams"] if s["codec_type"] == "video")
            assert pv["width"] <= 360 and pv["width"] % 2 == 0 and pv["height"] % 2 == 0
            p_mtime1 = poster1.stat().st_mtime_ns
            poster2 = templates.sample_poster()
            assert poster2 == poster1 and poster2.stat().st_mtime_ns == p_mtime1, "Poster should be served from disk cache"

            # 2. Low-res proxy MP4: <=320px wide, even height, ZERO audio streams, smaller than full-res
            thumb1 = templates.sample_thumb()
            assert thumb1.name == "style-sample-thumb.mp4" and thumb1.is_file()
            t_info = _ffprobe_json(thumb1)
            v_streams = [s for s in t_info["streams"] if s["codec_type"] == "video"]
            a_streams = [s for s in t_info["streams"] if s["codec_type"] == "audio"]
            assert len(v_streams) == 1
            assert len(a_streams) == 0, "Grid proxy MP4 must strip audio (-an)"
            assert v_streams[0]["width"] <= 320 and v_streams[0]["width"] % 2 == 0 and v_streams[0]["height"] % 2 == 0
            assert thumb1.stat().st_size < full_mp4.stat().st_size, "Low-res proxy must be smaller than full-res sample"
            t_mtime1 = thumb1.stat().st_mtime_ns
            thumb2 = templates.sample_thumb()
            assert thumb2 == thumb1 and thumb2.stat().st_mtime_ns == t_mtime1, "Thumb proxy should be served from disk cache"

            # 3. Cache invalidation when style-sample.mp4 is updated (e.g. Preview video changed)
            time.sleep(0.02)
            os.utime(full_mp4, None)
            assert full_mp4.stat().st_mtime_ns > t_mtime1
            thumb3 = templates.sample_thumb()
            poster3 = templates.sample_poster()
            assert thumb3.stat().st_mtime_ns >= full_mp4.stat().st_mtime_ns, "Stale thumb proxy must regenerate"
            assert poster3.stat().st_mtime_ns >= full_mp4.stat().st_mtime_ns, "Stale poster must regenerate"

            # 4. Explicit cache clear helper removes both cached derived files
            templates._clear_sample_cache(udir)
            assert not thumb1.exists() and not poster1.exists()


def test_server_route_exposes_thumb_and_poster_while_keeping_full_res():
    src = (ROOT / "studio" / "server.py").read_text(encoding="utf-8")
    m = re.search(r'@app\.get\("/api/templates/sample\.\{ext\}"\)\ndef style_sample\(.*?\n(?:    .*\n)+', src)
    assert m, "style_sample route missing in studio/server.py"
    route = m.group(0)
    assert "thumb: int = 0" in route and "poster: int = 0" in route
    assert "templates.sample_thumb()" in route
    assert "templates.sample_poster()" in route
    assert "mp4, jpg = templates.sample()" in route, "Full-res editor sample path must remain intact"


def test_frontend_styles_grid_optimization_and_editor_preservation():
    html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")

    # 1. JS syntax validity via node --check
    scripts = re.findall(r"<script(?:\s[^>]*)?>(.*?)</script>", html, flags=re.S)
    assert scripts
    with tempfile.NamedTemporaryFile("w", suffix=".js", encoding="utf-8", delete=False) as tf:
        tf.write(scripts[-1])
        js_path = tf.name
    try:
        res = subprocess.run(["node", "--check", js_path], capture_output=True, text=True)
        assert res.returncode == 0, f"JS syntax error in web/index.html:\n{res.stderr}"
    finally:
        os.unlink(js_path)

    # 2. Poster & thumb proxy URL helpers exist
    assert 'const tplPosterSrc = () => `${tplSrc("jpg")}&poster=1`;' in html
    assert 'const tplThumbVidSrc = () => `${tplSrc("mp4")}&thumb=1`;' in html

    # 3. Styles page grid cards (tplCard) and Style Picker cards (tplPickDlg) do NOT mount <video> at rest
    tpl_card_m = re.search(r"function tplCard\(t\)\s*\{(.*?)\n\}", html, flags=re.S)
    assert tpl_card_m
    assert "video: false, hoverPlay: true" in tpl_card_m.group(1)
    assert "video: true" not in tpl_card_m.group(1)
    assert 'data-act="tplclone"' in tpl_card_m.group(1), "Yours Copy button must stay intact"

    tpl_pick_m = re.search(r"function tplPickDlg\(id, made\)\s*\{(.*?)\n\}", html, flags=re.S)
    assert tpl_pick_m
    assert "video: false, hoverPlay: true" in tpl_pick_m.group(1)
    assert "video: true" not in tpl_pick_m.group(1)

    # 4. Hover-to-play enforces strict 1-video limit with full src release on stop
    assert "function tplGridHoverStop()" in html
    assert "function tplGridHoverStart(tp9)" in html
    assert 'v.pause(); v.removeAttribute("src"); v.load();' in html
    assert "vid.src = tplThumbVidSrc();" in html
    assert "tplGridHoverStop();" in html

    # 5. Idle grid cards excluded from IntersectionObserver & WebGL/2D canvas filter pipeline
    assert '.tp9[data-play]:not([data-hover-play=\'1\']):not([data-io])' in html
    assert 'if (tp9.dataset.hoverPlay === "1") {' in html
    assert 'function vfGridCssFilter(look)' in html
    assert '.tpl-card{' in html and 'content-visibility:auto' in html

    # 6. Style Editor STILL uses full-resolution sample.mp4 & live 60 FPS WebGL2 preview
    assert 'tplPrev(E.look, {edit: true, play: "edit", video: "full", focus})' in html
    assert 'vfRenderWebGL(glCv, compCv, vf)' in html


if __name__ == "__main__":
    test_backend_proxy_and_poster_generation_and_invalidation()
    test_server_route_exposes_thumb_and_poster_while_keeping_full_res()
    test_frontend_styles_grid_optimization_and_editor_preservation()
    print("ALL STYLES GRID PERF TESTS PASSED")
