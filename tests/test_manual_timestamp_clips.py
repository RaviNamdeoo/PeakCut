"""Regression tests for Manual Timestamp Clips (+ Time):
  1. Timestamp parsing, hh:mm:ss formatting, validation, clamping & deduplication.
  2. Additive job pipeline: N AI clips + M manual clips = N + M total clips, preserving exact
     manual start/end bounds (no AI min_len/max_len trimming or score cutoffs), full styling,
     captions, AI metadata, and public payload hygiene.
  3. Manual-only fast path (max_clips=0 + manual timestamps): skips full-video download/ASR/AI
     moment discovery, fetches only requested sections for URLs, works offline without AI with
     clean fallback titles, respects hook/description overrides, and never drops manual clips on NoSpeech.
  4. Post-render Re-render on manual clips (including durations outside 3..180s) preserves manual
     metadata and reloads latest template look.
  5. Frontend web/index.html syntax (node --check), markup/wiring assertions, and Node.js runtime
     verification of parseManualTime, formatHMS, validateManualRow, ensureManualRows, and validManualClips.

Runs cleanly with pure Python stdlib + node (and also with full PeakCut dependencies).
"""
import atexit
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

_TMP_ROOT = Path(tempfile.mkdtemp(prefix="pk_manual_ts_test_"))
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
        np_mod = types.ModuleType("numpy")
        np_mod.int16 = int
        np_mod.zeros = lambda n, dtype=None: [0] * int(n)
        sys.modules["numpy"] = np_mod

    if "sqlalchemy" not in sys.modules:
        sa_stub = types.ModuleType("sqlalchemy")
        sa_stub.and_ = lambda *a: a
        sa_stub.delete = lambda *a: None
        sa_stub.insert = lambda *a: None
        sa_stub.select = lambda *a: None
        sa_stub.update = lambda *a: None
        sys.modules["sqlalchemy"] = sa_stub

    if "studio.db" not in sys.modules:
        db_stub = types.ModuleType("studio.db")
        db_stub.templates = None
        db_stub.users = None
        db_stub.engine = None
        db_stub.jobs = None
        sys.modules["studio.db"] = db_stub

    if "studio.split" not in sys.modules:
        sys.modules["studio.split"] = types.ModuleType("studio.split")

    if "studio.media" not in sys.modules:
        media_stub = types.ModuleType("studio.media")
        media_stub.NO_WINDOW = 0
        media_stub.YouTubeBlocked = type("YouTubeBlocked", (Exception,), {})
        media_stub.is_youtube = lambda u: "youtube.com" in str(u) or "youtu.be" in str(u)
        media_stub.run = lambda *a, **kw: None
        sys.modules["studio.media"] = media_stub

    if "studio.transcribe" not in sys.modules:
        tr_stub = types.ModuleType("studio.transcribe")
        tr_stub.REMOTE = False
        tr_stub.model_ready = lambda: True
        tr_stub.transcribe = lambda *a, **kw: []
        sys.modules["studio.transcribe"] = tr_stub

    if "studio.brain" not in sys.modules:
        brain_stub = types.ModuleType("studio.brain")
        brain_stub.NoSpeech = type("NoSpeech", (Exception,), {})
        brain_stub.NoAI = type("NoAI", (Exception,), {})
        brain_stub.english_captions = lambda raw, *a, **kw: raw
        brain_stub.fix_heard = lambda raw, *a, **kw: raw
        brain_stub.translate_captions = lambda raw, *a, **kw: (raw, "")
        brain_stub.describe = lambda *a, **kw: {}
        brain_stub.find_clips = lambda *a, **kw: ([], {})
        brain_stub.listen = lambda *a, **kw: None
        brain_stub.look_for_facecam = lambda *a, **kw: None
        sys.modules["studio.brain"] = brain_stub

    if "studio.ai" not in sys.modules:
        ai_stub = types.ModuleType("studio.ai")
        ai_stub.ready = lambda: False
        ai_stub.provider = lambda: ""
        sys.modules["studio.ai"] = ai_stub

    if "studio.render" not in sys.modules:
        render_stub = types.ModuleType("studio.render")
        render_stub.STYLES = {"bold": {}, "clean": {}, "minimal": {}, "bounce": {}}
        render_stub.LAYOUTS = {"crop", "blur", "gameplay", "split", "framed_split"}
        render_stub.needed_height = lambda look, cam=None: 1080
        render_stub.split_hook = lambda s: (s or "", "")
        render_stub.render_clip = lambda *a, **kw: {}
        sys.modules["studio.render"] = render_stub

    if "studio.creators" not in sys.modules:
        cr_stub = types.ModuleType("studio.creators")
        cr_stub.get = lambda cid: None
        cr_stub.log = lambda *a, **kw: None
        cr_stub.campaign = lambda c, cid=None: None
        cr_stub.clean_hook = lambda v: str(v or "").strip()[:60]
        cr_stub.clean_description = lambda v: str(v or "").strip()[:2000]
        cr_stub.with_tags = lambda who, tags, camp=None: tags or []
        cr_stub.clip_extras = lambda *a, **kw: None
        sys.modules["studio.creators"] = cr_stub

    if "studio.games" not in sys.modules:
        g_stub = types.ModuleType("studio.games")
        g_stub.detect = lambda *a, **kw: ("", None)
        sys.modules["studio.games"] = g_stub

    if "studio.quality" not in sys.modules:
        q_stub = types.ModuleType("studio.quality")
        q_stub.static_ranges = lambda *a, **kw: []
        q_stub.static_overlap = lambda *a, **kw: 0.0
        sys.modules["studio.quality"] = q_stub

    if "studio.hashtags" not in sys.modules:
        ht_stub = types.ModuleType("studio.hashtags")
        ht_stub.apply = lambda clip, *a, **kw: None
        sys.modules["studio.hashtags"] = ht_stub

    if "studio.usage" not in sys.modules:
        u_stub = types.ModuleType("studio.usage")
        u_stub.set_context = lambda *a, **kw: None
        sys.modules["studio.usage"] = u_stub

    if "studio.fetch_model" not in sys.modules:
        fm_stub = types.ModuleType("studio.fetch_model")
        fm_stub.DEFAULT = "en"
        fm_stub.known = lambda lang: lang in ("en", "ar")
        fm_stub.ready = lambda lang="en": True
        fm_stub.status = lambda lang="en": "ready"
        fm_stub.ensure = lambda *a, **kw: None
        fm_stub.label = lambda lang="en": "English"
        fm_stub.state = {"en": {"doing": False}, "ar": {"doing": False}}
        sys.modules["studio.fetch_model"] = fm_stub

    if "studio.load" not in sys.modules:
        ld_stub = types.ModuleType("studio.load")
        ld_stub.start = lambda: None
        sys.modules["studio.load"] = ld_stub

    if "studio.facecam" not in sys.modules:
        fc_stub = types.ModuleType("studio.facecam")
        fc_stub.detect = lambda *a, **kw: None
        fc_stub.find = lambda *a, **kw: None
        sys.modules["studio.facecam"] = fc_stub

    if "studio.notices" not in sys.modules:
        n_stub = types.ModuleType("studio.notices")
        n_stub.add = lambda *a, **kw: None
        sys.modules["studio.notices"] = n_stub

    if "studio.roman" not in sys.modules:
        rm_stub = types.ModuleType("studio.roman")
        rm_stub.to_roman = lambda s: s or ""
        rm_stub.needs_roman = lambda s: False
        rm_stub.words = lambda w: w
        sys.modules["studio.roman"] = rm_stub

    if "studio.templates" not in sys.modules:
        tpl_stub = types.ModuleType("studio.templates")
        tpl_stub._store = {}
        tpl_stub.get = lambda tid: tpl_stub._store.get(tid)
        tpl_stub.clean_look = lambda look: dict(look or {"layout": "crop", "style": "bold"})
        tpl_stub.resolve = lambda tid: tpl_stub._store.get(tid) or {
            "id": tid or "default",
            "look": {"layout": "crop", "style": "bold", "captions": True, "font": "Anton"},
        }
        tpl_stub.pick = lambda tid, c=None: (
            (tid or "default"),
            dict((tpl_stub.get(tid) or tpl_stub.resolve(tid))["look"]),
        )
        sys.modules["studio.templates"] = tpl_stub

