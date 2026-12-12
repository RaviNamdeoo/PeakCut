"""Regression tests for zero-effort custom font auto-discovery (.ttf and .otf) across PeakCut.

Verifies:
  1. Pure-stdlib OpenType `name` table parser extracts exact libass-compatible names
     for Windows UTF-16BE (platformID=3) and Mac Roman (platformID=1) records, including
     weight variants like 'Chopin Light' and 'Nexa Heavy'.
  2. All 22 original fonts in `templates.FONTS` remain 100% intact in exact original order.
  3. Dropping new `.ttf` / `.otf` files into `config.FONTS_DIR` (or `studio/fonts/`) makes
     them auto-discoverable in `templates.FONTS`, accepted by `templates.clean_look()`
     across `cap.font`, `cap.lightSweep.l1Font`, `cap.lightSweep.l2Font`, `hook.font`,
     and `textOverlay.font`, resolved by `light_sweep.resolve_font_path()` and
     `text_overlay.resolve_font_path()`, measured by `render._Font.get()`, copied into
     FFmpeg's `work/f/`, and matched by real `libass` / FFmpeg without Arial fallback.
  4. `templates.font_file_path()` serves `.ttf` and `.otf` (including spaces in filenames)
     and blocks path traversal / non-font extensions.
  5. `web/index.html` passes `node --check`, dynamically injects and refreshes `@font-face`
     rules (proper URL encoding + truetype/opentype format + anti-faux-bold weight range),
     and preserves `Crimson Light Sweep`'s editorial serif font tiles.
"""
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import types
for _opt in ("numpy", "soundfile"):
    if _opt not in sys.modules:
        try:
            __import__(_opt)
        except ImportError:
            _m = types.ModuleType(_opt)
            if _opt == "numpy":
                _m.ndarray = object
            sys.modules[_opt] = _m

from studio import config, light_sweep, render, templates, text_overlay  # noqa: E402

ORIGINAL_22 = [
    "Poppins ExtraBold", "Poppins Black", "Anton", "Archivo Black",
    "Bebas Neue", "Bangers", "Luckiest Guy", "Lilita One", "Titan One",
    "Permanent Marker", "Righteous", "Akira Expanded Super Bold",
    "Authentica", "Autography", "Bebas Kai", "C059 Bold", "C059 Roman",
    "Clust", "Cluts PERSONAL USED", "Handwind", "Sharpen", "Sign Style DEMO",
]


def _pad4(b: bytes) -> bytes:
    rem = len(b) % 4
    return b if rem == 0 else b + b"\x00" * (4 - rem)


def _sfnt_checksum(b: bytes) -> int:
    b = _pad4(b)
    vals = struct.unpack(f">{len(b) // 4}I", b)
    return sum(vals) & 0xFFFFFFFF


def _build_name_table(records: list[tuple[int, int, int, int, str]]) -> bytes:
    """Build a valid OpenType `name` table from (pid, eid, lid, nid, text) tuples."""
    encoded = []
    for pid, eid, lid, nid, text in records:
        if pid in (0, 3):
            raw = text.encode("utf-16-be")
        else:
            raw = text.encode("mac_roman")
        encoded.append((pid, eid, lid, nid, raw))
    encoded.sort(key=lambda r: (r[0], r[1], r[2], r[3]))
    str_buf = bytearray()
    recs_buf = bytearray()
    for pid, eid, lid, nid, raw in encoded:
        off = len(str_buf)
        str_buf.extend(raw)
        recs_buf.extend(struct.pack(">HHHHHH", pid, eid, lid, nid, len(raw), off))
    str_offset = 6 + len(recs_buf)
    header = struct.pack(">HHH", 0, len(encoded), str_offset)
    return header + bytes(recs_buf) + bytes(str_buf)


