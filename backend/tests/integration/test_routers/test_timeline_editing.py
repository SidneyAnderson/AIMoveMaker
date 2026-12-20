"""Timeline editing (December 13, 2026): moving clips between tracks, splitting, in-points, shot volume and fades,
and an export that keeps timeline time (gaps play as black and silence)."""
import subprocess

import numpy as np
import pytest

from backend.engines import media
from backend.finishing import RenderClip, place_on_timeline, render_timeline, shot_audio_filter
from backend.models.audio_clip import AudioClip
from backend.models.track import Track
from backend.models.video_clip import VideoClip
from backend.tests.integration.test_routers.test_phase3_operations import _asset, _clip, _err, _png, _setup
from backend.tests.unit.test_services.test_media_and_worker import make_clip


async def _tracks(db_session, env):
    v2 = Track(timeline_id=env.tl_id, type="video", name="V2", order=1)
    a1 = Track(timeline_id=env.tl_id, type="audio", name="A1", order=2)
    db_session.add_all([v2, a1])
    await db_session.commit()
    return v2, a1


@pytest.mark.asyncio
async def test_moves_stay_on_tracks_of_their_kind(client, db_session, h3_profile, tmp_path, monkeypatch, dispatched):
    env = await _setup(client, db_session, h3_profile, tmp_path, monkeypatch)
    v2, a1 = await _tracks(db_session, env)
    clip = await _clip(client, env, core_operation="generate_shot", start_ms=0, end_ms=2000)
    url = f"/api/projects/{env.pid}/videoclips/{clip['id']}"

    resp = await client.patch(url, json={"track_id": a1.id})
    assert resp.status_code == 422 and _err(resp) == "track_type_mismatch"
    resp = await client.patch(url, json={"start_ms": 1000, "end_ms": 1020})
    assert resp.status_code == 422 and _err(resp) == "validation_error"
    resp = await client.patch(url, json={"source_in_ms": -5})
    assert resp.status_code == 422
    resp = await client.patch(url, json={"fade_in_ms": 1500, "fade_out_ms": 1500})
    assert resp.status_code == 422

    resp = await client.patch(url, json={"track_id": v2.id, "start_ms": 30000, "end_ms": 32000, "source_in_ms": 250,
                                         "volume": 0.5, "fade_in_ms": 200, "fade_out_ms": 300})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert (body["track_id"], body["start_ms"], body["source_in_ms"], body["volume"]) == (v2.id, 30000, 250, 0.5)
    assert (body["fade_in_ms"], body["fade_out_ms"]) == (200, 300)
    timeline = (await client.get(f"/api/projects/{env.pid}/timeline/")).json()
    assert timeline["duration_ms"] >= 32000

    # a track on another project's timeline is refused
    other = await _setup(client, db_session, h3_profile, tmp_path / "other", monkeypatch)
    resp = await client.patch(url, json={"track_id": other.track_id})
    assert resp.status_code == 422 and _err(resp) == "track_not_in_project"