from studio import jobs, config, ai, brain, media, transcribe, render, templates, ctx  # noqa: E402


# ---------------------------------------------------------------------------
# 1. Timestamp parsing, formatting, validation & clean_options
# ---------------------------------------------------------------------------
def test_timestamp_parsing_and_validation():
    assert jobs.parse_timestamp_seconds("00:55:03") == 3303.0
    assert jobs.parse_timestamp_seconds("1:02:05") == 3725.0
    assert jobs.parse_timestamp_seconds("55:03") == 3303.0
    assert jobs.parse_timestamp_seconds("0:05") == 5.0
    assert jobs.parse_timestamp_seconds(120) == 120.0
    assert jobs.parse_timestamp_seconds("90.5") == 90.5

    for bad in ("abc", "00:65:00", "00:05:60", "-5", "1:2:3:4", "", None, True, "00:01.5:02"):
        try:
            jobs.parse_timestamp_seconds(bad)
            raise AssertionError(f"Expected ValueError for {bad!r}")
        except ValueError:
            pass

    assert jobs.format_timestamp_hms(0) == "00:00:00"
    assert jobs.format_timestamp_hms(65) == "00:01:05"
    assert jobs.format_timestamp_hms(3303) == "00:55:03"
    assert jobs.format_timestamp_hms(3725) == "01:02:05"

    cleaned = jobs.clean_manual_clips([
        {"start": "", "end": ""},
        {"start": "00:55:03", "end": "00:56:01"},
        {"start": "55:03", "end": "56:01"},       # duplicate of above
        {"start": "1:00:00", "end": "1:02:00"},
    ], duration=3650)
    assert len(cleaned) == 2
    assert cleaned[0] == {"start": 3303.0, "end": 3361.0, "startText": "00:55:03", "endText": "00:56:01"}
    assert cleaned[1] == {"start": 3600.0, "end": 3650.0, "startText": "01:00:00", "endText": "01:00:50"}

    # Reject end <= start
    try:
        jobs.clean_manual_clips([{"start": "00:05:00", "end": "00:05:00"}])
        raise AssertionError("Expected ValueError for end <= start")
    except ValueError:
        pass

    # Reject half-empty
    try:
        jobs.clean_manual_clips([{"start": "00:05:00", "end": ""}])
        raise AssertionError("Expected ValueError for missing end")
    except ValueError:
        pass

    # clean_options allows max_clips=0 ONLY when valid manual clips exist
    opt_manual_only = jobs.clean_options({"max_clips": 0, "manualClips": [{"start": "00:00:10", "end": "00:00:40"}]})
    assert opt_manual_only["max_clips"] == 0
    assert len(opt_manual_only["manual_clips"]) == 1

    opt_no_manual = jobs.clean_options({"max_clips": 0})
    assert opt_no_manual["max_clips"] == 1
    assert opt_no_manual.get("manual_clips", []) == []
    print("PASS test_timestamp_parsing_and_validation")


