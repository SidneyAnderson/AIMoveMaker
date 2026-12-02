"""Structured H3 prompts and RefMods (Phase 4 Note v1.0, Sections N1 and N2).

Pure Python, shared by the API (validation) and the worker (rendering). The six sections come from the Seed Hunter
v3 workflow; H3 itself takes one text prompt, so `render_h3_prompt` turns the sections into that text. The layout is
an engineering choice for owner review (N1-04).
"""
import re
from typing import Any

SECTIONS: tuple[tuple[str, str, int, bool], ...] = (
    # (key, label, max characters, required)
    ("summary", "Summary", 600, True),
    ("retention_analysis", "Retention analysis", 1200, False),
    ("detailed_description", "Detailed description", 4000, True),
    ("overall_soundscape", "Overall soundscape", 800, False),
    ("non_diegetic_music", "Non-diegetic music", 400, False),
)
MAX_SUBJECTS = 9
_SHOT = re.compile(r"\[Shot (\d+)\]")
_REF = re.compile(r"<(Subject|Picture|Video|Audio) (\d+)>")
_DIALOGUE_OPEN = "<d>["
_DIALOGUE = re.compile(r"<d>\[[^\[\]:]+:[^\[\]]*\]")


def _text(prompt: dict, key: str) -> str:
    value = prompt.get(key)
    return value if isinstance(value, str) else ""


def mentioned_refs(prompt: dict) -> set[tuple[str, int]]:
    texts = [_text(prompt, k) for k, *_ in SECTIONS]
    texts += [s.get("text", "") for s in prompt.get("subject_definitions") or [] if isinstance(s, dict)]
    return {(kind, int(n)) for t in texts for kind, n in _REF.findall(t)}


def validate_structured_prompt(prompt: Any, refmods: list | None = None, reference_count: int = 0) -> list[str]:
    """N1-03. Returns human-readable problems; an empty list means valid."""
    if not isinstance(prompt, dict):
        return ["The structured prompt must be an object."]
    problems = []
    if prompt.get("version", 1) != 1:
        problems.append("Only version 1 of the structured prompt is supported.")
    for key, label, limit, required in SECTIONS:
        value = prompt.get(key)
        if value is not None and not isinstance(value, str):
            problems.append(f"{label} must be text.")
            continue
        text = (value or "").strip()
        if required and not text:
            problems.append(f"{label} is required.")
        if len(text) > limit:
            problems.append(f"{label} is {len(text)} characters; the limit is {limit}.")

    subjects = prompt.get("subject_definitions") or []
    if not isinstance(subjects, list):
        problems.append("Subject definitions must be a list.")
        subjects = []
    if len(subjects) > MAX_SUBJECTS:
        problems.append(f"At most {MAX_SUBJECTS} subject definitions.")
    for i, s in enumerate(subjects, start=1):
        if not isinstance(s, dict) or s.get("tag") != f"Subject {i}" or not str(s.get("text") or "").strip():
            problems.append(f"Subject definition {i} must be tagged 'Subject {i}' and have text.")

    desc = _text(prompt, "detailed_description")
    shots = [int(n) for n in _SHOT.findall(desc)]
    if shots and shots != list(range(1, len(shots) + 1)):
        expected = next((i for i, n in enumerate(shots, start=1) if n != i), len(shots) + 1)
        problems.append(f"[Shot N] tags must count up from 1 without gaps; expected [Shot {expected}].")
    for key, label, *_ in SECTIONS:
        text = _text(prompt, key)
        if text.count(_DIALOGUE_OPEN) != len(_DIALOGUE.findall(text)):
            problems.append(f"{label}: every <d>[ must read <d>[Language: text] and close with ].")

    pictures = sum(1 for m in refmods or [] if str(m.get("slot", "")).startswith("Picture")) + reference_count
    audios = sum(1 for m in refmods or [] if str(m.get("slot", "")).startswith("Audio"))
    for kind, n in sorted(mentioned_refs(prompt)):
        have = {"Subject": len(subjects), "Picture": pictures, "Audio": audios, "Video": 3}[kind]
        if n > have:
            problems.append(f"<{kind} {n}> is mentioned but has no matching "
                            f"{'subject definition' if kind == 'Subject' else 'reference slot'}.")
    return problems


def render_h3_prompt(prompt: dict) -> str:
    """N1-04: one paragraph per non-empty section in schema order; subjects as `<Subject i>: text`."""
    parts = []
    subjects = [s for s in prompt.get("subject_definitions") or [] if isinstance(s, dict) and s.get("text")]
    if subjects:
        parts.append("Subject definitions: " + " ".join(f"<{s['tag']}>: {s['text'].strip()}" for s in subjects))
    for key, label, *_ in SECTIONS:
        text = _text(prompt, key).strip()
        if text:
            parts.append(f"{label}: {text}")
    return "\n\n".join(parts)


def validate_refmods(refmods: Any) -> list[str]:
    """N2-01 shape check."""
    if refmods is None:
        return []
    if not isinstance(refmods, list):
        return ["RefMods must be a list."]
    problems, seen = [], set()
    for i, m in enumerate(refmods, start=1):
        if not isinstance(m, dict):
            problems.append(f"RefMod {i} must be an object.")
            continue
        slot = str(m.get("slot") or "")
        if not re.fullmatch(r"(Picture|Audio) [1-9]", slot):
            problems.append(f"RefMod {i}: slot must be 'Picture N' or 'Audio N'.")
        if slot in seen:
            problems.append(f"RefMod {i}: slot {slot} is used twice.")
        seen.add(slot)
        if not m.get("asset_id"):
            problems.append(f"RefMod {i}: asset_id is required.")
        w = m.get("weight", 1.0)
        if not isinstance(w, (int, float)) or not 0.0 <= float(w) <= 1.0:
            problems.append(f"RefMod {i}: weight must be between 0.0 and 1.0.")
    return problems


def weighted_refmods(refmods: list | None) -> list[dict]:
    """RefMods whose weight needs the (unported) RefMods node: anything other than 1.0 (N2-02)."""
    return [m for m in refmods or [] if abs(float(m.get("weight", 1.0)) - 1.0) > 1e-6]


def refmod_slots(refmods: list | None) -> tuple[list[str], str | None]:
    """Picture asset ids in slot order, and the first Audio slot's asset (the voice reference)."""
    def num(m):
        return int(str(m.get("slot", "x 0")).split(" ")[1])
    pictures = [m["asset_id"] for m in sorted(refmods or [], key=num) if str(m.get("slot", "")).startswith("Picture")]
    audio = next((m["asset_id"] for m in sorted(refmods or [], key=num) if str(m.get("slot", "")).startswith("Audio")),
                 None)
    return pictures, audio
