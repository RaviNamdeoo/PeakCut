"""End-to-end verification tests for:
  Task 1: Podcast split neon-green half-screen chroma bug fix
  Task 2: Free Frame layout (adjustable ratio/size, zoom, pan, black/blur bg)
  Task 3: Studio Blur Frame layout (dark desaturated blurred backdrop + top/bottom fade + feathered fg window)
  Task 4: Second Independent Persistent Heading Overlay (Neon Core Glow + emoji + independent from textOverlay)
  Locked Zones: 1080x1920 output, 22+ fonts + auto-discovery, no Node/Vite build files, NVENC + CUDA intact, JS syntax valid.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

_TMP = Path(tempfile.mkdtemp(prefix="pc-layouts-hdg-"))
os.environ["PEAKCUT_DATA"] = str(_TMP / "data")
os.environ["DATABASE_URL"] = ""

from studio import config, render, split, templates, text_overlay  # noqa: E402

FFMPEG = shutil.which("ffmpeg")
FFPROBE = shutil.which("ffprobe")
assert FFMPEG and FFPROBE, "ffmpeg and ffprobe are required"

fails = []


def check(name: str, ok: bool, detail: str = ""):
    print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail and not ok else ""))
    if not ok:
        fails.append((name, detail))


def probe_size(mp4: Path) -> tuple[int, int]:
    out = subprocess.check_output([
        FFPROBE, "-v", "error", "-select_streams", "v:0",
        "-show_entries", "stream=width,height", "-of", "csv=p=0:s=x", str(mp4),
    ], text=True).strip()
    w, h = out.split("x")
    return int(w), int(h)


def extract_frame_rgb(mp4: Path, t: float = 0.5) -> np.ndarray:
    png = _TMP / f"frame_{mp4.stem}_{int(t * 1000)}.png"
    subprocess.run([
        FFMPEG, "-y", "-v", "error", "-ss", f"{t:.2f}", "-i", str(mp4),
        "-frames:v", "1", str(png),
    ], check=True)
    return np.asarray(Image.open(png).convert("RGB"), dtype=np.float32)


def make_split_color_source(path: Path, dur: float = 2.0) -> Path:
    """Create a 1280x720 16:9 video: left half vivid orange-red, right half vivid cobalt-blue (zero pure green)."""
    fc = (
        f"color=c=#E04820:s=640x720:r=24:d={dur}[l];"
        f"color=c=#2060E0:s=640x720:r=24:d={dur}[r];"
        "[l][r]hstack=inputs=2,format=yuv420p[v]"
    )
    subprocess.run([
        FFMPEG, "-y", "-v", "error",
        "-f", "lavfi", "-i", f"anullsrc=r=48000:cl=stereo:d={dur}",
        "-filter_complex", fc,
        "-map", "[v]", "-map", "0:a",
        "-shortest", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
        "-c:a", "aac", str(path),
    ], check=True)
    return path


def make_dark_source(path: Path, dur: float = 2.0) -> Path:
    subprocess.run([
        FFMPEG, "-y", "-v", "error",
        "-f", "lavfi", "-i", f"color=c=#141820:s=1280x720:r=24:d={dur}",
        "-f", "lavfi", "-i", f"anullsrc=r=48000:cl=stereo:d={dur}",
        "-shortest", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
        "-c:a", "aac", str(path),
    ], check=True)
    return path


def make_circle_source(path: Path, dur: float = 1.2) -> Path:
    """Create a 1280x720 16:9 video with a crisp centered white circle (radius 120px) on dark gray for aspect-ratio checks."""
    img = np.full((720, 1280, 3), 24, dtype=np.uint8)
    yy, xx = np.ogrid[:720, :1280]
    mask = (xx - 640) ** 2 + (yy - 360) ** 2 <= 120 ** 2
    img[mask] = (245, 245, 245)
    png = _TMP / "circle_16x9.png"
    Image.fromarray(img, "RGB").save(png)
    subprocess.run([
        FFMPEG, "-y", "-v", "error",
        "-loop", "1", "-t", str(dur), "-i", str(png),
        "-f", "lavfi", "-i", f"anullsrc=r=48000:cl=stereo:d={dur}",
        "-shortest", "-r", "24", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
        "-c:a", "aac", str(path),
    ], check=True)
    return path


def green_excess(rgb: np.ndarray) -> float:
    """Mean amount by which G exceeds max(R, B). Bright #00FF00 neon green scores ~255; normal video ~0."""
    return float(np.mean(np.maximum(0.0, rgb[..., 1] - np.maximum(rgb[..., 0], rgb[..., 2]))))