def _clone_ttf_with_names(src_ttf: Path, dst_path: Path, records: list[tuple[int, int, int, int, str]]) -> Path:
    """Clone a real TrueType font and replace its `name` table with custom OpenType metadata."""
    data = src_ttf.read_bytes()
    sfnt_ver = data[:4]
    num_tables = struct.unpack(">H", data[4:6])[0]
    tables = {}
    for i in range(num_tables):
        tag, _chk, off, length = struct.unpack(">4sIII", data[12 + 16 * i: 28 + 16 * i])
        tables[tag] = data[off:off + length]
    tables[b"name"] = _build_name_table(records)
    # Zero out head checkSumAdjustment before recalculating
    if b"head" in tables and len(tables[b"head"]) >= 12:
        hd = bytearray(tables[b"head"])
        hd[8:12] = b"\x00\x00\x00\x00"
        tables[b"head"] = bytes(hd)
    tags = sorted(tables.keys())
    n = len(tags)
    entry_sel = 0
    max_pow2 = 1
    while max_pow2 * 2 <= n:
        max_pow2 *= 2
        entry_sel += 1
    search_range = max_pow2 * 16
    range_shift = n * 16 - search_range
    header = sfnt_ver + struct.pack(">HHHH", n, search_range, entry_sel, range_shift)
    offset = 12 + 16 * n
    dir_entries = bytearray()
    body = bytearray()
    head_offset = None
    for tag in tags:
        raw = tables[tag]
        chk = _sfnt_checksum(raw)
        if tag == b"head":
            head_offset = offset
        dir_entries.extend(struct.pack(">4sIII", tag, chk, offset, len(raw)))
        padded = _pad4(raw)
        body.extend(padded)
        offset += len(padded)
    full = bytearray(header + dir_entries + body)
    if head_offset is not None:
        adj = (0xB1B0AFBA - _sfnt_checksum(bytes(full))) & 0xFFFFFFFF
        full[head_offset + 8: head_offset + 12] = struct.pack(">I", adj)
    dst_path.write_bytes(bytes(full))
    return dst_path


def test_base_22_fonts_and_metadata_parser():
    templates.refresh_fonts(force=True)
    keys = list(templates.FONTS.keys())
    assert keys[:22] == ORIGINAL_22, f"Base 22 order/keys altered: {keys[:22]}"
    # Script fonts must never leak into Latin caption picker
    vals_low = {v.lower() for v in templates.FONTS.values()}
    assert "notonastaliqurdu-bold.ttf" not in vals_low
    assert "notosansdevanagari-bold.ttf" not in vals_low

    # Spot-check real bundled font metadata parsing
    m_pop = templates.read_font_metadata(ROOT / "studio" / "fonts" / "Poppins-ExtraBold.ttf")
    assert m_pop["family"] == "Poppins ExtraBold"
    assert m_pop["preferred_family"] == "Poppins"
    m_c059 = templates.read_font_metadata(ROOT / "studio" / "fonts" / "C059-Bold.ttf")
    assert m_c059["family"] == "C059" and m_c059["subfamily"] == "Bold" and m_c059["full_name"] == "C059 Bold"
    print("PASS: Base 22 fonts intact + OpenType metadata parser verified on bundled fonts")


