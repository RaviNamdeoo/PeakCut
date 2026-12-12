"""Regression tests for Tasks 1, 2, and 3:
  1. Style Editor preview white-screen fix (single persistent WebGL2 context, context-loss
     recovery + dedicated 2D fallback, dark stage, zero WebGL contexts on mini preset tiles,
     valid JS syntax via `node --check`, and Node.js runtime simulation of tab switches + context loss).
  2. Clip Detail modal `Re-render` button + backend guarantee that re-rendering with the
     same preset ID reloads the latest saved settings and overwrites output without skipping,
     while `Make again` with a different preset still works identically.
  3. `Copy` button on ALL user presets under `Yours` (default & non-default) + true deep-clone
     isolation (videoFilter + textOverlay + lightSweep + framedSplitConfig + custom font)
     without stealing Default status.

Runs cleanly with pure Python stdlib + ffmpeg + node (and also with full PeakCut dependencies).
"""
import atexit
import copy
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

_TMP_ROOT = Path(tempfile.mkdtemp(prefix="pk_ui_wf_test_"))
atexit.register(shutil.rmtree, _TMP_ROOT, ignore_errors=True)
os.environ["PEAKCUT_DATA"] = str(_TMP_ROOT / "data")
os.environ["DATABASE_URL"] = ""

# Allow running both in full PeakCut venv and pure stdlib + ffmpeg + node environments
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

    if "studio.transcribe" not in sys.modules:
        sys.modules["studio.transcribe"] = types.ModuleType("studio.transcribe")

    if "studio.brain" not in sys.modules:
        brain_stub = types.ModuleType("studio.brain")
        brain_stub.NoSpeech = type("NoSpeech", (Exception,), {})
        brain_stub.english_captions = lambda raw, *a, **kw: raw
        brain_stub.fix_heard = lambda raw, *a, **kw: raw
        sys.modules["studio.brain"] = brain_stub

    if "studio.ai" not in sys.modules:
        ai_stub = types.ModuleType("studio.ai")
        ai_stub.ready = lambda: False
        ai_stub.provider = lambda: ""
        sys.modules["studio.ai"] = ai_stub

    if "studio.creators" not in sys.modules:
        cr_stub = types.ModuleType("studio.creators")
        cr_stub.get = lambda cid: None
        cr_stub.log = lambda *a, **kw: None
        cr_stub.with_tags = lambda who, tags, camp=None: list(tags or [])
        cr_stub.clip_extras = lambda *a, **kw: None
        sys.modules["studio.creators"] = cr_stub

    if "studio.usage" not in sys.modules:
        us_stub = types.ModuleType("studio.usage")
        us_stub.set_context = lambda *a, **kw: None
        sys.modules["studio.usage"] = us_stub

    if "studio.adskip" not in sys.modules:
        sys.modules["studio.adskip"] = types.ModuleType("studio.adskip")

    if "studio.fetch_model" not in sys.modules:
        fm_stub = types.ModuleType("studio.fetch_model")
        fm_stub.DEFAULT = "en"
        fm_stub.known = lambda x: x == "en"
        fm_stub.ready = lambda x: True
        sys.modules["studio.fetch_model"] = fm_stub

    if "studio.quality" not in sys.modules:
        sys.modules["studio.quality"] = types.ModuleType("studio.quality")

    if "studio.review" not in sys.modules:
        sys.modules["studio.review"] = types.ModuleType("studio.review")

from studio import ctx, jobs, light_sweep, templates, text_overlay, video_filters  # noqa: E402

EXPECTED_FONTS = [
    "Poppins ExtraBold", "Poppins Black", "Anton", "Archivo Black", "Bebas Neue",
    "Bangers", "Luckiest Guy", "Lilita One", "Titan One", "Permanent Marker", "Righteous",
    "Akira Expanded Super Bold", "Authentica", "Autography", "Bebas Kai",
    "C059 Bold", "C059 Roman", "Clust", "Cluts PERSONAL USED", "Handwind",
    "Sharpen", "Sign Style DEMO",
]


def _extract_inline_scripts(html: str) -> list[str]:
    return re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, re.S)


