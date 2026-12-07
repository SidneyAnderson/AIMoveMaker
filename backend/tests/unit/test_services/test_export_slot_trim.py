"""Export assembly trims each rendered clip to its timeline slot (December 7, 2026).

H3 frame counts round up to valid lengths, so a rendered shot can run a few frames past its slot. The export must
cut it at end_ms - start_ms so later shots, the VO and the callouts stay on their marks.
"""
import subprocess

import pytest

from backend.engines import media
from backend.finishing import RenderClip, clip_play_seconds, render_timeline


def test_clip_play_seconds_is_the_slot_length():
    slot = RenderClip(path="x.mp4", start_ms=5000, end_ms=10000)
    assert clip_play_seconds(slot, 5.375) == 5.0          # 129 frames at 24 fps for a 5 s slot: trimmed
    assert clip_play_seconds(slot, 4.5) == 4.5            # shorter than its slot: plays to its end
    assert clip_play_seconds(RenderClip(path="x.mp4", start_ms=0, end_ms=0), 3.0) == 3.0  # no slot: whole file


@pytest.mark.skipif(not media.available(), reason="ffmpeg not installed")
def test_render_timeline_trims_overlong_clips(tmp_path):
    clips = []
    for i, color in enumerate(("red", "blue")):
        path = tmp_path / f"c{i}.mp4"
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i",
                        f"color=c={color}:s=320x180:r=24:d=5.375", "-pix_fmt", "yuv420p", str(path)], check=True)
        clips.append(RenderClip(path=str(path), start_ms=i * 2000, end_ms=(i + 1) * 2000))
    out = tmp_path / "export.mp4"
    info = render_timeline(clips, [], str(out), size=(320, 180), fps=24)
    assert abs(info["duration_s"] - 4.0) < 0.15, info     # two 2 s slots, not 2 x 5.375 s
