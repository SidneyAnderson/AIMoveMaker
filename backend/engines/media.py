"""ffmpeg helpers for the H3 core operations (v1.5 Section B4 fallbacks; v1.4 A19.2).

Everything here shells out to the system ffmpeg / ffprobe (Ubuntu package `ffmpeg`), so the API venv and the GPU
worker share it and the unit tests run without a GPU. Outputs are H.264 + AAC MP4 at the input's frame rate.
"""
import json
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path


class MediaError(RuntimeError):
    pass


@dataclass
class Probe:
    width: int
    height: int
    fps: float
    frames: int
    duration_s: float
    has_audio: bool


def _run(args: list[str]) -> str:
    try:
        proc = subprocess.run(args, check=True, capture_output=True, text=True)
    except FileNotFoundError as exc:
        raise MediaError(f"{args[0]} is not installed") from exc
    except subprocess.CalledProcessError as exc:
        tail = (exc.stderr or "").strip().splitlines()[-3:]
        raise MediaError(f"{args[0]} failed: {' | '.join(tail)}") from exc
    return proc.stdout


def _rate(value: str) -> float:
    num, _, den = (value or "0/1").partition("/")
    return float(num) / float(den or 1) if float(den or 1) else 0.0


def probe(path: str) -> Probe:
    out = json.loads(_run(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)]))
    video = next((s for s in out.get("streams", []) if s.get("codec_type") == "video"), None)
    if video is None:
        raise MediaError(f"{Path(path).name} has no video stream")
    fps = _rate(video.get("avg_frame_rate")) or _rate(video.get("r_frame_rate"))
    duration = float(video.get("duration") or out.get("format", {}).get("duration") or 0)
    frames = int(video.get("nb_frames") or round(duration * fps))
    return Probe(width=int(video["width"]), height=int(video["height"]), fps=fps, frames=frames,
                 duration_s=duration, has_audio=any(s.get("codec_type") == "audio" for s in out["streams"]))


_ENC = ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "16", "-preset", "medium",
        "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2"]


def _with_audio(src: str, work: Path) -> str:
    """Concatenation needs an audio stream on every piece; add silence where a piece has none."""
    if probe(src).has_audio:
        return src
    out = work / f"{Path(src).stem}_a{len(list(work.iterdir()))}.mp4"
    _run(["ffmpeg", "-y", "-v", "error", "-i", src, "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo",
          "-shortest", "-map", "0:v", "-map", "1:a", *_ENC, str(out)])
    return str(out)


def trim(src: str, start_s: float, end_s: float | None, out: str) -> str:
    """Frame-accurate cut (re-encode) of [start_s, end_s). end_s None means to the end."""
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    args = ["ffmpeg", "-y", "-v", "error", "-i", src, "-ss", f"{max(0.0, start_s):.4f}"]
    if end_s is not None:
        args += ["-to", f"{end_s:.4f}"]
    _run([*args, *_ENC, out])
    return out


def tail(src: str, frames: int, out: str) -> str:
    """The last `frames` frames of a shot (the continuation reference)."""
    p = probe(src)
    start = max(0.0, (p.frames - frames) / p.fps) if p.fps else 0.0
    return trim(src, start, None, out)


def frame_at(src: str, t_s: float, out_png: str, last: bool = False) -> str:
    """One frame as PNG: at t_s, or the final frame when last=True."""
    Path(out_png).parent.mkdir(parents=True, exist_ok=True)
    if last:
        _run(["ffmpeg", "-y", "-v", "error", "-sseof", "-0.5", "-i", src, "-update", "1", "-frames:v", "1",
              "-q:v", "1", out_png])  # keeps overwriting, so the file ends as the final decoded frame
    else:
        _run(["ffmpeg", "-y", "-v", "error", "-ss", f"{max(0.0, t_s):.4f}", "-i", src, "-frames:v", "1", out_png])
    return out_png