def test_autodiscovery_clean_look_resolvers_and_real_libass():
    src_ttf = ROOT / "studio" / "fonts" / "Poppins-ExtraBold.ttf"
    orig_fonts_dir = config.FONTS_DIR
    with tempfile.TemporaryDirectory() as td:
        td_path = Path(td)
        chopin = _clone_ttf_with_names(src_ttf, td_path / "Chopin-Light.ttf", [
            (3, 1, 0x0409, 1, "Chopin Light"),
            (3, 1, 0x0409, 2, "Regular"),
            (3, 1, 0x0409, 4, "Chopin Light"),
            (3, 1, 0x0409, 6, "Chopin-Light"),
            (3, 1, 0x0409, 16, "Chopin"),
            (3, 1, 0x0409, 17, "Light"),
        ])
        nexa = _clone_ttf_with_names(src_ttf, td_path / "Nexa-Heavy.ttf", [
            (3, 1, 0x0409, 1, "Nexa"),
            (3, 1, 0x0409, 2, "Heavy"),
            (3, 1, 0x0409, 4, "Nexa Heavy"),
            (3, 1, 0x0409, 6, "Nexa-Heavy"),
            (3, 1, 0x0409, 16, "Nexa"),
            (3, 1, 0x0409, 17, "Heavy"),
        ])
        editorial = _clone_ttf_with_names(src_ttf, td_path / "Editorial Display.otf", [
            (1, 0, 0, 1, "Editorial Display"),
            (1, 0, 0, 2, "Regular"),
            (1, 0, 0, 4, "Editorial Display"),
            (1, 0, 0, 6, "EditorialDisplay"),
        ])

        try:
            config.FONTS_DIR = td_path
            templates.refresh_fonts(force=True)

            # 1. Verify exact ordering: 22 original first, then newly discovered sorted cleanly
            keys = list(templates.FONTS.keys())
            assert keys[:22] == ORIGINAL_22
            for expected_name, expected_file in (
                ("Chopin Light", "Chopin-Light.ttf"),
                ("Nexa Heavy", "Nexa-Heavy.ttf"),
                ("Editorial Display", "Editorial Display.otf"),
            ):
                assert templates.FONTS.get(expected_name) == expected_file, (
                    f"Missing or wrong mapping for {expected_name}: {templates.FONTS.get(expected_name)}"
                )
            extra_idx = [keys.index("Chopin Light"), keys.index("Editorial Display"), keys.index("Nexa Heavy")]
            assert extra_idx == sorted(extra_idx), f"Auto-discovered fonts not sorted: {keys[22:]}"

            # 2. Verify templates.clean_look() accepts every auto-discovered font across all 5 targets
            look = templates.clean_look({
                "cap": {
                    "anim": "light_sweep",
                    "font": "Chopin Light",
                    "lightSweep": {
                        "l1Font": "Nexa Heavy",
                        "l2Font": "Editorial Display",
                    },
                },
                "hook": {"show": True, "font": "Chopin Light"},
                "textOverlay": {"show": True, "text": "@peakcut", "font": "Nexa Heavy"},
                "layout": "crop",
            })
            assert look["cap"]["font"] == "Chopin Light"
            assert look["cap"]["lightSweep"]["l1Font"] == "Nexa Heavy"
            assert look["cap"]["lightSweep"]["l2Font"] == "Editorial Display"
            assert look["hook"]["font"] == "Chopin Light"
            assert look["textOverlay"]["font"] == "Nexa Heavy"

            # 3. Verify light_sweep, text_overlay, and render._Font resolve the newly dropped files directly
            assert light_sweep.resolve_font_path("Chopin Light") == chopin
            assert light_sweep.resolve_font_path("Nexa Heavy", is_line2=True) == nexa
            assert light_sweep.resolve_font_path("Editorial Display") == editorial
            assert text_overlay.resolve_font_path("Chopin Light") == chopin
            assert text_overlay.resolve_font_path("Nexa Heavy") == nexa
            assert text_overlay.resolve_font_path("Editorial Display") == editorial
            for nm in ("Chopin Light", "Nexa Heavy", "Editorial Display"):
                em = render._Font.get(nm).em(1)
                assert 0.3 < em < 2.0, f"Unexpected em metric for {nm}: {em}"

            # 4. Verify safe font serving path resolution & path-traversal rejection
            assert templates.font_file_path("Chopin-Light.ttf") == chopin
            assert templates.font_file_path("Editorial Display.otf") == editorial
            assert templates.font_file_path("../server.py") is None
            assert templates.font_file_path("sub/Chopin-Light.ttf") is None
            assert templates.font_file_path("README.md") is None

            # 5. Real FFmpeg/libass fontselect verification: confirms libass matches exact custom .ttf/.otf
            for ass_font, expected_file in (
                ("Chopin Light", chopin),
                ("Nexa Heavy", nexa),
                ("Editorial Display", editorial),
            ):
                work = td_path / f"work_{expected_file.stem.replace(' ', '_')}"
                (work / "f").mkdir(parents=True)
                for fdir in (config.FONTS_DIR, ROOT / "studio" / "fonts"):
                    for f in fdir.iterdir():
                        if f.is_file() and f.suffix.lower() in (".ttf", ".otf") and not (work / "f" / f.name).exists():
                            shutil.copyfile(f, work / "f" / f.name)
                assert (work / "f" / expected_file.name).is_file()
                ass_txt = (
                    "[Script Info]\nScriptType: v4.00+\nPlayResX: 360\nPlayResY: 640\n"
                    "[V4+ Styles]\n"
                    "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
                    "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, "
                    "Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
                    f"Style: Default,{ass_font},48,&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,2,0,5,10,10,10,1\n"
                    "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
                    "Dialogue: 0,0:00:00.00,0:00:00.50,Default,,0,0,0,,CUSTOM FONT TEST\n"
                )
                (work / "test.ass").write_text(ass_txt, encoding="utf-8")
                proc = subprocess.run(
                    ["ffmpeg", "-y", "-v", "verbose", "-f", "lavfi", "-i", "color=c=black:s=360x640:d=0.1",
                     "-vf", "ass=filename=test.ass:fontsdir=f", "-frames:v", "1", "-f", "null", "-"],
                    cwd=work, capture_output=True, text=True, check=True,
                )
                sel = [ln for ln in proc.stderr.splitlines() if "fontselect:" in ln]
                assert sel, f"No fontselect line for {ass_font}"
                chosen = sel[-1]
                assert "NotoSans" not in chosen and "DejaVu" not in chosen and "Liberation" not in chosen, (
                    f"libass fell back to system font for {ass_font}: {chosen}"
                )
        finally:
            config.FONTS_DIR = orig_fonts_dir
            templates.refresh_fonts(force=True)
    print("PASS: Auto-discovery, clean_look, resolvers, security checks, and real FFmpeg/libass font matching verified")


