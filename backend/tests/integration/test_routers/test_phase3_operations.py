"""Phase 3: H3 core operations and Seed Hunter review (PRD addendum v1.4 A9.9; v1.5 B4 to B6).

The API plans and dispatches; the test then runs the gpu_h3 task body (h3_tasks.execute_job) the way the worker
would, with a runtime that writes small real MP4s through ffmpeg instead of rendering on a GPU.
"""
import os
import subprocess
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from backend.engines import h3_worker, media
from backend.models.asset import Asset
from backend.models.audio_clip import AudioClip
from backend.models.job import Job
from backend.models.project import Project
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
                        "seed": seed, "width": width, "height": height, "first": first_frame is not None,
                        "refs": references, "ckpt": self.ckpts.transformer_ckpt})
            return SimpleNamespace(frames=frames, audio=object(), sample_rate=48000, seconds=0.2, size=(width, height),
                                   peak_reserved_gb=27.53 if self.ckpts.partition == "ref2va" else 24.62)

        def save_mp4(self, out, path, fps=24):
            w, h = out.size
            return make_clip(path, seconds=out.frames / fps, size=f"{w // 4}x{h // 4}")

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


def _err(resp) -> str:
    return resp.json()["detail"]["error_code"]


async def _setup(client, db_session, h3_profile, tmp_path, monkeypatch):
    from backend.config import get_settings

    monkeypatch.setattr(get_settings(), "STORAGE_BASE_PATH", str(tmp_path / "storage"))
    admin = await make_user(db_session)
    engineer = await make_user(db_session, role="user")
    creative = await make_user(db_session, role="user")
    await db_session.commit()
    act_as(admin)
    pid = (await client.post("/api/projects/", json={
        "title": "P3", "core_video_model": "minimax_h3", "workflow_profile_id": h3_profile.id})).json()["id"]
    db_session.add_all([ProjectMember(project_id=pid, user_id=engineer.id, role="engineer", assigned_by=admin.id),
                        ProjectMember(project_id=pid, user_id=creative.id, role="creative", assigned_by=admin.id)])
    project = await db_session.get(Project, pid)
    project.state = "eng_active"
    tl = (await db_session.execute(select(Timeline).where(Timeline.project_id == pid))).scalar_one()
    track = Track(timeline_id=tl.id, type="video", name="V1", order=0)
    db_session.add(track)
    await db_session.commit()
    await seed_h3_pack(db_session, admin, tmp_path, monkeypatch)
    refresh_gates()
    act_as(engineer)
    return SimpleNamespace(pid=pid, track_id=track.id, tl_id=tl.id, admin=admin, engineer=engineer,
                           creative=creative)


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


async def _clip(client, env, **fields):
    body = {"track_id": env.track_id, "start_ms": 0, "end_ms": 5167, "frames": 124, **fields}
    resp = await client.post(f"/api/projects/{env.pid}/videoclips/", json=body)
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _run_last(test_engine, dispatched, log):
    sent = dispatched[-1]
    with _sync(test_engine) as s:
        return execute_job(s, *sent["args"], runtime_factory=fake_runtime(log))


async def _get(client, env, clip_id):
    return (await client.get(f"/api/projects/{env.pid}/videoclips/{clip_id}")).json()


async def _job(db_session, job_id):
    row = (await db_session.execute(select(Job).where(Job.id == job_id))).scalar_one()
    await db_session.refresh(row)
    return row


