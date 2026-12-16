"""Face detail pass endpoint (v1.6 C5 route B), wired December 7, 2026 for the NaughtyList nine-person still."""
import io
import json

import pytest
from PIL import Image
from sqlalchemy import select

from backend.config import get_settings
from backend.image_registry import seed_image_registry
from backend.models.model_registry import ModelRegistry
from backend.tests.conftest import act_as, make_user


def _err(resp) -> str:
    return resp.json()["detail"]["error_code"]


def _png(w=1344, h=768) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (w, h), (40, 50, 60)).save(buf, format="PNG")
    return buf.getvalue()


@pytest.mark.asyncio
async def test_face_pass_queues_a_flux_lora_inpaint_of_one_face(client, db_session, h3_profile, tmp_path,
                                                                 monkeypatch, dispatched):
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
    flux = (await db_session.execute(select(ModelRegistry).where(ModelRegistry.machine_key == "flux1_dev"))).scalar_one()
    assert (await client.patch(f"/api/models/{flux.id}", json={"license_authorization_status": "recorded"})).status_code == 200
    pid = (await client.post("/api/projects/", json={
        "title": "Toast", "core_video_model": "minimax_h3", "workflow_profile_id": h3_profile.id})).json()["id"]
    deb = (await client.post("/api/characters/", json={"name": "Deb", "description": "Deb", "project_id": pid})).json()["id"]
    assert (await client.post(f"/api/characters/{deb}/loras", json={
        "name": "DEB", "storage_path": "FRIENDS/DEB.safetensors", "trigger": "DEB", "strength": 1.0, "seed": 1101,
        "is_keeper": True, "base_model": "FLUX.1 Dev"})).status_code == 201
    jen = (await client.post("/api/characters/", json={"name": "Jen", "description": "Jen", "project_id": pid})).json()["id"]

    up = await client.post(f"/api/projects/{pid}/assets/", files={"file": ("group.png", _png(), "image/png")})
    assert up.status_code == 201, up.text
    group = up.json()["id"]
    kf = (await client.post(f"/api/projects/{pid}/keyframes/", json={"prompt": "nine friends toast"})).json()
    assert (await client.patch(f"/api/projects/{pid}/keyframes/{kf['id']}", json={"selected_asset_id": group})).status_code == 200
    base = f"/api/projects/{pid}/keyframes/{kf['id']}/face-pass"

    resp = await client.post(base, json={"character_id": deb, "face_box": [600, 200, 40, 48], "strength": 0.7})
    assert resp.status_code == 202, resp.text
    body = resp.json()
    assert body["operation"] == "face_pass" and body["lora"] == "DEB" and body["seed"] == 1101
    sent = dispatched[-1]
    assert sent["task"] == "tasks.image_generation" and sent["queue"] == "gpu_h3"
    params = sent["args"][1]
    assert params["mode"] == "inpaint" and params["face_box"] == [600, 200, 40, 48]
    assert params["model_path"] == str(flux_dir) and params["machine_key"] == "flux1_dev"
    assert params["positive_prompt"].startswith("DEB, ") and params["denoise_strength"] == 0.7
    assert params["source_asset_id"] == group and params["variation_count"] == 1
    assert params["lora_stack"][0]["storage_path"] == str(tmp_path / "loras" / "FRIENDS/DEB.safetensors")
    assert (params["steps"], params["cfg_scale"]) == (28, 3.5)
    assert params["route_trace"]["operation"] == "face_pass" and params["route_trace"]["character"] == "Deb"

    # No keeper LoRA: the default route needs one.
    no_lora = await client.post(base, json={"character_id": jen, "face_box": [600, 200, 40, 48]})
    assert no_lora.status_code == 422 and _err(no_lora) == "lora_load_failed"
    # The box must sit inside the still, and the strength in the C5 range.
    outside = await client.post(base, json={"character_id": deb, "face_box": [1330, 200, 40, 48]})
    assert outside.status_code == 422 and _err(outside) == "face_box_invalid"
    strong = await client.post(base, json={"character_id": deb, "face_box": [600, 200, 40, 48], "strength": 0.95})
    assert strong.status_code == 422 and _err(strong) == "strength_out_of_range"


