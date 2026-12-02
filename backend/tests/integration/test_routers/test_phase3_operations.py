"""Phase 3: the five H3 core operations end to end with a fake GPU runtime (BUILD_GUIDE Phase 3; v1.5 B4 to B6).

The API plans and dispatches; the test then runs the gpu_h3 task body (h3_tasks.execute_job) the way the worker
would, with a runtime that writes small real MP4s through ffmpeg instead of rendering on a GPU.
"""
import os
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from backend.engines import h3_worker, media
from backend.models.asset import Asset
from backend.models.audio_clip import AudioClip
from backend.models.job import Job
from backend.models.project_member import ProjectMember
from backend.models.timeline import Timeline
from backend.models.track import Track
from backend.models.video_clip import VideoClip
from backend.pipelines.adapters.gates import refresh_gates
from backend.tasks.h3_tasks import execute_job
from backend.tests.conftest import act_as, make_user, seed_h3_pack
from backend.tests.unit.test_services.test_media_and_worker import make_clip

pytestmark = pytest.mark.skipif(not media.available(), reason="ffmpeg not installed")


def fake_runtime(log: list):
    class Runtime:
        def __init__(self, ckpts):
            self.ckpts = ckpts
            self.loras = []

        def load(self):
            return 1.5

        def set_loras(self, loras):
            self.loras = loras
            return {}

        def render(self, prompt, *, frames, width, height, steps, seed, first_frame=None, last_frame=None,
                   references=None):
            log.append({"partition": self.ckpts.partition, "prompt": prompt, "frames": frames, "steps": steps,
                        "seed": seed, "first": first_frame is not None, "last": last_frame is not None,
                        "refs": references, "loras": list(self.loras), "ckpt": self.ckpts.transformer_ckpt})
            return SimpleNamespace(frames=frames, audio=object(), sample_rate=48000, seconds=0.2,
                                   peak_reserved_gb=27.53 if self.ckpts.partition == "ref2va" else 24.62)

        def save_mp4(self, out, path, fps=24):
            return make_clip(path, seconds=out.frames / fps)

        def unload(self):
            pass
    return Runtime


@pytest.fixture
def refs_passthrough(monkeypatch):
    """The dev venv has no diffusers: keep references as (kind, path) after the real limit checks."""
    def _refs(self, items):
        kinds = [k for k, _ in items]
        h3_worker.check_reference_counts(kinds)
        return list(items), kinds
    monkeypatch.setattr(h3_worker.H3Worker, "_refs", _refs)


def _sync(test_engine):
    return Session(create_engine(str(test_engine.url).replace("+aiosqlite", "")))


async def _setup(client, db_session, h3_profile, tmp_path, monkeypatch):
    from backend.config import get_settings

    monkeypatch.setattr(get_settings(), "STORAGE_BASE_PATH", str(tmp_path / "storage"))
    admin = await make_user(db_session)
    engineer = await make_user(db_session, role="user")
    await db_session.commit()
    act_as(admin)
    pid = (await client.post("/api/projects/", json={
        "title": "P3", "core_video_model": "minimax_h3", "workflow_profile_id": h3_profile.id})).json()["id"]
    db_session.add(ProjectMember(project_id=pid, user_id=engineer.id, role="engineer", assigned_by=admin.id))
    tl = (await db_session.execute(select(Timeline).where(Timeline.project_id == pid))).scalar_one()
    track = Track(timeline_id=tl.id, type="video", name="V1", order=0)
    db_session.add(track)
    await db_session.commit()
    await seed_h3_pack(db_session, admin, tmp_path, monkeypatch)
    refresh_gates()
    act_as(engineer)
    return pid, track.id


async def _asset(db_session, pid, path, kind="image", subtype="still", mime="image/png"):
    a = Asset(project_id=pid, type=kind, subtype=subtype, storage_path=str(path), mime_type=mime,
              file_size_bytes=os.path.getsize(path))
    db_session.add(a)
    await db_session.commit()
    return a.id


def _png(path):
    from PIL import Image

    Image.new("RGB", (64, 36), (200, 120, 40)).save(path)
    return path


