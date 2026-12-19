"""Character composite endpoint (December 19, 2026): queues one FLUX job that renders the character alone with their
keeper LoRA, cuts them out with SAM 3.1 and places them in the box."""
import io
import json

import pytest
from PIL import Image
from sqlalchemy import select

from backend.audio_registry import seed_audio_registry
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


async def _setup(client, db_session, h3_profile, tmp_path, monkeypatch, *, with_sam=True):
    admin = await make_user(db_session)
    await db_session.commit()
    act_as(admin)
    flux_dir = tmp_path / "flux"
    flux_dir.mkdir()
    (flux_dir / "model_index.json").write_text(json.dumps({"_class_name": "FluxPipeline"}))
    images = tmp_path / "images"
    (images / "Z-Image-Turbo").mkdir(parents=True)
    audio = tmp_path / "audio"
    audio.mkdir()
    if with_sam:
        (audio / "sam3.1").mkdir()
        (audio / "sam3.1" / "sam3.1_multiplex.pt").write_bytes(b"x")
    monkeypatch.setattr(get_settings(), "FLUX1_DEV_DIR", str(flux_dir))
    monkeypatch.setattr(get_settings(), "FLUX_LORA_ROOT", str(tmp_path / "loras"))
    monkeypatch.setattr(get_settings(), "IMAGE_MODEL_ROOT", str(images))
    monkeypatch.setattr(get_settings(), "AUDIO_MODEL_ROOT", str(audio))
    await seed_image_registry(db_session, admin.id)
    await seed_audio_registry(db_session, admin.id)
    await db_session.commit()
    flux = (await db_session.execute(select(ModelRegistry).where(ModelRegistry.machine_key == "flux1_dev"))).scalar_one()
    assert (await client.patch(f"/api/models/{flux.id}", json={"license_authorization_status": "recorded"})).status_code == 200
    pid = (await client.post("/api/projects/", json={
        "title": "Helm", "core_video_model": "minimax_h3", "workflow_profile_id": h3_profile.id})).json()["id"]
    sid = (await client.post("/api/characters/", json={"name": "Sid", "description": "Sid", "project_id": pid})).json()["id"]
    assert (await client.post(f"/api/characters/{sid}/loras", json={
        "name": "SID", "storage_path": "FRIENDS/SID.safetensors", "trigger": "SID", "strength": 1.0, "seed": 202,
        "is_keeper": True, "base_model": "FLUX.1 Dev"})).status_code == 201
    jen = (await client.post("/api/characters/", json={"name": "Jen", "description": "Jen", "project_id": pid})).json()["id"]
    up = await client.post(f"/api/projects/{pid}/assets/", files={"file": ("plate.png", _png(), "image/png")})
    assert up.status_code == 201, up.text
    kf = (await client.post(f"/api/projects/{pid}/keyframes/", json={"prompt": "the helm"})).json()
    assert (await client.patch(f"/api/projects/{pid}/keyframes/{kf['id']}",
                               json={"selected_asset_id": up.json()["id"]})).status_code == 200
    return {"pid": pid, "sid": sid, "jen": jen, "plate": up.json()["id"], "flux_dir": flux_dir, "audio": audio,
            "tmp": tmp_path, "base": f"/api/projects/{pid}/keyframes/{kf['id']}/character-composite"}