@pytest.mark.asyncio
async def test_h3_image_face_pass_uses_the_portrait_and_no_lora(client, db_session, h3_profile, tmp_path, monkeypatch,
                                                                dispatched):
    """Route H (trial, December 13, 2026): MiniMax-H3-Image edits the face crop with the portrait as <Picture 2>."""
    admin = await make_user(db_session)
    await db_session.commit()
    act_as(admin)
    images = tmp_path / "images"
    (images / "MiniMax-H3-Image").mkdir(parents=True)
    (images / "Z-Image-Turbo").mkdir(parents=True)
    conv = tmp_path / "converted"
    for name in ("image_transformer-modelopt-nvfp4", "text_encoder-modelopt-nvfp4"):
        (conv / name).mkdir(parents=True)
        (conv / name / "modelopt_nvfp4.pth").write_bytes(b"x")
    (images / "MiniMax-H3-Image" / "modular_model_index.json").write_text(
        '{"_class_name": "MiniMaxH3ImageModularPipeline"}')
    h3_dir = tmp_path / "MiniMax-H3"
    (h3_dir / "text_encoder").mkdir(parents=True)
    (h3_dir / "text_encoder" / "config.json").write_text("{}")
    monkeypatch.setattr(get_settings(), "IMAGE_MODEL_ROOT", str(images))
    monkeypatch.setattr(get_settings(), "H3_CONVERTED_DIR", str(conv))
    monkeypatch.setattr(get_settings(), "H3_MODEL_DIR", str(h3_dir))
    monkeypatch.setattr(get_settings(), "H3_IMAGE_TRANSFORMER_PRECISION", "nvfp4")  # this install is converted
    monkeypatch.setattr(get_settings(), "H3_IMAGE_TEXT_ENCODER_PRECISION", "nvfp4")
    await seed_image_registry(db_session, admin.id)
    await db_session.commit()
    h3i = (await db_session.execute(
        select(ModelRegistry).where(ModelRegistry.machine_key == "minimax_h3_image"))).scalar_one()
    assert (await client.patch(f"/api/models/{h3i.id}", json={"license_authorization_status": "recorded"})).status_code == 200
    pid = (await client.post("/api/projects/", json={
        "title": "Toast", "core_video_model": "minimax_h3", "workflow_profile_id": h3_profile.id})).json()["id"]
    still = (await client.post(f"/api/projects/{pid}/assets/", files={"file": ("group.png", _png(), "image/png")})).json()["id"]
    face = (await client.post(f"/api/projects/{pid}/assets/", files={"file": ("deb.png", _png(512, 512), "image/png")})).json()["id"]
    deb = (await client.post("/api/characters/", json={"name": "Deb", "description": "Deb", "project_id": pid})).json()["id"]
    jen = (await client.post("/api/characters/", json={"name": "Jen", "description": "Jen", "project_id": pid})).json()["id"]
    assert (await client.patch(f"/api/characters/{deb}", json={"portrait_asset_id": face})).status_code == 200
    kf = (await client.post(f"/api/projects/{pid}/keyframes/", json={"prompt": "nine friends toast"})).json()
    assert (await client.patch(f"/api/projects/{pid}/keyframes/{kf['id']}", json={"selected_asset_id": still})).status_code == 200
    base = f"/api/projects/{pid}/keyframes/{kf['id']}/face-pass"

    resp = await client.post(base, json={"character_id": deb, "face_box": [600, 200, 40, 48], "route": "h3_image",
                                         "seed": 7})
    assert resp.status_code == 202, resp.text
    body = resp.json()
    assert (body["route"], body["lora"], body["seed"]) == ("h3_image", None, 7)
    params = dispatched[-1]["args"][1]
    assert dispatched[-1]["task"] == "tasks.image_generation"
    assert (params["machine_key"], params["face_route"], params["mode"]) == ("minimax_h3_image", "h3_image", "inpaint")
    assert params["portrait_asset_id"] == face and params["source_asset_id"] == still
    assert params["lora_stack"] == [] and params["face_box"] == [600, 200, 40, 48]
    assert "<Picture 2>" in params["positive_prompt"]
    assert params["route_trace"]["route"] == "H" and params["route_trace"]["trial"] is True

    # No portrait: route H has nothing to match the face to.
    no_portrait = await client.post(base, json={"character_id": jen, "face_box": [600, 200, 40, 48], "route": "h3_image"})
    assert no_portrait.status_code == 422 and _err(no_portrait) == "portrait_required"
    unknown = await client.post(base, json={"character_id": deb, "face_box": [600, 200, 40, 48], "route": "krea"})
    assert unknown.status_code == 422 and _err(unknown) == "unknown_face_route"