async def _run_last(test_engine, dispatched, log, **kw):
    sent = dispatched[-1]
    with _sync(test_engine) as s:
        return execute_job(s, *sent["args"], runtime_factory=fake_runtime(log), **kw)


@pytest.mark.asyncio
async def test_seed_hunter_continue_edit_consistent_restore(client, db_session, test_engine, h3_profile, tmp_path,
                                                            monkeypatch, dispatched, refs_passthrough):
    pid, track_id = await _setup(client, db_session, h3_profile, tmp_path, monkeypatch)
    log: list = []

    # generate_shot with Seed Hunter: three previews, no output until one is promoted
    clip = (await client.post(f"/api/projects/{pid}/videoclips/", json={
        "track_id": track_id, "start_ms": 0, "end_ms": 5167, "frames": 124, "core_operation": "generate_shot",
        "positive_prompt": "a lighthouse at dusk", "seed": 7})).json()
    job = await client.post("/api/jobs/", json={"project_id": pid, "type": "video_preview",
                                                "source_entity_type": "videoclip", "source_entity_id": clip["id"]})
    assert job.status_code == 201, job.text
    assert dispatched[-1]["args"][3]["options"]["previews"] == 3
    assert (await _run_last(test_engine, dispatched, log))["status"] == "done"
    assert [c["seed"] for c in log] == [7, 8, 9] and {c["partition"] for c in log} == {"fl2va"}
    assert all(c["steps"] == 4 and c["ckpt"].endswith("transformer-modelopt-nvfp4-turbo4/modelopt_nvfp4.pth")
               for c in log)
    got = (await client.get(f"/api/projects/{pid}/videoclips/{clip['id']}")).json()
    assert len(got["preview_seeds_json"]) == 3 and got["output_asset_id"] is None and got["render_state"] == "done"

    resp = await client.post(f"/api/projects/{pid}/videoclips/{clip['id']}/promote-preview", json={"index": 5})
    assert resp.status_code == 422 and resp.json()["detail"]["error_code"] == "preview_not_found"
    got = (await client.post(f"/api/projects/{pid}/videoclips/{clip['id']}/promote-preview",
                             json={"index": 1})).json()
    assert got["output_asset_id"] == got["preview_seeds_json"][1]["asset_id"] and got["seed"] == 8
    job_row = (await db_session.execute(select(Job).where(Job.id == job.json()["id"]))).scalar_one()
    await db_session.refresh(job_row)
    assert job_row.route_trace["metrics"]["peak_reserved_gb"] == 24.62 and job_row.vram_actual_mb == 24620

    # continue_shot: new clip right after the source, Ref2VA on the source's last 48 frames
    log.clear()
    resp = await client.post(f"/api/projects/{pid}/videoclips/{clip['id']}/continue",
                             json={"prompt": "the light turns on"})
    assert resp.status_code == 201, resp.text
    cont = resp.json()
    assert cont["clip"]["order"] == got["order"] + 1 and cont["clip"]["drift_counter"] == 1
    assert cont["clip"]["source_asset_id"] == got["output_asset_id"] and cont["drift_warning"] is None
    assert (await _run_last(test_engine, dispatched, log))["status"] == "done"
    call = log[-1]
    assert call["partition"] == "ref2va" and call["prompt"].startswith("<Video 1> Continue this shot")
    assert [k for k, _ in call["refs"]] == ["video"] and abs(media.probe(call["refs"][0][1]).frames - 48) <= 2
    cont_job = (await db_session.execute(select(Job).where(Job.id == cont["job"]["id"]))).scalar_one()
    await db_session.refresh(cont_job)
    assert cont_job.route_trace["tool_id"] == "h3.ref2va.continue" and cont_job.route_trace["native"] is True

    # dialogue clone: refused on Generate shot, accepted on the continuation, then used as <Audio 1>
    wav = tmp_path / "voice.m4a"
    import subprocess

    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=220:duration=2", str(wav)],
                   check=True)
    audio_asset = await _asset(db_session, pid, wav, kind="audio", subtype="tts", mime="audio/mp4")
    a_track = Track(timeline_id=(await db_session.get(Track, track_id)).timeline_id, type="audio", name="A1", order=1)
    db_session.add(a_track)
    await db_session.commit()
    voice = AudioClip(track_id=a_track.id, start_ms=0, end_ms=2000, order=0, subtype="tts",
                      output_asset_id=audio_asset, params={})
    db_session.add(voice)
    await db_session.commit()
    resp = await client.post(f"/api/projects/{pid}/audioclips/{voice.id}/dialogue-clone",
                             json={"video_clip_id": clip["id"]})
    assert resp.status_code == 422 and resp.json()["detail"]["error_code"] == "voice_reference_unsupported"
    resp = await client.post(f"/api/projects/{pid}/audioclips/{voice.id}/dialogue-clone",
                             json={"video_clip_id": cont["clip"]["id"]})
    assert resp.status_code == 200 and resp.json()["audio_clip"]["dialogue_cloned"] is True
    await client.post("/api/jobs/", json={"project_id": pid, "type": "video_continuation",
                                          "source_entity_type": "videoclip", "source_entity_id": cont["clip"]["id"]})
    log.clear()
    await _run_last(test_engine, dispatched, log)
    assert [k for k, _ in log[-1]["refs"]] == ["video", "audio"] and "<Audio 1>" in log[-1]["prompt"]

    # edit_shot: the 1 s span is re-rendered at the shortest legal length, trimmed and spliced back
    edit = (await client.post(f"/api/projects/{pid}/videoclips/", json={
        "track_id": track_id, "start_ms": 20000, "end_ms": 25167, "frames": 124, "core_operation": "edit_shot",
        "source_asset_id": got["output_asset_id"], "edit_in_ms": 1000, "edit_out_ms": 2000,
        "positive_prompt": "make it snow"})).json()
    await client.post("/api/jobs/", json={"project_id": pid, "type": "video_generation",
                                          "source_entity_type": "videoclip", "source_entity_id": edit["id"]})
    log.clear()
    assert (await _run_last(test_engine, dispatched, log))["status"] == "done"
    assert log[-1]["frames"] == 124 and log[-1]["prompt"].startswith("<Video 1> Keep the camera")
    out = (await client.get(f"/api/projects/{pid}/videoclips/{edit['id']}")).json()["output_asset_id"]
    src_len = media.probe((await db_session.get(Asset, got["output_asset_id"])).storage_path).duration_s
    out_len = media.probe((await db_session.get(Asset, out)).storage_path).duration_s
    assert abs(out_len - src_len) < 0.2

    # keep_consistent: ordered reference images, labels added to the prompt
    r1 = await _asset(db_session, pid, _png(tmp_path / "r1.png"))
    r2 = await _asset(db_session, pid, _png(tmp_path / "r2.png"))
    kc = (await client.post(f"/api/projects/{pid}/videoclips/", json={
        "track_id": track_id, "start_ms": 30000, "end_ms": 35167, "frames": 124, "core_operation": "keep_consistent",
        "reference_asset_ids": [r1, r2], "positive_prompt": "the same keeper walks the stairs"})).json()
    await client.post("/api/jobs/", json={"project_id": pid, "type": "video_generation",
                                          "source_entity_type": "videoclip", "source_entity_id": kc["id"]})
    log.clear()
    await _run_last(test_engine, dispatched, log)
    assert [k for k, _ in log[-1]["refs"]] == ["image", "image"]
    assert log[-1]["prompt"].startswith("<Picture 1> <Picture 2> the same keeper")

    # Stage 2 reroll-upscale: restore_refine on the promoted output, previous output kept
    resp = await client.post(f"/api/projects/{pid}/videoclips/{clip['id']}/reroll-upscale", json={})
    assert resp.status_code == 201, resp.text
    assert dispatched[-1]["args"][2] == "restore_refine"
    log.clear()
    assert (await _run_last(test_engine, dispatched, log))["status"] == "done" and log == []  # no GPU render
    up = (await client.get(f"/api/projects/{pid}/videoclips/{clip['id']}")).json()
    assert up["params"]["pre_restore_asset_id"] == got["output_asset_id"]
    up_asset = await db_session.get(Asset, up["output_asset_id"])
    await db_session.refresh(up_asset)
    assert (up_asset.width, up_asset.height) == (640, 360)


