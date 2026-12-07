"""Phase 5 seam finishing and timeline render (PRD addendum v1.4 A10.6) with real ffmpeg, no GPU."""
import json
import subprocess

import numpy as np
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from backend.engines import media
from backend.finishing import grade_filter, transition_filter, validate_seam_grade, validate_seam_transition
from backend.models.asset import Asset
from backend.models.audio_clip import AudioClip
from backend.models.job import Job
from backend.models.track import Track
from backend.models.video_clip import VideoClip
from backend.tasks.finishing_tasks import execute_render
from backend.tests.integration.test_routers.test_phase3_operations import _asset, _clip, _err, _setup
from backend.tests.unit.test_services.test_media_and_worker import make_clip

pytestmark = pytest.mark.skipif(not media.available(), reason="ffmpeg not installed")


def _frames(path, size=(160, 90)):
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-vf", f"scale={size[0]}:{size[1]}", "-f", "rawvideo",
                          "-pix_fmt", "gray", "-"], capture_output=True, check=True).stdout
    return np.frombuffer(raw, np.uint8).reshape(-1, size[1], size[0]).astype(np.float32)


def _sharpness(frame):
    return float(np.abs(np.diff(frame, axis=1)).mean() + np.abs(np.diff(frame, axis=0)).mean())


def test_filters_build_and_run(tmp_path):
    grade = {"enabled": True, "shadows": 0.5, "highlights": -0.3, "contrast": 0.4, "warmth": 0.6, "details": 0.5}
    vf = grade_filter(grade)
    assert vf.startswith("curves=") and "eq=contrast=1.200" in vf and "colorbalance=" in vf and "unsharp=" in vf
    assert grade_filter({"enabled": False, "contrast": 1}) is None and grade_filter({"contrast": 0}) is None
    assert validate_seam_grade({"warmth": 2}) and validate_seam_grade({"applied_to": "left"})
    assert validate_seam_transition({"type": "wipe"}) and not validate_seam_transition(
        {"type": "blur_zoom", "duration_frames": 8, "blur_amount": 0.5, "zoom_amount": 0.5})
    tr = {"type": "blur_zoom", "duration_frames": 12, "blur_amount": 1, "zoom_amount": 1, "glow": 0.5}
    src = make_clip(tmp_path / "s.mp4", seconds=2)
    for side in ("in", "out"):
        chain = ",".join(filter(None, [vf, transition_filter(tr, side, 2.0, 24, (320, 180))]))
        out = tmp_path / f"{side}.mp4"
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", src, "-vf", chain, str(out)], check=True)
        assert abs(media.probe(str(out)).frames - 48) <= 1


async def _two_clips(client, db_session, env, tmp_path):
    a = await _asset(db_session, env.pid, make_clip(tmp_path / "a.mp4", seconds=2), kind="video", subtype="clip",
                     mime="video/mp4")
    b = await _asset(db_session, env.pid, make_clip(tmp_path / "b.mp4", seconds=2, size="320x180"), kind="video",
                     subtype="clip", mime="video/mp4")
    first = await _clip(client, env, core_operation="generate_shot", start_ms=0, end_ms=2000)
    second = await _clip(client, env, core_operation="generate_shot", start_ms=2000, end_ms=4000)
    for cid, aid in ((first["id"], a), (second["id"], b)):
        row = await db_session.get(VideoClip, cid)
        row.output_asset_id = aid
    await db_session.commit()
    return first, second


@pytest.mark.asyncio
async def test_seam_rules_preview_and_preflight(client, db_session, h3_profile, tmp_path, monkeypatch, dispatched):
    env = await _setup(client, db_session, h3_profile, tmp_path, monkeypatch)
    first, second = await _two_clips(client, db_session, env, tmp_path)
    base = f"/api/projects/{env.pid}/videoclips"
    grade = {"enabled": True, "warmth": 0.8, "contrast": 0.3, "applied_to": "incoming"}

    resp = await client.patch(f"{base}/{first['id']}", json={"seam_grade": grade})
    assert resp.status_code == 422 and _err(resp) == "seam_not_applicable"
    resp = await client.patch(f"{base}/{second['id']}", json={"seam_grade": {**grade, "warmth": 3}})
    assert resp.status_code == 422 and _err(resp) == "profile_limit_violation"
    resp = await client.patch(f"{base}/{second['id']}", json={
        "seam_grade": grade, "seam_transition": {"type": "blur_zoom", "duration_frames": 12, "blur_amount": 1,
                                                 "zoom_amount": 1, "glow": 0}})
    assert resp.status_code == 200 and resp.json()["seam_transition"]["type"] == "blur_zoom"

    # A10.6: A/B the outgoing last and incoming first frames; the graded preview follows unsaved sliders
    prev = (await client.post(f"{base}/{second['id']}/seam-preview", json={})).json()
    assert prev["outgoing_clip_id"] == first["id"]
    assert all(prev[k].startswith("data:image/jpeg;base64,") for k in
               ("outgoing_last", "incoming_first", "incoming_first_graded"))
    assert prev["incoming_first_graded"] != prev["incoming_first"]
    cold = (await client.post(f"{base}/{second['id']}/seam-preview",
                              json={"grade": {"enabled": True, "warmth": -0.8}})).json()
    assert cold["incoming_first_graded"] not in (prev["incoming_first_graded"], prev["incoming_first"])
    resp = await client.post(f"{base}/{first['id']}/seam-preview", json={})
    assert resp.status_code == 422 and _err(resp) == "seam_not_applicable"

    # EDIT-06 preflight: unrendered, stale, ungraded continuation seam
    third = await _clip(client, env, core_operation="generate_shot", start_ms=4000, end_ms=9167)
    row = await db_session.get(VideoClip, third["id"])
    row.stale, row.seam_grade_required = True, True
    await db_session.commit()
    pre = (await client.get(f"/api/projects/{env.pid}/render-preflight")).json()
    codes = {(w["code"], w["clip_id"]) for w in pre["warnings"]}
    assert {("unrendered_clip", third["id"]), ("stale_continuation", third["id"]),
            ("seam_ungraded", third["id"])} <= codes and pre["clips"] == 3
    resp = await client.post(f"/api/projects/{env.pid}/render", json={"block_on_stale": True})
    assert resp.status_code == 409 and _err(resp) == "stale_continuation"

    # EDIT-05: unknown upscaler model is missing; no model uses the labeled lanczos fallback through restore_refine
    resp = await client.post(f"{base}/{second['id']}/spatial-upscale", json={"target_h": 1080, "model_id": "nope"})
    assert resp.status_code == 409 and _err(resp) == "missing_model_piece"
    resp = await client.post(f"{base}/{second['id']}/spatial-upscale", json={"target_h": 1080})
    assert resp.status_code == 202, resp.text
    assert dispatched[-1]["args"][2] == "restore_refine" and dispatched[-1]["args"][3]["options"][
        "upscale_target_h"] == 1080


