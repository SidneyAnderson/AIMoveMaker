"""Trailer features through the API with real ffmpeg and fake TTS: audio upload and mix, callouts burned into
the export, script import (preview first), VO generation with Kokoro, large-group route notes."""
import json
import subprocess

import numpy as np
import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session

from backend.engines import media
from backend.models.asset import Asset
from backend.models.audio_clip import AudioClip
from backend.models.job import Job
from backend.models.keyframe import Keyframe
from backend.models.text_overlay import TextOverlay
from backend.models.video_clip import VideoClip
from backend.tasks.audio_tasks import execute_narration
from backend.tasks.finishing_tasks import execute_render
from backend.tests.integration.test_routers.test_phase3_operations import _err, _setup
from backend.tests.integration.test_routers.test_phase4_media_tools import _tools
from backend.tests.integration.test_routers.test_phase5_finishing import _frames, _two_clips
from backend.tests.unit.test_services.test_trailer_units import BEATS, DIVE, VO_BIBLE

pytestmark = pytest.mark.skipif(not media.available(), reason="ffmpeg not installed")


def _tone(path, seconds=2.0, freq=330):
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", f"sine=frequency={freq}:duration={seconds}",
                    str(path)], check=True)
    return path


def _sync(test_engine):
    return Session(create_engine(str(test_engine.url).replace("+aiosqlite", "")))


@pytest.mark.asyncio
async def test_audio_upload_mix_and_callouts_in_the_export(client, db_session, test_engine, h3_profile, tmp_path,
                                                           monkeypatch, dispatched):
    env = await _setup(client, db_session, h3_profile, tmp_path, monkeypatch)
    await _two_clips(client, db_session, env, tmp_path)
    base = f"/api/projects/{env.pid}/trailer"

    vo = _tone(tmp_path / "vo_b1a.wav", 1.5, 500)
    with open(vo, "rb") as f:
        resp = await client.post(f"{base}/audio/upload", files={"file": ("vo_b1a.wav", f, "audio/wav")},
                                 data={"kind": "vo", "start_ms": "1000", "gain_db": "-3", "fade_in_ms": "100",
                                       "fade_out_ms": "200"})
    assert resp.status_code == 201, resp.text
    vo_clip = resp.json()
    assert vo_clip["kind"] == "vo" and vo_clip["track_name"] == "VO" and abs(vo_clip["gain_db"] + 3) < 0.01
    assert abs(vo_clip["end_ms"] - 2500) < 60 and vo_clip["render_state"] == "done"
    with open(_tone(tmp_path / "pomp.mp3", 4.0, 220), "rb") as f:
        resp = await client.post(f"{base}/audio/upload", files={"file": ("pomp.mp3", f, "audio/mpeg")},
                                 data={"kind": "music", "fade_out_ms": "500"})
    assert resp.status_code == 201, resp.text
    music = resp.json()
    # not audio -> refused
    resp = await client.post(f"{base}/audio/upload", files={"file": ("notes.txt", b"hello", "text/plain")},
                             data={"kind": "sfx"})
    assert resp.status_code == 422
    resp = await client.patch(f"{base}/audio/{music['id']}", json={"gain_db": -6, "trim_in_ms": 250})
    assert resp.status_code == 200 and resp.json()["trim_in_ms"] == 250
    resp = await client.patch(f"{base}/audio/{music['id']}", json={"fade_in_ms": 4000})
    assert resp.status_code == 422
    resp = await client.patch(f"{base}/mix", json={"music_duck_db": 7, "clip_audio_gain_db": -12})
    assert resp.json() == {"clip_audio_gain_db": -12.0, "clip_audio_muted": False, "music_duck_db": 7.0}
    overview = (await client.get(f"{base}/audio")).json()
    assert {t["name"] for t in overview["tracks"]} == {"VO", "Music"}

    resp = await client.post(f"{base}/overlays", json={"text": "HIS EXCELLENCY, THE ENVOY", "start_ms": 500,
                                                       "duration_ms": 1000, "position": "lower_third",
                                                       "style": {"box": True, "box_opacity": 0.9}})
    assert resp.status_code == 201, resp.text
    ov = resp.json()
    bad = await client.post(f"{base}/overlays", json={"text": "x", "start_ms": 0, "duration_ms": 100,
                                                      "position": "sideways"})
    assert bad.status_code == 422
    png = await client.get(f"{base}/overlays/{ov['id']}/preview.png")
    assert png.status_code == 200 and png.content[:4] == b"\x89PNG"

    resp = await client.post(f"/api/projects/{env.pid}/render", json={"resolution": "1024x576"})
    assert resp.status_code == 202, resp.text
    with _sync(test_engine) as s:
        out = execute_render(s, *dispatched[-1]["args"])
    assert out["status"] == "done" and abs(out["duration_s"] - 4.0) < 0.15
    job = await db_session.get(Job, dispatched[-1]["args"][0])
    await db_session.refresh(job)
    assert job.route_trace["audio_clips"] == 2 and job.route_trace["text_overlays"]["overlays"] == 1
    assert abs(job.route_trace["clip_audio_gain"] - 10 ** (-12 / 20)) < 1e-3
    asset = await db_session.get(Asset, out["asset_id"])
    streams = json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-of", "json",
                                         asset.storage_path], capture_output=True, text=True).stdout)["streams"]
    assert any(st["codec_type"] == "audio" for st in streams)
    # The callout is in the lower third during its window and gone after it
    got, ref = _frames(asset.storage_path), _frames(str(tmp_path / "a.mp4"))
    lower = slice(60, 90)
    assert np.abs(got[24][lower] - ref[24][lower]).mean() > 6     # t = 1.0 s, inside 0.5-1.5 s
    assert np.abs(got[44][lower] - ref[44][lower]).mean() < np.abs(got[24][lower] - ref[24][lower]).mean() / 3

    assert (await client.delete(f"{base}/overlays/{ov['id']}")).status_code == 204
    assert (await client.delete(f"{base}/audio/{music['id']}")).status_code == 204