@pytest.mark.asyncio
async def test_composite_queues_a_solo_lora_render_cut_out_and_placed_in_the_box(client, db_session, h3_profile,
                                                                                 tmp_path, monkeypatch, dispatched):
    s = await _setup(client, db_session, h3_profile, tmp_path, monkeypatch)
    resp = await client.post(s["base"], json={
        "character_id": s["sid"], "person_box": [700, 30, 300, 900],
        "prompt": "waist-up, three-quarter view, smiling down to his right, charcoal sharkskin dinner jacket"})
    assert resp.status_code == 202, resp.text
    body = resp.json()
    assert body["operation"] == "character_composite" and body["lora"] == "SID" and body["seed"] == 202
    assert body["person_box"] == [700, 30, 300, 738]          # clamped to the still
    assert body["solo_size"] == [768, 1344]                   # tall box: the FLUX portrait size
    sent = dispatched[-1]
    assert sent["task"] == "tasks.image_generation" and sent["queue"] == "gpu_h3"
    params = sent["args"][1]
    assert params["mode"] == "inpaint" and "face_box" not in params
    assert params["model_path"] == str(s["flux_dir"]) and params["source_asset_id"] == s["plate"]
    assert params["lora_stack"][0]["storage_path"] == str(s["tmp"] / "loras" / "FRIENDS/SID.safetensors")
    comp = params["composite"]
    assert comp["solo_prompt"].startswith("SID, waist-up") and "Only this one person" in comp["solo_prompt"]
    assert comp["blend_prompt"].startswith("SID, ") and comp["blend_strength"] == 0.75
    assert comp["remove_existing"] is True and comp["sam_dir"] == str(s["audio"] / "sam3.1")
    assert params["route_trace"]["operation"] == "character_composite"


@pytest.mark.asyncio
async def test_composite_refuses_what_it_cannot_do(client, db_session, h3_profile, tmp_path, monkeypatch, dispatched):
    s = await _setup(client, db_session, h3_profile, tmp_path, monkeypatch)
    ok = {"character_id": s["sid"], "person_box": [700, 30, 300, 700], "prompt": "waist-up"}
    no_lora = await client.post(s["base"], json={**ok, "character_id": s["jen"]})
    assert no_lora.status_code == 422 and _err(no_lora) == "lora_load_failed"
    tiny = await client.post(s["base"], json={**ok, "person_box": [700, 30, 10, 700]})
    assert tiny.status_code == 422 and _err(tiny) == "person_box_invalid"
    weak = await client.post(s["base"], json={**ok, "blend_strength": 0.2})
    assert weak.status_code == 422 and _err(weak) == "strength_out_of_range"
    blank = await client.post(s["base"], json={**ok, "prompt": "  "})
    assert blank.status_code == 422 and _err(blank) == "prompt_required"
    assert not dispatched


@pytest.mark.asyncio
async def test_composite_needs_sam(client, db_session, h3_profile, tmp_path, monkeypatch, dispatched):
    s = await _setup(client, db_session, h3_profile, tmp_path, monkeypatch, with_sam=False)
    resp = await client.post(s["base"], json={"character_id": s["sid"], "person_box": [700, 30, 300, 700],
                                              "prompt": "waist-up"})
    assert resp.status_code == 409 and _err(resp) == "missing_model_piece"


@pytest.mark.asyncio
async def test_composite_flip_and_background_reach_the_worker(client, db_session, h3_profile, tmp_path, monkeypatch,
                                                              dispatched):
    s = await _setup(client, db_session, h3_profile, tmp_path, monkeypatch)
    resp = await client.post(s["base"], json={"character_id": s["sid"], "person_box": [700, 30, 300, 700],
                                              "prompt": "waist-up", "flip": True,
                                              "background": "the bronze helm wall with round portholes"})
    assert resp.status_code == 202, resp.text
    comp = dispatched[-1]["args"][1]["composite"]
    assert comp["flip"] is True and comp["blend_strength"] == 0.75
    assert comp["plate_prompt"].startswith("the bronze helm wall with round portholes. Nobody standing there.")
    assert dispatched[-1]["args"][1]["route_trace"]["flip"] is True


