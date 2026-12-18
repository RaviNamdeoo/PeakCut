"""Cinematic Glow (AE Deep Glow + Word-Wave) schema, sanitization, line splitting, and keyword selection.

Pure stdlib module with zero external dependencies so template validation, ASS subtitle rendering, and the
JavaScript twin in web/index.html compute identical multi-line splits, keyword selections, and timing curves
for 100% preview-to-export parity.
"""
import math
import re

DEFAULT_FONT = "Poppins ExtraBold"  # studio/fonts/Poppins-ExtraBold.ttf (bundled geometric bold sans-serif)
REF_W = 1080
REF_H = 1920
CAP_MAX_W_CG = 940.0

VALID_EXIT_STYLES = ("ghost_wave", "simultaneous", "reverse_wave", "center_out", "hard_cut")
VALID_EASINGS = ("ease_in_out", "ease_out", "linear")
VALID_KEYWORD_MODES = ("auto", "custom", "auto_custom")
VALID_KEYWORD_DENSITIES = ("low", "medium", "high")
VALID_KEYWORD_GLOW_MODES = ("main", "custom")
VALID_LINE_COUNTS = ("1", "2", "3", "auto")
VALID_SPLIT_STYLES = ("pyramid", "balanced", "pause", "width")
VALID_ITALIC_MODES = ("upright", "italic", "auto")

# Filler / stop words skipped by smart Auto Keyword detection (English + Hinglish/Romanized Hindi; mirrored identically in web/index.html)
STOP_WORDS = frozenset({
    "a", "an", "the", "is", "are", "was", "were", "be", "been", "being", "am",
    "to", "of", "in", "on", "at", "by", "for", "with", "about", "as", "into",
    "from", "up", "down", "out", "over", "under", "we", "you", "i", "it", "he",
    "she", "they", "me", "him", "her", "us", "them", "my", "your", "his", "our",
    "their", "its", "this", "that", "these", "those", "ok", "okay", "guys", "guy",
    "bro", "man", "like", "so", "and", "but", "or", "nor", "if", "then", "than",
    "just", "very", "really", "actually", "literally", "basically", "well", "yeah",
    "yes", "no", "not", "dont", "don't", "cant", "can't", "wont", "won't", "do",
    "does", "did", "have", "has", "had", "will", "would", "could", "should", "can",
    "may", "might", "gonna", "wanna", "gotta", "there", "here", "where", "when",
    "what", "who", "how", "why", "which", "all", "some", "any", "more", "most",
    "much", "many", "too", "also", "now", "still", "even", "only", "back", "get",
    "got", "go", "going", "went", "make", "made", "take", "took", "come", "came",
    "say", "said", "know", "think", "see", "look", "want", "one", "two", "im",
    "i'm", "ive", "i've", "youre", "you're", "its", "it's", "thats", "that's",
    "we're", "they're", "he's", "she's", "wasn't", "didn't", "isn't", "aren't",
    # Hinglish / Romanized Hindi common fillers
    "hai", "hain", "ho", "tha", "thi", "ye", "yeh", "woh", "wo", "ki", "ka",
    "ke", "ko", "se", "me", "mein", "par", "pe", "toh", "na", "ab", "aur",
    "bhi", "yaar", "bhai", "le", "kya", "hum", "tum", "aap", "jo", "jab",
    "tab", "agar", "phir", "fir", "bas", "ek",
})

_CG_ANIM_ALIASES = frozenset({
    "cinematic_glow", "cinematic-glow", "cinematicglow", "cinematic glow",
    "glow_wave", "glow-wave", "glowwave", "glow wave",
})


def normalize_anim(anim, cap=None) -> str:
    """Normalize any Glow Wave / Cinematic Glow alias to canonical 'cinematic_glow'."""
    s = str(anim or "").strip()
    low = s.lower()
    if low in _CG_ANIM_ALIASES:
        return "cinematic_glow"
    if not s and isinstance(cap, dict):
        if isinstance(cap.get("cinematicGlow"), dict) or isinstance(cap.get("cinematic_glow"), dict):
            return "cinematic_glow"
    return s

