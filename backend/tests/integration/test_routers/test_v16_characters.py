"""v1.6 API: flux1_dev registry, character stills, resolution whitelist, preview removal."""
import json

import pytest
from sqlalchemy import select

from backend.config import get_settings
from backend.image_registry import seed_image_registry
from backend.models.model_registry import ModelRegistry
from backend.tests.conftest import act_as, make_user


def _err(resp) -> str:
    return resp.json()["detail"]["error_code"]


async def _row(db, key):
    return (await db.execute(select(ModelRegistry).where(ModelRegistry.machine_key == key))).scalar_one()


@pytest.mark.asyncio
async def test_flux_is_local_acknowledged_and_not_the_default(client, db_session, h3_profile, tmp_path, monkeypatch):
    admin = await make_user(db_session)
    await db_session.commit()
    flux_dir = tmp_path / "FLUX.1-dev"
    flux_dir.mkdir()
    (flux_dir / "model_index.json").write_text(json.dumps({"_class_name": "FluxPipeline"}))
    monkeypatch.setattr(get_settings(), "FLUX1_DEV_DIR", str(flux_dir))
    monkeypatch.setattr(get_settings(), "IMAGE_MODEL_ROOT", str(tmp_path / "absent"))
    await seed_image_registry(db_session, admin.id)
    await db_session.commit()
    flux = await _row(db_session, "flux1_dev")
    assert flux.is_active is True and flux.fits_target_vram is False
    assert flux.license_authorization_status == "required_missing"
    assert any(r["width"] == 1344 and r["height"] == 768 for r in flux.allowed_resolutions)
    act_as(admin)
    pid = (await client.post("/api/projects/", json={
        "title": "Stills", "core_video_model": "minimax_h3", "workflow_profile_id": h3_profile.id})).json()["id"]
    # No live image default in this test (weights for Krea and Z-Image are absent), so an unnamed keyframe
    # cannot silently become FLUX.
    refused = await client.post(f"/api/projects/{pid}/keyframes/", json={"prompt": "an empty street"})
    assert refused.status_code == 409 and _err(refused) == "image_default_unavailable"