@pytest.mark.asyncio
async def test_previews_promote_and_stage2(client, db_session, test_engine, h3_profile, tmp_path, monkeypatch,
                                           dispatched, refs_passthrough):
    env = await _setup(client, db_session, h3_profile, tmp_path, monkeypatch)
    log: list = []
    clip = await _clip(client, env, core_operation="generate_shot", positive_prompt="a lighthouse at dusk")
    base = f"/api/projects/{env.pid}/videoclips/{clip['id']}"

    resp = await client.post(f"{base}/previews/promote", json={"index": 0})
    assert resp.status_code == 422 and _err(resp) == "preview_not_found"
    resp = await client.post(f"{base}/upscale-latent", json={"spatial_fallback": True})
    assert resp.status_code == 422 and _err(resp) == "preview_not_promoted"

    # v1.6 C13-01: the three-seed preview is gone. A shot renders at the project canvas.
    resp = await client.post(f"{base}/previews", json={"seed": 10})
    assert resp.status_code == 409 and _err(resp) == "capability_unavailable"
    assert (await client.patch(f"{base}", json={"seed": 10})).status_code == 200
    resp = await client.post("/api/jobs/", json={"project_id": env.pid, "type": "video_generation",
                                                 "source_entity_type": "videoclip", "source_entity_id": clip["id"]})
    assert resp.status_code == 201, resp.text
    assert (await _run_last(test_engine, dispatched, log))["status"] == "done"
    assert [c["seed"] for c in log] == [10]
    assert all(c["width"] == 1344 and c["height"] == 768 for c in log)
    got = await _get(client, env, clip["id"])
    assert not got["preview_asset_ids"] and got["output_asset_id"]
    assert "stage1_cache_key" not in got and got["stage1_cached"] is False

    # Stage-2: no latent upscaler, so the Engineer must pick the labeled spatial fallback
    resp = await client.post(f"{base}/upscale-latent", json={})
    assert resp.status_code == 409 and _err(resp) == "missing_model_piece"
    resp = await client.post(f"{base}/upscale-latent", json={"spatial_fallback": True, "seed": 77})
    assert resp.status_code == 202, resp.text
    log.clear()
    assert (await _run_last(test_engine, dispatched, log))["status"] == "done" and log == []  # no GPU render
    job = await _job(db_session, resp.json()["job"]["id"])
    assert job.route_trace["metrics"]["stage2"]["route"] == "spatial_fallback"
    after = await _get(client, env, clip["id"])
    assert after["stage2_seed"] == 77 and not after["preview_asset_ids"]
    up = await db_session.get(Asset, after["output_asset_id"])
    await db_session.refresh(up)
    assert (up.subtype, up.width, up.height) == ("upscaled", 1600, 900)
    stills = (await db_session.execute(select(Asset).where(Asset.job_id == job.id, Asset.type == "image"))
              ).scalars().all()
    assert sorted(a.subtype for a in stills) == ["first_frame", "last_frame"]