@pytest.mark.asyncio
async def test_timeline_render_with_seam(client, db_session, test_engine, h3_profile, tmp_path, monkeypatch,
                                         dispatched):
    env = await _setup(client, db_session, h3_profile, tmp_path, monkeypatch)
    first, second = await _two_clips(client, db_session, env, tmp_path)
    base = f"/api/projects/{env.pid}/videoclips"
    await client.patch(f"{base}/{second['id']}", json={"seam_transition": {
        "type": "blur_zoom", "duration_frames": 12, "blur_amount": 1, "zoom_amount": 1, "glow": 0}})
    # music bed on an audio track, 0.5 s in
    music = tmp_path / "music.m4a"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=330:duration=3", str(music)],
                   check=True)
    mid = await _asset(db_session, env.pid, music, kind="audio", subtype="music", mime="audio/mp4")
    a_track = Track(timeline_id=env.tl_id, type="audio", name="Music", order=3)
    db_session.add(a_track)
    await db_session.commit()
    db_session.add(AudioClip(track_id=a_track.id, start_ms=500, end_ms=3500, order=0, subtype="music",
                             output_asset_id=mid, params={}, volume=0.5))
    await db_session.commit()

    resp = await client.post(f"/api/projects/{env.pid}/render", json={"resolution": "1024x576"})
    assert resp.status_code == 202, resp.text
    sent = dispatched[-1]
    assert (sent["task"], sent["queue"]) == ("finishing.render_timeline", "default")
    with Session(create_engine(str(test_engine.url).replace("+aiosqlite", ""))) as s:
        out = execute_render(s, *sent["args"])
    assert out["status"] == "done" and (out["width"], out["height"]) == (1024, 576)
    assert abs(out["duration_s"] - 4.0) < 0.15
    asset = await db_session.get(Asset, out["asset_id"])
    streams = json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-of", "json",
                                         asset.storage_path], capture_output=True, text=True).stdout)["streams"]
    audio = next(st for st in streams if st["codec_type"] == "audio")
    assert (audio["sample_rate"], audio["channels"]) == ("48000", 2)  # EDIT-07

    # A10.6: blur and zoom across the boundary (frames 42 to 53 at 24 fps) and not mid-clip
    frames = _frames(asset.storage_path)
    ref = [_sharpness(f) for f in _frames(str(tmp_path / "a.mp4"), (160, 90))]
    assert _sharpness(frames[47]) < 0.85 * ref[47]  # measured about 0.75 at this test size
    assert abs(_sharpness(frames[20]) - ref[20]) < 0.25 * ref[20]
    job = (await db_session.execute(__import__("sqlalchemy").select(Job).where(Job.id == sent["args"][0]))).scalar_one()
    await db_session.refresh(job)
    assert job.route_trace["audio_clips"] == 1 and job.route_trace["clips"] == 2


@pytest.mark.asyncio
async def test_export_at_the_h3_canvas_size(client, db_session, test_engine, h3_profile, tmp_path, monkeypatch,
                                            dispatched):
    """1344x768 is the v1.6 H3 project canvas; exporting at it keeps the shots' own pixels (NaughtyList run)."""
    env = await _setup(client, db_session, h3_profile, tmp_path, monkeypatch)
    await _two_clips(client, db_session, env, tmp_path)
    resp = await client.post(f"/api/projects/{env.pid}/render", json={"resolution": "1344x768"})
    assert resp.status_code == 202, resp.text
    sent = dispatched[-1]
    with Session(create_engine(str(test_engine.url).replace("+aiosqlite", ""))) as s:
        out = execute_render(s, *sent["args"])
    assert out["status"] == "done" and (out["width"], out["height"]) == (1344, 768)
    dry = await client.post(f"/api/projects/{env.pid}/rerender", json={"resolution": "1344x768", "dry_run": True})
    assert dry.status_code == 202, dry.text
