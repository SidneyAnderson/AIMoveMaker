"""Tolerant beat-sheet parser (trailer feature 3).

Input: one or more markdown sources (a beat sheet, a VO bible, a shot plan). Output: a preview of beats, shots with
prompts and named characters, VO lines and draft callouts, laid out on one timeline. Nothing is created here.

Rules that keep it tolerant:
- Beats come from headings ("### Beat 2 — The Envoy (00:10–00:20)"), screenplay banners ("BEAT 2 — THE ENVOY
  00:10–00:20") or, when a source has no beats, "Segment N" headings. Numbers are taken as written: a Beat 0 is
  fine, gaps are fine, and there is no assumed total length.
- A source can be forced into one beat (Source.as_beat), for a shot plan written for another slot (Sidney, Dec 7:
  plan/exterior_dive_sequence.md becomes Beat 0). Its "Clip A / Clip B" sections become that beat's shots.
- Beats are laid end to end in number order, each as long as its window, its clips, or default_beat_ms. Clocks in a
  source are read relative to that source's own beat window, so re-numbering never shifts VO inside a beat.
- VO lines: cue-sheet table rows win over labelled "**b1a.** In 00:01.0" lines, which win over unlabelled V.O.
  blocks. A disagreement between sources is reported as a warning, never silently merged.
- Shots longer than max_shot_ms (H3's 345 frames at 24 fps by default, about 14.4 s) are split into equal parts when
  split_long_shots is on, and the split is shown in the preview.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

H3_MIN_FRAMES, H3_MAX_FRAMES = 124, 345   # the app's H3 Diffusers range (17n+5), engines/h3_worker.py
H3_MAX_MS = int(H3_MAX_FRAMES / 24 * 1000)  # 14375 ms at 24 fps
STOP_CAPS = {
    "INT", "EXT", "VO", "V.O", "NIGHT", "DAY", "CONTINUOUS", "HERALD", "TITLE", "CARD", "FADE", "IN", "OUT", "CUT",
    "TO", "THE", "AND", "OF", "A", "AN", "FLUX", "H3", "LED", "DJ", "HD", "MM", "SS", "FPS", "LUFS", "TTS", "API",
    "LORA", "NOTE", "FLAG", "BEAT", "SHOT", "CLIP", "SUPER", "OS", "ON", "OFF", "SCREEN", "NO", "UI", "MP4", "WAV",
    "AT", "ALL", "WITH", "FOR", "BY", "SFX", "MUSIC", "CAMERA", "LIGHTING", "PICTURE", "SCORE", "I2V", "I2VA",
    "T2I", "RGB", "USA", "OK", "TBD",
}

TC = r"(\d{1,2}:\d{2}(?:\.\d+)?)"
DASH = r"\s*[–—-]\s*"
BEAT_HEAD = re.compile(
    r"^(#{1,6})\s*(?:\*\*)?\s*Beat\s+(\d+)\b\s*[—–:.\-]*\s*(.*?)\s*(?:\(" + TC + DASH + TC + r"\))?\s*(?:\*\*)?\.?\s*$",
    re.I)
SEG_HEAD = re.compile(r"^(#{1,6})\s*Segment\s+(\d+)\s*(?:\((\d+(?:\.\d+)?)\s*-\s*(\d+(?:\.\d+)?)\s*s\))?\s*[:—–-]*\s*(.*)$",
                      re.I)
BANNER = re.compile(r"^\s*BEAT\s+(\d+)\s*[—–-]\s*(.+?)\s{2,}" + TC + DASH + TC + r"\s*$")
BOLD_BEAT = re.compile(r"^\*\*Beat\s+(\d+)\s*[—–-]\s*([^(*]+?)\s*\(" + TC + DASH + TC + r"\)\.?\*\*(.*)$", re.I)
CLIP_HEAD = re.compile(r"^(#{2,6})\s*Clip\s+([A-Z0-9]+)\b\s*[—–:\-]*\s*(.*)$", re.I)
HEADING = re.compile(r"^(#{1,6})\s+")
DURATION = re.compile(r"\*\*Duration:?\*\*:?\s*" + TC + DASH + TC)
FRAMES = re.compile(r"\((\d+)\s*frames?\s*@\s*(\d+)\s*fps\)", re.I)
VO_HEADER = re.compile(r"^\s{4,}([A-Z][A-Z .'\-]+?)\s*\((?:V\.?O\.?|O\.?S\.?)\)\s*$")
LABELLED_VO = re.compile(r"^\*\*(b\d+[a-z]?)\.?\*\*\.?\s*(?:In|Script start)\s*" + TC, re.I)
INLINE_VO = re.compile(r"^\s*[-*]\s*\*\*(b\d+[a-z]?)\*\*\s*\(([^)]*)\)\s*:\s*[\"“](.+?)[\"”]\s*$", re.I)
CUE_ROW = re.compile(r"^\|\s*(b\d+[a-z]?)\s*\|\s*" + TC + r"[^|]*\|\s*(.+?)\s*\|\s*$", re.I)
BULLET_VO = re.compile(r"^\s*[-*]\s*Beat\s+(\d+)\s*\(" + TC + r"[^)]*\)\s*:\s*(.+?)\s*$", re.I)
IN_MENTION = re.compile(r"\b(b\d+[a-z]?)\s+(?:in|script start)\s+" + TC, re.I)
TITLE_CARD = re.compile(r"^\s*(?:TITLE CARD|END CARD)\s*:\s*(.+?)\s*$", re.I)
SUPER = re.compile(r"^\s*[-*]?\s*(?:SUPER|CALLOUT|ON-SCREEN|On-screen text)\s*:\s*(.+?)\s*$", re.I)
CODE_FENCE = re.compile(r"^\s*```")


def tc_ms(tc: str) -> int:
    m, s = tc.split(":")
    return int(round((int(m) * 60 + float(s)) * 1000))


@dataclass
class Source:
    name: str
    text: str
    as_beat: int | None = None     # force the whole source into this beat (its clips become the shots)
    beat_offset: int = 0           # renumber: beat N in this source becomes N + beat_offset
    title: str | None = None       # beat title when as_beat is used


@dataclass
class ParseOptions:
    split_long_shots: bool = True
    max_shot_ms: int = H3_MAX_MS
    default_beat_ms: int = 10000
    fps: int = 24
    roster: list[dict] = field(default_factory=list)   # [{"name": "Deb", "aliases": ["DEB"], "id": ...}]
    title_card_ms: int = 3000
    callout_ms: int = 3000


# --------------------------------------------------------------------------------------------- low-level helpers
def _code_blocks(lines: list[str]) -> list[tuple[int, str]]:
    """(line index of the opening fence, content) for each fenced block."""
    out, i = [], 0
    while i < len(lines):
        if CODE_FENCE.match(lines[i]):
            j = i + 1
            buf = []
            while j < len(lines) and not CODE_FENCE.match(lines[j]):
                buf.append(lines[j])
                j += 1
            out.append((i, "\n".join(buf).strip()))
            i = j + 1
        else:
            i += 1
    return out


def _after_label(lines: list[str], label: re.Pattern) -> str | None:
    """The code block or paragraph that follows a bold label like **FLUX still ...:**."""
    for i, ln in enumerate(lines):
        if not label.search(ln):
            continue
        rest = re.sub(r"^.*?\*\*[^*]*\*\*:?\s*", "", ln).strip()
        j = i + 1
        while j < len(lines) and not lines[j].strip():
            j += 1
        if j < len(lines) and CODE_FENCE.match(lines[j]):
            buf, k = [], j + 1
            while k < len(lines) and not CODE_FENCE.match(lines[k]):
                buf.append(lines[k])
                k += 1
            return "\n".join(buf).strip() or None
        if rest and len(rest) > 20:
            return rest
        buf = []
        while j < len(lines) and lines[j].strip() and not HEADING.match(lines[j]) and not lines[j].startswith("**"):
            buf.append(lines[j].strip())
            j += 1
        return " ".join(buf).strip() or None
    return None


H3_LABEL = re.compile(r"^\*\*(?:MiniMax\s+)?H3\b[^*]*prompt", re.I)
FLUX_LABEL = re.compile(r"^\*\*FLUX still", re.I)
PICTURE_LABEL = re.compile(r"^\*\*Picture\.?\*\*", re.I)


def _vo_blocks(lines: list[str]) -> list[tuple[int, str, str]]:
    """Screenplay V.O. blocks: (line index, speaker, text). Parentheticals are dropped."""
    out, i = [], 0
    while i < len(lines):
        m = VO_HEADER.match(lines[i])
        if not m:
            i += 1
            continue
        j, buf = i + 1, []
        while j < len(lines) and lines[j].strip():
            t = lines[j].strip()
            if not (t.startswith("(") and t.endswith(")")):
                buf.append(t)
            j += 1
        if buf:
            out.append((i, m.group(1).strip(), " ".join(buf)))
        i = j
    return out


def detect_characters(text: str, roster: list[dict]) -> tuple[list[str], list[str]]:
    """(roster names found, capitalised names suggested). Roster matches are case-insensitive on name and aliases
    (word boundaries); suggestions are ALL-CAPS words that look like a name ("DEB stands ...") and are not in it."""
    found = []
    t = text or ""
    for c in roster:
        names = [c.get("name") or "", *(c.get("aliases") or [])]
        for n in names:
            n = n.strip()
            if n and re.search(r"(?<![\w-])" + re.escape(n) + r"(?![\w-])", t, re.I):
                found.append(c.get("name"))
                break
    known = {(n or "").upper() for c in roster for n in [c.get("name"), *(c.get("aliases") or [])]}
    suggested = []
    for m in re.finditer(r"(?<![\w-])([A-Z][A-Z\-]{2,})(?![\w-])(?=\s+[a-z(,'])", t):
        w = m.group(1)
        if w in STOP_CAPS or w in known or w.title() in suggested:
            continue
        suggested.append(w.title())
    return found, suggested


# --------------------------------------------------------------------------------------------- source structure
@dataclass
class _Beat:
    number: int
    title: str = ""
    window: tuple[int, int] | None = None
    bodies: list[list[str]] = field(default_factory=list)  # heading sections
    source: str = ""


def _sections(lines: list[str], src: Source) -> dict[int, _Beat]:
    """Beat sections from headings; screenplay banners add windows and titles."""
    beats: dict[int, _Beat] = {}
    heads = []
    for i, ln in enumerate(lines):
        m = BEAT_HEAD.match(ln)
        if m:
            heads.append((i, len(m.group(1)), int(m.group(2)), m.group(3), m.group(4), m.group(5)))
    if not heads:
        for i, ln in enumerate(lines):
            m = SEG_HEAD.match(ln)
            if m:
                a, b = m.group(3), m.group(4)
                win = (f"00:{float(a):05.2f}", f"00:{float(b):05.2f}") if a and b and float(b) < 60 else (None, None)
                heads.append((i, len(m.group(1)), int(m.group(2)), m.group(5), *win))
    for idx, (i, level, num, title, a, b) in enumerate(heads):
        end = len(lines)
        for j in range(i + 1, len(lines)):
            h = HEADING.match(lines[j])
            if h and len(h.group(1)) <= level:
                end = j
                break
        n = num + src.beat_offset
        beat = beats.setdefault(n, _Beat(number=n, source=src.name))
        beat.title = beat.title or re.sub(r"[*_]", "", title or "").strip(" .—–-")
        if a and b and beat.window is None:
            beat.window = (tc_ms(a), tc_ms(b))
        beat.bodies.append(lines[i + 1:end])
    for ln in lines:
        m = BANNER.match(ln) or BOLD_BEAT.match(ln)
        if m:
            n = int(m.group(1)) + src.beat_offset
            beat = beats.setdefault(n, _Beat(number=n, source=src.name))
            beat.title = beat.title or m.group(2).strip().title()
            if beat.window is None:
                beat.window = (tc_ms(m.group(3)), tc_ms(m.group(4)))
    return beats


def _clips(lines: list[str]) -> list[dict]:
    """'Clip A — title' sections: duration, assembled H3 prompt, first FLUX still prompt."""
    heads = [(i, len(m.group(1)), m.group(2), m.group(3)) for i, ln in enumerate(lines)
             if (m := CLIP_HEAD.match(ln)) and "assembled" not in ln.lower()]
    out = []
    for k, (i, level, label, title) in enumerate(heads):
        end = heads[k + 1][0] if k + 1 < len(heads) else len(lines)
        for j in range(i + 1, end):
            h = HEADING.match(lines[j])
            if h and len(h.group(1)) < level:
                end = j
                break
        body = lines[i + 1:end]
        dur = None
        window = None
        for ln in body[:12]:
            d = DURATION.search(ln)
            if d:
                window = (tc_ms(d.group(1)), tc_ms(d.group(2)))
                dur = window[1] - window[0]
                break
            f = FRAMES.search(ln)
            if f and dur is None:
                dur = int(round(int(f.group(1)) / int(f.group(2)) * 1000))
        prompt = None
        for j, ln in enumerate(body):
            if CLIP_HEAD.match(ln) and "assembled" in ln.lower():
                blocks = _code_blocks(body[j:])
                if blocks:
                    prompt = blocks[0][1]
                break
        if prompt is None:
            prompt = _after_label(body, H3_LABEL)
        out.append({"label": label, "title": re.sub(r"[*_]", "", title).strip(" .—–-"), "duration_ms": dur,
                    "window": window, "prompt": prompt, "still_prompt": _after_label(body, FLUX_LABEL),
                    "text": "\n".join(body)})
    return out


def _vo_candidates(lines: list[str], src: Source, beats: dict[int, _Beat]) -> list[dict]:
    """Every VO line this source states, with a priority (3 cue sheet, 2 labelled, 1 inferred)."""
    out = []
    blocks = _vo_blocks(lines)

    def block_after(i: int) -> str | None:
        for bi, _spk, text in blocks:
            if bi > i:
                nxt_label = next((k for k in range(i + 1, bi) if LABELLED_VO.match(lines[k])), None)
                return None if nxt_label is not None else text
        return None

    for i, ln in enumerate(lines):
        if m := CUE_ROW.match(ln):
            out.append({"id": m.group(1).lower(), "tc_ms": tc_ms(m.group(2)), "text": m.group(3).strip(),
                        "priority": 3, "line": i})
        elif m := LABELLED_VO.match(ln):
            text = block_after(i)
            if text:
                out.append({"id": m.group(1).lower(), "tc_ms": tc_ms(m.group(2)), "text": text, "priority": 2,
                            "line": i})
        elif m := INLINE_VO.match(ln):
            t = re.search(TC, m.group(2))
            if t:
                out.append({"id": m.group(1).lower(), "tc_ms": tc_ms(t.group(1)), "text": m.group(3).strip(),
                            "priority": 2, "line": i})
        elif m := BULLET_VO.match(ln):
            out.append({"id": None, "beat": int(m.group(1)) + src.beat_offset, "tc_ms": tc_ms(m.group(2)),
                        "text": m.group(3).strip(), "priority": 1, "line": i})
        elif m := BOLD_BEAT.match(ln):
            mentions = IN_MENTION.findall(m.group(5))
            # The V.O. blocks that follow this paragraph, up to the next bold beat paragraph or heading.
            j, mine = i + 1, []
            while j < len(lines) and not BOLD_BEAT.match(lines[j]) and not HEADING.match(lines[j]):
                j += 1
            mine = [b for b in blocks if i < b[0] < j]
            for (vid, tc), (_bi, _spk, text) in zip(mentions, mine):
                out.append({"id": vid.lower(), "tc_ms": tc_ms(tc), "text": text, "priority": 1, "line": i})
    # bullet lines without ids get b{beat}{letter}
    counters: dict[int, int] = {}
    for c in out:
        if c["id"] is None:
            n = c["beat"]
            counters[n] = counters.get(n, 0) + 1
            c["id"] = f"b{n}{chr(96 + counters[n])}"
        if "beat" not in c:
            c["beat"] = int(re.match(r"b(\d+)", c["id"]).group(1)) + src.beat_offset
        c["source"] = src.name
        win = beats.get(c["beat"]).window if c["beat"] in beats else None
        c["source_window_start"] = win[0] if win else None
    return out


def _callout_candidates(lines: list[str], src: Source, beats: dict[int, _Beat]) -> list[dict]:
    out, current = [], None
    for i, ln in enumerate(lines):
        if m := (BANNER.match(ln) or BEAT_HEAD.match(ln)):
            current = int(m.group(1) if BANNER.match(ln) else m.group(2)) + src.beat_offset
        if src.as_beat is not None:
            current = src.as_beat
        if m := TITLE_CARD.match(ln):
            out.append({"beat": current, "text": m.group(1).strip(), "kind": "title", "source": src.name})
        elif m := SUPER.match(ln):
            raw = m.group(1).strip()
            text, start, end = raw, None, None
            if raw.startswith("{"):
                try:
                    data = json.loads(raw)
                    text = data.get("text") or ""
                    t = re.search(r"(\d+(?:\.\d+)?)\s*s\s*in\s*to\s*(\d+(?:\.\d+)?)\s*s", str(data.get("fallback", "")))
                    if t:
                        start, end = int(float(t.group(1)) * 1000), int(float(t.group(2)) * 1000)
                except ValueError:
                    pass
            if text:
                out.append({"beat": current, "text": text.strip(" \"“”"), "kind": "callout", "source": src.name,
                            "offset_ms": start, "duration_ms": (end - start) if start is not None and end else None})
    return [c for c in out if c["beat"] is not None]


# --------------------------------------------------------------------------------------------- main entry point
def parse_sources(sources: list[Source], opts: ParseOptions | None = None) -> dict:
    opts = opts or ParseOptions()
    warnings: list[str] = []
    beats: dict[int, dict] = {}
    vo_all: list[dict] = []
    callouts_all: list[dict] = []
    source_info = []
    suggested_all: list[str] = []

    for src in sources:
        lines = (src.text or "").replace("\r\n", "\n").split("\n")
        secs = _sections(lines, src)
        info = {"name": src.name, "as_beat": src.as_beat, "beats_found": sorted(secs), "warnings": []}
        if src.as_beat is not None:
            clips = _clips(lines)
            n = src.as_beat
            title = src.title or next((re.sub(r"^#+\s*", "", ln).strip() for ln in lines if ln.startswith("# ")),
                                      src.name)
            b = beats.setdefault(n, {"number": n, "title": title, "window": None, "shots": [], "sources": [],
                                     "window_source": None})
            b["sources"].append(src.name)
            if clips:
                if b["shots"]:
                    warnings.append(f"Beat {n}: shots already came from {b['shots'][0]['source']}; "
                                    f"{src.name} was not used for shots.")
                else:
                    b["shots"] = [{**c, "source": src.name} for c in clips]
            else:
                body = lines
                b["shots"] = b["shots"] or [_single_shot(body, src.name, title)]
            # VO in a forced source keeps its own ids (b1a stays Beat 1's line); clocks are read against the
            # windows this source gives for those beats.
            vo_all += _vo_candidates(lines, src, secs)
            callouts_all += _callout_candidates(lines, src, secs)
            info["note"] = f"whole file used as Beat {n} ({len(b['shots'])} shot(s))"
        else:
            if not secs:
                info["warnings"].append("no 'Beat N' headings, banners or segments found")
            for n, sec in secs.items():
                b = beats.setdefault(n, {"number": n, "title": sec.title, "window": None, "shots": [],
                                         "sources": [], "window_source": None})
                b["title"] = b["title"] or sec.title
                if b["window"] is None and sec.window:
                    b["window"], b["window_source"] = sec.window, src.name
                b["sources"].append(src.name)
                body = [ln for part in sec.bodies for ln in part]
                if not body:
                    continue
                clips = _clips(body)
                has_prompt = clips or _after_label(body, H3_LABEL) or _after_label(body, FLUX_LABEL) \
                    or _after_label(body, PICTURE_LABEL)
                if not has_prompt:
                    continue
                if b["shots"]:
                    if b["shots"][0]["source"] != src.name:
                        warnings.append(f"Beat {n}: shots already came from {b['shots'][0]['source']}; "
                                        f"{src.name} was not used for shots.")
                    continue
                b["shots"] = [{**c, "source": src.name} for c in clips] if clips else \
                    [_single_shot(body, src.name, sec.title)]
            vo_all += _vo_candidates(lines, src, secs)
            callouts_all += _callout_candidates(lines, src, secs)
        source_info.append(info)

    # A beat that only VO mentions (e.g. Beat 5 with no line) still needs a slot if any source names it.
    for c in vo_all:
        if c["beat"] not in beats:
            warnings.append(f"VO line {c['id']} names Beat {c['beat']}, which no source defines; it was skipped.")

    # --- layout: beats end to end in number order
    order = sorted(beats)
    cursor = 0
    for n in order:
        b = beats[n]
        shot_ms = [s.get("duration_ms") for s in b["shots"]]
        if b["window"]:
            dur = b["window"][1] - b["window"][0]
        elif shot_ms and all(shot_ms):
            dur = sum(shot_ms)
        else:
            dur = opts.default_beat_ms
            if b["shots"]:
                warnings.append(f"Beat {n}: no window or clip durations; using {dur / 1000:g} s.")
        b["duration_ms"], b["start_ms"] = dur, cursor
        cursor += dur
        b["shots"] = _lay_out_shots(b, opts, warnings)
    total = cursor

    # --- VO: resolve duplicates, then place
    chosen: dict[str, dict] = {}
    for c in vo_all:
        if c["beat"] not in beats:
            continue
        prev = chosen.get(c["id"])
        if prev is None or c["priority"] > prev["priority"]:
            if prev is not None and _norm(prev["text"]) != _norm(c["text"]):
                warnings.append(f"VO {c['id']}: using \"{c['text']}\" from {c['source']} over \"{prev['text']}\" "
                                f"from {prev['source']}.")
            chosen[c["id"]] = c
        elif _norm(prev["text"]) != _norm(c["text"]) or prev["tc_ms"] != c["tc_ms"]:
            warnings.append(f"VO {c['id']}: kept {prev['source']}; {c['source']} differs "
                            f"(\"{c['text']}\" at {c['tc_ms'] / 1000:g} s).")
    vo_lines = []
    for vid, c in sorted(chosen.items(), key=lambda kv: (beats[kv[1]["beat"]]["start_ms"], kv[1]["tc_ms"])):
        b = beats[c["beat"]]
        base = c["source_window_start"]
        if base is None:
            base = b["window"][0] if b["window"] else 0
        offset = c["tc_ms"] - base
        if offset < 0 or offset > b["duration_ms"]:
            offset = max(0, min(offset, b["duration_ms"]))
            warnings.append(f"VO {vid}: its clock falls outside Beat {b['number']}; clamped to the beat.")
        words = len(re.findall(r"[\w']+", c["text"]))
        vo_lines.append({"id": vid, "beat": b["number"], "text": c["text"], "offset_ms": offset,
                         "start_ms": b["start_ms"] + offset, "est_duration_ms": int(words / 2.2 * 1000) + 400,
                         "source": c["source"]})

    # --- callouts
    callouts, seen = [], set()
    for c in callouts_all:
        if c["beat"] not in beats or (c["beat"], _norm(c["text"])) in seen:
            continue
        seen.add((c["beat"], _norm(c["text"])))
        b = beats[c["beat"]]
        if c["kind"] == "title":
            d = min(opts.title_card_ms, b["duration_ms"])
            start, pos = b["start_ms"] + b["duration_ms"] - d, "center"
            style = {"size": 0.09, "uppercase": True, "bold": True}
        else:
            d = c.get("duration_ms") or min(opts.callout_ms, b["duration_ms"])
            start, pos = b["start_ms"] + (c.get("offset_ms") or 500), "lower_third"
            style = {"size": 0.05}
        callouts.append({"beat": b["number"], "text": c["text"], "kind": c["kind"], "start_ms": start,
                         "duration_ms": d, "position": pos, "style": style, "source": c["source"]})

    # --- characters
    for n in order:
        for s in beats[n]["shots"]:
            text = " ".join(filter(None, [s.get("prompt"), s.get("still_prompt")]))
            found, suggested = detect_characters(text, opts.roster)
            s["characters"] = found
            s["suggested_characters"] = suggested
            suggested_all += [x for x in suggested if x not in suggested_all]

    out_beats = []
    for n in order:
        b = beats[n]
        out_beats.append({"number": n, "title": b["title"], "start_ms": b["start_ms"],
                          "duration_ms": b["duration_ms"], "window_in_source": list(b["window"]) if b["window"] else None,
                          "sources": b["sources"], "shots": [_public_shot(s) for s in b["shots"]],
                          "vo_line_ids": [v["id"] for v in vo_lines if v["beat"] == n]})
        if not b["shots"]:
            warnings.append(f"Beat {n} has no shot prompt; an empty shot will be created for it.")
    return {"beats": out_beats, "vo_lines": vo_lines, "callouts": callouts, "total_ms": total,
            "sources": source_info, "suggested_characters": suggested_all, "warnings": warnings,
            "options": {"split_long_shots": opts.split_long_shots, "max_shot_ms": opts.max_shot_ms,
                        "fps": opts.fps}}


def _norm(t: str) -> str:
    return re.sub(r"\W+", " ", (t or "").lower()).strip()


def _single_shot(body: list[str], source: str, title: str) -> dict:
    prompt = _after_label(body, H3_LABEL) or _after_label(body, PICTURE_LABEL)
    return {"label": "1", "title": title, "duration_ms": None, "window": None, "prompt": prompt,
            "still_prompt": _after_label(body, FLUX_LABEL), "source": source}


def _frames(ms: int, fps: int) -> int:
    """Shortest legal H3 render (17n+5 frames, 124 to 345) that covers the shot; the edit trims the overrun."""
    import math

    raw = max(H3_MIN_FRAMES, min(H3_MAX_FRAMES, math.ceil(ms / 1000 * fps)))
    return min(H3_MAX_FRAMES, 17 * math.ceil((raw - 5) / 17) + 5)


def _lay_out_shots(b: dict, opts: ParseOptions, warnings: list[str]) -> list[dict]:
    shots = b["shots"] or [{"label": "1", "title": b["title"], "duration_ms": None, "prompt": None,
                            "still_prompt": None, "source": (b["sources"] or [""])[0]}]
    known = sum(s.get("duration_ms") or 0 for s in shots)
    unknown = [s for s in shots if not s.get("duration_ms")]
    share = max(0, b["duration_ms"] - known) // max(1, len(unknown)) if unknown else 0
    out, cursor = [], b["start_ms"]
    for s in shots:
        dur = s.get("duration_ms") or share or b["duration_ms"]
        parts = 1
        if opts.split_long_shots and dur > opts.max_shot_ms:
            parts = -(-dur // opts.max_shot_ms)
        piece = dur // parts
        for p in range(parts):
            d = piece if p < parts - 1 else dur - piece * (parts - 1)
            out.append({**s, "duration_ms": d, "start_ms": cursor, "frames": _frames(d, opts.fps),
                        "part": p + 1, "parts": parts})
            cursor += d
        if not opts.split_long_shots and dur > opts.max_shot_ms:
            warnings.append(f"Beat {b['number']} shot {s.get('label')}: {dur / 1000:g} s is longer than one H3 "
                            f"clip ({opts.max_shot_ms / 1000:g} s).")
    return out


def _public_shot(s: dict) -> dict:
    title = s.get("title") or ""
    if s.get("parts", 1) > 1:
        title = f"{title} (part {s['part']} of {s['parts']})"
    return {"label": s.get("label"), "title": title, "start_ms": s["start_ms"], "duration_ms": s["duration_ms"],
            "frames": s["frames"], "part": s.get("part", 1), "parts": s.get("parts", 1),
            "prompt": s.get("prompt"), "still_prompt": s.get("still_prompt"),
            "characters": s.get("characters", []), "suggested_characters": s.get("suggested_characters", []),
            "source": s.get("source")}