def _mean_luma(video_path: Path, t: float = 0.5) -> float:
    cmd = [
        "ffmpeg", "-v", "error", "-ss", f"{t:.2f}", "-i", str(video_path),
        "-frames:v", "1", "-vf", "scale=90:160", "-pix_fmt", "rgb24", "-f", "rawvideo", "-",
    ]
    raw = subprocess.run(cmd, check=True, capture_output=True).stdout
    assert len(raw) == 90 * 160 * 3, f"unexpected raw frame length: {len(raw)}"
    total = 0.0
    for i in range(0, len(raw), 3):
        total += 0.2126 * raw[i] + 0.7152 * raw[i + 1] + 0.0722 * raw[i + 2]
    return total / (90 * 160)


def test_task1_webgl_preview_white_screen_fix():
    html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")

    # 1. Valid JS syntax via `node --check`
    scripts = _extract_inline_scripts(html)
    assert scripts, "No inline <script> found in web/index.html"
    for idx, src in enumerate(scripts):
        with tempfile.NamedTemporaryFile("w", suffix=".js", encoding="utf-8", delete=True) as f:
            f.write(src)
            f.flush()
            r = subprocess.run(["node", "--check", f.name], capture_output=True, text=True)
            assert r.returncode == 0, f"node --check failed on script #{idx}: {r.stderr}"

    # 2. Dark preview stage & hidden-until-ready WebGL canvas overlay CSS
    assert ".tpe-stage{border-radius:14px;overflow:hidden;background:#000}" in html
    assert ".tp9{position:relative;width:100%;aspect-ratio:9/16;overflow:hidden;background:#000;" in html
    assert ".tp9-vf-cv{position:absolute;inset:0;width:100%;height:100%;z-index:3;pointer-events:none;display:block;opacity:0;visibility:hidden;background:transparent}" in html
    assert ".tp9-vf-cv.vf-ready{opacity:1;visibility:visible}" in html

    # 3. Single persistent WebGL2 context + context-loss recovery + 2D fallback + zero leaked contexts
    for needle in [
        "function vfDisposeCanvas(",
        'getExtension("WEBGL_lose_context")?.loseContext()',
        "function vfGetMainCanvas()",
        "function vfGetMain2DCanvas()",
        "function vfReleaseMainCanvas()",
        'addEventListener("webglcontextlost"',
        "e.preventDefault();",
        'addEventListener("webglcontextrestored"',
        "gl.isContextLost()",
        "gl.getError()",
        "vid.readyState >= 2 && vid.videoWidth > 0 && vid.videoHeight > 0",
        "domImg.complete && domImg.naturalWidth > 0 && domImg.naturalHeight > 0",
        "vfRender2DFallback(cv2d, compCv, vf)",
        "vfRender2DFallback(cv, compCv, vf)",
        "if (sharedGlCv) vfDisposeCanvas(sharedGlCv);",
    ]:
        assert needle in html, f"Missing Task 1 safeguard in web/index.html: {needle}"

    # 4. Mini preset / animation / layout selector tiles strip videoFilter so switching tabs spawns 0 WebGL contexts
    assert html.count("videoFilter: null") >= 9, (
        f"Expected mini preset/animation/layout tiles to strip videoFilter (found {html.count('videoFilter: null')})"
    )

    # 5. Node.js runtime simulation of persistent canvas lifecycle, tab switches, and webglcontextlost -> 2D fallback -> recovery
    sim_js = r"""
const assert = require("assert");
const fs = require("fs");
const html = fs.readFileSync("web/index.html", "utf8");
const m = html.match(/<script(?![^>]*\bsrc=)[^>]*>([\s\S]*?)<\/script>/);
assert(m, "script block missing");
const src = m[1];

// Extract the exact helper functions from web/index.html
function extractFn(name) {
  const re = new RegExp(`function ${name}\\b[\\s\\S]*?\\n\\}(?=\\n(?:function |const |let |var |//|S\\.|window\\.))`);
  const hit = src.match(re);
  assert(hit, "Could not extract " + name);
  return hit[0];
}

// Build a lightweight mock DOM & Canvas harness
let glCreated = 0;
let glLostCount = 0;
let glDisposed = 0;
let render2dCalls = 0;

class ClassList {
  constructor(init = "") { this.set = new Set(init.split(/\s+/).filter(Boolean)); }
  add(c) { this.set.add(c); }
  remove(c) { this.set.delete(c); }
  toggle(c, force) { if (force === undefined) { if (this.set.has(c)) this.set.delete(c); else this.set.add(c); } else if (force) this.set.add(c); else this.set.delete(c); }
  contains(c) { return this.set.has(c); }
}

class MockEl {
  constructor(tag) {
    this.tagName = tag.toUpperCase();
    this.children = [];
    this.parentElement = null;
    this.dataset = {};
    this.listeners = {};
    this.width = 0;
    this.height = 0;
    this._cls = new ClassList();
    this._gl = null;
  }
  get className() { return [...this._cls.set].join(" "); }
  set className(v) { this._cls = new ClassList(String(v || "")); }
  get classList() { return this._cls; }
  get isConnected() { return !!this.parentElement; }
  addEventListener(ev, fn) { (this.listeners[ev] ||= []).push(fn); }
  dispatch(ev, payload = {preventDefault() { this._pd = true; }}) {
    for (const fn of (this.listeners[ev] || [])) fn(payload);
    return payload;
  }
  append(child) {
    if (child.parentElement) child.remove();
    child.parentElement = this;
    this.children.push(child);
  }
  before(child) {
    if (!this.parentElement) return;
    if (child.parentElement) child.remove();
    child.parentElement = this.parentElement;
    const idx = this.parentElement.children.indexOf(this);
    this.parentElement.children.splice(idx, 0, child);
  }
  remove() {
    if (!this.parentElement) return;
    const i = this.parentElement.children.indexOf(this);
    if (i >= 0) this.parentElement.children.splice(i, 1);
    this.parentElement = null;
  }
  querySelector(sel) {
    if (sel.includes(".tp9-vf-2d")) return this.children.find(c => c.classList.contains("tp9-vf-2d")) || null;
    if (sel.includes(".tp9-hook")) return this.children.find(c => c.classList.contains("tp9-hook")) || null;
    return null;
  }
  querySelectorAll(sel) {
    if (sel.includes(".tp9-vf-cv")) return this.children.filter(c => c.classList.contains("tp9-vf-cv"));
    return [];
  }
  getContext(kind) {
    if (kind === "webgl2") {
      if (!this._gl) {
        glCreated++;
        this._gl = {
          _lost: false,
          NO_ERROR: 0,
          isContextLost() { return this._lost; },
          getError() { return 0; },
          getExtension(n) {
            if (n === "WEBGL_lose_context") return { loseContext: () => { this._lost = true; glDisposed++; } };
            return null;
          },
        };
      }
      return this._gl;
    }
    if (kind === "2d") return this._gl ? null : { clearRect() {}, drawImage() {} };
    return null;
  }
}

const stage = new MockEl("div");
const tp9 = new MockEl("div");
tp9.dataset.play = "edit";
const hookEl = new MockEl("div");
hookEl.className = "tp9-hook";
tp9.append(hookEl);
stage.append(tp9);

let mediaReady = false;
const window = { _vfMainCv: null, _vfMain2DCv: null, _vfMainLost: false };
const S = { tplEdit: { look: { videoFilter: { active: ["deep_glow_2"] } } } };
const _vfGLCache = new Map();
const document = { createElement: tag => new MockEl(tag) };
const $ = sel => (sel === "#tpestage .tp9" ? tp9 : null);
const vfIsActive = look => !!(look && look.videoFilter && look.videoFilter.active && look.videoFilter.active.length);
const vfGetCfg = look => look.videoFilter;
function vfCompositeLayoutFrame(el, look, compCv) {
  if (!mediaReady) return false;
  compCv.width = 360; compCv.height = 640;
  return true;
}
function vfRenderWebGL(cv, compCv) {
  let st = _vfGLCache.get(cv);
  if (!st) {
    const gl = cv.getContext("webgl2");
    if (!gl || gl.isContextLost()) return false;
    st = { gl };
    _vfGLCache.set(cv, st);
  }
  if (st.gl.isContextLost()) return false;
  cv.width = compCv.width; cv.height = compCv.height;
  return true;
}
function vfRender2DFallback(cv, compCv) {
  render2dCalls++;
  cv.width = compCv.width; cv.height = compCv.height;
}

eval([
  extractFn("vfDisposeCanvas"),
  extractFn("vfGetMainCanvas"),
  extractFn("vfGetMain2DCanvas"),
  extractFn("vfReleaseMainCanvas"),
  extractFn("vfMountCanvas"),
  extractFn("vfRemoveCanvas"),
  extractFn("vfSyncPreview"),
].join("\n"));

// 1. Before media is ready: canvas is NEVER marked vf-ready (base preview stays visible)
vfSyncPreview(tp9, S.tplEdit.look);
assert.strictEqual(glCreated, 0, "Should not create GL context before media frame is ready");

// 2. Once media is ready: exactly ONE persistent WebGL2 context is created and marked vf-ready
mediaReady = true;
vfSyncPreview(tp9, S.tplEdit.look);
assert.strictEqual(glCreated, 1);
assert(window._vfMainCv.classList.contains("vf-ready"), "Main GL canvas must be vf-ready");

// 3. Simulate 10 tab switches / re-renders + 20 non-editor cards: STILL strictly 1 WebGL2 context!
for (let i = 0; i < 10; i++) vfSyncPreview(tp9, S.tplEdit.look);
for (let i = 0; i < 20; i++) {
  const card = new MockEl("div");
  card.dataset.play = "card-" + i;
  stage.append(card);
  vfSyncPreview(card, S.tplEdit.look);
}
assert.strictEqual(glCreated, 1, "Tab switches and non-editor cards must NEVER create extra WebGL contexts");

// 4. Simulate webglcontextlost: preventDefault() called, GL canvas immediately hides (no white/sad-face!), 2D fallback takes over
window._vfMainCv._gl._lost = true;
const ev = window._vfMainCv.dispatch("webglcontextlost");
assert.strictEqual(ev._pd, true, "webglcontextlost must call preventDefault()");
assert.strictEqual(window._vfMainCv.classList.contains("vf-ready"), false, "Lost GL canvas must immediately hide");
assert(window._vfMain2DCv && window._vfMain2DCv.classList.contains("vf-ready"), "Dedicated 2D fallback canvas must show seamlessly");
assert(render2dCalls >= 1, "2D fallback must actually draw");

// 5. Simulate webglcontextrestored: GL canvas recovers, 2D fallback hides
window._vfMainCv._gl._lost = false;
window._vfMainCv.dispatch("webglcontextrestored");
assert.strictEqual(window._vfMainCv.classList.contains("vf-ready"), true, "Restored GL canvas must become visible again");
assert.strictEqual(window._vfMain2DCv.classList.contains("vf-ready"), false, "2D fallback must hide once GL recovers");
assert.strictEqual(glCreated, 1, "Context recovery must reuse the same persistent main canvas");

// 6. Release on leaving editor disposes the WebGL context cleanly
vfReleaseMainCanvas();
assert.strictEqual(glDisposed, 1, "vfReleaseMainCanvas must release WebGL context via WEBGL_lose_context");
console.log("NODE_SIM_OK");
"""
    r = subprocess.run(["node", "-e", sim_js], cwd=str(ROOT), capture_output=True, text=True)
    assert r.returncode == 0 and "NODE_SIM_OK" in r.stdout, f"Node preview simulation failed:\n{r.stdout}\n{r.stderr}"
    print("PASS: Task 1 (WebGL persistent context, dark stage, zero context exhaustion, context-loss recovery + 2D fallback, node --check)")