# High-impact punch / action words prioritized by smart Auto Keyword detection (mirrored in web/index.html)
PUNCH_WORDS = frozenset({
    "never", "always", "everything", "nothing", "impossible", "insane", "crazy",
    "secret", "truth", "power", "future", "world", "history", "legend", "moment",
    "dream", "million", "billion", "thousand", "zero", "first", "final", "last",
    "forever", "destroyed", "built", "changed", "saved", "won", "win", "winning",
    "lost", "broke", "broken", "unstoppable", "electric", "cinematic", "silence",
    "lights", "light", "fire", "storm", "gold", "champion", "clutch", "record",
    "shocked", "believe", "stop", "watch", "remember", "freedom", "legacy",
    "empire", "money", "fear", "focus", "discipline", "victory", "miracle",
    "perfect", "real", "alive", "alone", "changed", "happened", "matters",
})

CLAUSE_WORDS = frozenset({
    "and", "but", "or", "so", "because", "that", "when", "while", "if", "then",
    "until", "before", "after", "where", "which", "who", "yet", "though",
})


def default_config() -> dict:
    """Return a fresh copy of the exact AE Deep Glow + Word-Wave defaults (calibrated to 1080x1920)."""
    return {
        # A. Glow Settings
        "glowColor": "FFFFFF",
        "glowIntensity": 100,
        "glowOpacity": 100,
        "innerGlowIntensity": 72,
        "innerGlowRadius": 6.0,
        "outerBloomIntensity": 38,
        "outerBloomRadius": 30.0,
        "glowThreshold": 60,
        # B. Shadow Settings
        "shadowColor": "000000",
        "shadowOpacity": 52,
        "shadowBlur": 18.0,
        "shadowDistance": 0.0,
        "shadowAngle": 90,
        # C. Smooth Transition & Word-Wave Timing
        "appearMs": 160,
        "disappearMs": 420,
        "exitStyle": "ghost_wave",
        "waveOverlap": 55,
        "easing": "ease_in_out",
        "microBlur": 2.5,
        "verticalDrift": 0,
        "breathingScale": True,
        "breathingStrength": 2.0,
        # D. Keyword Highlighting
        "keywordHighlight": False,
        "keywordMode": "auto",
        "keywordDensity": "medium",
        "customKeywords": "",
        "keywordColor": "22C55E",
        "keywordMatchGlow": True,
        "keywordGlowMode": "main",
        "keywordGlowColor": "22C55E",
        "keywordGlowBoost": 100,
        "keywordScaleBoost": 100,
        # E. Line Count, Line Splitting & Typography
        "lineCount": "2",
        "lineSplitStyle": "pyramid",
        "lineHeight": 1.3,
        "maxWords": 6,
        "coreOpacity": 100,
        "letterSpacing": 6.0,
        "italicMode": "upright",
        "outline": 0.0,
        "outlineColor": "000000",
    }


def default_cap() -> dict:
    """Full caption look dict for the Cinematic Glow preset."""
    return {
        "show": True,
        "anim": "cinematic_glow",
        "font": DEFAULT_FONT,
        "color": "FFFFFF",
        "hi": "FFFFFF",
        "key": "22C55E",
        "outline": 0,
        "shadow": False,
        "size": 62,
        "per": 6,
        "upper": True,
        "pop": 100,
        "x": 50.0,
        "y": 50.0,
        "bg": False,
        "bgc": "000000",
        "hue_shift": False,
        "two_tone": False,
        "glow": 65,
        "italic": False,
        "wipe": False,
        "cinematicGlow": default_config(),
    }


def _hex(v, d: str) -> str:
    s = str(v or "").strip().lstrip("#").upper()
    return s if re.fullmatch(r"[0-9A-F]{6}", s) else d


def _int(v, lo: int, hi: int, d: int) -> int:
    try:
        x = float(v)
        if not math.isfinite(x):
            return d
        return max(lo, min(hi, int(round(x))))
    except (TypeError, ValueError):
        return d


def _flt(v, lo: float, hi: float, d: float, digits: int = 2) -> float:
    try:
        x = float(v)
        if not math.isfinite(x):
            return d
        return round(max(lo, min(hi, x)), digits)
    except (TypeError, ValueError):
        return d