@pytest.mark.asyncio
async def test_continuation_drift_reset_and_stale(client, db_session, test_engine, h3_profile, tmp_path, monkeypatch,
                                                  dispatched, refs_passthrough):
    env = await _setup(client, db_session, h3_profile, tmp_path, monkeypatch)
    log: list = []
    src = await _asset(db_session, env.pid, make_clip(tmp_path / "src.mp4", seconds=124 / 24), kind="video",
                       subtype="clip", mime="video/mp4")
    root = await _clip(client, env, core_operation="generate_shot", positive_prompt="a keeper climbs")
    row = await db_session.get(VideoClip, root["id"])
    row.output_asset_id = src
    await db_session.commit()

    resp = await client.post(f"/api/projects/{env.pid}/videoclips/{root['id']}/continue", json={"overlap_frames": 5})
    assert resp.status_code == 422 and _err(resp) == "profile_limit_violation"  # Ref2VA needs 13+ frames

    # A9.9 (overlap as measured, v1.5 B4-03): overlap 22 conditions on the last 22 frames and their audio; the
    # timeline does not repeat the overlap
    resp = await client.post(f"/api/projects/{env.pid}/videoclips/{root['id']}/continue",
                             json={"overlap_frames": 22, "prompt": "he opens the door"})
    assert resp.status_code == 202, resp.text
    c1 = resp.json()["clip"]
    assert (c1["continuation_of_clip_id"], c1["extension_index"], c1["overlap_frames"]) == (root["id"], 1, 22)
    assert c1["start_ms"] == root["end_ms"] and c1["order"] == root["order"] + 1
    assert (await _run_last(test_engine, dispatched, log))["status"] == "done"
    call = log[-1]
    assert call["partition"] == "ref2va" and call["prompt"].startswith("<Video 1> Continue this shot")
    ref = media.probe(call["refs"][0][1])
    assert call["refs"][0][0] == "video" and abs(ref.frames - 22) <= 1 and ref.has_audio
    job = await _job(db_session, resp.json()["job"]["id"])
    assert job.route_trace["tool_id"] == "h3.ref2va.continue" and job.route_trace["native"] is True
    out = await db_session.get(Asset, (await _get(client, env, c1["id"]))["output_asset_id"])
    assert out.subtype == "continuation" and abs(media.probe(out.storage_path).frames - 124) <= 1

    # extensions 2 and 3, then the drift limit (CONT-04)
    parent = c1
    for _ in range(2):
        nxt = (await client.post(f"/api/projects/{env.pid}/videoclips/{parent['id']}/continue", json={})).json()
        await _run_last(test_engine, dispatched, log)
        parent = nxt["clip"]
    assert parent["extension_index"] == 3
    resp = await client.post(f"/api/projects/{env.pid}/videoclips/{parent['id']}/continue", json={})
    assert resp.status_code == 409 and _err(resp) == "drift_limit_reached"
    resp = await client.post(f"/api/projects/{env.pid}/videoclips/{parent['id']}/continue",
                             json={"acknowledge_drift": True})
    assert resp.status_code == 202 and resp.json()["clip"]["drift_ack"] is True
    assert resp.json()["clip"]["extension_index"] == 4

    # A9.9: a pinned-last-frame quality reset makes the still the next continuation's last_frame_asset_id
    still = await _asset(db_session, env.pid, _png(tmp_path / "still.png"))
    resp = await client.post(f"/api/projects/{env.pid}/videoclips/{parent['id']}/quality-reset",
                             json={"method": "pinned_last_frame", "asset_id": still})
    assert resp.status_code == 200, resp.text
    resp = await client.post(f"/api/projects/{env.pid}/videoclips/{parent['id']}/continue", json={})
    assert resp.status_code == 202, resp.text
    reset_clip = resp.json()["clip"]
    assert reset_clip["last_frame_asset_id"] == still and reset_clip["extension_index"] == 1
    log.clear()
    await _run_last(test_engine, dispatched, log)
    assert [k for k, _ in log[-1]["refs"]] == ["video", "image"] and log[-1]["refs"][1][1].endswith("still.png")

    # camera_away: the next segment redraws from the reference sheet (Keep consistent)
    sheet = await _asset(db_session, env.pid, _png(tmp_path / "sheet.png"))
    await client.post(f"/api/projects/{env.pid}/videoclips/{parent['id']}/quality-reset",
                      json={"method": "camera_away", "asset_id": sheet})
    away = (await client.post(f"/api/projects/{env.pid}/videoclips/{parent['id']}/continue", json={})).json()["clip"]
    assert away["core_operation"] == "keep_consistent" and away["reference_asset_ids"] == [sheet]

    # CONT-06: re-rendering a segment flags its descendants stale
    await client.post("/api/jobs/", json={"project_id": env.pid, "type": "video_generation",
                                          "source_entity_type": "videoclip", "source_entity_id": c1["id"]})
    await _run_last(test_engine, dispatched, log)
    lineage = {c["id"]: c for c in (await client.get(f"/api/projects/{env.pid}/videoclips/")).json()["items"]}
    assert lineage[c1["id"]]["stale"] is False
    descendants = [c for c in lineage.values() if c["extension_index"] >= 2 and c["continuation_of_clip_id"]]
    assert descendants and all(c["stale"] for c in descendants)


