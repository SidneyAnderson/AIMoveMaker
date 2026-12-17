"""Seam finishing and timeline render (PRD addendum v1.4 Section A10, EDIT-01 to EDIT-08; Phase 5).

Pure ffmpeg filter builders plus a timeline renderer that runs on a CPU queue:
- seam_grade -> curves (shadows, highlights), eq (contrast), colorbalance (warmth), unsharp (details).
- seam_transition -> time-limited gblur, zoompan and an eq glow across the boundary (EDIT-03).
- cadence_limit_enabled -> animate on twos (fps=12 then back to the timeline rate), optional, off by default (EDIT-04).
- audio is resampled to 48 kHz stereo AAC (EDIT-07); H3 renders at 32 kHz.
Slider ranges are -1.0 to 1.0 with 0 as neutral (A10.2.1 says ranges are TBD; these mappings are engineering
choices for owner review).
"""
import base64
import subprocess
import tempfile
from dataclasses import dataclass
from typing import Callable
from pathlib import Path

from backend.engines import media

GRADE_KEYS = ("shadows", "highlights", "contrast", "warmth", "details")
TRANSITION_TYPES = ("none", "blur", "zoom", "blur_zoom")
APPLIED_TO = ("incoming", "outgoing", "both")


def _clamp(v, lo=-1.0, hi=1.0) -> float:
    try:
        return max(lo, min(hi, float(v or 0)))
    except (TypeError, ValueError):
        return 0.0


def validate_seam_grade(grade) -> list[str]:
    if grade is None:
        return []
    if not isinstance(grade, dict):
        return ["seam_grade must be an object."]
    problems = []
    for k in GRADE_KEYS:
        v = grade.get(k, 0)
        if not isinstance(v, (int, float)) or not -1.0 <= float(v) <= 1.0:
            problems.append(f"seam_grade.{k} must be between -1.0 and 1.0.")
    if grade.get("applied_to", "incoming") not in APPLIED_TO:
        problems.append(f"seam_grade.applied_to must be one of {list(APPLIED_TO)}.")
    return problems


def validate_seam_transition(tr) -> list[str]:
    if tr is None:
        return []
    if not isinstance(tr, dict):
        return ["seam_transition must be an object."]
    problems = []
    if tr.get("type", "none") not in TRANSITION_TYPES:
        problems.append(f"seam_transition.type must be one of {list(TRANSITION_TYPES)}.")
    d = tr.get("duration_frames", 6)
    if not isinstance(d, int) or not 2 <= d <= 48:
        problems.append("seam_transition.duration_frames must be an integer from 2 to 48.")
    for k in ("blur_amount", "zoom_amount", "glow"):
        v = tr.get(k, 0)
        if not isinstance(v, (int, float)) or not 0.0 <= float(v) <= 1.0:
            problems.append(f"seam_transition.{k} must be between 0.0 and 1.0.")
    return problems


def grade_filter(grade: dict | None) -> str | None:
    """ffmpeg filter chain for a clip-level seam grade, or None when neutral or disabled."""
    if not grade or not grade.get("enabled", True):
        return None
    s, h, c, w, d = (_clamp(grade.get(k)) for k in GRADE_KEYS)
    parts = []
    if s or h:
        lo = min(0.4, max(0.0, 0.25 + 0.12 * s))
        hi = min(1.0, max(0.6, 0.75 + 0.12 * h))
        parts.append(f"curves=all='0/0 0.25/{lo:.3f} 0.75/{hi:.3f} 1/1'")
    if c:
        parts.append(f"eq=contrast={1 + 0.5 * c:.3f}")
    if w:
        parts.append(f"colorbalance=rs={0.08 * w:.3f}:rm={0.12 * w:.3f}:bs={-0.08 * w:.3f}:bm={-0.12 * w:.3f}")
    if d:
        parts.append(f"unsharp=5:5:{1.2 * d:.3f}:5:5:0")
    return ",".join(parts) or None