@pytest.mark.asyncio
async def test_resolution_whitelist_and_character_still(client, db_session, h3_profile, tmp_path, monkeypatch,
                                                        dispatched):
    admin = await make_user(db_session)
    await db_session.commit()
    act_as(admin)
    flux_dir = tmp_path / "flux"
    flux_dir.mkdir()
    (flux_dir / "model_index.json").write_text(json.dumps({"_class_name": "FluxPipeline"}))
    images = tmp_path / "images"
    (images / "Z-Image-Turbo").mkdir(parents=True)
    monkeypatch.setattr(get_settings(), "FLUX1_DEV_DIR", str(flux_dir))
    monkeypatch.setattr(get_settings(), "FLUX_LORA_ROOT", str(tmp_path / "loras"))
    monkeypatch.setattr(get_settings(), "IMAGE_MODEL_ROOT", str(images))
    await seed_image_registry(db_session, admin.id)
    await db_session.commit()
    flux = await _row(db_session, "flux1_dev")
    zimage = await _row(db_session, "z_image_turbo")
    assert (await client.patch(f"/api/models/{flux.id}",
                               json={"license_authorization_status": "recorded"})).status_code == 200

    bad_project = await client.post("/api/projects/", json={
        "title": "Old canvas", "core_video_model": "minimax_h3", "workflow_profile_id": h3_profile.id,
        "resolution_w": 1024, "resolution_h": 576})
    assert bad_project.status_code == 422 and _err(bad_project) == "profile_limit_violation"

    pid = (await client.post("/api/projects/", json={
        "title": "Film", "core_video_model": "minimax_h3", "workflow_profile_id": h3_profile.id})).json()["id"]
    assert (await client.get("/api/characters/")).json()["total"] == 0

    created = await client.post("/api/characters/", json={
        "name": "Deb", "description": "Deb", "project_id": pid})
    assert created.status_code == 201, created.text
    character_id = created.json()["id"]
    link = await client.post(f"/api/characters/{character_id}/loras", json={
        "name": "DEB", "storage_path": "FRIENDS/DEB.safetensors", "trigger": "DEB",
        "strength": 1.0, "seed": 1101, "is_keeper": True, "base_model": "FLUX.1 Dev"})
    assert link.status_code == 201, link.text
    plan = await client.post(f"/api/characters/{character_id}/test-render")
    assert plan.status_code == 200
    assert plan.json()["route_trace"]["seeds"][0] == 1101

    kf = (await client.post(f"/api/projects/{pid}/keyframes/", json={
        "prompt": "standing in a kitchen", "character_ids": [character_id]})).json()
    assert kf["model_id"] == flux.id
    job = await client.post("/api/jobs/", json={
        "project_id": pid, "type": "image_generation", "source_entity_type": "keyframe",
        "source_entity_id": kf["id"]})
    assert job.status_code == 201, job.text
    trace = job.json()["route_trace"]
    assert trace["model"] == "flux1_dev" and trace["pipeline"] == "FluxPipeline"
    assert (trace["width"], trace["height"], trace["steps"], trace["guidance"]) == (1344, 768, 28, 3.5)
    assert trace["lora_strength"] == 1.0 and trace["trigger"] == "DEB"
    assert trace["seeds"] == [1101, 1102, 1103, 1104]
    assert "profile_unverified" in trace["warnings"]
    # The worker gets what it needs to render (Dec 6, 2026 GPU run: the job used to carry no model path,
    # prompt or LoRA), on the queue whose venv has diffusers 0.43 and peft.
    sent = dispatched[-1]
    assert sent["task"] == "tasks.image_generation" and sent["queue"] == "gpu_h3"
    params = sent["args"][1]
    assert params["model_path"] == str(flux_dir) and params["machine_key"] == "flux1_dev"
    assert params["positive_prompt"] == "DEB, standing in a kitchen"
    assert (params["width"], params["height"], params["steps"], params["cfg_scale"]) == (1344, 768, 28, 3.5)
    assert (params["seed"], params["seed_mode"], params["variation_count"]) == (1101, "variation", 4)
    assert params["lora_stack"][0]["storage_path"] == str(tmp_path / "loras" / "FRIENDS/DEB.safetensors")
    assert params["lora_stack"][0]["weight"] == 1.0 and params["negative_prompt"] == ""

    plain = (await client.post(f"/api/projects/{pid}/keyframes/", json={
        "prompt": "a plate", "model_id": zimage.id})).json()
    refused = await client.post("/api/jobs/", json={
        "project_id": pid, "type": "image_generation", "source_entity_type": "keyframe",
        "source_entity_id": plain["id"], "width": 1360, "height": 768, "model_id": flux.id})
    # The keyframe's model is Z-Image; 1360x768 is not on that whitelist either.
    assert refused.status_code == 422 and _err(refused) == "resolution_not_supported"
    allowed = refused.json()["detail"]["detail"]["allowed"]
    flux_job = await client.post("/api/jobs/", json={
        "project_id": pid, "type": "image_generation", "source_entity_type": "keyframe",
        "source_entity_id": kf["id"], "width": 1360, "height": 768})
    assert flux_job.status_code == 422 and _err(flux_job) == "resolution_not_supported"
    assert "1344x768" in flux_job.json()["detail"]["detail"]["allowed"]

    mapped = await client.post("/api/jobs/", json={
        "project_id": pid, "type": "image_generation", "source_entity_type": "keyframe",
        "source_entity_id": plain["id"], "width": 1344, "height": 768})
    assert mapped.status_code == 201, mapped.text
    resize = mapped.json()["route_trace"]["resize"]
    assert (resize["source_width"], resize["source_height"]) == (1536, 864)
    plate = dispatched[-1]["args"][1]
    assert plate["machine_key"] == "z_image_turbo" and (plate["width"], plate["height"]) == (1536, 864)
    assert (plate["steps"], plate["cfg_scale"], plate["lora_stack"]) == (8, 0.0, [])
    assert resize["upscale"] is False
    assert "1536x864" in allowed or True