@pytest.mark.asyncio
async def test_edit_consistent_voice_and_restore(client, db_session, test_engine, h3_profile, tmp_path, monkeypatch,
                                                 dispatched, refs_passthrough):
    env = await _setup(client, db_session, h3_profile, tmp_path, monkeypatch)
    log: list = []
    src = await _asset(db_session, env.pid, make_clip(tmp_path / "src.mp4", seconds=124 / 24), kind="video",
                       subtype="clip", mime="video/mp4")

    # edit_shot: the 1 s span renders at the shortest legal length, is trimmed and spliced back
    edit = await _clip(client, env, core_operation="edit_shot", source_asset_id=src, edit_in_ms=1000,
                       edit_out_ms=2000, positive_prompt="make it snow")
    await client.post("/api/jobs/", json={"project_id": env.pid, "type": "video_generation",
                                          "source_entity_type": "videoclip", "source_entity_id": edit["id"]})
    assert (await _run_last(test_engine, dispatched, log))["status"] == "done"
    assert log[-1]["frames"] == 124 and log[-1]["prompt"].startswith("<Video 1> Keep the camera")
    out = await db_session.get(Asset, (await _get(client, env, edit["id"]))["output_asset_id"])
    src_len = media.probe((await db_session.get(Asset, src)).storage_path).duration_s
    assert abs(media.probe(out.storage_path).duration_s - src_len) < 0.2

    # keep_consistent: ordered reference images, labels added to the prompt
    r1 = await _asset(db_session, env.pid, _png(tmp_path / "r1.png"))
    r2 = await _asset(db_session, env.pid, _png(tmp_path / "r2.png"))
    kc = await _clip(client, env, core_operation="keep_consistent", reference_asset_ids=[r1, r2],
                     positive_prompt="the same keeper walks the stairs")
    await client.post("/api/jobs/", json={"project_id": env.pid, "type": "video_generation",
                                          "source_entity_type": "videoclip", "source_entity_id": kc["id"]})
    log.clear()
    await _run_last(test_engine, dispatched, log)
    assert [k for k, _ in log[-1]["refs"]] == ["image", "image"]
    assert log[-1]["prompt"].startswith("<Picture 1> <Picture 2> the same keeper")

    # dialogue clone: refused on Generate shot, used as <Audio 1> on Keep consistent
    wav = tmp_path / "voice.m4a"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=220:duration=2", str(wav)],
                   check=True)
    audio_asset = await _asset(db_session, env.pid, wav, kind="audio", subtype="tts", mime="audio/mp4")
    a_track = Track(timeline_id=env.tl_id, type="audio", name="A1", order=1)
    db_session.add(a_track)
    await db_session.commit()
    voice = AudioClip(track_id=a_track.id, start_ms=0, end_ms=2000, order=0, subtype="tts",
                      output_asset_id=audio_asset, params={})
    db_session.add(voice)
    await db_session.commit()
    gen = await _clip(client, env, core_operation="generate_shot")
    resp = await client.post(f"/api/projects/{env.pid}/audioclips/{voice.id}/dialogue-clone",
                             json={"video_clip_id": gen["id"]})
    assert resp.status_code == 422 and _err(resp) == "voice_reference_unsupported"
    resp = await client.post(f"/api/projects/{env.pid}/audioclips/{voice.id}/dialogue-clone",
                             json={"video_clip_id": kc["id"]})
    assert resp.status_code == 200 and resp.json()["audio_clip"]["dialogue_cloned"] is True
    await client.post("/api/jobs/", json={"project_id": env.pid, "type": "video_generation",
                                          "source_entity_type": "videoclip", "source_entity_id": kc["id"]})
    log.clear()
    await _run_last(test_engine, dispatched, log)
    assert [k for k, _ in log[-1]["refs"]] == ["image", "image", "audio"] and "<Audio 1>" in log[-1]["prompt"]

    # force audio, latent_lock (December 13, 2026): needs a picture, conditions a Ref2VA render on the audio as
    # <Audio 1>, then puts the original file on as the soundtrack
    def tone(name, seconds):
        path = tmp_path / name
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", f"sine=frequency=330:duration={seconds}",
                        str(path)], check=True)
        return path
    lock_asset = await _asset(db_session, env.pid, tone("lock.m4a", 3), kind="audio", subtype="music",
                              mime="audio/mp4")
    row = await db_session.get(VideoClip, gen["id"])
    row.force_audio_asset_id, row.force_audio_mode = lock_asset, "latent_lock"
    await db_session.commit()
    job_body = {"project_id": env.pid, "type": "video_generation", "source_entity_type": "videoclip",
                "source_entity_id": gen["id"]}
    resp = await client.post("/api/jobs/", json=job_body)
    assert resp.status_code == 422 and _err(resp) == "source_asset_required"
    row.first_frame_asset_id = r1
    await db_session.commit()
    resp = await client.post("/api/jobs/", json=job_body)
    assert resp.status_code == 201, resp.text
    log.clear()
    result = await _run_last(test_engine, dispatched, log)
    assert result["status"] == "done", ((await _job(db_session, resp.json()["id"])).error_msg, result)
    assert [k for k, _ in log[-1]["refs"]] == ["image", "audio"]
    assert log[-1]["prompt"].startswith("<Picture 1> <Audio 1> Use <Audio 1> as the complete final soundtrack")
    job = await _job(db_session, resp.json()["id"])
    assert job.route_trace["tool_id"] == "h3.ref2va.audio_lock" and job.route_trace["native"] is True
    assert job.route_trace["metrics"]["force_audio"] == {"mode": "latent_lock", "fallback": None, "conditioned": True}
    out = await db_session.get(Asset, (await _get(client, env, gen["id"]))["output_asset_id"])
    assert media.probe(out.storage_path).has_audio

    # a reference clip outside MiniMax's 2 to 15 seconds is refused before rendering
    row.force_audio_asset_id = await _asset(db_session, env.pid, tone("short.m4a", 1), kind="audio",
                                            subtype="music", mime="audio/mp4")
    await db_session.commit()
    await client.post("/api/jobs/", json=job_body)
    assert (await _run_last(test_engine, dispatched, log)) == {"status": "failed",
                                                              "error_code": "profile_limit_violation"}

    # turned off, latent_lock is the labelled mux fallback; mux_only is a plain mux
    from backend.config import get_settings
    monkeypatch.setattr(get_settings(), "H3_FORCE_AUDIO_LATENT_LOCK", False)
    row.force_audio_asset_id = lock_asset
    await db_session.commit()
    resp = await client.post("/api/jobs/", json=job_body)
    assert (await _run_last(test_engine, dispatched, log))["status"] == "done"
    job = await _job(db_session, resp.json()["id"])
    assert job.route_trace["tool_id"] == "h3.fl2va.audio_mux" and job.route_trace["native"] is False
    assert job.route_trace["metrics"]["force_audio"] == {"mode": "latent_lock", "fallback": "mux_only",
                                                         "conditioned": False}
    row.force_audio_mode = "mux_only"
    await db_session.commit()
    resp = await client.post("/api/jobs/", json=job_body)
    assert (await _run_last(test_engine, dispatched, log))["status"] == "done"
    job = await _job(db_session, resp.json()["id"])
    assert job.route_trace["metrics"]["force_audio"] == {"mode": "mux_only", "fallback": "mux_only",
                                                         "conditioned": False}