def _enum(v, valid: tuple, d: str) -> str:
    s = str(v or "").strip()
    return s if s in valid else d


def _clean_keywords_str(v) -> str:
    s = re.sub(r"[\x00-\x1f\x7f{}\\]+", " ", str(v or ""))
    return re.sub(r"\s{2,}", " ", s).strip()[:500]


def _pick(raw: dict, camel: str, snake: str, default=None):
    """Read camelCase key first, falling back to snake_case alias for resilience."""
    if camel in raw and raw[camel] is not None:
        return raw[camel]
    if snake in raw and raw[snake] is not None:
        return raw[snake]
    return default


def clean_config(raw) -> dict:
    """Validate and clamp a cinematicGlow config dict, accepting camelCase or snake_case keys."""
    base = default_config()
    if not isinstance(raw, dict):
        return base
    return {
        # A. Glow Settings
        "glowColor": _hex(_pick(raw, "glowColor", "glow_color"), base["glowColor"]),
        "glowIntensity": _int(_pick(raw, "glowIntensity", "glow_intensity"), 0, 200, base["glowIntensity"]),
        "glowOpacity": _int(_pick(raw, "glowOpacity", "glow_opacity"), 0, 100, base["glowOpacity"]),
        "innerGlowIntensity": _int(_pick(raw, "innerGlowIntensity", "inner_glow_intensity"), 0, 100, base["innerGlowIntensity"]),
        "innerGlowRadius": _flt(_pick(raw, "innerGlowRadius", "inner_glow_radius"), 0.0, 25.0, base["innerGlowRadius"], 1),
        "outerBloomIntensity": _int(_pick(raw, "outerBloomIntensity", "outer_bloom_intensity"), 0, 100, base["outerBloomIntensity"]),
        "outerBloomRadius": _flt(_pick(raw, "outerBloomRadius", "outer_bloom_radius"), 0.0, 65.0, base["outerBloomRadius"], 1),
        "glowThreshold": _int(_pick(raw, "glowThreshold", "glow_threshold"), 0, 85, base["glowThreshold"]),
        # B. Shadow Settings
        "shadowColor": _hex(_pick(raw, "shadowColor", "shadow_color"), base["shadowColor"]),
        "shadowOpacity": _int(_pick(raw, "shadowOpacity", "shadow_opacity"), 0, 100, base["shadowOpacity"]),
        "shadowBlur": _flt(_pick(raw, "shadowBlur", "shadow_blur"), 0.0, 45.0, base["shadowBlur"], 1),
        "shadowDistance": _flt(_pick(raw, "shadowDistance", "shadow_distance"), 0.0, 30.0, base["shadowDistance"], 1),
        "shadowAngle": _int(_pick(raw, "shadowAngle", "shadow_angle"), 0, 360, base["shadowAngle"]),
        # C. Smooth Transition & Word-Wave Timing
        "appearMs": _int(_pick(raw, "appearMs", "appear_ms"), 40, 600, base["appearMs"]),
        "disappearMs": _int(_pick(raw, "disappearMs", "disappear_ms"), 80, 1000, base["disappearMs"]),
        "exitStyle": _enum(_pick(raw, "exitStyle", "exit_style"), VALID_EXIT_STYLES, base["exitStyle"]),
        "waveOverlap": _int(_pick(raw, "waveOverlap", "wave_overlap"), 0, 100, base["waveOverlap"]),
        "easing": _enum(raw.get("easing"), VALID_EASINGS, base["easing"]),
        "microBlur": _flt(_pick(raw, "microBlur", "micro_blur"), 0.0, 10.0, base["microBlur"], 1),
        "verticalDrift": _int(_pick(raw, "verticalDrift", "vertical_drift"), -20, 20, base["verticalDrift"]),
        "breathingScale": bool(_pick(raw, "breathingScale", "breathing_scale", base["breathingScale"])),
        "breathingStrength": _flt(_pick(raw, "breathingStrength", "breathing_strength"), 0.0, 6.0, base["breathingStrength"], 1),
        # D. Keyword Highlighting
        "keywordHighlight": bool(_pick(raw, "keywordHighlight", "keyword_highlight", base["keywordHighlight"])),
        "keywordMode": _enum(_pick(raw, "keywordMode", "keyword_mode"), VALID_KEYWORD_MODES, base["keywordMode"]),
        "keywordDensity": _enum(_pick(raw, "keywordDensity", "keyword_density"), VALID_KEYWORD_DENSITIES, base["keywordDensity"]),
        "customKeywords": _clean_keywords_str(_pick(raw, "customKeywords", "custom_keywords", base["customKeywords"])),
        "keywordColor": _hex(_pick(raw, "keywordColor", "keyword_color"), base["keywordColor"]),
        "keywordMatchGlow": bool(_pick(raw, "keywordMatchGlow", "keyword_match_glow", base["keywordMatchGlow"])),
        "keywordGlowMode": _enum(_pick(raw, "keywordGlowMode", "keyword_glow_mode"), VALID_KEYWORD_GLOW_MODES, base["keywordGlowMode"]),
        "keywordGlowColor": _hex(_pick(raw, "keywordGlowColor", "keyword_glow_color"), base["keywordGlowColor"]),
        "keywordGlowBoost": _int(_pick(raw, "keywordGlowBoost", "keyword_glow_boost"), 0, 150, base["keywordGlowBoost"]),
        "keywordScaleBoost": _int(_pick(raw, "keywordScaleBoost", "keyword_scale_boost"), 100, 115, base["keywordScaleBoost"]),
        # E. Line Count, Line Splitting & Typography
        "lineCount": _enum(str(_pick(raw, "lineCount", "line_count", base["lineCount"])), VALID_LINE_COUNTS, base["lineCount"]),
        "lineSplitStyle": _enum(_pick(raw, "lineSplitStyle", "line_split_style"), VALID_SPLIT_STYLES, base["lineSplitStyle"]),
        "lineHeight": _flt(_pick(raw, "lineHeight", "line_height"), 1.0, 1.8, base["lineHeight"], 2),
        "maxWords": _int(_pick(raw, "maxWords", "max_words"), 2, 10, base["maxWords"]),
        "coreOpacity": _int(_pick(raw, "coreOpacity", "core_opacity"), 50, 100, base["coreOpacity"]),
        "letterSpacing": _flt(_pick(raw, "letterSpacing", "letter_spacing"), 0.0, 24.0, base["letterSpacing"], 1),
        "italicMode": _enum(_pick(raw, "italicMode", "italic_mode"), VALID_ITALIC_MODES, base["italicMode"]),
        "outline": _flt(raw.get("outline"), 0.0, 6.0, base["outline"], 1),
        "outlineColor": _hex(_pick(raw, "outlineColor", "outline_color"), base["outlineColor"]),
    }