def transition_filter(tr: dict | None, side: str, clip_s: float, fps: int, size: tuple[int, int]) -> str | None:
    """Blur / zoom / glow over the half of the transition that falls in this clip.
    side='out': the last half of the outgoing clip; side='in': the first half of the incoming clip."""
    if not tr or tr.get("type", "none") == "none":
        return None
    half = max(1, int(tr.get("duration_frames", 6))) / 2 / fps
    a, b = (max(0.0, clip_s - half), clip_s) if side == "out" else (0.0, half)
    window = f"between(t,{a:.4f},{b:.4f})"
    # Strength peaks at the boundary and falls to zero at the window's far edge.
    ramp = f"(1-abs(t-{b if side == 'out' else a:.4f})/{half:.4f})"
    parts = []
    kind = tr["type"]
    if kind in ("blur", "blur_zoom"):
        sigma = 2 + 18 * _clamp(tr.get("blur_amount", 0.5), 0, 1)
        parts.append(f"gblur=sigma={sigma:.2f}:enable='{window}'")
    if kind in ("zoom", "blur_zoom"):
        z = 0.15 * _clamp(tr.get("zoom_amount", 0.5), 0, 1)
        w, h = size
        parts.append(f"zoompan=z='if({window.replace('t,', 'it,')},1+{z:.4f}*{ramp.replace('t-', 'it-')},1)'"
                     f":x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d=1:s={w}x{h}:fps={fps}")
    glow = _clamp(tr.get("glow", 0), 0, 1)
    if glow:
        parts.append(f"eq=brightness={0.12 * glow:.3f}:enable='{window}'")
    return ",".join(parts) or None


def _frame_jpeg(src: str, last: bool, vf: str | None, out: Path) -> str:
    args = ["ffmpeg", "-y", "-v", "error"]
    args += ["-sseof", "-0.2"] if last else []
    args += ["-i", src]
    if vf:
        args += ["-vf", vf]
    args += (["-update", "1"] if last else ["-frames:v", "1"]) + ["-q:v", "3", str(out)]
    subprocess.run(args, check=True, capture_output=True)
    return "data:image/jpeg;base64," + base64.b64encode(out.read_bytes()).decode()


def seam_preview(outgoing: str, incoming: str, grade: dict | None) -> dict:
    """A10.3: outgoing last frame, incoming first frame, and the graded frame (A/B inspector)."""
    with tempfile.TemporaryDirectory() as tmp:
        t = Path(tmp)
        applied = (grade or {}).get("applied_to", "incoming")
        vf = grade_filter(grade)
        out = {
            "outgoing_last": _frame_jpeg(outgoing, True, vf if applied in ("outgoing", "both") else None, t / "a.jpg"),
            "incoming_first": _frame_jpeg(incoming, False, None, t / "b.jpg"),
            "incoming_first_graded": _frame_jpeg(incoming, False, vf if applied in ("incoming", "both") else None,
                                                 t / "c.jpg"),
            "applied_to": applied,
        }
    return out


@dataclass
class RenderClip:
    path: str
    start_ms: int
    end_ms: int
    grades: list | None = None         # seam grades that land on this clip (its own and the next clip's)
    transition_in: dict | None = None  # the seam transition at this clip's start
    transition_out: dict | None = None  # the transition at this clip's end (the next clip's transition_in)
    cadence: bool = False
    source_in_ms: int = 0       # where playback starts inside the file (head trim, split)
    volume: float = 1.0         # the shot's own sound
    fade_in_ms: int = 0
    fade_out_ms: int = 0
    gap_before_ms: int = 0      # black and silence before this clip, so the cut keeps timeline time


@dataclass
class RenderAudio:
    path: str
    start_ms: int
    volume: float = 1.0
    end_ms: int | None = None      # trailer feature 1: the clip stops here on the timeline (None: play to its end)
    fade_in_ms: int = 0
    fade_out_ms: int = 0
    trim_in_ms: int = 0            # skip this much of the source file
    duck_windows: list | None = None  # [(start_ms, end_ms)] where this clip is lowered by duck_db (music under VO)
    duck_db: float = 0.0
    kind: str | None = None        # vo / music / sfx (informational)