def test_task2_clip_detail_rerender_and_same_preset_reload():
    html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
    server_src = (ROOT / "studio" / "server.py").read_text(encoding="utf-8")

    # 1. UI & API wiring checks
    for needle in [
        '"refresh":',
        "function clipVer(j, c)",
        "function cdTplRowHtml(c)",
        'data-act="cdremake"',
        'data-act="cdrerender"',
        '${ic("refresh")}Re-render',
        "Re-rendering…",
        'if (a === "cdrerender")',
        "force: true",
        "?v=${vq}",
    ]:
        assert needle in html, f"Missing Task 2 UI element in web/index.html: {needle}"
    assert '@app.post("/api/jobs/{jid}/clips/{cid}/render")' in server_src
    assert "jobs.request_render(jid, cid, body)" in server_src

    # 2. Backend end-to-end test with real FFmpeg rendering
    # Create a real 4-second mid-grey synthetic source video
    src_mp4 = _TMP_ROOT / "source_clip_test.mp4"
    subprocess.run([
        "ffmpeg", "-y", "-v", "error",
        "-f", "lavfi", "-i", "color=c=0x556677:s=640x360:r=24:d=4.0",
        "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo:d=4.0",
        "-shortest", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
        str(src_mp4),
    ], check=True)

    with ctx.as_user("u_task2"):
        # Create preset1 and preset2
        p1 = templates.add({
            "name": "Preset One",
            "look": {
                "layout": "crop",
                "cap": {"show": True, "anim": "pop", "font": "Poppins ExtraBold", "color": "00FF00", "hi": "FFF000", "size": 120},
                "hook": {"show": False},
                "videoFilter": {
                    "active": ["custom"],
                    "configs": {"custom": {"masterStrength": 100, "exposure": -0.35}},
                },
            },
        })
        p2 = templates.add({
            "name": "Preset Two",
            "look": {
                "layout": "blur",
                "cap": {"show": True, "anim": "pop", "font": "Anton", "color": "FF00FF", "hi": "00FFFF", "size": 130},
                "hook": {"show": False},
            },
        })

        # Create a job and one clip rendered with preset1
        jdir = _TMP_ROOT / "job_task2"
        (jdir / "clips").mkdir(parents=True, exist_ok=True)
        jid = "j-task2-01"
        cid = "c-01"
        job = {
            "id": jid,
            "user_id": "u_task2",
            "dir": str(jdir),
            "source_path": str(src_mp4),
            "width": 640,
            "height": 360,
            "duration": 4.0,
            "status": "done",
            "creator": None,
            "options": {"template": p1["id"], "look": copy.deepcopy(p1["look"]), "quality": 1080},
            "clips": [{
                "id": cid,
                "start": 0.2,
                "end": 3.5,
                "title": "Test clip",
                "description": "Desc",
                "hashtags": ["gaming"],
                "hook": "WAIT FOR IT",
                "score": 88,
                "style": "bounce",
                "layout": "crop",
                "template": p1["id"],
                "look": copy.deepcopy(p1["look"]),
                "status": "queued",
                "version": 0,
            }],
        }
        jobs._jobs[jid] = job
        words = [{"w": "hello", "s": 0.4, "e": 0.9}, {"w": "world", "s": 1.0, "e": 1.5}]

        # Initial render with preset1
        jobs.render_one(job, job["clips"][0], words)
        clip = job["clips"][0]
        assert clip["status"] == "done", f"Initial render failed: {clip.get('error')}"
        assert clip["version"] == 1
        out_mp4 = jdir / "clips" / clip["file"]
        assert out_mp4.is_file() and out_mp4.stat().st_size > 1000
        luma_v1 = _mean_luma(out_mp4)
        assert clip["look"]["cap"]["color"] == "00FF00"

        # Now edit preset1: change caption color and raise videoFilter exposure sharply
        templates.edit(p1["id"], {
            "look": {
                "layout": "crop",
                "cap": {"show": True, "anim": "pop", "font": "Poppins ExtraBold", "color": "FF3300", "hi": "FFF000", "size": 120},
                "hook": {"show": False},
                "videoFilter": {
                    "active": ["custom"],
                    "configs": {"custom": {"masterStrength": 100, "exposure": 1.35}},
                },
            },
        })

        # Trigger Re-render with the SAME preset1 ID + force=True
        jobs.request_render(jid, cid, {"template": p1["id"], "force": True})
        assert clip["status"] == "queued", "Same-preset Re-render must queue, never skip/no-op"
        assert clip["template"] == p1["id"]
        assert clip["look"]["cap"]["color"] == "FF3300", "request_render must reload latest preset1 caption color"
        assert abs(clip["look"]["videoFilter"]["configs"]["custom"]["exposure"] - 1.35) < 1e-6

        # Execute the queued re-render
        jobs.render_one(job, clip, words)
        assert clip["status"] == "done", f"Re-render failed: {clip.get('error')}"
        assert clip["version"] == 2, f"Expected version 2 after re-render, got {clip['version']}"
        assert clip.get("rendered_at"), "Expected rendered_at timestamp after re-render"
        luma_v2 = _mean_luma(out_mp4)
        assert luma_v2 > luma_v1 + 25.0, (
            f"Expected updated preset1 exposure (+1.35 vs -0.35) to visibly brighten rendered output: "
            f"v1={luma_v1:.1f}, v2={luma_v2:.1f}"
        )

        # Verify `Make again` with a different preset (preset2) still works identically
        jobs.request_render(jid, cid, {"template": p2["id"], "force": True})
        assert clip["status"] == "queued"
        assert clip["template"] == p2["id"]
        assert clip["look"]["cap"]["font"] == "Anton"
        assert clip["look"]["cap"]["color"] == "FF00FF"
        assert clip["look"]["layout"] == "blur"

        jobs._jobs.pop(jid, None)

    print(f"PASS: Task 2 (Re-render button UI + same-preset reload & FFmpeg pixel proof: luma {luma_v1:.1f} -> {luma_v2:.1f}, Make again intact)")