@pytest.mark.asyncio
async def test_fallback_routes_rbac_and_failures(client, db_session, test_engine, h3_profile, tmp_path, monkeypatch,
                                                 dispatched, refs_passthrough):
    env = await _setup(client, db_session, h3_profile, tmp_path, monkeypatch)
    src = await _asset(db_session, env.pid, make_clip(tmp_path / "src.mp4", seconds=124 / 24), kind="video",
                       subtype="clip", mime="video/mp4")
    cont = await _clip(client, env, core_operation="continue_shot", source_asset_id=src, positive_prompt="go on")
    await client.post("/api/jobs/", json={"project_id": env.pid, "type": "video_generation",
                                          "source_entity_type": "videoclip", "source_entity_id": cont["id"]})

    # The worker re-plans: a gate that stopped passing selects the FL2VA last-frame fallback.
    monkeypatch.setattr("backend.pipelines.adapters.h3.gate_passed", lambda gate: False)
    log: list = []
    assert (await _run_last(test_engine, dispatched, log))["status"] == "done"
    assert log[-1]["partition"] == "fl2va" and log[-1]["first"] and log[-1]["refs"] is None
    job = (await db_session.execute(select(Job).where(Job.source_entity_id == cont["id"]))).scalar_one()
    await db_session.refresh(job)
    assert job.route_trace["native"] is False and job.route_trace["tool_id"] == "h3.fl2va.last_frame+ffmpeg_concat"
    out = (await _get(client, env, cont["id"]))["output_asset_id"]
    assert abs(media.probe((await db_session.get(Asset, out)).storage_path).frames - 123) <= 1  # dup frame dropped

    # A9.6 access: Engineer + EngActive, or Admin
    act_as(env.creative)
    resp = await client.post(f"/api/projects/{env.pid}/videoclips/{cont['id']}/previews", json={})
    assert resp.status_code == 403 and _err(resp) == "insufficient_role"
    project = await db_session.get(Project, env.pid)
    project.state = "creative_active"
    await db_session.commit()
    act_as(env.engineer)
    resp = await client.post(f"/api/projects/{env.pid}/videoclips/{cont['id']}/continue", json={})
    assert resp.status_code == 403 and _err(resp) == "insufficient_role"
    act_as(env.admin)
    resp = await client.post(f"/api/projects/{env.pid}/videoclips/{cont['id']}/previews", json={"megapixels": 5})
    assert resp.status_code == 409 and _err(resp) == "capability_unavailable"

    # A source file that disappeared fails the job with source_asset_required and marks the clip as error.
    os.remove((await db_session.get(Asset, src)).storage_path)
    await client.post("/api/jobs/", json={"project_id": env.pid, "type": "video_generation",
                                          "source_entity_type": "videoclip", "source_entity_id": cont["id"]})
    result = await _run_last(test_engine, dispatched, [])
    assert result == {"status": "failed", "error_code": "source_asset_required"}
    clip_row = await db_session.get(VideoClip, cont["id"])
    await db_session.refresh(clip_row)
    assert clip_row.render_state == "error"