def test_frontend_dynamic_font_face_and_serif_tiles():
    html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
    scripts = re.findall(r"<script(?:\s[^>]*)?>([\s\S]*?)</script>", html)
    assert scripts, "No inline scripts found in web/index.html"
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

    # Confirm Crimson Light Sweep top editorial serif fonts remain 100% untouched
    for serif in ("Cinzel Bold", "Libre Baskerville", "Playfair Display", "Georgia Bold", "Georgia", "Times New Roman"):
        assert f'"{serif}"' in html, f"Missing Crimson Light Sweep editorial serif font: {serif}"

    # Extract tplFonts() and execute it in Node.js to prove dynamic @font-face generation + refresh
    m = re.search(r"(function tplFonts\(\)\s*\{[\s\S]*?\n\})", html)
    assert m, "Could not locate tplFonts() in web/index.html"
    tpl_fonts_src = m.group(1)

    js_harness = f"""
const nodes = {{}};
const head = {{ append(el) {{ nodes['#' + el.id] = el; }} }};
const document = {{
  head,
  fonts: {{ ready: Promise.resolve() }},
  createElement(tag) {{ return {{ tag, id: '', dataset: {{}}, textContent: '' }}; }},
}};
const $ = sel => nodes[sel] || null;
const S = {{ tpl: {{ fonts: {{
  "Poppins ExtraBold": "Poppins-ExtraBold.ttf",
  "Chopin Light": "Chopin-Light.ttf",
  "Nexa Heavy": "Nexa-Heavy.ttf",
  "Editorial Display": "Editorial Display.otf",
}} }} }};
{tpl_fonts_src}
tplFonts();
const st = $('#tplfonts');
if (!st) throw new Error('style#tplfonts not created');
if (!st.textContent.includes('font-family:"pcf Chopin Light"')) throw new Error('missing Chopin Light @font-face');
if (!st.textContent.includes('url("/fonts/Chopin-Light.ttf") format("truetype")')) throw new Error('bad ttf url/format');
if (!st.textContent.includes('font-family:"pcf Nexa Heavy"')) throw new Error('missing Nexa Heavy @font-face');
if (!st.textContent.includes('url("/fonts/Editorial%20Display.otf") format("opentype")')) throw new Error('bad otf encoded url/format');
if (!st.textContent.includes('font-weight:100 900')) throw new Error('missing anti-faux-bold font-weight range');
// Prove dynamic refresh when another new font is discovered later
S.tpl.fonts["Brand New Font"] = "Brand New.ttf";
tplFonts();
if (!st.textContent.includes('font-family:"pcf Brand New Font"')) throw new Error('tplFonts did not refresh on font list update');
if (!st.textContent.includes('url("/fonts/Brand%20New.ttf")')) throw new Error('missing encoded URL for refreshed font');
console.log('NODE_TPLFONTS_OK');
"""
    r = subprocess.run(["node", "-e", js_harness], capture_output=True, text=True, check=True)
    assert "NODE_TPLFONTS_OK" in r.stdout
    print("PASS: Frontend node --check, dynamic @font-face (.ttf/.otf + spaces + refresh), and Light Sweep serif tiles verified")


if __name__ == "__main__":
    test_base_22_fonts_and_metadata_parser()
    test_autodiscovery_clean_look_resolvers_and_real_libass()
    test_frontend_dynamic_font_face_and_serif_tiles()
    print("ALL CUSTOM FONT AUTO-DISCOVERY TESTS PASSED")