def audio_clip_filter(a: "RenderAudio") -> str:
    """ffmpeg chain for one extra audio clip: trim, fades, gain, ducking and the timeline offset (trailer feature 1).

    Fades are on the clip's own clock, before the delay, so a fade-out lands at the clip's end on the timeline."""
    parts = ["aresample=48000", "aformat=channel_layouts=stereo"]
    dur_ms = (int(a.end_ms) - int(a.start_ms)) if a.end_ms is not None else None
    trim_in = max(0, int(a.trim_in_ms or 0))
    if trim_in or dur_ms:
        args = [f"start={trim_in / 1000:.3f}"]
        if dur_ms and dur_ms > 0:
            args.append(f"duration={dur_ms / 1000:.3f}")
        parts += [f"atrim={':'.join(args)}", "asetpts=PTS-STARTPTS"]
    if a.fade_in_ms and a.fade_in_ms > 0:
        parts.append(f"afade=t=in:st=0:d={a.fade_in_ms / 1000:.3f}")
    if a.fade_out_ms and a.fade_out_ms > 0 and dur_ms and dur_ms > 0:
        st = max(0.0, (dur_ms - a.fade_out_ms) / 1000)
        parts.append(f"afade=t=out:st={st:.3f}:d={a.fade_out_ms / 1000:.3f}")
    parts.append(f"volume={float(a.volume):.3f}")
    if a.duck_db and a.duck_windows:
        gain = 10 ** (-abs(float(a.duck_db)) / 20)
        for ws, we in a.duck_windows:
            # Windows are timeline times; the clip's own clock starts at start_ms.
            ls, le = (int(ws) - int(a.start_ms)) / 1000, (int(we) - int(a.start_ms)) / 1000
            if le <= 0:
                continue
            parts.append(f"volume={gain:.4f}:enable='between(t,{max(0.0, ls):.3f},{le:.3f})'")
    d = max(0, int(a.start_ms))
    parts.append(f"adelay={d}|{d}")
    return ",".join(parts)


def clip_play_seconds(c: RenderClip, file_duration_s: float) -> float:
    """How long a clip plays in the export: its timeline slot (end_ms - start_ms). H3 frame counts round up to valid
    lengths (4n+1), so a rendered file can run a few frames past its slot; the extra frames are trimmed so the next
    shot, the VO and the callouts stay on their marks. A file shorter than its slot plays to its end. The in-point
    (source_in_ms) is skipped first."""
    slot_s = (int(c.end_ms) - int(c.start_ms)) / 1000 if c.end_ms is not None and c.start_ms is not None else 0
    dur = max(0.0, float(file_duration_s or 0) - max(0, int(c.source_in_ms or 0)) / 1000)
    if slot_s <= 0:
        return dur
    return min(dur, slot_s) if dur > 0 else slot_s


def place_on_timeline(clips: list[RenderClip]) -> list[RenderClip]:
    """Timeline editing: a clip that starts after the previous one ends gets that gap as black and silence, so the
    picture stays on the timeline clock the audio clips are placed by. Overlapping clips still play one after the
    other (one video track is rendered)."""
    cursor = 0
    for c in clips:
        c.gap_before_ms = max(0, int(c.start_ms) - cursor)
        cursor = max(cursor, int(c.end_ms))
    return clips


def shot_audio_filter(c: RenderClip, play_s: float) -> str:
    """The shot's own sound: 48 kHz stereo, then its volume and fades on the clip's clock."""
    parts = ["aresample=48000", "aformat=channel_layouts=stereo"]
    if c.fade_in_ms and c.fade_in_ms > 0:
        parts.append(f"afade=t=in:st=0:d={c.fade_in_ms / 1000:.3f}")
    if c.fade_out_ms and c.fade_out_ms > 0 and play_s > 0:
        parts.append(f"afade=t=out:st={max(0.0, play_s - c.fade_out_ms / 1000):.3f}:d={c.fade_out_ms / 1000:.3f}")
    if float(c.volume if c.volume is not None else 1.0) != 1.0:
        parts.append(f"volume={float(c.volume):.3f}")
    return ",".join(parts)


