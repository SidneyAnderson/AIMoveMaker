"""Keyframe image defaults and license gates (v1.4 A18.6, IMG-GATE-01/02) on an H3 project (v1.5 B8)."""
import pytest
from sqlalchemy import select

from backend.config import get_settings
from backend.image_registry import IMAGE_MODEL_PACK, seed_image_registry
from backend.models.keyframe import Keyframe
from backend.models.model_registry import ModelRegistry
from backend.models.project_member import ProjectMember
from backend.models.timeline import Timeline
from backend.models.track import Track
from backend.tests.conftest import act_as, make_user, seed_h3_pack


def _err(resp) -> str:
    return resp.json()["detail"]["error_code"]


async def _image_pack(db_session, admin, tmp_path, monkeypatch, present=("krea_2_turbo", "z_image_turbo",
                                                                         "flux_3_image_klein", "minimax_h3_image")):
    root = tmp_path / "images"
    for spec in IMAGE_MODEL_PACK:
        if spec["machine_key"] in present:
            (root / spec["folder"]).mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(get_settings(), "IMAGE_MODEL_ROOT", str(root))
    monkeypatch.setattr(get_settings(), "MINIMAX_AUTHORIZATION_RECORDED", True)
    await seed_image_registry(db_session, admin.id)
    await db_session.commit()


async def _row(db, key):
    return (await db.execute(select(ModelRegistry).where(ModelRegistry.machine_key == key))).scalar_one()


async def _project(client, h3_profile):
    return (await client.post("/api/projects/", json={
        "title": "Keyframes", "core_video_model": "minimax_h3", "workflow_profile_id": h3_profile.id})).json()["id"]


@pytest.mark.asyncio
async def test_image_pack_measurements(db_session, tmp_path, monkeypatch):
    admin = await make_user(db_session)
    await _image_pack(db_session, admin, tmp_path, monkeypatch)
    krea = await _row(db_session, "krea_2_turbo")
    h3i = await _row(db_session, "minimax_h3_image")
    raw = await _row(db_session, "krea_2_raw")
    assert (krea.is_active, krea.fits_target_vram, krea.peak_vram_gb) == (True, True, 27.13)
    assert krea.license_authorization_status == "required_missing"  # IMG-10 acknowledgement pending
    # The November torchao run (fail_vram, 30.71 GB) measured a different runtime. The row reads the ModelOpt NVFP4
    # runtime's own result (phase0/h3_image_fit.py, December 11, 2026: pass, 21.37 GB at 16 MP).
    assert (h3i.fits_target_vram, h3i.peak_vram_gb, h3i.phase0_result) == (
        True, 21.37, "minimax_h3_image__modelopt_nvfp4__te_modelopt_nvfp4.json")
    assert raw.is_active is False  # not downloaded


@pytest.mark.asyncio
async def test_keyframe_defaults_follow_gates(client, db_session, h3_profile, tmp_path, monkeypatch):
    admin = await make_user(db_session)
    await db_session.commit()
    await _image_pack(db_session, admin, tmp_path, monkeypatch)
    act_as(admin)
    pid = await _project(client, h3_profile)

    # H3-Image does not fit (Phase 0 fail_vram): the live T2I default is Z-Image Turbo, and under v1.6 C15 that is
    # the default itself, not a fallback.
    live = (await client.get(f"/api/projects/{pid}/image-defaults")).json()
    assert live["t2i"]["machine_key"] == "z_image_turbo" and live["t2i_is_fallback"] is False
    kf = (await client.post(f"/api/projects/{pid}/keyframes/", json={"prompt": "a fox"})).json()
    assert kf["model_id"] == (await _row(db_session, "z_image_turbo")).id

    # C15-04: recording the Krea 2 acknowledgement makes it pickable, not the default
    krea = await _row(db_session, "krea_2_turbo")
    assert (await client.patch(f"/api/models/{krea.id}",
                               json={"license_authorization_status": "recorded"})).status_code == 200
    kf = (await client.post(f"/api/projects/{pid}/keyframes/", json={"prompt": "a fox"})).json()
    assert kf["model_id"] == (await _row(db_session, "z_image_turbo")).id
    picked = (await client.post(f"/api/projects/{pid}/keyframes/", json={"prompt": "a fox", "model_id": krea.id}))
    assert picked.json()["model_id"] == krea.id

    # C15-01: H3-Image is the default only when it is active, acknowledged and fits -- and only once the image
    # worker can run it here: its NVFP4 transformer and H3's NVFP4 text encoder are converted (runtime_ready).
    # Until then a row that fits still must not become the default, because every job on it would fail
    # image_runtime_unavailable.
    h3i = await _row(db_session, "minimax_h3_image")
    h3i.fits_target_vram = True
    await db_session.commit()
    kf = (await client.post(f"/api/projects/{pid}/keyframes/", json={"prompt": "a fox"})).json()
    assert kf["model_id"] == (await _row(db_session, "z_image_turbo")).id
    from backend import image_registry
    monkeypatch.setattr(image_registry, "runtime_ready", lambda key, settings=None: True)
    kf = (await client.post(f"/api/projects/{pid}/keyframes/", json={"prompt": "a fox"})).json()
    assert kf["model_id"] == h3i.id


@pytest.mark.asyncio
async def test_explicit_and_unavailable_image_models(client, db_session, h3_profile, tmp_path, monkeypatch):
    admin = await make_user(db_session)
    creative = await make_user(db_session, role="user")
    await db_session.commit()
    await _image_pack(db_session, admin, tmp_path, monkeypatch, present=("flux_3_image_klein",))
    act_as(admin)
    pid = await _project(client, h3_profile)
    flux = await _row(db_session, "flux_3_image_klein")
    resp = await client.post(f"/api/projects/{pid}/keyframes/", json={"prompt": "x", "model_id": flux.id})
    assert resp.status_code == 403 and _err(resp) == "license_authorization_required"
    resp = await client.post(f"/api/projects/{pid}/keyframes/", json={"prompt": "x"})
    assert resp.status_code == 409 and _err(resp) == "image_default_unavailable"  # nothing enabled for T2I

    act_as(creative)  # only an Admin records license acknowledgements
    resp = await client.patch(f"/api/models/{flux.id}", json={"license_authorization_status": "recorded"})
    assert resp.status_code in (403, 404)


@pytest.mark.asyncio
async def test_h3_video_job_needs_minimax_authorization(client, db_session, h3_profile, tmp_path, monkeypatch):
    admin = await make_user(db_session)
    await db_session.commit()
    act_as(admin)
    pid = await _project(client, h3_profile)
    db_session.add(ProjectMember(project_id=pid, user_id=admin.id, role="engineer", assigned_by=admin.id))
    tl = (await db_session.execute(select(Timeline).where(Timeline.project_id == pid))).scalar_one()
    track = Track(timeline_id=tl.id, type="video", name="V1", order=0)
    db_session.add(track)
    await db_session.commit()
    await seed_h3_pack(db_session, admin, tmp_path, monkeypatch, minimax_authorized=False)
    clip = (await client.post(f"/api/projects/{pid}/videoclips/", json={
        "track_id": track.id, "start_ms": 0, "end_ms": 5000, "frames": 124,
        "core_operation": "generate_shot"})).json()
    resp = await client.post("/api/jobs/", json={"project_id": pid, "type": "video_generation",
                                                 "source_entity_type": "videoclip", "source_entity_id": clip["id"]})
    assert resp.status_code == 403 and _err(resp) == "license_authorization_required"  # A18.6, no GPU job
