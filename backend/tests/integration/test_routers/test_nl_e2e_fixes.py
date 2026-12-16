"""Fixes from the NaughtyList end-to-end run on MesaAI (December 7, 2026)."""
import json

import pytest
from sqlalchemy import select

from backend.config import get_settings
from backend.image_registry import explicit_image_ok, gates_pass, runtime_ready, seed_image_registry
from backend.models.model_registry import ModelRegistry
from backend.tests.conftest import act_as, make_user

BEATS = """# Sheet

### Beat 1 — Plate (00:00–00:05)

**Picture.** An empty night quay beside a bronze submarine.

**MiniMax H3 prompt (summary for the clip):**

A 5-second wide shot of an empty night quay beside a bronze submarine.
"""


async def _row(db, key):
    return (await db.execute(select(ModelRegistry).where(ModelRegistry.machine_key == key))).scalar_one()


async def _setup(client, db_session, h3_profile, tmp_path, monkeypatch):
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
    pid = (await client.post("/api/projects/", json={
        "title": "NL", "core_video_model": "minimax_h3", "workflow_profile_id": h3_profile.id})).json()["id"]
    return pid, images


@pytest.mark.asyncio
async def test_switching_the_keeper_lora_demotes_the_old_one(client, db_session, h3_profile, tmp_path, monkeypatch):
    pid, _ = await _setup(client, db_session, h3_profile, tmp_path, monkeypatch)
    cid = (await client.post("/api/characters/", json={"name": "Nick", "description": "Nick", "project_id": pid})).json()["id"]
    a = (await client.post(f"/api/characters/{cid}/loras", json={
        "name": "NICK", "storage_path": "FRIENDS/NICK.safetensors", "trigger": "NICK", "is_keeper": True})).json()
    b = (await client.post(f"/api/characters/{cid}/loras", json={
        "name": "NICK2", "storage_path": "FRIENDS/NICK2.safetensors", "trigger": "NICK", "is_keeper": False})).json()
    for target in (b, a, b):
        resp = await client.patch(f"/api/characters/{cid}/loras/{target['id']}", json={"is_keeper": True})
        assert resp.status_code == 200, resp.text
        loras = (await client.get(f"/api/characters/{cid}")).json()["loras"]
        assert [l["id"] for l in loras if l["is_keeper"]] == [target["id"]]


@pytest.mark.asyncio
async def test_imported_plate_keyframe_uses_the_live_t2i_default(client, db_session, h3_profile, tmp_path, monkeypatch,
                                                                  dispatched):
    pid, images = await _setup(client, db_session, h3_profile, tmp_path, monkeypatch)
    base = f"/api/projects/{pid}/trailer"
    plan = (await client.post(f"{base}/script/preview", json={"sources": [{"name": "s.md", "text": BEATS}]})).json()
    created = (await client.post(f"{base}/script/import", json={"plan": plan, "create_vo": False})).json()["created"]
    kf_id = created["keyframes"][0]
    job = await client.post("/api/jobs/", json={"project_id": pid, "type": "image_generation",
                                                "source_entity_type": "keyframe", "source_entity_id": kf_id})
    assert job.status_code == 201, job.text
    params = dispatched[-1]["args"][1]
    assert params["machine_key"] == "z_image_turbo"
    assert params["model_path"] == str(images / "Z-Image-Turbo")
    zimage = await _row(db_session, "z_image_turbo")
    kf = (await client.get(f"/api/projects/{pid}/keyframes/{kf_id}")).json()
    assert kf["model_id"] == zimage.id


def _h3_image_install(tmp_path, precision: str):
    from types import SimpleNamespace

    root, h3, conv = tmp_path / "image", tmp_path / "h3", tmp_path / "converted"
    (root / "MiniMax-H3-Image").mkdir(parents=True)
    (root / "MiniMax-H3-Image" / "modular_model_index.json").write_text("{}")
    (h3 / "text_encoder").mkdir(parents=True)
    (h3 / "text_encoder" / "config.json").write_text("{}")
    return SimpleNamespace(H3_CONVERTED_DIR=str(conv), IMAGE_MODEL_ROOT=str(root), H3_MODEL_DIR=str(h3),
                           H3_IMAGE_TRANSFORMER_PRECISION=precision, H3_IMAGE_TEXT_ENCODER_PRECISION=precision)