def norm_token(word: str) -> str:
    """Lowercase alphanumeric/apostrophe token for deterministic keyword & stop-word matching."""
    return re.sub(r"^[^a-z0-9']+|[^a-z0-9']+$", "", str(word or "").lower())


def parse_custom_keywords(raw_text: str) -> list:
    """Split comma/newline/semicolon-separated custom keywords into lists of normalized tokens."""
    out = []
    for part in re.split(r"[,;\n]+", str(raw_text or "")):
        toks = [norm_token(t) for t in part.strip().split() if norm_token(t)]
        if toks:
            out.append(toks)
    return out


def select_keywords(words: list, cfg: dict, strong_set=None) -> set:
    """Return the set of 0-based word indices in `words` that should be highlighted as keywords.

    Mirrored identically in web/index.html (`cgSelectKeywords`) for 100% preview/export parity.
    `words`: list of dicts `{"w": str, "s": float, "e": float}` (or strings).
    """
    if not cfg.get("keywordHighlight") or not words:
        return set()
    strong_set = set(strong_set or ())
    mode = cfg.get("keywordMode", "auto")
    density = cfg.get("keywordDensity", "medium")
    n = len(words)
    raw_texts = [w["w"] if isinstance(w, dict) else str(w) for w in words]
    norm_words = [norm_token(t) for t in raw_texts]

    selected = set()

    # 1. Custom keyword / multi-word phrase matching
    if mode in ("custom", "auto_custom"):
        phrases = parse_custom_keywords(cfg.get("customKeywords", ""))
        for ptoks in phrases:
            plen = len(ptoks)
            if plen == 0 or plen > n:
                continue
            for i in range(n - plen + 1):
                if norm_words[i:i + plen] == ptoks:
                    for k in range(i, i + plen):
                        selected.add(k)

    # 2. Smart Auto Keyword detection
    if mode in ("auto", "auto_custom"):
        durs = []
        for w in words:
            if isinstance(w, dict) and "s" in w and "e" in w:
                durs.append(max(0.05, float(w["e"]) - float(w["s"])))
            else:
                durs.append(0.3)
        avg_dur = sum(durs) / max(1, len(durs))

        scores = []
        for i, (raw_t, tok) in enumerate(zip(raw_texts, norm_words)):
            sc = 0.0
            if not tok or tok in STOP_WORDS:
                scores.append(0.0)
                continue
            key_clean = re.sub(r"[^a-z0-9']", "", tok)
            if key_clean in strong_set or tok in strong_set:
                sc += 120.0
            if re.search(r"[\d$%]", raw_t):
                sc += 65.0
            if raw_t.rstrip().endswith(("!", "?")):
                sc += 45.0
            if tok in PUNCH_WORDS:
                sc += 42.0
            elif len(tok) >= 7:
                sc += 34.0
            elif len(tok) >= 5:
                sc += 22.0
            elif len(tok) >= 4:
                sc += 12.0
            else:
                sc += 6.0
            # Climax / second-half preference
            if n >= 3 and i >= n // 2:
                sc += 12.0
            # Vocal emphasis (longer spoken duration than average)
            if avg_dur > 0 and durs[i] >= avg_dur * 1.25:
                sc += 15.0
            scores.append(sc)

        ranked = sorted((i for i in range(n) if scores[i] > 0), key=lambda i: (-scores[i], -i))
        if ranked:
            if density == "low":
                selected.add(ranked[0])
            elif density == "medium":
                best = ranked[0]
                selected.add(best)
                if n >= 4:
                    # Prefer a cohesive 2-word key phrase if an adjacent word is also strong
                    adj = [j for j in (best + 1, best - 1) if 0 <= j < n and scores[j] >= 22.0]
                    if adj:
                        adj.sort(key=lambda j: -scores[j])
                        selected.add(adj[0])
                    elif len(ranked) >= 2 and scores[ranked[1]] >= 28.0:
                        selected.add(ranked[1])
            else:  # "high"
                target = max(2, min(4, int(math.floor(n * 0.45 + 0.5))))
                picked = []
                for idx in ranked:
                    if len(picked) >= target:
                        break
                    picked.append(idx)
                    # Pull in strong adjacent partner for phrase emphasis
                    if len(picked) < target:
                        for nb in (idx + 1, idx - 1):
                            if 0 <= nb < n and nb not in picked and scores[nb] >= 20.0:
                                picked.append(nb)
                                break
                selected.update(picked[:target])
        elif not selected and n >= 2:
            # Guaranteed fallback: if every word was filtered out as a filler, highlight the longest (or final) word
            fallback_idx = max(range(n), key=lambda i: (len(norm_words[i] or raw_texts[i].strip()), i))
            selected.add(fallback_idx)

    return selected