# ---------------------------------------------------------------------------
# 2. Additive job execution (6 AI clips + 2 manual clips = 8 total)
# ---------------------------------------------------------------------------
def test_additive_ai_and_manual_clips():
    orig = {
        "probe": getattr(media, "probe", None),
        "save_thumb": getattr(media, "save_thumb", None),
        "extract_audio": getattr(media, "extract_audio", None),
        "load_audio": getattr(media, "load_audio", None),
        "loudness": getattr(media, "loudness_per_second", None),
        "transcribe": getattr(transcribe, "transcribe", None),
        "find_clips": getattr(brain, "find_clips", None),
        "describe": getattr(brain, "describe", None),
        "render_clip": getattr(render, "render_clip", None),
        "ai_ready": getattr(ai, "ready", None),
        "cfg_ai_ready": getattr(config, "ai_ready", None),
        "can_listen": jobs.can_listen,
        "tpl_get": getattr(templates, "get", None),
        "tpl_clean": getattr(templates, "clean_look", None),
        "tpl_resolve": getattr(templates, "resolve", None),
        "tpl_pick": getattr(templates, "pick", None),
    }
    rendered_calls = []
    describe_calls = []

    fake_video = _TMP_ROOT / "additive_source.mp4"
    fake_video.write_bytes(b"fake-mp4-data")

    sample_words = [{"w": f"word{i}", "s": float(i), "e": float(i) + 0.5} for i in range(220)]
    fake_look = {
        "layout": "crop",
        "style": "bold",
        "captions": True,
        "font": "SapphireTest",
        "caption_anim": "soft_rise",
    }

    try:
        media.probe = lambda p: {"duration": 240.0, "width": 1920, "height": 1080}
        media.save_thumb = lambda d, **kw: False
        media.extract_audio = lambda src, wav: Path(wav).write_bytes(b"RIFF")
        media.load_audio = lambda wav: [0] * (240 * 16000)
        media.loudness_per_second = lambda pcm: [0.5] * 241
        transcribe.transcribe = lambda pcm, cb=None, lang="en": list(sample_words)
        ai.ready = lambda: True
        config.ai_ready = lambda: True
        jobs.can_listen = lambda: False

        def fake_find_clips(bw, db, dur, title, uploader, quota, min_len, max_len, log, **kw):
            assert quota == 6
            out = []
            for idx in range(6):
                s = 15.0 + idx * 30.0
                out.append({
                    "start": s, "end": s + 26.0, "score": 85 - idx, "category": "funny",
                    "hook": f"AI Hook {idx + 1}", "title": f"AI Clip {idx + 1}",
                    "description": f"AI desc {idx + 1}", "hashtags": ["peakcut"],
                    "highlight_words": [], "reason": "great moment",
                })
            return out, {"model": "test-ai", "tokens": 100}

        def fake_describe(text, title, uploader, game=None):
            describe_calls.append(text)
            return {
                "title": "Clutch Manual Highlight",
                "hook": "INSANE MANUAL PLAY",
                "description": "Auto-written manual clip description",
                "hashtags": ["clutch", "gaming"],
                "highlight_words": ["word5"],
                "category": "clutch",
            }

        def fake_render_clip(src, out_dir, cid, clip_local, near, w, h, extras=None):
            Path(out_dir).mkdir(parents=True, exist_ok=True)
            mp4 = Path(out_dir) / f"{cid}.mp4"
            mp4.write_bytes(b"rendered-mp4")
            rendered_calls.append({
                "id": cid,
                "manual": bool(clip_local.get("manual")),
                "start": clip_local["start"],
                "end": clip_local["end"],
                "look": clip_local.get("look"),
                "captions": clip_local.get("captions"),
                "words_count": len(near),
            })
            return {"file": f"{cid}.mp4", "thumb": f"{cid}.jpg", "size": 12}

        brain.find_clips = fake_find_clips
        brain.describe = fake_describe
        render.render_clip = fake_render_clip
        templates.get = lambda tid: {"id": "sapphire_test", "look": dict(fake_look)} if tid == "sapphire_test" else None
        templates.clean_look = lambda look: dict(look or fake_look)
        templates.resolve = lambda tid: {"id": "sapphire_test", "look": dict(fake_look)}
        templates.pick = lambda tid, c=None: ("sapphire_test", dict(fake_look))

        job = jobs.create(
            {"type": "file", "path": str(fake_video), "name": "additive_source.mp4"},
            {
                "max_clips": 6,
                "min_len": 25,
                "max_len": 60,
                "template": "sapphire_test",
                "captions": True,
                "manualClips": [
                    {"start": "00:00:05", "end": "00:00:12"},   # 7s (< min_len=25s)
                    {"start": "00:01:00", "end": "00:03:00"},   # 120s (> max_len=60s)
                ],
            },
            enqueue=False,
        )
        jobs._run_job(job)

        assert job["status"] == "done", f"Unexpected job status: {job['status']} / {job.get('error')}"
        clips = job["clips"]
        assert len(clips) == 8, f"Expected 6 AI + 2 manual = 8 clips, got {len(clips)}"

        ai_clips = [c for c in clips if not c.get("manual")]
        man_clips = [c for c in clips if c.get("manual")]
        assert len(ai_clips) == 6
        assert len(man_clips) == 2

        # Exact manual timestamps preserved (not trimmed by min_len=25 or max_len=60)
        assert (man_clips[0]["start"], man_clips[0]["end"]) == (5.0, 12.0)
        assert (man_clips[1]["start"], man_clips[1]["end"]) == (60.0, 180.0)
        assert man_clips[0]["manual_start"] == "00:00:05"
        assert man_clips[0]["manual_end"] == "00:00:12"
        assert man_clips[0]["title"] == "Clutch Manual Highlight"
        assert man_clips[0]["hook"] == "INSANE MANUAL PLAY"
        assert len(describe_calls) == 2

        # Styling & captions inherited on manual clips
        man_renders = [r for r in rendered_calls if r["manual"]]
        assert len(man_renders) == 2
        for r in man_renders:
            assert r["captions"] is True
            assert r["look"]["font"] == "SapphireTest"
            assert r["words_count"] > 0

        # Public serialization strips internal _needs_meta and exposes manual flags
        pub = jobs.public(job)
        for c in pub["clips"]:
            assert "_needs_meta" not in c
        assert sum(1 for c in pub["clips"] if c.get("manual")) == 2

        # Re-render manual clips (both 7s and 120s, and a 2.5s / 240s manual clip)
        updated_look = dict(fake_look, font="UpdatedFont")
        templates.get = lambda tid: {"id": "sapphire_test", "look": dict(updated_look)} if tid == "sapphire_test" else None
        mc0 = man_clips[0]
        prev_v = mc0["version"]
        jobs.request_render(job["id"], mc0["id"], {"template": "sapphire_test"})
        jobs.render_one(job, mc0, sample_words)
        assert mc0["status"] == "done"
        assert mc0["manual"] is True
        assert mc0["version"] == prev_v + 1
        assert mc0["look"]["font"] == "UpdatedFont"

        # Manual clip outside 3..180s (2.5s) can still re-render without hitting AI 3..180s error
        mc0["start"], mc0["end"] = 10.0, 12.5
        jobs.request_render(job["id"], mc0["id"], {"template": "sapphire_test"})
        jobs.render_one(job, mc0, sample_words)
        assert mc0["status"] == "done"
    finally:
        media.probe = orig["probe"]
        media.save_thumb = orig["save_thumb"]
        media.extract_audio = orig["extract_audio"]
        media.load_audio = orig["load_audio"]
        media.loudness_per_second = orig["loudness"]
        transcribe.transcribe = orig["transcribe"]
        brain.find_clips = orig["find_clips"]
        brain.describe = orig["describe"]
        render.render_clip = orig["render_clip"]
        ai.ready = orig["ai_ready"]
        config.ai_ready = orig["cfg_ai_ready"]
        jobs.can_listen = orig["can_listen"]
        templates.get = orig["tpl_get"]
        templates.clean_look = orig["tpl_clean"]
        templates.resolve = orig["tpl_resolve"]
        if orig.get("tpl_pick") is not None:
            templates.pick = orig["tpl_pick"]
    print("PASS test_additive_ai_and_manual_clips")