@pytest.mark.asyncio
async def test_composite_remove_boxes_reach_the_worker_and_are_checked(client, db_session, h3_profile, tmp_path,
                                                                     monkeypatch, dispatched):
    s = await _setup(client, db_session, h3_profile, tmp_path, monkeypatch)
    ok = {"character_id": s["sid"], "person_box": [700, 30, 300, 700], "prompt": "waist-up"}
    resp = await client.post(s["base"], json={**ok, "remove_boxes": [[450, 520, 260, 140]]})
    assert resp.status_code == 202, resp.text
    assert dispatched[-1]["args"][1]["composite"]["remove_boxes"] == [[450, 520, 260, 140]]
    assert dispatched[-1]["args"][1]["route_trace"]["remove_boxes"] == [[450, 520, 260, 140]]
    count = len(dispatched)
    bad = await client.post(s["base"], json={**ok, "remove_boxes": [[450, 520, 5, 5]]})
    assert bad.status_code == 422 and _err(bad) == "remove_boxes_invalid"
    keep = await client.post(s["base"], json={**ok, "remove_existing": False, "remove_boxes": [[450, 520, 260, 140]]})
    assert keep.status_code == 422 and _err(keep) == "remove_boxes_invalid"
    assert len(dispatched) == count


@pytest.mark.asyncio
async def test_picking_a_lora_character_drops_a_size_flux_cannot_render(client, db_session, h3_profile, tmp_path,
                                                                        monkeypatch, dispatched):
    """December 19: an H3-Image keyframe (5472x3072) switched to FLUX by its character kept the size and the job
    was refused. The size is now dropped, so the job maps the project canvas to FLUX's whitelist."""
    s = await _setup(client, db_session, h3_profile, tmp_path, monkeypatch)
    kf = (await client.post(f"/api/projects/{s['pid']}/keyframes/", json={"prompt": "the bar"})).json()
    url = f"/api/projects/{s['pid']}/keyframes/{kf['id']}"
    assert (await client.patch(url, json={"params": {"title": "09", "width": 5472, "height": 3072}})).status_code == 200
    resp = await client.patch(url, json={"character_ids": [s["sid"]]})
    assert resp.status_code == 200, resp.text
    params = resp.json()["params"]
    assert params["title"] == "09" and "width" not in params and "height" not in params
    job = await client.post("/api/jobs/", json={"project_id": s["pid"], "type": "image_generation",
                                                "source_entity_type": "keyframe", "source_entity_id": kf["id"]})
    assert job.status_code in (200, 201, 202), job.text
    sent = dispatched[-1]["args"][1]
    assert (sent["width"], sent["height"]) == (1344, 768)
    # A size the new model does render is kept.
    assert (await client.patch(url, json={"character_ids": [], "params": {"width": 1024, "height": 1024}})).status_code == 200


@pytest.mark.asyncio
async def test_outpaint_of_a_character_still_paints_with_the_keeper_lora(client, db_session, h3_profile, tmp_path,
                                                                        monkeypatch, dispatched):
    """December 19, 2026: a zoom out that adds a character's head must paint it with their LoRA, once."""
    s = await _setup(client, db_session, h3_profile, tmp_path, monkeypatch)
    kf_url = s["base"].rsplit("/", 1)[0]
    kf_id = kf_url.rsplit("/", 1)[1]
    assert (await client.patch(kf_url, json={"character_ids": [s["sid"]], "variation_count": 4})).status_code == 200
    body = {"project_id": s["pid"], "source_entity_type": "keyframe", "source_entity_id": kf_id, "type": "outpaint"}
    resp = await client.post("/api/jobs/", json={**body, "params": {
        "source_asset_id": s["plate"], "positive_prompt": "her face and hair above the pour",
        "expand_direction": "top", "expand_amount": 192}})
    assert resp.status_code == 201, resp.text
    sent = dispatched[-1]["args"][1]
    assert (sent["mode"], sent["expand_direction"], sent["expand_amount"]) == ("outpaint", "up", 192)
    assert sent["machine_key"] == "flux1_dev" and sent["variation_count"] == 1
    assert [e["name"] for e in sent["lora_stack"]] == ["SID"] and sent["lora_stack"][0]["weight"] == 1.0
    assert sent["positive_prompt"] == "SID, her face and hair above the pour"
    tiny = await client.post("/api/jobs/", json={**body, "params": {"source_asset_id": s["plate"],
                                                                     "expand_amount": 4}})
    assert tiny.status_code == 422 and _err(tiny) == "invalid_expand_amount"