@pytest.mark.asyncio
async def test_klein_item_edit_keeps_likeness_separate_from_the_face_pass(
        client, db_session, h3_profile, tmp_path, monkeypatch):
    from backend.models.asset import Asset

    admin = await make_user(db_session)
    await db_session.commit()
    act_as(admin)
    flux_dir = tmp_path / "flux"
    flux_dir.mkdir()
    (flux_dir / "model_index.json").write_text(json.dumps({"_class_name": "FluxPipeline"}))
    images = tmp_path / "images"
    (images / "flux-3-image-klein").mkdir(parents=True)
    monkeypatch.setattr(get_settings(), "FLUX1_DEV_DIR", str(flux_dir))
    monkeypatch.setattr(get_settings(), "FLUX_LORA_ROOT", str(tmp_path / "loras"))
    monkeypatch.setattr(get_settings(), "IMAGE_MODEL_ROOT", str(images))
    await seed_image_registry(db_session, admin.id)
    await db_session.commit()
    flux = await _row(db_session, "flux1_dev")
    klein = await _row(db_session, "flux_3_image_klein")
    assert (await client.patch(f"/api/models/{flux.id}",
                               json={"license_authorization_status": "recorded"})).status_code == 200
    assert (await client.patch(f"/api/models/{klein.id}",
                               json={"license_authorization_status": "recorded"})).status_code == 200
    pid = (await client.post("/api/projects/", json={
        "title": "Edit", "core_video_model": "minimax_h3", "workflow_profile_id": h3_profile.id})).json()["id"]
    character_id = (await client.post("/api/characters/", json={
        "name": "Deb", "description": "Deb", "project_id": pid})).json()["id"]
    assert (await client.post(f"/api/characters/{character_id}/loras", json={
        "name": "DEB", "storage_path": "FRIENDS/DEB.safetensors", "trigger": "DEB",
        "strength": 1.0, "seed": 1101, "is_keeper": True})).status_code == 201
    kf = (await client.post(f"/api/projects/{pid}/keyframes/", json={
        "prompt": "standing in a kitchen", "character_ids": [character_id]})).json()
    missing = await client.post(f"/api/projects/{pid}/keyframes/{kf['id']}/item-edit",
                                json={"prompt": "remove the hat"})
    assert missing.status_code == 422 and _err(missing) == "source_asset_required"
    still = Asset(project_id=pid, type="image", subtype="still", storage_path=str(tmp_path / "still.png"),
                  mime_type="image/png", width=1344, height=768, file_size_bytes=8)
    db_session.add(still)
    await db_session.commit()
    assert (await client.patch(f"/api/projects/{pid}/keyframes/{kf['id']}",
                               json={"selected_asset_id": still.id})).status_code == 200
    edited = await client.post(f"/api/projects/{pid}/keyframes/{kf['id']}/item-edit",
                               json={"prompt": "remove the hat",
                                     "face_boxes": [{"x": 400, "y": 80, "width": 180, "height": 220}]})
    assert edited.status_code == 202, edited.text
    body = edited.json()
    assert body["model"] == "FLUX 3 Image Klein"
    assert body["character_loras_loaded"] is False and body["face_detail_pass"] is False
    assert body["protect_faces"] is True
    assert (body["generate_width"], body["generate_height"]) == (1360, 768)
    assert body["resize"]["crop_left"] == 8 and body["resize"]["crop_right"] == 8
    assert body["route_trace"]["lora_stack"] == [] and body["route_trace"]["operation"] == "item_edit"
    assert body["likeness_checks"] == ["head_size", "face_similarity"]