def should_auto_italic(words: list, strong_set=None) -> bool:
    """True when Auto Emphasis Italic detects an exclamation or strongly emphasized phrase."""
    strong_set = set(strong_set or ())
    for w in words:
        t = w["w"] if isinstance(w, dict) else str(w)
        if "!" in t or "?" in t:
            return True
        if norm_token(t) in strong_set:
            return True
    return False


def _line_width(widths: list, space_w: float, start: int, end: int) -> float:
    count = end - start
    if count <= 0:
        return 0.0
    return sum(widths[start:end]) + space_w * (count - 1)


def _width_wrap(widths: list, space_w: float, max_w: float) -> list:
    """Greedy left-to-right width wrap strictly when exceeding max_w."""
    n = len(widths)
    if n == 0:
        return []
    lines = []
    cur = [0]
    cur_w = widths[0]
    for i in range(1, n):
        nxt_w = cur_w + space_w + widths[i]
        if nxt_w > max_w and cur:
            lines.append(cur)
            cur = [i]
            cur_w = widths[i]
        else:
            cur.append(i)
            cur_w = nxt_w
    if cur:
        lines.append(cur)
    return lines


def _wrap_overflow_lines(lines: list, widths: list, space_w: float, max_w: float) -> list:
    """Wrap any multi-word line that still exceeds max_w so font size stays locked to user cap.size."""
    out = []
    for ln in lines:
        if len(ln) <= 1:
            out.append(ln)
            continue
        ln_w = sum(widths[i] for i in ln) + space_w * (len(ln) - 1)
        if ln_w <= max_w:
            out.append(ln)
            continue
        cur = [ln[0]]
        cur_w = widths[ln[0]]
        for idx in ln[1:]:
            nxt_w = cur_w + space_w + widths[idx]
            if nxt_w > max_w and cur:
                out.append(cur)
                cur = [idx]
                cur_w = widths[idx]
            else:
                cur.append(idx)
                cur_w = nxt_w
        if cur:
            out.append(cur)
    return out