@pytest.mark.asyncio
async def test_fallback_routes_and_failures(client, db_session, test_engine, h3_profile, tmp_path, monkeypatch,
                                            dispatched, refs_passthrough):
    pid, track_id = await _setup(client, db_session, h3_profile, tmp_path, monkeypatch)
    src = await _asset(db_session, pid, make_clip(tmp_path / "src.mp4", seconds=124 / 24), kind="video",
                       subtype="clip", mime="video/mp4")
    cont = (await client.post(f"/api/projects/{pid}/videoclips/", json={
        "track_id": track_id, "start_ms": 0, "end_ms": 5167, "frames": 124, "core_operation": "continue_shot",
        "source_asset_id": src, "positive_prompt": "go on"})).json()
    await client.post("/api/jobs/", json={"project_id": pid, "type": "video_generation",
                                          "source_entity_type": "videoclip", "source_entity_id": cont["id"]})

    # The worker re-plans: a gate that stopped passing selects the FL2VA last-frame fallback.
    monkeypatch.setattr("backend.pipelines.adapters.h3.gate_passed", lambda gate: False)
    log: list = []
    assert (await _run_last(test_engine, dispatched, log))["status"] == "done"
    assert log[-1]["partition"] == "fl2va" and log[-1]["first"] and log[-1]["refs"] is None
    job = (await db_session.execute(select(Job).where(Job.source_entity_id == cont["id"]))).scalar_one()
    await db_session.refresh(job)
    assert job.route_trace["native"] is False and job.route_trace["tool_id"] == "h3.fl2va.last_frame+ffmpeg_concat"
    out = (await client.get(f"/api/projects/{pid}/videoclips/{cont['id']}")).json()["output_asset_id"]
    assert abs(media.probe((await db_session.get(Asset, out)).storage_path).frames - 123) <= 1  # dup frame dropped

    # A source file that disappeared fails the job with source_asset_required and marks the clip as error.
    os.remove((await db_session.get(Asset, src)).storage_path)
    await client.post("/api/jobs/", json={"project_id": pid, "type": "video_generation",
                                          "source_entity_type": "videoclip", "source_entity_id": cont["id"]})
    result = await _run_last(test_engine, dispatched, [])
    assert result == {"status": "failed", "error_code": "source_asset_required"}
    clip_row = await db_session.get(VideoClip, cont["id"])
    await db_session.refresh(clip_row)
    assert clip_row.render_state == "error"


@pytest.mark.asyncio
async def test_drift_warning_after_long_chain(client, db_session, test_engine, h3_profile, tmp_path, monkeypatch,
                                              dispatched, refs_passthrough):
    pid, track_id = await _setup(client, db_session, h3_profile, tmp_path, monkeypatch)
    src = await _asset(db_session, pid, make_clip(tmp_path / "s.mp4", seconds=124 / 24), kind="video",
                       subtype="clip", mime="video/mp4")
    clip = (await client.post(f"/api/projects/{pid}/videoclips/", json={
        "track_id": track_id, "start_ms": 0, "end_ms": 5167, "frames": 124, "core_operation": "generate_shot"})).json()
    row = await db_session.get(VideoClip, clip["id"])
    row.output_asset_id, row.drift_counter = src, 2
    await db_session.commit()
    resp = (await client.post(f"/api/projects/{pid}/videoclips/{clip['id']}/continue", json={})).json()
    assert resp["clip"]["drift_counter"] == 3 and resp["drift_warning"]["code"] == "continuation_drift"
    resp = await client.post(f"/api/projects/{pid}/videoclips/{clip['id']}/continue", json={"frames": 121})
    assert resp.status_code == 422 and resp.json()["detail"]["error_code"] == "profile_limit_violation"