def test_h3_image_is_offered_only_once_its_checkpoints_are_converted(tmp_path, monkeypatch):
    from backend import image_registry

    settings = _h3_image_install(tmp_path, "nvfp4")
    conv = tmp_path / "converted"
    monkeypatch.setattr(image_registry, "get_settings", lambda: settings)
    row = ModelRegistry(machine_key="minimax_h3_image", name="minimax_h3_image", display_name="MiniMax-H3-Image",
                        type="image", architecture="h3", storage_path="/x", is_active=True, fits_target_vram=True,
                        license_authorization_status="recorded", image_role="t2i")
    assert runtime_ready("minimax_h3_image") is False
    assert explicit_image_ok(row) is False and gates_pass(row) is False
    for name in ("image_transformer-modelopt-nvfp4", "text_encoder-modelopt-nvfp4"):
        (conv / name).mkdir(parents=True)
        (conv / name / "modelopt_nvfp4.pth").write_bytes(b"x")
    assert runtime_ready("minimax_h3_image") is True
    assert explicit_image_ok(row) is True and gates_pass(row) is True
    assert runtime_ready("z_image_turbo") is True  # other models need no conversion


def test_h3_image_at_bf16_needs_the_vendor_shards_not_the_conversions(tmp_path, monkeypatch):
    """December 15, 2026: bf16 is the default. It reads the vendor shards, so it is ready without any NVFP4
    conversion and not ready while a shard folder is empty."""
    from backend import image_registry

    settings = _h3_image_install(tmp_path, "bf16")
    monkeypatch.setattr(image_registry, "get_settings", lambda: settings)
    assert runtime_ready("minimax_h3_image") is False
    (tmp_path / "image" / "MiniMax-H3-Image" / "transformer_diffusers").mkdir()
    (tmp_path / "image" / "MiniMax-H3-Image" / "transformer_diffusers" / "a.safetensors").write_bytes(b"x")
    assert runtime_ready("minimax_h3_image") is False  # the text encoder shards are still missing
    (tmp_path / "h3" / "text_encoder" / "model-00001-of-00001.safetensors").write_bytes(b"x")
    assert runtime_ready("minimax_h3_image") is True


@pytest.mark.asyncio
async def test_a_shot_imported_before_its_still_starts_from_the_still_picked_later(client, db_session, h3_profile,
                                                                                   tmp_path, monkeypatch):
    import io

    from PIL import Image

    from backend.models.video_clip import VideoClip
    from backend.services.job_service import _sync_linked_still

    pid, _ = await _setup(client, db_session, h3_profile, tmp_path, monkeypatch)
    base = f"/api/projects/{pid}/trailer"
    plan = (await client.post(f"{base}/script/preview", json={"sources": [{"name": "s.md", "text": BEATS}]})).json()
    created = (await client.post(f"{base}/script/import", json={"plan": plan, "create_vo": False})).json()["created"]
    kf_id, clip_id = created["keyframes"][0], created["shots"][0]
    buf = io.BytesIO()
    Image.new("RGB", (1344, 768)).save(buf, format="PNG")
    still = (await client.post(f"/api/projects/{pid}/assets/", files={"file": ("p.png", buf.getvalue(), "image/png")})).json()["id"]
    assert (await client.patch(f"/api/projects/{pid}/keyframes/{kf_id}", json={"selected_asset_id": still})).status_code == 200
    clip = await db_session.get(VideoClip, clip_id)
    await db_session.refresh(clip)
    assert clip.first_frame_asset_id is None
    await _sync_linked_still(db_session, clip)
    assert clip.first_frame_asset_id == still
    # a first frame set on the shot itself is kept
    clip.first_frame_asset_id = "other"
    await _sync_linked_still(db_session, clip)
    assert clip.first_frame_asset_id == "other"


@pytest.mark.asyncio
async def test_a_video_job_cancelled_in_the_queue_never_runs(client, db_session, test_engine, h3_profile, tmp_path,
                                                            monkeypatch, dispatched):
    from backend.tests.integration.test_routers.test_phase3_operations import _clip, _run_last
    from backend.tests.integration.test_routers.test_phase3_operations import _setup as _p3_setup

    env = await _p3_setup(client, db_session, h3_profile, tmp_path, monkeypatch)
    clip = await _clip(client, env, core_operation="generate_shot", positive_prompt="a quiet lounge")
    job = (await client.post("/api/jobs/", json={"project_id": env.pid, "type": "video_generation",
                                                 "source_entity_type": "videoclip",
                                                 "source_entity_id": clip["id"]})).json()
    assert (await client.delete(f"/api/jobs/{job['id']}")).status_code == 204
    log: list = []
    assert (await _run_last(test_engine, dispatched, log))["status"] == "cancelled"
    assert log == []   # the runtime was never asked to render
    assert (await client.get(f"/api/jobs/{job['id']}")).json()["status"] == "cancelled"