def _break_scores(words: list) -> list:
    """Boundary break affinity score for each cut c in 1..n-1 (higher = better natural pause/clause break)."""
    n = len(words)
    scores = [0.0] * n
    for c in range(1, n):
        prev_w = words[c - 1]
        cur_w = words[c]
        s = 0.0
        if isinstance(prev_w, dict) and isinstance(cur_w, dict) and "e" in prev_w and "s" in cur_w:
            gap = max(0.0, float(cur_w["s"]) - float(prev_w["e"]))
            s += min(gap, 1.0) * 600.0
        ptxt = (prev_w["w"] if isinstance(prev_w, dict) else str(prev_w)).strip()
        ctxt = norm_token(cur_w["w"] if isinstance(cur_w, dict) else str(cur_w))
        if ptxt.endswith((".", "?", "!")):
            s += 340.0
        elif ptxt.endswith((",", ";", ":", "—", "-")):
            s += 260.0
        if ctxt in CLAUSE_WORDS:
            s += 140.0
        scores[c] = s
    return scores


def split_lines(words: list, widths: list, space_w: float, max_w: float, line_count: str = "2",
                split_style: str = "pyramid") -> list:
    """Deterministically partition word indices `0..n-1` into lines.

    Mirrored identically in web/index.html (`cgSplitLines`) for 100% preview/export parity.
    Returns a list of lists of word indices, e.g. `[[0, 1], [2, 3, 4, 5]]`.
    """
    n = len(widths)
    if n == 0:
        return []
    if n == 1:
        return [[0]]

    total_w = _line_width(widths, space_w, 0, n)

    # 1 Line mode: strictly keep the entire phrase on 1 horizontal line
    if line_count == "1":
        return [list(range(n))]

    # Width Wrap Only mode: wrap strictly when exceeding max_w
    if split_style == "width":
        return _width_wrap(widths, space_w, max_w)

    # Determine exact active target line count k
    if line_count == "2":
        if n >= 3:
            k = 2
        elif total_w > max_w:
            k = 2
        else:
            return [list(range(n))]
    elif line_count == "3":
        if n >= 5:
            k = 3
        elif n >= 3:
            k = 2
        elif total_w > max_w:
            k = 2
        else:
            return [list(range(n))]
    else:  # "auto"
        if total_w <= max_w and n <= 3:
            return [list(range(n))]
        if (n >= 7 or total_w > max_w * 1.85) and n >= 5:
            k = 3
        elif n >= 4 or total_w > max_w:
            k = 2
        else:
            return [list(range(n))]

    b_scores = _break_scores(words)

    def _punct_bonus(cut_idx: int) -> float:
        prev_w = words[cut_idx - 1]
        ptxt = (prev_w["w"] if isinstance(prev_w, dict) else str(prev_w)).strip()
        if ptxt.endswith((".", "?", "!", ",", ";", ":", "—")):
            return 80.0
        return 0.0

    if k == 2:
        best_cost = None
        best_cut = 1
        for c in range(1, n):
            w1 = _line_width(widths, space_w, 0, c)
            w2 = _line_width(widths, space_w, c, n)
            over = (max(0.0, w1 - max_w) + max(0.0, w2 - max_w)) * 50.0
            if split_style == "pyramid":
                tot = max(1.0, w1 + w2)
                w_ratio = w1 / tot
                c_ratio = c / float(n)
                inv = 500.0 if w1 > w2 * 1.02 else 0.0
                cost = over + abs(w_ratio - 0.38) * 1000.0 + abs(c_ratio - 0.38) * 350.0 + inv - _punct_bonus(c)
            elif split_style == "pause":
                bal = max(w1, w2) + abs(w1 - w2) * 0.35
                cost = over + bal - b_scores[c]
            else:  # "balanced"
                cost = over + max(w1, w2) + abs(w1 - w2) * 0.35
            if best_cost is None or cost < best_cost:
                best_cost, best_cut = cost, c
        return _wrap_overflow_lines([list(range(0, best_cut)), list(range(best_cut, n))], widths, space_w, max_w)

    # k == 3
    best_cost = None
    best_pair = (1, 2)
    for c1 in range(1, n - 1):
        w1 = _line_width(widths, space_w, 0, c1)
        for c2 in range(c1 + 1, n):
            w2 = _line_width(widths, space_w, c1, c2)
            w3 = _line_width(widths, space_w, c2, n)
            over = (max(0.0, w1 - max_w) + max(0.0, w2 - max_w) + max(0.0, w3 - max_w)) * 50.0
            if split_style == "pyramid":
                tot = max(1.0, w1 + w2 + w3)
                r1, r2, r3 = w1 / tot, w2 / tot, w3 / tot
                cr1, cr2, cr3 = c1 / float(n), (c2 - c1) / float(n), (n - c2) / float(n)
                inv = (350.0 if w1 > w2 * 1.05 else 0.0) + (350.0 if w2 > w3 * 1.05 else 0.0)
                cost = (over + (abs(r1 - 0.24) + abs(r2 - 0.33) + abs(r3 - 0.43)) * 900.0
                        + (abs(cr1 - 0.24) + abs(cr2 - 0.33) + abs(cr3 - 0.43)) * 300.0
                        + inv - _punct_bonus(c1) - _punct_bonus(c2))
            elif split_style == "pause":
                mx, mn = max(w1, w2, w3), min(w1, w2, w3)
                cost = over + mx + (mx - mn) * 0.35 - b_scores[c1] - b_scores[c2]
            else:  # "balanced"
                mx, mn = max(w1, w2, w3), min(w1, w2, w3)
                cost = over + mx + (mx - mn) * 0.35
            if best_cost is None or cost < best_cost:
                best_cost, best_pair = cost, (c1, c2)
    c1, c2 = best_pair
    return _wrap_overflow_lines([list(range(0, c1)), list(range(c1, c2)), list(range(c2, n))], widths, space_w, max_w)