@pytest.mark.asyncio
async def test_h3_job_records_stage_steps_eta_and_heartbeat(client, db_session, test_engine, h3_profile, tmp_path,
                                                            monkeypatch, dispatched, refs_passthrough):
    """The H3 job writes stage labels, a step counter and a heartbeat to its Job row (render progress bar)."""
    from sqlalchemy import create_engine as _ce

    from backend.services import job_progress as jp

    monkeypatch.setattr(jp, "_sync_engine", lambda: _ce(str(test_engine.url).replace("+aiosqlite", "")))
    seen: list[dict] = []

    class SteppingRuntime(fake_runtime([])):
        def render(self, prompt, *, frames, width, height, steps, **kw):
            rep = jp.current_reporter()
            jp.report_stage("encoding prompt", pct=6)
            jp.report_stage("loading H3 transformer", pct=8)
            jp.report_phase("denoising", base=10, span=80, units=steps)  # what the modular step hook does
            for k in range(1, steps + 1):
                jp.report_step(k, steps)
            seen.append({"history": list(rep.history)})
            return super().render(prompt, frames=frames, width=width, height=height, steps=steps, **kw)

    env = await _setup(client, db_session, h3_profile, tmp_path, monkeypatch)
    clip = await _clip(client, env, core_operation="generate_shot", positive_prompt="a lighthouse at dusk")
    resp = await client.post("/api/jobs/", json={"project_id": env.pid, "type": "video_generation",
                                                 "source_entity_type": "videoclip", "source_entity_id": clip["id"]})
    assert resp.status_code == 201, resp.text
    sent = dispatched[-1]
    with _sync(test_engine) as s:
        assert execute_job(s, *sent["args"], runtime_factory=SteppingRuntime)["status"] == "done"
    job = await _job(db_session, resp.json()["id"])
    assert job.status == "done" and job.progress_pct == 100
    assert job.progress_stage == "done" and job.last_progress_at is not None
    assert job.current_step == job.total_steps and job.total_steps >= 1
    history = seen[0]["history"]
    stages = [h["progress_stage"] for h in history]
    assert "encoding prompt" in stages and "loading H3 transformer" in stages
    assert any(h["progress_stage"] == "denoising" and h["current_step"] for h in history)
    pcts = [h["progress_pct"] for h in history]
    assert pcts == sorted(pcts)  # the bar never goes backwards