@pytest.mark.asyncio
async def test_split_cuts_one_take_in_two(client, db_session, h3_profile, tmp_path, monkeypatch, dispatched):
    env = await _setup(client, db_session, h3_profile, tmp_path, monkeypatch)
    _, a1 = await _tracks(db_session, env)
    asset = await _asset(db_session, env.pid, make_clip(tmp_path / "a.mp4", seconds=4), kind="video",
                         subtype="clip", mime="video/mp4")
    clip = await _clip(client, env, core_operation="generate_shot", start_ms=1000, end_ms=5000,
                       positive_prompt="a lighthouse")
    row = await db_session.get(VideoClip, clip["id"])
    row.output_asset_id, row.source_in_ms, row.fade_in_ms, row.fade_out_ms = asset, 100, 200, 300
    await db_session.commit()
    split = f"/api/projects/{env.pid}/timeline/split"

    resp = await client.post(split, json={"kind": "video", "clip_id": clip["id"], "at_ms": 1010})
    assert resp.status_code == 422 and _err(resp) == "split_out_of_range"
    resp = await client.post(split, json={"kind": "video", "clip_id": clip["id"], "at_ms": 2500})
    assert resp.status_code == 200, resp.text
    out = resp.json()
    left = (await client.get(f"/api/projects/{env.pid}/videoclips/{out['left_id']}")).json()
    right = (await client.get(f"/api/projects/{env.pid}/videoclips/{out['right_id']}")).json()
    assert (left["start_ms"], left["end_ms"], left["fade_in_ms"], left["fade_out_ms"]) == (1000, 2500, 200, 0)
    assert (right["start_ms"], right["end_ms"], right["fade_in_ms"], right["fade_out_ms"]) == (2500, 5000, 0, 300)
    assert right["source_in_ms"] == 100 + 1500 and left["source_in_ms"] == 100
    assert right["output_asset_id"] == left["output_asset_id"] == asset
    assert right["positive_prompt"] == "a lighthouse" and right["track_id"] == env.track_id
    assert right["order"] > left["order"]

    audio = AudioClip(track_id=a1.id, start_ms=0, end_ms=6000, order=0, subtype="music", trim_in_ms=400, params={})
    db_session.add(audio)
    await db_session.commit()
    resp = await client.post(split, json={"kind": "audio", "clip_id": audio.id, "at_ms": 2000})
    assert resp.status_code == 200, resp.text
    right_audio = (await client.get(f"/api/projects/{env.pid}/audioclips/{resp.json()['right_id']}")).json()
    assert (right_audio["start_ms"], right_audio["end_ms"], right_audio["trim_in_ms"]) == (2000, 6000, 2400)

    resp = await client.post(split, json={"kind": "title", "clip_id": audio.id, "at_ms": 2000})
    assert resp.status_code == 422


def test_placement_and_shot_audio_filter():
    clips = place_on_timeline([RenderClip(path="a", start_ms=0, end_ms=2000),
                               RenderClip(path="b", start_ms=3000, end_ms=4000),
                               RenderClip(path="c", start_ms=3500, end_ms=5000)])
    assert [c.gap_before_ms for c in clips] == [0, 1000, 0]
    plain = shot_audio_filter(RenderClip(path="a", start_ms=0, end_ms=2000), 2.0)
    assert plain == "aresample=48000,aformat=channel_layouts=stereo"
    shaped = shot_audio_filter(RenderClip(path="a", start_ms=0, end_ms=2000, volume=0.5, fade_in_ms=250,
                                          fade_out_ms=500), 2.0)
    assert "afade=t=in:st=0:d=0.250" in shaped and "afade=t=out:st=1.500:d=0.500" in shaped
    assert shaped.endswith("volume=0.500")


def _mean_luma(path, at_s):
    raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{at_s}", "-i", path, "-frames:v", "1", "-vf",
                          "scale=32:18", "-f", "rawvideo", "-pix_fmt", "gray", "-"], capture_output=True,
                         check=True).stdout
    return float(np.frombuffer(raw, np.uint8).mean())


@pytest.mark.skipif(not media.available(), reason="ffmpeg not installed")
def test_export_keeps_timeline_time_and_in_points(tmp_path):
    white = tmp_path / "white.mp4"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "color=c=white:s=320x180:r=24:d=2",
                    "-pix_fmt", "yuv420p", str(white)], check=True)
    ramp = tmp_path / "ramp.mp4"  # black for 1 s, then white: an in-point of 1 s starts on white
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "color=c=black:s=320x180:r=24:d=1",
                    "-f", "lavfi", "-i", "color=c=white:s=320x180:r=24:d=2", "-filter_complex",
                    "[0][1]concat=n=2:v=1:a=0", "-pix_fmt", "yuv420p", str(ramp)], check=True)
    clips = place_on_timeline([
        RenderClip(path=str(white), start_ms=0, end_ms=1000),
        RenderClip(path=str(ramp), start_ms=2000, end_ms=3000, source_in_ms=1000),
    ])
    out = tmp_path / "export.mp4"
    info = render_timeline(clips, [], str(out), size=(320, 180), fps=24)
    assert abs(info["duration_s"] - 3.0) < 0.15, info      # 1 s shot, 1 s gap, 1 s shot
    assert _mean_luma(str(out), 0.5) > 200                  # first shot
    assert _mean_luma(str(out), 1.5) < 30                   # the gap is black
    assert _mean_luma(str(out), 2.5) > 200                  # second shot starts at its in-point (white)