def shadow_offset(distance: float, angle_deg: float) -> tuple:
    """Compute (dx, dy) shadow offset in pixels from distance and angle (0 deg = right, 90 deg = down)."""
    d = max(0.0, float(distance or 0.0))
    if d <= 0.001:
        return (0.0, 0.0)
    rad = math.radians(float(angle_deg or 0.0))
    return (round(d * math.cos(rad), 2), round(d * math.sin(rad), 2))


def word_timings(word_starts_ms: list, dur_ms: int, cfg: dict) -> list:
    """Compute clamped, non-negative appear, hold, disappear, and thresholded glow intervals for every word.

    Returns a list of dicts (one per word in reading order):
      {a0, a1, ga0, ga1, d0, d1, gd0, gd1, has_exit}
    Guarantees: 0 <= a0 < a1 <= d0 <= d1 <= dur_ms, and ga0 < ga1, gd0 < gd1 whenever active.
    """
    n = len(word_starts_ms)
    dur_ms = max(100, int(dur_ms))
    if n == 0:
        return []

    appear_cfg = int(cfg.get("appearMs", 160))
    disappear_cfg = int(cfg.get("disappearMs", 420))
    exit_style = cfg.get("exitStyle", "ghost_wave")
    overlap = max(0.0, min(1.0, float(cfg.get("waveOverlap", 55)) / 100.0))
    thresh = max(0.0, min(0.85, float(cfg.get("glowThreshold", 60)) / 100.0))
    # Extinguish fraction: 1.0 at thresh=0, ~0.45 at thresh=0.60, ~0.22 at thresh=0.85
    extinguish_frac = max(0.15, min(1.0, 1.0 - thresh * (0.55 / 0.60)))

    # First pass: compute clamped appear intervals [a0, a1]
    appears = []
    for idx, raw_s in enumerate(word_starts_ms):
        a0 = max(0, min(dur_ms - 40, int(round(raw_s))))
        max_app = max(20, (dur_ms - a0) // 2)
        app = max(20, min(appear_cfg, max_app))
        a1 = min(dur_ms - 10, a0 + app)
        if a1 <= a0:
            a1 = min(dur_ms, a0 + 10)
        appears.append((a0, a1))

    # Reserve exit sweep window near the end of the phrase
    if exit_style == "hard_cut":
        out = []
        for a0, a1 in appears:
            ga0 = a0 + int(round((a1 - a0) * thresh))
            ga1 = max(ga0 + 1, a1)
            out.append({
                "a0": a0, "a1": a1, "ga0": min(ga0, a1 - 1), "ga1": ga1,
                "d0": dur_ms, "d1": dur_ms, "gd0": dur_ms, "gd1": dur_ms,
                "has_exit": False,
            })
        return out

    # Total exit sweep fits cleanly after the first word finishes appearing
    earliest_sweep_start = appears[0][1]
    max_sweep = max(40, dur_ms - earliest_sweep_start)
    sweep_ms = max(40, min(disappear_cfg, max_sweep))
    sweep_start = max(0, dur_ms - sweep_ms)

    # Individual word exit duration inside the sweep
    if n == 1 or exit_style == "simultaneous":
        word_exit_ms = float(sweep_ms)
    else:
        denom = n - (n - 1) * overlap
        word_exit_ms = float(sweep_ms) / max(1.0, denom)
        word_exit_ms = max(35.0, min(float(sweep_ms), word_exit_ms))

    out = []
    mid = (n - 1) / 2.0
    for idx, (a0, a1) in enumerate(appears):
        if n == 1 or exit_style == "simultaneous":
            rank = 0.0
        elif exit_style == "reverse_wave":
            rank = (n - 1 - idx) / float(n - 1)
        elif exit_style == "center_out":
            rank = min(1.0, abs(idx - mid) / max(0.5, mid))
        else:  # "ghost_wave" (Left-to-Right)
            rank = idx / float(n - 1)

        raw_d0 = sweep_start + rank * max(0.0, sweep_ms - word_exit_ms)
        raw_d1 = raw_d0 + word_exit_ms

        d0 = max(a1, int(round(raw_d0)))
        d1 = min(dur_ms, int(round(raw_d1)))
        has_exit = d1 > d0 + 5
        if not has_exit:
            # If the word appeared very close to dur_ms, still give it a short clean fade if room exists
            if dur_ms - a1 >= 25:
                d0 = a1
                d1 = dur_ms
                has_exit = True
            else:
                d0 = dur_ms
                d1 = dur_ms

        ga0 = min(a1 - 1, a0 + int(round((a1 - a0) * thresh)))
        ga1 = max(ga0 + 1, a1)

        if has_exit:
            gd0 = d0
            gd1 = min(d1, max(gd0 + 1, d0 + int(round((d1 - d0) * extinguish_frac))))
        else:
            gd0 = d0
            gd1 = d1

        out.append({
            "a0": a0, "a1": a1,
            "ga0": ga0, "ga1": ga1,
            "d0": d0, "d1": d1,
            "gd0": gd0, "gd1": gd1,
            "has_exit": has_exit,
        })
    return out