def test_task3_yours_copy_button_and_deep_clone_isolation():
    html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
    server_src = (ROOT / "studio" / "server.py").read_text(encoding="utf-8")

    # 1. Verify UI renders Copy button on BOTH default and non-default user presets under Yours
    m = re.search(r"function tplCard\(t\)\s*\{[\s\S]*?\n\}", html)
    assert m, "tplCard not found in web/index.html"
    tpl_card_src = m.group(0)
    assert 'data-act="tpledit"' in tpl_card_src
    assert 'data-act="tplclone"' in tpl_card_src, "User presets under Yours must render Copy button (tplclone)"
    assert 'data-act="tpldef"' in tpl_card_src
    assert 'data-act="tpldel"' in tpl_card_src
    # Copy must NOT be inside the `${def ? "" : ...}` branch (so both default AND non-default cards get Copy!)
    idx_clone = tpl_card_src.index('data-act="tplclone"')
    idx_def_branch = tpl_card_src.index('${def ? "" :')
    assert idx_clone < idx_def_branch, "Copy button must render on active Default user presets too, not only non-default ones"

    # Verify click handler calls POST /api/templates/{tid}/copy and updates Yours immediately
    assert 'if (a === "tplclone")' in html
    assert "/api/templates/${encodeURIComponent(d.id)}/copy" in html
    assert '@app.post("/api/templates/{tid}/copy")' in server_src
    assert "templates.copy_template" in server_src

    # 2. Verify backend deep-clone isolation & default preservation
    with ctx.as_user("u_task3"):
        rich_look = {
            "layout": "framed_split",
            "cap": {
                **light_sweep.default_cap(),
                "font": "Akira Expanded Super Bold",
                "lightSweep": {
                    **light_sweep.default_config(),
                    "l1Font": "C059 Bold",
                    "l2Font": "Poppins Black",
                    "l1Color": "E8141C",
                    "sweepColor": "FFCC00",
                },
            },
            "hook": {"show": True, "font": "Bebas Kai", "color": "FFE600", "bg": False, "outline": 8, "size": 110, "upper": True},
            "framedSplitConfig": {
                "aspectPreset": "4:5",
                "splitRatio": 42.5,
                "order": "cam_top",
                "barBgType": "solid",
                "barBgColor": "101218",
            },
            "videoFilter": {
                "active": ["custom", "deep_glow_2"],
                "configs": {
                    "custom": {"masterStrength": 85, "exposure": 0.4, "contrast": 14, "temperature": 10},
                    "deep_glow_2": {"masterStrength": 75, "radius": 180, "exposure": 1.15, "threshold": 55},
                },
            },
            "textOverlay": {
                **text_overlay.default_config(),
                "show": True,
                "text": "@PEAKCUT_PRO",
                "font": "Sharpen",
                "x": 50.0,
                "y": 91.5,
                "color": "FFF000",
            },
        }
        orig = templates.add({"name": "My Pro Preset", "look": rich_look})
        templates.set_default(orig["id"])
        assert templates.all_templates()["default"] == orig["id"]

        # First copy
        c1 = templates.copy_template(orig["id"])
        assert c1["id"] != orig["id"]
        assert c1["name"] == "My Pro Preset copy"
        assert c1["look"] == orig["look"], "Copied preset must preserve 100% of nested look settings"
        assert c1["look"]["cap"]["font"] == "Akira Expanded Super Bold"
        assert c1["look"]["cap"]["lightSweep"]["l1Font"] == "C059 Bold"
        assert c1["look"]["videoFilter"]["active"] == ["custom", "deep_glow_2"]
        assert c1["look"]["textOverlay"]["text"] == "@PEAKCUT_PRO"
        assert c1["look"]["layout"] == "framed_split"

        # Copy NEVER steals Default status from original
        all_t = templates.all_templates()
        assert all_t["default"] == orig["id"], "Copying default preset must never steal Default status"
        assert len(all_t["own"]) == 2

        # Second copy gets clean unique name `<Original> copy 2`
        c2 = templates.copy_template(orig["id"])
        assert c2["id"] not in (orig["id"], c1["id"])
        assert c2["name"] == "My Pro Preset copy 2"
        assert templates.all_templates()["default"] == orig["id"]

        # Mutate copy 1 heavily and verify original & copy 2 remain 100% isolated
        mutated_look = copy.deepcopy(c1["look"])
        mutated_look["cap"]["font"] = "Bangers"
        mutated_look["cap"]["lightSweep"]["l1Color"] = "00FFAA"
        mutated_look["videoFilter"]["configs"]["custom"]["exposure"] = -1.2
        mutated_look["textOverlay"]["text"] = "@EDITED_COPY"
        mutated_look["layout"] = "crop"
        templates.edit(c1["id"], {"name": "Renamed Copy", "look": mutated_look})

        orig_after = templates.get(orig["id"])
        c2_after = templates.get(c2["id"])
        assert orig_after["name"] == "My Pro Preset"
        assert orig_after["look"]["cap"]["font"] == "Akira Expanded Super Bold"
        assert orig_after["look"]["cap"]["lightSweep"]["l1Color"] == "E8141C"
        assert abs(orig_after["look"]["videoFilter"]["configs"]["custom"]["exposure"] - 0.4) < 1e-6
        assert orig_after["look"]["textOverlay"]["text"] == "@PEAKCUT_PRO"
        assert orig_after["look"]["layout"] == "framed_split"
        assert c2_after["look"] == orig_after["look"]

    print("PASS: Task 3 (Yours Copy button on default & non-default presets + deep-clone isolation + clean naming)")


def test_font_preservation_audit():
    actual = list(templates.FONTS.keys())
    assert len(actual) == 22, f"Expected 22 fonts, got {len(actual)}"
    assert actual == EXPECTED_FONTS, f"FONTS mismatch!\nExpected: {EXPECTED_FONTS}\nActual:   {actual}"
    for name, fname in templates.FONTS.items():
        fp = ROOT / "studio" / "fonts" / fname
        assert fp.is_file(), f"Missing font file for {name}: {fp}"
    print("PASS: Font preservation audit (exact 22/22 fonts intact)")


if __name__ == "__main__":
    test_task1_webgl_preview_white_screen_fix()
    test_task2_clip_detail_rerender_and_same_preset_reload()
    test_task3_yours_copy_button_and_deep_clone_isolation()
    test_font_preservation_audit()
    print("ALL UI AND WORKFLOW REGRESSION TESTS PASSED")
