"""Phase 3: ffmpeg helpers (engines/media.py) and the H3 worker's pure rules (engines/h3_worker.py)."""
import subprocess

import pytest

from backend.engines import media
from backend.engines.h3_worker import check_reference_counts, frames_to_cover, label_prompt, legal_frames
from backend.pipelines.adapters import RoutingError

needs_ffmpeg = pytest.mark.skipif(not media.available(), reason="ffmpeg not installed")


def make_clip(path, seconds=5.0, size="320x180", fps=24, audio=True):
    args = ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", f"testsrc=size={size}:rate={fps}:duration={seconds}"]
    if audio:
        args += ["-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}", "-shortest"]
    subprocess.run([*args, "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(path)], check=True)
    return str(path)


def test_legal_frames_snap_to_measured_range():
    assert legal_frames(None) == 124
    assert legal_frames(22) == 124            # below 5 s
    assert legal_frames(124) == 124
    assert legal_frames(125) == 141           # next in 17n+5
    assert legal_frames(1000) == 345          # above 15 s
    assert all((legal_frames(f) - 5) % 17 == 0 for f in range(1, 400))
    assert frames_to_cover(1.0) == 124 and frames_to_cover(6.0) == 158


def test_label_prompt_adds_missing_reference_labels():
    assert label_prompt("a dog runs", ["image", "image"]) == "<Picture 1> <Picture 2> a dog runs"
    assert label_prompt("<Video 1> keep going", ["video", "image"]) == "<Picture 1> <Video 1> keep going"
    assert label_prompt("x", ["video", "audio"]) == "<Video 1> <Audio 1> x"


def test_reference_limits():
    check_reference_counts(["image"] * 9 + ["video"] * 3 + ["audio"] * 3)
    with pytest.raises(RoutingError) as exc:
        check_reference_counts(["image"] * 10)
    assert exc.value.error_code == "profile_limit_violation"
    with pytest.raises(RoutingError) as exc:
        check_reference_counts(["audio"])
    assert exc.value.error_code == "source_asset_required"


@needs_ffmpeg
def test_media_round_trip(tmp_path):
    src = make_clip(tmp_path / "src.mp4")
    p = media.probe(src)
    assert (p.width, p.height, round(p.fps), p.has_audio) == (320, 180, 24, True)
    assert abs(p.frames - 120) <= 1

    t = media.probe(media.tail(src, 48, str(tmp_path / "tail.mp4")))
    assert abs(t.frames - 48) <= 2

    span = media.probe(media.trim(src, 1.0, 2.0, str(tmp_path / "span.mp4")))
    assert abs(span.duration_s - 1.0) < 0.1

    insert = make_clip(tmp_path / "ins.mp4", seconds=1.0, size="640x360", audio=False)
    spliced = media.probe(media.splice(src, 1.0, 2.0, insert, str(tmp_path / "spliced.mp4")))
    assert (spliced.width, spliced.height, spliced.has_audio) == (320, 180, True)
    assert abs(spliced.duration_s - 5.0) < 0.15

    up = media.probe(media.upscale(src, 2.0, str(tmp_path / "up.mp4")))
    assert (up.width, up.height) == (640, 360)

    png = media.frame_at(src, 0, str(tmp_path / "last.png"), last=True)
    from PIL import Image

    assert Image.open(png).size == (320, 180)


@needs_ffmpeg
def test_probe_rejects_non_video(tmp_path):
    bad = tmp_path / "x.mp4"
    bad.write_bytes(b"not a video")
    with pytest.raises(media.MediaError):
        media.probe(str(bad))