def do_render(src: Path, out_dir: Path, name: str, dur: float, look: dict) -> dict:
    clip = {"start": 0.0, "end": dur, "layout": look.get("layout", "crop"), "look": look, "hook": ""}
    return render.render_clip(src, out_dir, name, clip, [], 1280, 720)


def main():
    config.FONTS_DIR.mkdir(parents=True, exist_ok=True)
    src = make_split_color_source(_TMP / "src_split.mp4", dur=2.0)
    dark_src = make_dark_source(_TMP / "src_dark.mp4", dur=2.0)
    out_dir = _TMP / "clips"
    out_dir.mkdir(exist_ok=True)

    # =========================================================================
    # TASK 1: Podcast split neon-green half-screen chroma bug fix
    # =========================================================================
    pod_plan = {
        "fps": 30, "w": 1280, "h": 720,
        "segments": [{"a": 0, "b": 45, "mode": "fit", "boxes": []}],
    }
    fc_fit = split.graph(pod_plan)
    check(
        "Task 1: split.graph single-shot fit uses format=yuv420p + gblur (no fragile boxblur)",
        "format=yuv420p" in fc_fit and "gblur=" in fc_fit and "boxblur" not in fc_fit,
        fc_fit,
    )

    fc_blur = render._filter("blur", 608)
    check(
        "Task 1: render._filter('blur') uses format=yuv420p + even gblur (no boxblur)",
        "format=yuv420p" in fc_blur and "gblur=" in fc_blur and "boxblur" not in fc_blur,
        fc_blur,
    )

    # Real render through render.render_clip with podcast single-shot fit segment
    orig_plan = split.plan
    try:
        split.plan = lambda *a, **kw: pod_plan
        res_pod = do_render(
            src, out_dir, "pod_single", 1.5,
            templates.clean_look({"layout": "podcast", "cap": {"show": False}, "hook": {"show": False}}),
        )
        pod_mp4 = out_dir / res_pod["file"]
        check("Task 1: podcast single-shot renders 1080x1920", probe_size(pod_mp4) == (1080, 1920), str(probe_size(pod_mp4)))
        frm = extract_frame_rgb(pod_mp4, 0.5)
        # Check blurred top & bottom background strips on left half vs right half
        top_l = frm[40:300, 40:500]
        top_r = frm[40:300, 580:1040]
        bot_l = frm[1620:1880, 40:500]
        bot_r = frm[1620:1880, 580:1040]
        ge_tr = green_excess(top_r)
        ge_br = green_excess(bot_r)
        ge_tl = green_excess(top_l)
        check(
            "Task 1: podcast single-shot right-half blurred background has ZERO neon-green artifact",
            ge_tr < 5.0 and ge_br < 5.0 and ge_tl < 5.0,
            f"green_excess top_l={ge_tl:.2f}, top_r={ge_tr:.2f}, bot_r={ge_br:.2f}",
        )

        # Also verify podcast single-shot WITH an active Filter tab filter
        res_pod_vf = do_render(
            src, out_dir, "pod_single_vf", 1.5,
            templates.clean_look({
                "layout": "podcast",
                "cap": {"show": False},
                "hook": {"show": False},
                "videoFilter": {"active": ["custom"], "configs": {"custom": {"contrast": 15, "saturation": 10}}},
            }),
        )
        pod_vf_mp4 = out_dir / res_pod_vf["file"]
        frm_vf = extract_frame_rgb(pod_vf_mp4, 0.5)
        ge_vf_tr = green_excess(frm_vf[40:300, 580:1040])
        ge_vf_br = green_excess(frm_vf[1620:1880, 580:1040])
        check(
            "Task 1: podcast single-shot + active Filter tab has ZERO neon-green artifact",
            probe_size(pod_vf_mp4) == (1080, 1920) and ge_vf_tr < 5.0 and ge_vf_br < 5.0,
            f"green_excess top_r={ge_vf_tr:.2f}, bot_r={ge_vf_br:.2f}",
        )
    finally:
        split.plan = orig_plan

    # =========================================================================
    # TASK 2: Free Frame layout
    # =========================================================================
    lk_plain = templates.clean_look({"layout": "crop"})
    check(
        "Task 2/3/4: zero key pollution on existing styles",
        "free_frame" not in lk_plain and "studio_blur" not in lk_plain and "headingOverlay" not in lk_plain,
        str(list(lk_plain.keys())),
    )

    lk_ff_black = templates.clean_look({
        "layout": "free_frame",
        "cap": {"show": False},
        "hook": {"show": False},
        "free_frame": {"ratio": "16:9", "posY": 50, "zoom": 100, "panX": 0, "panY": 0, "bgMode": "black"},
    })
    check(
        "Task 2: clean_look preserves free_frame and clears cam",
        lk_ff_black["layout"] == "free_frame" and lk_ff_black["cam"] is None and lk_ff_black["free_frame"]["ratio"] == "16:9",
        str(lk_ff_black.get("free_frame")),
    )

    res_ff_blk = do_render(src, out_dir, "ff_black", 1.2, lk_ff_black)
    ff_blk_mp4 = out_dir / res_ff_blk["file"]
    frm_blk = extract_frame_rgb(ff_blk_mp4, 0.4)
    check(
        "Task 2: Free Frame (black bg) renders 1080x1920 with pure black top/bottom canvas",
        probe_size(ff_blk_mp4) == (1080, 1920) and float(frm_blk[40:200, :].mean()) < 5.0 and float(frm_blk[1720:1880, :].mean()) < 5.0,
        f"top={frm_blk[40:200,:].mean():.1f}, bot={frm_blk[1720:1880,:].mean():.1f}",
    )

    lk_ff_blur = templates.clean_look({
        "layout": "free_frame",
        "cap": {"show": False},
        "hook": {"show": False},
        "free_frame": {"ratio": "16:9", "posY": 50, "zoom": 100, "panX": 0, "panY": 0, "bgMode": "blur"},
    })
    res_ff_blur = do_render(src, out_dir, "ff_blur", 1.2, lk_ff_blur)
    ff_blur_mp4 = out_dir / res_ff_blur["file"]
    frm_ff_blur = extract_frame_rgb(ff_blur_mp4, 0.4)
    check(
        "Task 2: Free Frame (blur bg) renders 1080x1920 with non-black blurred bg & zero green artifact",
        probe_size(ff_blur_mp4) == (1080, 1920)
        and float(frm_ff_blur[40:200, :].mean()) > 15.0
        and green_excess(frm_ff_blur[40:200, 580:1040]) < 5.0,
        f"top_mean={frm_ff_blur[40:200,:].mean():.1f}, ge={green_excess(frm_ff_blur[40:200,580:1040]):.2f}",
    )

    # Backward compatibility for saved bg="subtle_blur" / bg="blur"
    ff_compat = templates.clean_free_frame({"bg": "subtle_blur"})
    sb_compat = templates.clean_studio_blur({"bg": "subtle_blur"})
    check(
        "Fix 2: backward-compatible bg='subtle_blur' maps cleanly to bgMode='blur'",
        ff_compat["bgMode"] == "blur" and ff_compat["blur"] == 24 and sb_compat["bgMode"] == "blur" and sb_compat["blur"] == 24,
        f"ff={ff_compat['bgMode']}/{ff_compat['blur']}, sb={sb_compat['bgMode']}/{sb_compat['blur']}",
    )

    # Free Frame Custom Blur mode: dark desaturated blurred bg + top fade, crisp colorful fg, zero green
    lk_ff_cblur = templates.clean_look({
        "layout": "free_frame",
        "cap": {"show": False},
        "hook": {"show": False},
        "free_frame": {
            "ratio": "16:9", "posY": 50, "zoom": 100, "panX": 0, "panY": 0,
            "bgMode": "custom_blur", "blur": 28, "exposure": -0.5, "saturation": 10,
            "contrast": 105, "bgZoom": 120, "topFade": 90, "bottomFade": 10,
        },
    })
    ff_cb_mp4 = out_dir / do_render(src, out_dir, "ff_custom_blur", 1.2, lk_ff_cblur)["file"]
    frm_ff_cb = extract_frame_rgb(ff_cb_mp4, 0.4)
    ff_cb_top = frm_ff_cb[10:70, 100:980]
    ff_cb_bot = frm_ff_cb[1660:1760, 100:980]
    ff_cb_fg = frm_ff_cb[860:1060, 100:450]
    ff_blur_bot = frm_ff_blur[1660:1760, 100:980]
    ff_cb_bot_sat = float(np.mean(np.max(ff_cb_bot, axis=2) - np.min(ff_cb_bot, axis=2)))
    ff_blur_bot_sat = float(np.mean(np.max(ff_blur_bot, axis=2) - np.min(ff_blur_bot, axis=2)))
    check(
        "Fix 2: Free Frame Custom Blur applies top fade, desaturation, and lower exposure vs neutral Blur, zero green",
        probe_size(ff_cb_mp4) == (1080, 1920)
        and float(ff_cb_top.mean()) < 22.0
        and ff_cb_bot_sat < ff_blur_bot_sat - 20.0
        and float(ff_cb_fg[..., 0].mean() - ff_cb_fg[..., 2].mean()) > 80.0
        and green_excess(frm_ff_cb[1600:1880, 580:1040]) < 5.0,
        f"top={ff_cb_top.mean():.1f}, cb_sat={ff_cb_bot_sat:.1f}, blur_sat={ff_blur_bot_sat:.1f}",
    )

    # Pan Left vs Pan Right at zoom=200% on 4:5 frame
    lk_ff_left = templates.clean_look({
        "layout": "free_frame", "cap": {"show": False}, "hook": {"show": False},
        "free_frame": {"ratio": "4:5", "zoom": 200, "panX": -90, "panY": 0, "bgMode": "black"},
    })
    lk_ff_right = templates.clean_look({
        "layout": "free_frame", "cap": {"show": False}, "hook": {"show": False},
        "free_frame": {"ratio": "4:5", "zoom": 200, "panX": 90, "panY": 0, "bgMode": "black"},
    })
    frm_left = extract_frame_rgb(out_dir / do_render(src, out_dir, "ff_pan_l", 1.0, lk_ff_left)["file"], 0.4)
    frm_right = extract_frame_rgb(out_dir / do_render(src, out_dir, "ff_pan_r", 1.0, lk_ff_right)["file"], 0.4)
    c_l = frm_left[860:1060, 440:640].mean(axis=(0, 1))
    c_r = frm_right[860:1060, 440:640].mean(axis=(0, 1))
    check(
        "Task 2: Free Frame Zoom + Pan X=-90 vs +90 shifts framing accurately (orange-red -> blue)",
        (c_l[0] - c_l[2]) > 80.0 and (c_r[2] - c_r[0]) > 80.0,
        f"panLeft RGB={c_l.round(1)}, panRight RGB={c_r.round(1)}",
    )

    # Zero aspect-ratio stretching check across presets + custom width/height + real circle render
    ar_ok = True
    ar_detail = ""
    for w_pct, h_pct in ((100, 31.67), (100, 42.19), (100, 56.25), (100, 70.31), (100, 100), (50, 70), (80, 35)):
        g = templates.compute_free_frame_geometry({"widthPct": w_pct, "heightPct": h_pct, "zoom": 120}, 1280, 720, 1080, 1920)
        crop_ar = g["cropW"] / float(g["cropH"])
        dst_ar = g["dstW"] / float(g["dstH"])
        err = abs(crop_ar - dst_ar) / dst_ar
        if err > 0.015:
            ar_ok = False
            ar_detail = f"w={w_pct} h={h_pct}: crop_ar={crop_ar:.4f} dst_ar={dst_ar:.4f} err={err:.4f}"
            break
    check("Fix 2: Free Frame crop geometry preserves exact aspect ratio (no stretching) across all shapes", ar_ok, ar_detail)

    circle_src = make_circle_source(_TMP / "src_circle.mp4", dur=1.2)
    lk_ff_tall_box = templates.clean_look({
        "layout": "free_frame", "cap": {"show": False}, "hook": {"show": False},
        "free_frame": {"widthPct": 55, "heightPct": 70, "posY": 50, "zoom": 100, "panX": 0, "panY": 0, "bgMode": "black"},
    })
    frm_circ = extract_frame_rgb(out_dir / do_render(circle_src, out_dir, "ff_circle", 1.0, lk_ff_tall_box)["file"], 0.4)
    white_px = frm_circ.mean(axis=2) > 180.0
    ys, xs = np.where(white_px)
    circ_w = int(xs.max() - xs.min() + 1) if len(xs) else 0
    circ_h = int(ys.max() - ys.min() + 1) if len(ys) else 0
    circ_ratio = (circ_w / float(circ_h)) if circ_h > 0 else 0.0
    check(
        "Fix 2: Rendered Free Frame custom box (55%x70%) keeps circle strictly 1:1 (ZERO aspect stretching)",
        circ_w > 50 and circ_h > 50 and 0.94 <= circ_ratio <= 1.06,
        f"circ_w={circ_w}, circ_h={circ_h}, ratio={circ_ratio:.3f}",
    )

    # =========================================================================
    # TASK 3: Studio Blur Frame layout (all 3 background modes: black, blur, custom_blur)
    # =========================================================================
    lk_sb_def = templates.clean_look({
        "layout": "studio_blur", "cap": {"show": False}, "hook": {"show": False},
        "studio_blur": templates.default_studio_blur(),
    })
    check(
        "Task 3: clean_look preserves studio_blur defaults (bgMode=custom_blur) and clears cam",
        lk_sb_def["layout"] == "studio_blur" and lk_sb_def["cam"] is None and lk_sb_def["studio_blur"]["blur"] == 28 and lk_sb_def["studio_blur"]["bgMode"] == "custom_blur",
        str(lk_sb_def.get("studio_blur")),
    )

    sb_def_mp4 = out_dir / do_render(src, out_dir, "sb_def", 1.2, lk_sb_def)["file"]
    frm_sb_def = extract_frame_rgb(sb_def_mp4, 0.4)
    top_strip_def = frm_sb_def[10:80, 100:980]
    bot_strip_def = frm_sb_def[1760:1890, 100:980]
    fg_mid_def = frm_sb_def[760:1160, 100:450]
    check(
        "Task 3: Studio Blur Frame custom_blur renders 1080x1920 with dark top fade, dark desat bg, vivid fg, zero green artifact",
        probe_size(sb_def_mp4) == (1080, 1920)
        and float(top_strip_def.mean()) < 22.0
        and float(fg_mid_def.mean()) > float(bot_strip_def.mean()) + 20.0
        and green_excess(frm_sb_def[1720:1900, 580:1040]) < 5.0,
        f"top={top_strip_def.mean():.1f}, bot={bot_strip_def.mean():.1f}, fg={fg_mid_def.mean():.1f}",
    )

    # Studio Blur Frame in Black Bars mode (including with feather > 0)
    lk_sb_black = templates.clean_look({
        "layout": "studio_blur", "cap": {"show": False}, "hook": {"show": False},
        "studio_blur": {**templates.default_studio_blur(), "bgMode": "black", "fgHeight": 60, "feather": 12},
    })
    sb_blk_mp4 = out_dir / do_render(src, out_dir, "sb_black", 1.2, lk_sb_black)["file"]
    frm_sb_blk = extract_frame_rgb(sb_blk_mp4, 0.4)
    check(
        "Fix 2: Studio Blur Frame Black Bars mode renders pure #000000 bars with feathered foreground",
        probe_size(sb_blk_mp4) == (1080, 1920)
        and float(frm_sb_blk[20:200, :].mean()) < 4.0
        and float(frm_sb_blk[1720:1900, :].mean()) < 4.0
        and float(frm_sb_blk[860:1060, 100:450].mean()) > 40.0,
        f"top={frm_sb_blk[20:200,:].mean():.1f}, bot={frm_sb_blk[1720:1900,:].mean():.1f}",
    )

    # Studio Blur Frame in neutral Blur mode (no dark top fade, natural color)
    lk_sb_blur = templates.clean_look({
        "layout": "studio_blur", "cap": {"show": False}, "hook": {"show": False},
        "studio_blur": {**templates.default_studio_blur(), "bgMode": "blur", "blur": 24, "bgZoom": 115, "fgHeight": 60},
    })
    sb_blur_mp4 = out_dir / do_render(src, out_dir, "sb_blur", 1.2, lk_sb_blur)["file"]
    frm_sb_blur = extract_frame_rgb(sb_blur_mp4, 0.4)
    sb_blur_top = frm_sb_blur[20:160, 100:980]
    sb_blur_sat = float(np.mean(np.max(sb_blur_top, axis=2) - np.min(sb_blur_top, axis=2)))
    check(
        "Fix 2: Studio Blur Frame Blur mode renders natural colorful blurred bg (no dark top fade) & zero green artifact",
        probe_size(sb_blur_mp4) == (1080, 1920)
        and float(sb_blur_top.mean()) > 40.0
        and sb_blur_sat > 40.0
        and green_excess(frm_sb_blur[20:200, 580:1040]) < 5.0,
        f"top_mean={sb_blur_top.mean():.1f}, top_sat={sb_blur_sat:.1f}, ge={green_excess(frm_sb_blur[20:200,580:1040]):.2f}",
    )

    # Adjust background exposure & saturation -> bottom strip gets noticeably brighter/more colorful, foreground unchanged
    lk_sb_bright = templates.clean_look({
        "layout": "studio_blur", "cap": {"show": False}, "hook": {"show": False},
        "studio_blur": {
            **templates.default_studio_blur(),
            "bgMode": "custom_blur", "exposure": 0.6, "saturation": 180, "topFade": 0, "bottomFade": 0,
        },
    })
    sb_br_mp4 = out_dir / do_render(src, out_dir, "sb_bright", 1.2, lk_sb_bright)["file"]
    frm_sb_br = extract_frame_rgb(sb_br_mp4, 0.4)
    bot_strip_br = frm_sb_br[1760:1890, 100:980]
    fg_mid_br = frm_sb_br[760:1160, 100:450]
    bg_delta = float(bot_strip_br.mean() - bot_strip_def.mean())
    fg_diff = float(np.abs(fg_mid_br - fg_mid_def).mean())
    check(
        "Task 3: Studio Blur background controls alter bg strip without altering foreground window",
        bg_delta > 25.0 and fg_diff < 3.0,
        f"bg_delta={bg_delta:.1f}, fg_diff={fg_diff:.2f}",
    )

    # =========================================================================
    # TASK 4: Second Independent Persistent Heading Overlay (Neon Core Glow)
    # =========================================================================
    lk_both = templates.clean_look({
        "layout": "crop",
        "cap": {"show": False},
        "hook": {"show": False},
        "textOverlay": {"show": True, "text": "@legacy_1club", "x": 50, "y": 90, "size": 52, "color": "FFFFFF"},
        "headingOverlay": {
            "show": True, "text": "WATCH THIS 🔥", "font": "Bebas Neue", "upper": True,
            "size": 72, "color": "FF1E1E", "glowIntensity": 90, "glowSpread": 32,
            "innerStrength": 85, "innerRadius": 4.0, "innerColor": "FFFFFF",
            "x": 50, "y": 10,
        },
    })
    check(
        "Task 4: textOverlay and headingOverlay stored cleanly and independently",
        lk_both["textOverlay"]["text"] == "@legacy_1club"
        and lk_both["headingOverlay"]["text"] == "WATCH THIS 🔥"
        and lk_both["headingOverlay"]["color"] == "FF1E1E",
        str((lk_both.get("textOverlay", {}).get("text"), lk_both.get("headingOverlay", {}).get("text"))),
    )

    # PNG pixel tests: outer bloom + white inner shadow + emoji + color change
    png_full = _TMP / "hdg_full.png"
    png_no_glow = _TMP / "hdg_noglow.png"
    png_no_inner = _TMP / "hdg_noinner.png"
    png_cyan = _TMP / "hdg_cyan.png"

    cfg_base = lk_both["headingOverlay"]
    text_overlay.render_heading_overlay_png(cfg_base, 1080, 1920, png_full)
    text_overlay.render_heading_overlay_png({**cfg_base, "glowIntensity": 0, "innerStrength": 0, "backShadow": False}, 1080, 1920, png_no_glow)
    text_overlay.render_heading_overlay_png({**cfg_base, "innerStrength": 0}, 1080, 1920, png_no_inner)
    text_overlay.render_heading_overlay_png({**cfg_base, "color": "2CF5FF"}, 1080, 1920, png_cyan)

    im_full = np.asarray(Image.open(png_full).convert("RGBA"), dtype=np.float32)
    im_ng = np.asarray(Image.open(png_no_glow).convert("RGBA"), dtype=np.float32)
    im_ni = np.asarray(Image.open(png_no_inner).convert("RGBA"), dtype=np.float32)
    im_cy = np.asarray(Image.open(png_cyan).convert("RGBA"), dtype=np.float32)

    check("Task 4: heading PNG is strictly 1080x1920 RGBA", im_full.shape == (1920, 1080, 4), str(im_full.shape))

    # Outer bloom: pixels outside solid glyph core (where no-glow alpha < 10) with glowing red alpha > 12
    outside_mask = im_ng[..., 3] < 10.0
    red_bloom_px = int(np.sum(outside_mask & (im_full[..., 3] > 12.0) & (im_full[..., 0] > im_full[..., 1] + 40.0)))
    check(
        "Task 4: Neon Core Glow produces strong red outer bloom outside glyph stroke",
        red_bloom_px > 1000,
        f"red_bloom_px={red_bloom_px}",
    )

    # White inner shadow: inside glyph strokes (no-glow alpha > 200 and red glyph pixels), G & B jump dramatically
    glyph_core = (im_ng[..., 3] > 200.0) & (im_ng[..., 0] > 200.0) & (im_ng[..., 1] < 80.0)
    gb_with_inner = float(np.mean(im_full[glyph_core, 1] + im_full[glyph_core, 2]) / 2.0) if np.any(glyph_core) else 0.0
    gb_no_inner = float(np.mean(im_ni[glyph_core, 1] + im_ni[glyph_core, 2]) / 2.0) if np.any(glyph_core) else 0.0
    check(
        "Task 4: White inner shadow significantly brightens glyph interiors toward white",
        (gb_with_inner - gb_no_inner) > 20.0,
        f"gb_with_inner={gb_with_inner:.1f}, gb_no_inner={gb_no_inner:.1f}",
    )

    # Color change updates outer bloom color (cyan -> B > R + 40)
    cyan_bloom_px = int(np.sum(outside_mask & (im_cy[..., 3] > 12.0) & (im_cy[..., 2] > im_cy[..., 0] + 40.0)))
    check(
        "Task 4: Changing heading color shifts outer bloom color to match (cyan)",
        cyan_bloom_px > 1000,
        f"cyan_bloom_px={cyan_bloom_px}",
    )

    # Full FFmpeg clip render with BOTH textOverlay and headingOverlay active simultaneously
    res_both = do_render(dark_src, out_dir, "both_overlays", 1.5, lk_both)
    both_mp4 = out_dir / res_both["file"]
    check("Task 4: combined textOverlay + headingOverlay clip renders 1080x1920", probe_size(both_mp4) == (1080, 1920))
    for label, ts in (("start", 0.25), ("end", 1.25)):
        f_both = extract_frame_rgb(both_mp4, ts)
        top_zone = f_both[80:320, 150:930]
        bot_zone = f_both[1600:1840, 150:930]
        top_max_r = float(top_zone[..., 0].max())
        bot_max_l = float(bot_zone.max())
        check(
            f"Task 4: both Neon Heading (top) and Persistent Text (bottom) visible at {label} (t={ts}s)",
            top_max_r > 180.0 and bot_max_l > 160.0,
            f"top_max_r={top_max_r:.1f}, bot_max_l={bot_max_l:.1f}",
        )

    # =========================================================================
    # LOCKED ZONES & INTEGRITY AUDITS
    # =========================================================================
    check(
        "Locked Zone: NO Node/Vite/React build files in repo root",
        not any((ROOT / f).exists() for f in ("package.json", "vite.config.ts", "vite.config.js", "tsconfig.json")),
    )
    check(
        "Locked Zone: all 22+ fonts discovered in templates.FONTS",
        len(templates.FONTS) >= 22 and "Bebas Neue" in templates.FONTS and "Poppins ExtraBold" in templates.FONTS,
        f"count={len(templates.FONTS)}",
    )
    render_src = (ROOT / "studio" / "render.py").read_text(encoding="utf-8")
    check(
        "Locked Zone: RTX 2060 h264_nvenc + -hwaccel cuda preserved in studio/render.py",
        "h264_nvenc" in render_src and '"-hwaccel", "cuda"' in render_src,
    )
    html_text = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
    m = re.search(r"<script>([\s\S]*?)</script>", html_text)
    assert m, "Missing <script> tag in web/index.html"
    js_tmp = _TMP / "index_check.js"
    js_tmp.write_text(m.group(1), encoding="utf-8")
    node_res = subprocess.run(["node", "--check", str(js_tmp)], capture_output=True, text=True)
    check("Locked Zone: web/index.html JS passes node --check", node_res.returncode == 0, node_res.stderr)
    gl_calls = len(re.findall(r'\.getContext\(\s*["\']webgl2?["\']', m.group(1)))
    check("Locked Zone: single persistent WebGL2 preview context preserved (no extra WebGL contexts)", gl_calls <= 2, f"gl_calls={gl_calls}")
    check(
        "Fix 1: web/index.html renders Free Frame & Studio Blur Frame directly in Layout -> Video grid (LAYOUT_NAMES merged into layoutMap)",
        'const LAYOUT_NAMES = {' in html_text
        and 'free_frame: "Free Frame"' in html_text
        and 'studio_blur: "Studio Blur Frame"' in html_text
        and 'const layoutMap = {...LAYOUT_NAMES, ...(S.tpl.layouts || {})};' in html_text
        and 'Object.entries(layoutMap).map' in html_text,
    )
    check(
        "Fix 2: web/index.html uses object-fit:cover on Free Frame & Studio Blur Frame video/img (never object-fit:fill)",
        '.tp9-ff-box img,.tp9-ff-box video.tpv,.tp9-sb-fg img,.tp9-sb-fg video.tpv{position:absolute;max-width:none;object-fit:cover;' in html_text,
    )
    check(
        "Fix 2: web/index.html exposes Black Bars / Blur / Custom Blur selector for both Free Frame and Studio Blur Frame",
        'data-v="black"' in html_text and '>Black Bars</button>' in html_text
        and 'data-v="blur"' in html_text and '>Blur</button>' in html_text
        and 'data-v="custom_blur"' in html_text and '>Custom Blur</button>' in html_text
        and 'canvasBgCard("ff"' in html_text and 'canvasBgCard("sb"' in html_text
        and '[data-sb-b]' in html_text,
    )

    shutil.rmtree(_TMP, ignore_errors=True)
    if fails:
        print(f"\n{len(fails)} FAILED:")
        for n, d in fails:
            print(f"  - {n}: {d}")
        sys.exit(1)
    print("\nALL CHECKS PASSED")


if __name__ == "__main__":
    main()