def gap_piece(path: str, seconds: float, size, fps) -> str:
    w, h = size
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", f"color=c=black:s={w}x{h}:r={fps}",
                    "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo", "-t", f"{seconds:.3f}",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "16", "-c:a", "aac", "-ar", "48000", path],
                   check=True, capture_output=True)
    return path


def render_timeline(clips: list[RenderClip], audio: list[RenderAudio], out: str, size=(1920, 1080), fps=24,
                    native_audio_rate: bool = False, clip_audio_gain: float = 1.0,
                    clip_progress: Callable[[int, int], None] | None = None) -> dict:
    """EDIT-01 to EDIT-08: grade and transition each clip, join them, mix extra audio, 48 kHz stereo AAC."""
    if not clips:
        raise ValueError("No rendered video clips on the timeline.")
    w, h = size
    with tempfile.TemporaryDirectory() as tmp:
        pieces = []
        for i, c in enumerate(clips):
            if clip_progress:
                clip_progress(i, len(clips))
            if c.gap_before_ms > 0:
                pieces.append(gap_piece(str(Path(tmp) / f"g{i:03d}.mp4"), c.gap_before_ms / 1000, size, fps))
            p = media.probe(c.path)
            play_s = clip_play_seconds(c, p.duration_s)  # in-point skipped, trimmed to its timeline slot
            chain = [f"scale={w}:{h}:force_original_aspect_ratio=decrease,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,setsar=1",
                     f"fps={fps}"]
            if c.cadence:
                chain += ["fps=12", f"fps={fps}"]  # EDIT-04: hold every frame for two
            for part in (*[grade_filter(g) for g in c.grades or []],
                         transition_filter(c.transition_in, "in", play_s, fps, size),
                         transition_filter(c.transition_out, "out", play_s, fps, size)):
                if part:
                    chain.append(part)
            piece = str(Path(tmp) / f"p{i:03d}.mp4")
            seek = ["-ss", f"{c.source_in_ms / 1000:.3f}"] if c.source_in_ms and c.source_in_ms > 0 else []
            args = ["ffmpeg", "-y", "-v", "error", *seek, "-i", c.path]
            if not p.has_audio:
                args += ["-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo", "-shortest"]
            args += ["-vf", ",".join(chain), "-map", "0:v", "-map", "0:a" if p.has_audio else "1:a",
                     "-af", shot_audio_filter(c, play_s),
                     "-t", f"{play_s:.3f}",
                     "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "16", "-c:a", "aac", "-ar", "48000", piece]
            subprocess.run(args, check=True, capture_output=True)
            pieces.append(piece)
        if clip_progress:
            clip_progress(len(clips), len(clips))
        joined = str(Path(tmp) / "joined.mp4")
        media.concat(pieces, joined, size=size, fps=fps)
        Path(out).parent.mkdir(parents=True, exist_ok=True)
        rate = "32000" if native_audio_rate else "48000"
        if audio:
            args = ["ffmpeg", "-y", "-v", "error", "-i", joined]
            for a in audio:
                args += ["-i", a.path]
            labels = []
            graph = []
            for j, a in enumerate(audio, start=1):
                graph.append(f"[{j}:a]{audio_clip_filter(a)}[x{j}]")
                labels.append(f"[x{j}]")
            # clip_audio_gain scales the H3 clips' own sound (0 mutes it under a VO-and-music trailer mix).
            graph.append(f"[0:a]volume={float(clip_audio_gain):.3f}[base]")
            graph.append(f"[base]{''.join(labels)}amix=inputs={len(audio) + 1}:duration=first:normalize=0[aout]")
            subprocess.run([*args, "-filter_complex", ";".join(graph), "-map", "0:v", "-map", "[aout]",
                            "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-ar", rate, "-ac", "2", out],
                           check=True, capture_output=True)
        else:
            gain = [] if float(clip_audio_gain) == 1.0 else ["-af", f"volume={float(clip_audio_gain):.3f}"]
            subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", joined, "-c:v", "copy", *gain, "-c:a", "aac",
                            "-b:a", "192k", "-ar", rate, "-ac", "2", out], check=True, capture_output=True)
    p = media.probe(out)
    return {"width": p.width, "height": p.height, "duration_s": round(p.duration_s, 3), "frames": p.frames}