@pytest.mark.asyncio
async def test_script_preview_then_import_vo_generation_and_route_notes(client, db_session, test_engine, h3_profile,
                                                                         tmp_path, monkeypatch, dispatched):
    env = await _setup(client, db_session, h3_profile, tmp_path, monkeypatch)
    base = f"/api/projects/{env.pid}/trailer"
    sources = [{"name": "beats.md", "text": BEATS}, {"name": "vo.md", "text": VO_BIBLE},
               {"name": "dive.md", "text": DIVE, "as_beat": 0, "title": "Exterior dive"}]
    extra = ["Deb", "Sid", "Lance", "Tara", "Jen", "Len", "Kristen", "Nick", "Sierra"]
    resp = await client.post(f"{base}/script/preview", json={"sources": sources, "extra_characters": extra})
    assert resp.status_code == 200, resp.text
    plan = resp.json()
    assert [b["number"] for b in plan["beats"]] == [0, 1, 2] and plan["total_ms"] == 30000
    finale = plan["beats"][2]["shots"][0]
    assert finale["route_note"]["code"] == "large_group_fl2va" and finale["route"].startswith("fl2va")
    # preview creates nothing
    assert (await db_session.execute(select(func.count()).select_from(VideoClip)
                                    .where(VideoClip.track_id == env.track_id))).scalar() == 0
    resp = await client.post(f"{base}/script/preview", json={"sources": [{"name": "x", "text": "no beats here"}]})
    assert resp.status_code == 422 and _err(resp) == "script_unparsed"

    resp = await client.post(f"{base}/script/import", json={"plan": plan})
    assert resp.status_code == 201, resp.text
    created = resp.json()["created"]
    assert len(created["shots"]) == 4 and len(created["keyframes"]) == 4   # 2 dive clips + one per 10 s beat
    assert len(created["vo_clips"]) == 3 and len(created["overlays"]) == 1
    clips = (await db_session.execute(select(VideoClip).where(VideoClip.track_id == env.track_id)
                                      .order_by(VideoClip.start_ms))).scalars().all()
    assert clips[0].params["script_import"]["beat"] == 0 and clips[-1].end_ms == 30000
    assert clips[-1].params["route_note"]["code"] == "large_group_fl2va" and clips[0].frames == 124 and clips[-1].frames == 243
    kf = await db_session.get(Keyframe, clips[0].params["keyframe_id"])
    assert kf.positive_prompt.startswith("Wide establishing")
    title = (await db_session.execute(select(TextOverlay).where(TextOverlay.project_id == env.pid))).scalar_one()
    assert title.source == "script_import" and title.start_ms == 27000
    notes = (await client.get(f"{base}/route-notes")).json()["items"]
    assert len(notes) == 1 and all(n["route"] == "fl2va" for n in notes)

    # VO: refused until a local TTS engine is registered, then one job per unrendered line
    resp = await client.post(f"{base}/vo/generate", json={"all_unrendered": True, "engine": "kokoro"})
    assert resp.status_code == 409 and _err(resp) == "missing_model_piece"
    await _tools(db_session, env, tmp_path, monkeypatch)
    engines = (await client.get(f"{base}/vo/engines")).json()["engines"]
    assert {e["engine"]: e["active"] for e in engines} == {"kokoro": True, "voxcpm2": True}
    resp = await client.post(f"{base}/vo/generate", json={"all_unrendered": True, "engine": "kokoro",
                                                           "voice": "bm_george", "speed": 0.95})
    assert resp.status_code == 202, resp.text
    assert len(resp.json()["jobs"]) == 3
    sent = dispatched[-3]
    assert sent["task"] == "audio.narrate" and sent["args"][1]["engine"] == "kokoro"
    assert sent["args"][1]["voice"] == "bm_george" and sent["args"][1]["fit_clip"] is True
    resp = await client.post(f"{base}/vo/generate", json={"lines": [{"text": "Hi", "start_ms": 0}],
                                                           "engine": "kokoro", "voice_asset_id": "x"})
    assert resp.status_code == 422

    calls = []

    class FakeKokoro:
        sample_rate = 24000
        stage = {"placement": "gpu", "need_gb": 1.1}

        def __init__(self, d, voice=None, speed=1.0):
            calls.append(("kokoro", voice, speed))

        def generate(self, text, voice=None):
            return 0.2 * np.sin(np.linspace(0, 2 * np.pi * 300, 24000 * 3))  # 3.0 s

        def unload(self):
            pass

    with _sync(test_engine) as s:
        out = execute_narration(s, *sent["args"], engine_factory=lambda kind, d, **kw: FakeKokoro(d, **kw))
    assert out["status"] == "done", out
    assert calls == [("kokoro", "bm_george", 0.95)]
    clip = await db_session.get(AudioClip, sent["args"][1]["audio_clip_id"])
    await db_session.refresh(clip)
    assert clip.render_state == "done" and clip.end_ms - clip.start_ms == 3000   # fits the generated line
    job = await db_session.get(Job, sent["args"][0])
    await db_session.refresh(job)
    assert job.route_trace["tool_id"] == "tts.kokoro" and job.route_trace["stage"]["placement"] == "gpu"