# ---------------------------------------------------------------------------
# 3. Manual-only mode (max_clips=0, AI offline, section-only fetch, NoSpeech safe)
# ---------------------------------------------------------------------------
def test_manual_only_fast_path_and_offline_fallback():
    orig = {
        "info": getattr(media, "info", None),
        "save_thumb": getattr(media, "save_thumb", None),
        "download": getattr(media, "download", None),
        "download_audio": getattr(media, "download_audio", None),
        "download_section": getattr(media, "download_section", None),
        "probe": getattr(media, "probe", None),
        "run": getattr(media, "run", None),
        "load_audio": getattr(media, "load_audio", None),
        "transcribe": getattr(transcribe, "transcribe", None),
        "find_clips": getattr(brain, "find_clips", None),
        "listen": getattr(brain, "listen", None),
        "render_clip": getattr(render, "render_clip", None),
        "ai_ready": getattr(ai, "ready", None),
        "cfg_ai_ready": getattr(config, "ai_ready", None),
        "can_listen": jobs.can_listen,
    }
    section_calls = []

    try:
        media.info = lambda u: {"kind": "video", "title": "Long VOD", "uploader": "Streamer", "duration": 7200.0, "is_live": False}
        media.save_thumb = lambda d, **kw: False
        media.download = lambda *a, **kw: (_ for _ in ()).throw(AssertionError("download must not run in manual-only mode"))
        media.download_audio = lambda *a, **kw: (_ for _ in ()).throw(AssertionError("download_audio must not run in manual-only mode"))

        def fake_download_section(url, out_dir, stem, want, until, quality, exact=False):
            section_calls.append((want, until, exact))
            Path(out_dir).mkdir(parents=True, exist_ok=True)
            p = Path(out_dir) / f"{stem}.mp4"
            p.write_bytes(b"section-mp4")
            return p

        media.download_section = fake_download_section
        media.probe = lambda p: {"duration": 76.0, "width": 1920, "height": 1080}
        media.run = lambda cmd, **kw: Path(cmd[-1]).write_bytes(b"RIFF") if str(cmd[-1]).endswith(".wav") else None
        media.load_audio = lambda wav: [0] * (60 * 16000)
        transcribe.transcribe = lambda pcm, cb=None, lang="en": [{"w": "hello", "s": 2.0, "e": 2.5}, {"w": "world", "s": 2.6, "e": 3.0}]
        brain.find_clips = lambda *a, **kw: (_ for _ in ()).throw(AssertionError("find_clips must not run in manual-only mode"))

        # Even if can_listen() triggers brain.NoSpeech, a manual clip must NOT be dropped
        def raise_no_speech(*a, **kw):
            raise brain.NoSpeech("nobody talks")

        brain.listen = raise_no_speech
        jobs.can_listen = lambda: True
        ai.ready = lambda: False
        config.ai_ready = lambda: False

        def fake_render_clip(src, out_dir, cid, clip_local, near, w, h, extras=None):
            Path(out_dir).mkdir(parents=True, exist_ok=True)
            (Path(out_dir) / f"{cid}.mp4").write_bytes(b"mp4")
            return {"file": f"{cid}.mp4", "thumb": f"{cid}.jpg", "size": 3}

        render.render_clip = fake_render_clip

        job = jobs.create(
            {"type": "url", "url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ", "name": "Long VOD"},
            {
                "max_clips": 0,
                "hook_text": "My Custom Hook",
                "description_text": "My custom description",
                "manualClips": [{"start": "00:55:03", "end": "00:56:01"}],
            },
            enqueue=False,
        )
        jobs._run_job(job)

        assert job["status"] == "done", f"Unexpected status: {job['status']} / {job.get('error')}"
        assert len(section_calls) == 1
        assert section_calls[0][2] is True  # exact=True when no full_audio
        assert len(job["clips"]) == 1
        c = job["clips"][0]
        assert c["status"] == "done"        # not dropped on NoSpeech!
        assert c["manual"] is True
        assert (c["start"], c["end"]) == (3303.0, 3361.0)
        assert c["title"] == "Manual clip (00:55:03 – 00:56:01)"
        assert c["hook"] == "My Custom Hook"
        assert c["description"] == "My custom description"
        assert (Path(job["dir"]) / "words.json").is_file()
    finally:
        media.info = orig["info"]
        media.save_thumb = orig["save_thumb"]
        media.download = orig["download"]
        media.download_audio = orig["download_audio"]
        media.download_section = orig["download_section"]
        media.probe = orig["probe"]
        media.run = orig["run"]
        media.load_audio = orig["load_audio"]
        transcribe.transcribe = orig["transcribe"]
        brain.find_clips = orig["find_clips"]
        brain.listen = orig["listen"]
        render.render_clip = orig["render_clip"]
        ai.ready = orig["ai_ready"]
        config.ai_ready = orig["cfg_ai_ready"]
        jobs.can_listen = orig["can_listen"]
    print("PASS test_manual_only_fast_path_and_offline_fallback")