@pytest.mark.asyncio
async def test_cancel_stops_a_rendering_shot(client, db_session, test_engine, h3_profile, tmp_path, monkeypatch,
                                             dispatched, refs_passthrough):
    """December 17, 2026: cancel only stopped queued jobs; a shot that was rendering ran to the end and was then
    marked done. Now it stops at its next denoise step, the job stays cancelled, the shot goes back to unrendered,
    nothing is attached and the runtime is unloaded."""
    from sqlalchemy import create_engine as _ce

    from backend.services import job_progress as jp
    from backend.tasks import generation_tasks as gt

    sync_url = str(test_engine.url).replace("+aiosqlite", "")
    monkeypatch.setattr(jp, "_sync_engine", lambda: _ce(sync_url))
    monkeypatch.setattr(jp, "CANCEL_CHECK_S", 0.0)
    steps_run, unloaded = [], []
    env = await _setup(client, db_session, h3_profile, tmp_path, monkeypatch)
    clip = await _clip(client, env, core_operation="generate_shot", positive_prompt="a lighthouse at dusk")
    resp = await client.post("/api/jobs/", json={"project_id": env.pid, "type": "video_generation",
                                                 "source_entity_type": "videoclip", "source_entity_id": clip["id"]})
    assert resp.status_code == 201, resp.text
    job_id = resp.json()["id"]

    class CancelledMidRender(fake_runtime([])):
        def render(self, prompt, *, frames, width, height, steps, **kw):
            jp.report_phase("denoising", base=10, span=80, units=steps)
            for k in range(1, steps + 1):
                if k == 2:  # the user presses Cancel during the second step (what DELETE /api/jobs/{id} writes)
                    with Session(_ce(sync_url)) as s:
                        s.get(Job, job_id).status = "cancelled"
                        s.commit()
                jp.report_step(k, steps)
                steps_run.append(k)
            return super().render(prompt, frames=frames, width=width, height=height, steps=steps, **kw)

        def unload(self):
            unloaded.append(1)

    sent = dispatched[-1]
    with _sync(test_engine) as s:
        assert execute_job(s, *sent["args"], runtime_factory=CancelledMidRender) == {"status": "cancelled"}
    assert steps_run == [1]
    job = await _job(db_session, job_id)
    assert job.status == "cancelled" and job.progress_stage == "cancelled"
    assert (job.route_trace or {}).get("stages") is not None
    row = await db_session.get(VideoClip, clip["id"])
    await db_session.refresh(row)
    assert row.render_state == "unrendered" and row.output_asset_id is None
    assert (await db_session.execute(select(Asset).where(Asset.job_id == job_id))).scalars().all() == []
    assert unloaded == [1]

    # A task that ends after the cancel cannot mark the row done or failed.
    monkeypatch.setattr(gt.SETTINGS, "DATABASE_URL", str(test_engine.url))
    gt._update_job_status(job_id, "done", progress_pct=100)
    gt._update_job_status(job_id, "failed", error_msg="late")
    job = await _job(db_session, job_id)
    assert job.status == "cancelled" and job.error_msg is None