def test_export_is_frame_exact_when_shot_audio_runs_long(tmp_path):
    """Each shot's AAC runs a little past its last frame. The join must cut the audio to the picture, or every cut
    slips part of a frame (18 three-second shots came out 1444 frames, not 1440, December 19, 2026)."""
    clips = []
    for i in range(6):
        src = tmp_path / f"s{i}.mp4"
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "color=c=gray:s=320x180:r=24:d=5.1667",
                        "-f", "lavfi", "-i", "sine=f=440:r=44100:d=5.2", "-pix_fmt", "yuv420p", "-c:a", "aac",
                        str(src)], check=True)
        clips.append(RenderClip(path=str(src), start_ms=i * 3000, end_ms=(i + 1) * 3000))
    out = tmp_path / "export.mp4"
    render_timeline(place_on_timeline(clips), [], str(out), size=(320, 180), fps=24)
    frames = subprocess.run(["ffprobe", "-v", "error", "-count_frames", "-select_streams", "v",
                             "-show_entries", "stream=nb_read_frames", "-of", "csv=p=0", str(out)],
                            capture_output=True, text=True, check=True).stdout.strip()
    assert int(frames) == 6 * 72, frames

@pytest.mark.asyncio
async def test_forced_audio_row_takes_this_projects_audio(client, db_session, h3_profile, tmp_path, monkeypatch,
                                                          dispatched):
    """The shot panel's forced-audio row (December 17, 2026): the mode is one of three, the file is audio in the
    project, and an uploaded file keeps its name and length so the row can show them."""
    env = await _setup(client, db_session, h3_profile, tmp_path, monkeypatch)
    clip = await _clip(client, env, core_operation="generate_shot", start_ms=0, end_ms=2000)
    url = f"/api/projects/{env.pid}/videoclips/{clip['id']}"

    wav = tmp_path / "line one.wav"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=330:duration=3", str(wav)],
                   check=True)
    with open(wav, "rb") as f:
        resp = await client.post(f"/api/projects/{env.pid}/assets/", files={"file": ("line one.wav", f, "audio/wav")})
    assert resp.status_code == 201, resp.text
    audio = resp.json()
    assert audio["type"] == "audio" and audio["label"] == "line one.wav" and 2900 <= audio["duration_ms"] <= 3100
    picture = await _asset(db_session, env.pid, _png(tmp_path / "x.png"), kind="image", subtype="still", mime="image/png")
    other = await _setup(client, db_session, h3_profile, tmp_path / "other", monkeypatch)
    foreign = await _asset(db_session, other.pid, wav, kind="audio", subtype="music", mime="audio/wav")

    resp = await client.patch(url, json={"force_audio_mode": "loud"})
    assert resp.status_code == 422 and _err(resp) == "invalid_force_audio_mode"
    for asset_id in (picture, foreign, "no-such-asset"):
        resp = await client.patch(url, json={"force_audio_mode": "mux_only", "force_audio_asset_id": asset_id})
        assert resp.status_code == 422 and _err(resp) == "force_audio_not_audio", asset_id

    resp = await client.patch(url, json={"force_audio_mode": "latent_lock", "force_audio_asset_id": audio["id"]})
    assert resp.status_code == 200, resp.text
    assert (resp.json()["force_audio_mode"], resp.json()["force_audio_asset_id"]) == ("latent_lock", audio["id"])
    resp = await client.patch(url, json={"force_audio_mode": "off"})
    assert resp.status_code == 200 and resp.json()["force_audio_mode"] == "off"
