"""Library: H3 pack from Phase 0 (AGENTS.md), preflight (A6.7), visibility and delete rules (A4.7, A7.6)."""
import json

import pytest
from sqlalchemy import select

from backend.config import get_settings
from backend.models.lora_registry import LoRARegistry
from backend.models.model_registry import ModelRegistry
from backend.models.project_member import ProjectMember
from backend.models.timeline import Timeline
from backend.models.track import Track
from backend.pipelines.adapters.gates import refresh_gates
from backend.tests.conftest import act_as, make_user, seed_h3_pack


def _err(resp) -> str:
    return resp.json()["detail"]["error_code"]


async def _row(db, key):
    return (await db.execute(select(ModelRegistry).where(ModelRegistry.machine_key == key))).scalar_one()


@pytest.mark.asyncio
async def test_h3_pack_uses_phase0_measurements(db_session, tmp_path, monkeypatch):
    admin = await make_user(db_session)
    counts = await seed_h3_pack(db_session, admin, tmp_path, monkeypatch)
    assert counts["active"] == 9  # 6 generators + 3 companions
    fl = await _row(db_session, "minimax_h3_turbo4_fl2va")
    ref = await _row(db_session, "minimax_h3_quality_ref2va")
    assert (fl.fits_target_vram, fl.peak_vram_gb, fl.max_lora_stack_size, fl.quant_format) == (True, 24.62, 3, "nvfp4")
    assert ref.peak_vram_gb == 27.54 and ref.phase0_result.startswith("h3_ref2va__")
    assert "storage_path" not in json.dumps({"x": 1})  # sanity; API responses checked below


@pytest.mark.asyncio
async def test_unmeasured_or_gated_results_stay_inactive(db_session, tmp_path, monkeypatch):
    results = tmp_path / "results"
    results.mkdir()
    (results / "minimax_h3__nvfp4__modelopt_nvfp4_turbo4__te_modelopt_nvfp4__4step.json").write_text(
        json.dumps({"status": "gated_no_access", "vram_fit": True, "peak_vram_gb": 1.0}))
    monkeypatch.setattr(get_settings(), "PHASE0_RESULTS_DIR", str(results))
    admin = await make_user(db_session)
    await seed_h3_pack(db_session, admin, tmp_path / "files", monkeypatch)
    row = await _row(db_session, "minimax_h3_turbo4_fl2va")
    # gated_no_access is not a measurement: nothing copied, row inactive (AGENTS.md Phase 0 rules)
    assert (row.is_active, row.fits_target_vram, row.peak_vram_gb, row.phase0_result) == (False, False, None, None)
    monkeypatch.setattr(get_settings(), "PHASE0_RESULTS_DIR", "")


@pytest.mark.asyncio
async def test_preflight_reports_missing_pieces(client, db_session, h3_profile, tmp_path, monkeypatch):
    admin = await make_user(db_session)
    engineer = await make_user(db_session, role="user")
    await db_session.commit()
    act_as(admin)
    pid = (await client.post("/api/projects/", json={
        "title": "Preflight", "core_video_model": "minimax_h3", "workflow_profile_id": h3_profile.id})).json()["id"]
    db_session.add(ProjectMember(project_id=pid, user_id=engineer.id, role="engineer", assigned_by=admin.id))
    tl = (await db_session.execute(select(Timeline).where(Timeline.project_id == pid))).scalar_one()
    track = Track(timeline_id=tl.id, type="video", name="V1", order=0)
    db_session.add(track)
    await db_session.commit()
    await seed_h3_pack(db_session, admin, tmp_path, monkeypatch, skip=("minimax_h3_video_vae",))
    refresh_gates()

    act_as(engineer)
    clip = (await client.post(f"/api/projects/{pid}/videoclips/", json={
        "track_id": track.id, "start_ms": 0, "end_ms": 5000, "frames": 124,
        "core_operation": "generate_shot"})).json()
    pre = (await client.post(f"/api/projects/{pid}/preflight", json={"clip_id": clip["id"]})).json()
    assert pre["ok"] is False and pre["missing_pieces"] == [{"role": "video_vae", "reason": "no active companion"}]
    resp = await client.post("/api/jobs/", json={"project_id": pid, "type": "video_generation",
                                                 "source_entity_type": "videoclip", "source_entity_id": clip["id"]})
    assert resp.status_code == 409 and _err(resp) == "missing_model_piece"  # no GPU job queued

    await seed_h3_pack(db_session, admin, tmp_path, monkeypatch)  # VAE now present
    pre = (await client.post(f"/api/projects/{pid}/preflight", json={"clip_id": clip["id"]})).json()
    assert pre["ok"] is True and pre["vram_estimate_mb"] == round(24.62 * 1024)
    assert pre["route_trace"]["partition"] == "fl2va"


