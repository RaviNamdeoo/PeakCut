"""Focused regression test for Glow Wave (cinematic_glow) consistent font size across frames.

Verifies:
  1. Consecutive short & long chunks ("IN A STARTUP WHICH" vs "LOOKED INCREDIBLY SUCCESSFUL") render
     at the exact same user-configured cap.size (no auto-fit-to-width shrinking / size jumping) in
     multi-line (2, 3, auto) AND single-line (1) modes.
  2. Adjusting cap.size scales emitted \\fs proportionally 1:1 in ASS output.
  3. Long phrases wrap cleanly (multi-line) or split by measured width (single-line) within 1080px safe
     horizontal bounds with zero off-screen clipping.
  4. Emergency safety shrink triggers ONLY when a single indivisible word alone exceeds safe max_w,
     leaving normal neighboring chunks untouched at exact cap.size.
  5. Python <-> JS parity for cgSplitLines overflow wrapping and web/index.html JS syntax check.
"""
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from studio import cinematic_glow, render  # noqa: E402

PASS = 0
FAIL = 0


def check(name: str, cond: bool, detail: str = ""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [PASS] {name}")
    else:
        FAIL += 1
        print(f"  [FAIL] {name}" + (f" -- {detail}" if detail else ""))


def _extract_core_events(ass_text: str):
    """Return list of (start_s, end_s, fs, x, y, word_text) for Layer 3 (Core Text) Dialogue rows."""
    out = []
    for line in ass_text.splitlines():
        if not line.startswith("Dialogue: 3,"):
            continue
        parts = line.split(",", 9)
        if len(parts) < 10:
            continue
        body = parts[9]
        m_fs = re.search(r"\\fs(\d+)", body)
        m_pos = re.search(r"\\(?:pos|move)\(([0-9.-]+),([0-9.-]+)", body)
        m_txt = re.search(r"\}([^}]*)$", body)
        if not (m_fs and m_pos and m_txt):
            continue
        out.append((
            parts[1],
            parts[2],
            int(m_fs.group(1)),
            float(m_pos.group(1)),
            float(m_pos.group(2)),
            m_txt.group(1),
        ))
    return out


def _make_cap(size: int, line_count: str = "2", split_style: str = "pyramid", max_words: int = 4):
    cg = cinematic_glow.default_config()
    cg["lineCount"] = line_count
    cg["lineSplitStyle"] = split_style
    cg["maxWords"] = max_words
    cg["keywordScaleBoost"] = 100
    return {
        "anim": "cinematic_glow",
        "font": cinematic_glow.DEFAULT_FONT,
        "size": size,
        "per": max_words,
        "upper": True,
        "color": "FFFFFF",
        "cinematicGlow": cg,
    }


# Two consecutive chunks from the bug report: short 4-word chunk followed by long-character 3-word chunk
TWO_CHUNKS_WORDS = [
    {"w": "in", "s": 0.00, "e": 0.18},
    {"w": "a", "s": 0.20, "e": 0.34},
    {"w": "startup", "s": 0.36, "e": 0.72},
    {"w": "which", "s": 0.74, "e": 1.00},
    {"w": "looked", "s": 1.40, "e": 1.78},
    {"w": "incredibly", "s": 1.80, "e": 2.30},
    {"w": "successful", "s": 2.32, "e": 2.90},
]

font = render._Font.get(cinematic_glow.DEFAULT_FONT)

print("Glow Wave font-size consistency tests:")

# 1. Exact same \fs across short & long chunks for multi-line modes AND single-line mode
for lc, style in [("2", "pyramid"), ("2", "balanced"), ("auto", "pyramid"), ("1", "pyramid")]:
    for sz in (86, 100):
        cap = _make_cap(size=sz, line_count=lc, split_style=style, max_words=4)
        ass = render.build_ass(
            TWO_CHUNKS_WORDS, 0.0, 3.5, "", cap, [], 260, 960, show_hook=False,
        )
        rows = _extract_core_events(ass)
        fs_values = {r[2] for r in rows}
        words_rendered = [r[5] for r in rows]
        check(
            f"lineCount={lc} style={style} size={sz}: exact \\fs={sz} for BOTH short and long chunks",
            fs_values == {sz} and len(rows) == len(TWO_CHUNKS_WORDS),
            f"fs={fs_values} words={words_rendered}",
        )
        # Verify every word stays cleanly inside [0, 1080] safe bounds
        eff_fsp = float(cap["cinematicGlow"]["letterSpacing"])
        out_of_bounds = []
        for _ts, _te, fs_now, cx, _cy, txt in rows:
            w_px = font.width_spaced(txt, fs_now, eff_fsp)
            left = cx - w_px / 2.0
            right = cx + w_px / 2.0
            if left < 0.0 or right > float(render.W):
                out_of_bounds.append((txt, round(left, 1), round(right, 1)))
        check(
            f"lineCount={lc} style={style} size={sz}: zero horizontal clipping inside 1080px canvas",
            not out_of_bounds,
            f"clipped={out_of_bounds}",
        )

# 2. Single-line mode width-aware chunking splits "LOOKED INCREDIBLY SUCCESSFUL" into >1 time group instead of shrinking
cap_1l = _make_cap(size=96, line_count="1", split_style="pyramid", max_words=4)
ass_1l = render.build_ass(TWO_CHUNKS_WORDS, 0.0, 3.5, "", cap_1l, [], 260, 960, show_hook=False)
rows_1l = _extract_core_events(ass_1l)
by_group_1l = {}
for ts, te, fs_now, cx, cy, txt in rows_1l:
    by_group_1l.setdefault((ts, te), []).append((txt, fs_now, cx, cy))
long_chunk_groups = [
    [w[0] for w in grp]
    for grp in by_group_1l.values()
    if any(w[0] in ("LOOKED", "INCREDIBLY", "SUCCESSFUL") for w in grp)
]
check(
    "lineCount=1 at size=96 splits 'LOOKED INCREDIBLY SUCCESSFUL' into multiple width-safe single-line chunks at exact fs=96",
    len(long_chunk_groups) >= 2 and all(w[1] == 96 for grp in by_group_1l.values() for w in grp),
    f"long_chunk_groups={long_chunk_groups}",
)

# 3. Increasing cap.size scales rendered \fs strictly 1:1
emitted_sizes = []
for sz in (56, 86, 112):
    ass_s = render.build_ass(TWO_CHUNKS_WORDS, 0.0, 3.5, "", _make_cap(size=sz, line_count="2"), [], 260, 960, show_hook=False)
    fs_set = {r[2] for r in _extract_core_events(ass_s)}
    emitted_sizes.append(sorted(fs_set))
check(
    "Font size slider scales Glow Wave \\fs proportionally 1:1 (56 -> 86 -> 112)",
    emitted_sizes == [[56], [86], [112]],
    f"emitted={emitted_sizes}",
)

# 4. Emergency shrink triggers ONLY on a single indivisible word exceeding max_w, not on normal neighbors
emergency_words = [
    {"w": "in", "s": 0.00, "e": 0.20},
    {"w": "a", "s": 0.22, "e": 0.36},
    {"w": "startup", "s": 0.38, "e": 0.72},
    {"w": "which", "s": 0.74, "e": 1.00},
    {"w": "SUPERLONGINDIVISIBLEWORDEXCEEDINGCANVASWIDTH", "s": 1.50, "e": 2.40},
]
cap_em = _make_cap(size=90, line_count="2", max_words=4)
ass_em = render.build_ass(emergency_words, 0.0, 3.0, "", cap_em, [], 260, 960, show_hook=False)
rows_em = _extract_core_events(ass_em)
normal_fs = {r[2] for r in rows_em if r[5] != "SUPERLONGINDIVISIBLEWORDEXCEEDINGCANVASWIDTH"}
giant_rows = [r for r in rows_em if r[5] == "SUPERLONGINDIVISIBLEWORDEXCEEDINGCANVASWIDTH"]
giant_fs = giant_rows[0][2] if giant_rows else 0
giant_w = font.width_spaced(giant_rows[0][5], giant_fs, float(cap_em["cinematicGlow"]["letterSpacing"]) * (giant_fs / 90.0)) if giant_rows else 9999.0
check(
    "Emergency shrink applies ONLY to single indivisible mega-word (normal chunk stays exact fs=90)",
    normal_fs == {90} and 24 <= giant_fs < 90 and giant_w <= cinematic_glow.CAP_MAX_W_CG + 8.0,
    f"normal_fs={normal_fs} giant_fs={giant_fs} giant_w={giant_w:.1f}",
)

# 5. Python <-> JS parity for overflow wrapping and web/index.html syntax check
html = Path("web/index.html").read_text(encoding="utf-8")
scripts = re.findall(r"<script(?:\s[^>]*)?>(.*?)</script>", html, flags=re.S)
node_bin = shutil.which("node")
if node_bin and scripts:
    js_main = max(scripts, key=len)
    with tempfile.TemporaryDirectory() as td:
        js_file = Path(td) / "app_check.js"
        js_file.write_text(js_main, encoding="utf-8")
        r_chk = subprocess.run([node_bin, "--check", str(js_file)], capture_output=True, text=True)
        check("web/index.html passes node --check", r_chk.returncode == 0, r_chk.stderr.strip())

    m_blk = re.search(
        r"(const CG_DEFAULT_FONT = .*?function cgWordTimings\(wordStartsMs, durMs, cfg\) \{.*?\n\})",
        js_main,
        flags=re.S,
    )
    overflow_words = [{"w": "LOOKED"}, {"w": "INCREDIBLY"}, {"w": "SUCCESSFUL"}]
    fit2_ws = [320.0, 560.0, 580.0]       # [0,1] = 906 <= 940, [1,2] = 1166 > 940 -> smart 2-line split
    overflow_ws = [420.0, 560.0, 580.0]   # every 2-word pair > 940 -> wraps cleanly onto 3 lines
    py_fit2 = cinematic_glow.split_lines(overflow_words, fit2_ws, 26.0, 940.0, "2", "pyramid")
    py_over = cinematic_glow.split_lines(overflow_words, overflow_ws, 26.0, 940.0, "2", "pyramid")
    check(
        "Python split_lines picks non-overflowing 2-line cut when possible and wraps onto 3 lines when every pair > 940px",
        py_fit2 == [[0, 1], [2]] and py_over == [[0], [1], [2]],
        f"py_fit2={py_fit2} py_over={py_over}",
    )
    if m_blk:
        harness = m_blk.group(1) + f"""
const out = {{
  maxW: CG_MAX_W,
  fit2: cgSplitLines({json.dumps(overflow_words)}, {json.dumps(fit2_ws)}, 26, 940, "2", "pyramid"),
  over: cgSplitLines({json.dumps(overflow_words)}, {json.dumps(overflow_ws)}, 26, 940, "2", "pyramid"),
}};
console.log(JSON.stringify(out));
"""
        r_par = subprocess.run([node_bin, "-e", harness], capture_output=True, text=True)
        js_out = json.loads(r_par.stdout) if r_par.returncode == 0 else {}
        check(
            "Python <-> JS parity for CG_MAX_W (940) and cgSplitLines overflow wrapping",
            r_par.returncode == 0
            and js_out.get("maxW") == int(cinematic_glow.CAP_MAX_W_CG)
            and js_out.get("fit2") == py_fit2
            and js_out.get("over") == py_over,
            f"rc={r_par.returncode} js_out={js_out} py_fit2={py_fit2} py_over={py_over} err={r_par.stderr.strip()}",
        )

print(f"\nResult: {PASS} passed, {FAIL} failed")
sys.exit(0 if FAIL == 0 else 1)
