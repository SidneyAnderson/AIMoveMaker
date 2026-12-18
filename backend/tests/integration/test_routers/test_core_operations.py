"""Clips and jobs under the H3 lock: v1.4 A5.7, A7.6, A8.8, A19.4 as amended by v1.5 B4/B6/B10."""
import pytest
from sqlalchemy import select

from backend.models.lora_registry import LoRARegistry
from backend.models.model_registry import ModelRegistry
from backend.models.project import Project
from backend.models.project_member import ProjectMember
from backend.models.timeline import Timeline
from backend.models.track import Track
from backend.pipelines.adapters.gates import refresh_gates
from backend.tests.conftest import act_as, make_user, seed_h3_pack


def _err(resp) -> str:
    return resp.json()["detail"]["error_code"]


async def _setup(client, db_session, h3_profile):
    admin = await make_user(db_session)
    engineer = await make_user(db_session, role="user")
    creative = await make_user(db_session, role="user")
    await db_session.commit()
    act_as(admin)
    pid = (await client.post("/api/projects/", json={
        "title": "Ops", "core_video_model": "minimax_h3", "workflow_profile_id": h3_profile.id})).json()["id"]
    db_session.add_all([ProjectMember(project_id=pid, user_id=engineer.id, role="engineer", assigned_by=admin.id),
                        ProjectMember(project_id=pid, user_id=creative.id, role="creative", assigned_by=admin.id)])
    tl = (await db_session.execute(select(Timeline).where(Timeline.project_id == pid))).scalar_one()
    track = Track(timeline_id=tl.id, type="video", name="V1", order=0)
    db_session.add(track)
    await db_session.commit()
    refresh_gates()  # read the committed phase0/results/h3_ref2va.json (status pass)
    return admin, engineer, creative, pid, track.id


async def _clip(client, pid, track_id, **fields):
    body = {"track_id": track_id, "start_ms": 0, "end_ms": 5000, "frames": 124, **fields}
    return await client.post(f"/api/projects/{pid}/videoclips/", json=body)


@pytest.mark.asyncio
async def test_clip_rules(client, db_session, h3_profile):
    admin, engineer, creative, pid, track_id = await _setup(client, db_session, h3_profile)
    act_as(engineer)
    resp = await _clip(client, pid, track_id, core_operation="ref2va")
    assert resp.status_code == 422 and _err(resp) == "unknown_core_operation"
    resp = await _clip(client, pid, track_id, core_operation="generate_shot", mode="t2v")
    assert resp.status_code == 422 and _err(resp) == "mode_not_in_profile"
    resp = await _clip(client, pid, track_id, core_operation="generate_shot", frames=121)
    assert resp.status_code == 422 and _err(resp) == "profile_limit_violation"

    wan = ModelRegistry(name="wan22-old", display_name="Wan", type="video", architecture="wan", vram_floor_mb=1,
                        vram_recommended_mb=1, storage_path="/x", added_by=admin.id)
    db_session.add(wan)
    loras = [LoRARegistry(name=f"l{i}", display_name=f"L{i}", architecture="minimax_h3", storage_path="/x",
                          added_by=admin.id, core_video_model="minimax_h3") for i in range(4)]
    wan_lora = LoRARegistry(name="wl", display_name="Wan LoRA", architecture="wan", storage_path="/x",
                            added_by=admin.id)
    db_session.add_all([*loras, wan_lora])
    await db_session.commit()

    resp = await _clip(client, pid, track_id, core_operation="generate_shot", model_id=wan.id)
    assert resp.status_code == 422 and _err(resp) == "core_model_mismatch"
    stack = [{"lora_id": l.id, "weight": 0.8} for l in loras]
    resp = await _clip(client, pid, track_id, core_operation="generate_shot", lora_stack=stack)
    assert resp.status_code == 422 and _err(resp) == "profile_limit_violation"  # v1.5 B10: limit of 3
    resp = await _clip(client, pid, track_id, core_operation="generate_shot", lora_stack=stack[:3])
    assert resp.status_code == 201, resp.text
    resp = await _clip(client, pid, track_id, core_operation="generate_shot",
                       lora_stack=[{"lora_id": wan_lora.id, "weight": 1.0}])
    assert resp.status_code == 422 and _err(resp) == "lora_architecture_mismatch"


@pytest.mark.asyncio
async def test_job_routing_and_redaction(client, db_session, h3_profile, tmp_path, monkeypatch, dispatched):
    admin, engineer, creative, pid, track_id = await _setup(client, db_session, h3_profile)
    await seed_h3_pack(db_session, admin, tmp_path, monkeypatch)
    act_as(engineer)
    clip = (await _clip(client, pid, track_id, core_operation="continue_shot", source_asset_id=None)).json()
    assert "mode" in clip  # Engineer sees the internal route field

    # continue_shot without a source shot is refused (A8.7)
    job_body = {"project_id": pid, "type": "video_generation", "source_entity_type": "videoclip",
                "source_entity_id": clip["id"]}
    resp = await client.post("/api/jobs/", json=job_body)
    assert resp.status_code == 422 and _err(resp) == "source_asset_required"

    gen = (await _clip(client, pid, track_id, core_operation="keep_consistent",
                       reference_asset_ids=["ref-a", "ref-b"])).json()
    resp = await client.post("/api/jobs/", json={**job_body, "source_entity_id": gen["id"]})
    assert resp.status_code == 201, resp.text
    job = resp.json()
    assert job["celery_queue"] == "gpu_h3" and job["core_operation"] == "keep_consistent"
    assert job["route_trace"]["native"] is True and job["route_trace"]["partition"] == "ref2va"  # gate passed
    assert job["route_trace"]["base_variant"] == "turbo8"  # v1.6 C17-06 default
    sent = dispatched[-1]
    assert (sent["task"], sent["queue"], sent["args"][1], sent["args"][2]) == (
        "h3.run_core_operation", "gpu_h3", "minimax_h3", "keep_consistent")
    assert not any(d["task"] == "tasks.video_generation" for d in dispatched)  # never the v1 LTX/WAN task

    act_as(creative)
    seen = (await client.get(f"/api/jobs/{job['id']}")).json()
    assert seen["core_operation"] == "keep_consistent" and "route_trace" not in seen
    clip_seen = (await client.get(f"/api/projects/{pid}/videoclips/{gen['id']}")).json()
    assert "mode" not in clip_seen
    listed = (await client.get("/api/jobs/", params={"project_id": pid})).text
    for name in ("ref2va", "fl2va", "t2va", "Ref2VA", "FL2VA"):
        assert name not in listed


@pytest.mark.asyncio
async def test_video_job_on_unassigned_project_is_refused(client, db_session, h3_profile):
    admin = await make_user(db_session)
    legacy = Project(title="Legacy", created_by=admin.id, fps=24, resolution_w=1280, resolution_h=720)
    db_session.add(legacy)
    await db_session.commit()
    act_as(admin)
    resp = await client.post("/api/jobs/", json={"project_id": legacy.id, "type": "video_generation",
                                                 "source_entity_type": "videoclip", "source_entity_id": "x"})
    assert resp.status_code == 409 and _err(resp) == "core_model_required"