def concat(pieces: list[str], out: str, size: tuple[int, int] | None = None, fps: float | None = None) -> str:
    """Join clips end to end (re-encode, audio kept). All pieces are scaled to `size` / `fps` (defaults: first piece).

    Each piece's audio is cut (or padded) to its picture's length first. An AAC track runs a little past its last
    video frame (encoder padding, about 20 ms), and the concat filter starts the next piece after the longer stream,
    so without this the picture slips by part of a frame at every cut: 18 shots drifted 4 frames (December 19, 2026)
    and pushed the end title past the timeline's end."""
    if not pieces:
        raise MediaError("nothing to concatenate")
    first = probe(pieces[0])
    w, h = size or (first.width, first.height)
    rate = fps or first.fps or 24
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        inputs = [_with_audio(p, work) for p in pieces]
        args = ["ffmpeg", "-y", "-v", "error"]
        for p in inputs:
            args += ["-i", p]
        chains, labels = [], ""
        for i, src in enumerate(inputs):
            info = probe(src)
            picture_s = info.frames / info.fps if info.fps and info.frames else info.duration_s
            chains.append(f"[{i}:v]scale={w}:{h}:flags=lanczos,setsar=1,fps={rate},format=yuv420p[v{i}]")
            chains.append(f"[{i}:a]aformat=sample_rates=48000:channel_layouts=stereo,"
                          f"apad,atrim=duration={picture_s:.6f},asetpts=PTS-STARTPTS[a{i}]")
            labels += f"[v{i}][a{i}]"
        graph = ";".join(chains) + f";{labels}concat=n={len(inputs)}:v=1:a=1[v][a]"
        _run([*args, "-filter_complex", graph, "-map", "[v]", "-map", "[a]", *_ENC, out])
    return out


def splice(src: str, in_s: float, out_s: float, insert: str, out: str) -> str:
    """Replace [in_s, out_s) of `src` with `insert` (edit_shot)."""
    p = probe(src)
    with tempfile.TemporaryDirectory() as tmp:
        pieces = []
        if in_s > 0:
            pieces.append(trim(src, 0, in_s, f"{tmp}/head.mp4"))
        pieces.append(insert)
        if out_s < p.duration_s - 1 / max(p.fps, 1):
            pieces.append(trim(src, out_s, None, f"{tmp}/tail.mp4"))
        return concat(pieces, out, size=(p.width, p.height), fps=p.fps)


def fit_duration(src: str, seconds: float, out: str) -> str:
    """Cut a render down to the span it replaces (H3 renders at least 124 frames, v1.5 B3-03)."""
    return trim(src, 0, seconds, out)


def upscale(src: str, factor: float, out: str) -> str:
    """Lanczos spatial upscale; the finishing fallback when no spatial upscaler is registered (v1.5 B4)."""
    p = probe(src)
    w, h = int(round(p.width * factor / 2) * 2), int(round(p.height * factor / 2) * 2)
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    _run(["ffmpeg", "-y", "-v", "error", "-i", src, "-vf", f"scale={w}:{h}:flags=lanczos", *_ENC, out])
    return out


def scale_to(src: str, width: int, height: int, out: str) -> str:
    """Lanczos resize to an exact size (Stage-2 spatial fallback, PREVIEW-05)."""
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    _run(["ffmpeg", "-y", "-v", "error", "-i", src, "-vf", f"scale={width}:{height}:flags=lanczos,setsar=1",
          *_ENC, out])
    return out


def mux_audio(video: str, audio: str, out: str) -> str:
    """Replace a clip's soundtrack with `audio`, padded with silence or cut to the video's length (GEN-H3-06
    mux_only fallback; A9.4 silence padding)."""
    p = probe(video)
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    _run(["ffmpeg", "-y", "-v", "error", "-i", video, "-i", audio, "-filter_complex",
          f"[1:a]aformat=sample_rates=48000:channel_layouts=stereo,apad,atrim=0:{p.duration_s:.4f}[a]",
          "-map", "0:v", "-map", "[a]", "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", out])
    return out


def extract_audio(src: str, out: str, rate: int = 16000) -> str:
    """Mono WAV at `rate` for speech models (Whisper and Qwen3 take 16 kHz)."""
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    _run(["ffmpeg", "-y", "-v", "error", "-i", src, "-vn", "-ac", "1", "-ar", str(rate), "-c:a", "pcm_s16le", out])
    return out


def audio_duration(src: str) -> float:
    out = json.loads(_run(["ffprobe", "-v", "error", "-show_format", "-of", "json", str(src)]))
    return float(out.get("format", {}).get("duration") or 0)


def available() -> bool:
    return bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))