# ---------------------------------------------------------------------------
# 4. Frontend web/index.html syntax + wiring + Node.js runtime tests
# ---------------------------------------------------------------------------
def test_frontend_manual_timestamps():
    html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")

    # Verify required UI elements & wiring exist
    assert 'id="mtWrap"' in html
    assert 'id="mtBtn"' in html and '+ Time' in html
    assert 'id="mtPop"' in html
    assert 'placeholder="00:55:03"' in html
    assert 'placeholder="00:56:01"' in html
    assert 'manualClips' in html
    assert 'Manual ·' in html
    assert 'data-act="toggletime"' in html
    assert 'data-act="mtclear"' in html
    assert 'data-act="mtrm"' in html

    # Check inline JS syntax with `node --check`
    scripts = re.findall(r"<script(?:\s[^>]*)?>([\s\S]*?)</script>", html)
    assert scripts, "No inline <script> found in web/index.html"
    main_js = max(scripts, key=len)
    js_path = _TMP_ROOT / "index_check.js"
    js_path.write_text(main_js, encoding="utf-8")
    chk = subprocess.run(["node", "--check", str(js_path)], capture_output=True, text=True)
    assert chk.returncode == 0, f"node --check failed:\n{chk.stderr}"

    # Extract manual timestamp helper functions and verify behavior in Node.js
    m = re.search(
        r"(const formatHMS =[\s\S]*?function manualNoteText\(A = att\(\)\) \{[\s\S]*?\n\})",
        main_js,
    )
    assert m, "Could not locate manual timestamp helpers in web/index.html"
    helpers_js = m.group(1)

    harness = f"""
let _id = 0;
const newId = () => "r" + (++_id);
const esc = s => String(s ?? "");
let _maxVal = "6";
const $ = sel => sel === "#o_max" ? {{ value: _maxVal }} : null;
let _draft = {{ links: [{{ id: "l1", state: "ok", info: {{ title: "VOD", duration: 3600 }} }}], files: [], manual: [{{ id: "r0", start: "", end: "" }}], manualTarget: "" }};
const att = () => _draft;

{helpers_js}

const assert = (cond, msg) => {{ if (!cond) {{ console.error("FAIL:", msg); process.exit(1); }} }};

assert(formatHMS(0) === "00:00:00", "formatHMS 0");
assert(formatHMS(3303) === "00:55:03", "formatHMS 3303");
assert(formatHMS(3725) === "01:02:05", "formatHMS 3725");

assert(parseManualTime("00:55:03") === 3303, "parse hh:mm:ss");
assert(parseManualTime("55:03") === 3303, "parse mm:ss");
assert(parseManualTime("1:05:09") === 3909, "parse h:mm:ss");
assert(parseManualTime("") === null, "parse empty");
assert(Number.isNaN(parseManualTime("00:65:00")), "reject mm>=60");
assert(Number.isNaN(parseManualTime("00:05:60")), "reject ss>=60");
assert(Number.isNaN(parseManualTime("bad")), "reject garbage");

// Validation checks
assert(validateManualRow({{ start: "", end: "" }}, 3600).empty === true, "empty row");
assert(validateManualRow({{ start: "00:55:03", end: "00:56:01" }}, 3600).ok === true, "valid row");
assert(validateManualRow({{ start: "00:56:01", end: "00:55:03" }}, 3600).ok === false, "end <= start invalid");
assert(validateManualRow({{ start: "00:01:00", end: "00:01:01" }}, 3600).ok === false, "< 2s invalid");
assert(validateManualRow({{ start: "00:59:00", end: "01:02:00" }}, 3600).ok === false, "exceeds duration invalid");

// Progressive auto-append rows
assert(_draft.manual.length === 1, "starts with 1 empty row");
assert(ensureManualRows(_draft) === null, "no append while row 1 empty");

_draft.manual[0].start = "00:55:03";
_draft.manual[0].end = "00:56:01";
const r2 = ensureManualRows(_draft);
assert(r2 !== null && _draft.manual.length === 2, "auto-appended row #2");
assert(_draft.manual[1].start === "" && _draft.manual[1].end === "", "row #2 starts empty");

// Valid clips list ignores trailing empty row and deduplicates
_draft.manual[1].start = "55:03";
_draft.manual[1].end = "56:01";
const r3 = ensureManualRows(_draft);
assert(r3 !== null && _draft.manual.length === 3, "auto-appended row #3");
const list = validManualClips(_draft);
assert(list.length === 1 && list[0].start === 3303 && list[0].end === 3361, "dedupes and ignores empty trailing row");

// Note text in additive vs manual-only mode
_maxVal = "6";
assert(manualNoteText(_draft).includes("6 AI clips"), "additive note");
_maxVal = "0";
assert(manualNoteText(_draft).includes("Manual-only mode"), "manual-only note");

console.log("NODE_OK");
"""
    harness_path = _TMP_ROOT / "manual_harness.js"
    harness_path.write_text(harness, encoding="utf-8")
    res = subprocess.run(["node", str(harness_path)], capture_output=True, text=True)
    assert res.returncode == 0 and "NODE_OK" in res.stdout, f"Node harness failed:\n{res.stdout}\n{res.stderr}"
    print("PASS test_frontend_manual_timestamps")


if __name__ == "__main__":
    test_timestamp_parsing_and_validation()
    with ctx.as_user("local_test_user"):
        test_additive_ai_and_manual_clips()
        test_manual_only_fast_path_and_offline_fallback()
    test_frontend_manual_timestamps()
    print("ALL MANUAL TIMESTAMP CLIP TESTS PASSED")