@pytest.mark.asyncio
async def test_visibility_and_delete_rules(client, db_session):
    admin = await make_user(db_session)
    eng_a = await make_user(db_session, role="user")
    eng_b = await make_user(db_session, role="user")
    await db_session.commit()
    body = {"display_name": "Eros Max", "type": "video", "architecture": "minimax_h3", "vram_floor_mb": 1,
            "vram_recommended_mb": 1, "storage_path": "/models/eros", "core_video_model": "minimax_h3"}

    act_as(eng_a)
    mine = (await client.post("/api/models/", json={**body, "name": "eros-a"})).json()
    assert mine["visibility"] == "user" and mine["owner_id"] == eng_a.id  # VIS-04
    assert "storage_path" not in mine and "original_archive_path" not in mine

    act_as(eng_b)
    resp = await client.get(f"/api/models/{mine['id']}")
    assert resp.status_code == 404 and _err(resp) == "not_found"  # VIS-05: 404, not 403
    assert mine["id"] not in (await client.get("/api/models/")).text
    resp = await client.delete(f"/api/models/{mine['id']}")
    assert resp.status_code == 404

    act_as(admin)
    shared = (await client.post("/api/models/", json={**body, "name": "eros-global"})).json()
    assert shared["visibility"] == "global"
    assert (await client.get(f"/api/models/{mine['id']}")).status_code == 200  # Admin sees user rows

    act_as(eng_b)
    assert shared["id"] in (await client.get("/api/models/")).text
    resp = await client.delete(f"/api/models/{shared['id']}")
    assert resp.status_code == 403 and _err(resp) == "insufficient_role"
    resp = await client.patch(f"/api/models/{shared['id']}", json={"visibility": "user"})
    assert resp.status_code == 403

    act_as(eng_a)
    assert (await client.delete(f"/api/models/{mine['id']}")).status_code == 204  # owner, unreferenced


@pytest.mark.asyncio
async def test_lora_project_filter_and_in_use(client, db_session, h3_profile):
    admin = await make_user(db_session)
    await db_session.commit()
    act_as(admin)
    pid = (await client.post("/api/projects/", json={
        "title": "LoRAs", "core_video_model": "minimax_h3", "workflow_profile_id": h3_profile.id})).json()["id"]
    h3 = (await client.post("/api/loras/", json={"name": "insta", "display_name": "InstaPic", "architecture":
                                                 "minimax_h3", "storage_path": "/l/a", "core_video_model":
                                                 "minimax_h3", "target_partition": "both"})).json()
    other = (await client.post("/api/loras/", json={"name": "wanl", "display_name": "Wan LoRA",
                                                    "architecture": "wan", "storage_path": "/l/b"})).json()
    listed = (await client.get("/api/loras/", params={"project_id": pid})).json()
    assert [i["id"] for i in listed["items"]] == [h3["id"]]  # LORA-01: other families hidden, no error
    assert other["id"] not in json.dumps(listed)

    tl = (await db_session.execute(select(Timeline).where(Timeline.project_id == pid))).scalar_one()
    track = Track(timeline_id=tl.id, type="video", name="V1", order=0)
    db_session.add(track)
    await db_session.commit()
    resp = await client.post(f"/api/projects/{pid}/videoclips/", json={
        "track_id": track.id, "start_ms": 0, "end_ms": 5000, "core_operation": "generate_shot",
        "lora_stack": [{"lora_id": h3["id"], "weight": 0.8}]})
    assert resp.status_code == 201, resp.text
    resp = await client.delete(f"/api/loras/{h3['id']}")
    assert resp.status_code == 409 and _err(resp) == "resource_in_use"
    assert (await db_session.get(LoRARegistry, h3["id"])).is_active
