"""Dev-complete audit P0 items 1-5 and single-user mode (owner decisions, December 7, 2026).

- Single-user mode (MM_SINGLE_USER=true, the shipped default): no token, one built-in local Admin.
- Item 1: the keyframe character picker stores characters and moves the still to FLUX for a keeper LoRA.
- Items 2 and 3: shot create / read / update / delete, the keyframe link, and the shot's characters through to the
  render job (two or more -> Ref2VA keep_consistent; multi_character_route=fl2va overrides).
- Item 4: a finished export downloads with a real file name; media loads without a token in single-user mode.
- Item 5: inpaint and outpaint jobs carry their edit inputs; Cancel is DELETE /jobs/{id}; PNG Sequence is a timeline
  render packed as one ZIP of PNG frames.
"""
import io
import subprocess
import zipfile
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from backend.config import get_settings
from backend.engines import media
from backend.models.asset import Asset
from backend.models.job import Job
from backend.models.keyframe import Keyframe
from backend.models.storyboard import Storyboard
from backend.models.timeline import Timeline
from backend.models.track import Track
from backend.pipelines.adapters.gates import refresh_gates
from backend.tests.conftest import seed_h3_pack


def _err(resp) -> str:
    return resp.json()["detail"]["error_code"]


@pytest.fixture
def single_user(monkeypatch):
    monkeypatch.setattr(get_settings(), "MM_SINGLE_USER", True)


async def _project(client, db_session, h3_profile, tmp_path, monkeypatch, *, seed=True):
    monkeypatch.setattr(get_settings(), "STORAGE_BASE_PATH", str(tmp_path / "storage"))
    resp = await client.post("/api/projects/", json={
        "title": "NaughtyList", "core_video_model": "minimax_h3", "workflow_profile_id": h3_profile.id})
    assert resp.status_code == 201, resp.text
    pid = resp.json()["id"]
    track = await client.post(f"/api/projects/{pid}/tracks/", json={"type": "video", "name": "V1"})
    assert track.status_code == 201, track.text
    if seed:
        from backend.dependencies import get_or_create_local_user

        await seed_h3_pack(db_session, await get_or_create_local_user(db_session), tmp_path, monkeypatch)
        refresh_gates()
    tl = (await db_session.execute(select(Timeline).where(Timeline.project_id == pid))).scalar_one()
    return SimpleNamespace(pid=pid, track_id=track.json()["id"], tl_id=tl.id)


async def _character(client, pid, name):
    resp = await client.post("/api/characters/", json={"name": name, "description": name, "project_id": pid})
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


async def _keyframe(db_session, pid, character_ids, still="still-approved"):
    from backend.dependencies import LOCAL_USER_ID

    sb = (await db_session.execute(select(Storyboard).where(Storyboard.project_id == pid))).scalar_one()
    kf = Keyframe(storyboard_id=sb.id, index=0, positive_prompt="Deb and Lance raise a toast", mode="t2i",
                  selected_asset_id=still, character_ids=list(character_ids), created_by=LOCAL_USER_ID,
                  params={}, lora_stack=[])
    db_session.add(kf)
    await db_session.commit()
    return kf.id


# --------------------------------------------------------------------------- single-user mode

@pytest.mark.asyncio
async def test_single_user_requests_need_no_token(client, db_session, single_user):
    mode = (await client.get("/api/auth/mode")).json()
    assert mode["single_user"] is True and mode["user"]["global_role"] == "admin"
    me = await client.get("/api/users/me")  # no Authorization header at all
    assert me.status_code == 200, me.text
    assert me.json()["email"] == "local@moviemaker.local" and me.json()["global_role"] == "admin"
    assert (await client.get("/api/projects/")).status_code == 200
    # A stale token from an old multi-user session is ignored, not refused.
    stale = await client.get("/api/projects/", headers={"Authorization": "Bearer not-a-real-token"})
    assert stale.status_code == 200

    from backend.dependencies import LOCAL_USER_ID
    from backend.routers.websockets import _authenticate_ws

    payload = await _authenticate_ws(None, None)  # never touches the socket in single-user mode
    assert payload["sub"] == LOCAL_USER_ID


@pytest.mark.asyncio
async def test_multi_user_mode_still_requires_a_token(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "MM_SINGLE_USER", False)
    assert (await client.get("/api/auth/mode")).json() == {"single_user": False, "user": None}
    assert (await client.get("/api/projects/")).status_code == 401
    assert (await client.get("/api/users/me")).status_code == 401


# --------------------------------------------------------------------------- items 2 and 3

@pytest.mark.asyncio
async def test_shot_crud_keyframe_link_and_characters_round_trip(client, db_session, h3_profile, tmp_path,
                                                                 monkeypatch, single_user, dispatched):
    env = await _project(client, db_session, h3_profile, tmp_path, monkeypatch)
    deb, lance, tara = [await _character(client, env.pid, n) for n in ("Deb", "Lance", "Tara")]
    kf_id = await _keyframe(db_session, env.pid, [deb, lance])
    base = f"/api/projects/{env.pid}/videoclips"

    # Create from the keyframe: its still is the first frame and its characters carry over.
    created = await client.post(f"{base}/", json={"track_id": env.track_id, "start_ms": 0, "end_ms": 5167,
                                                  "frames": 124, "keyframe_id": kf_id})
    assert created.status_code == 201, created.text
    shot = created.json()
    assert shot["keyframe_id"] == kf_id and shot["first_frame_asset_id"] == "still-approved"
    assert shot["character_ids"] == [deb, lance] and shot["positive_prompt"] == "Deb and Lance raise a toast"
    assert shot["multi_character_route"] == "ref2va"

    # Read back, single and listed.
    got = (await client.get(f"{base}/{shot['id']}")).json()
    assert got["character_ids"] == [deb, lance] and got["keyframe_id"] == kf_id
    listed = (await client.get(f"{base}/")).json()["items"]
    assert [c["character_ids"] for c in listed if c["id"] == shot["id"]] == [[deb, lance]]

    # Update: characters keep their order; duplicates drop; unknown ids are refused.
    upd = await client.patch(f"{base}/{shot['id']}", json={"character_ids": [tara, deb, tara],
                                                            "positive_prompt": "Tara and Deb toast"})
    assert upd.status_code == 200, upd.text
    assert upd.json()["character_ids"] == [tara, deb] and upd.json()["keyframe_id"] == kf_id
    bad = await client.patch(f"{base}/{shot['id']}", json={"character_ids": ["nobody"]})
    assert bad.status_code == 422 and _err(bad) == "unknown_character"
    bad_route = await client.patch(f"{base}/{shot['id']}", json={"multi_character_route": "t2va"})
    assert bad_route.status_code == 422 and _err(bad_route) == "invalid_multi_character_route"

    # Render: two characters reach the Ref2VA keep_consistent default from PR #27.
    job_body = {"project_id": env.pid, "type": "video_generation", "source_entity_type": "videoclip",
                "source_entity_id": shot["id"]}
    resp = await client.post("/api/jobs/", json=job_body)
    assert resp.status_code == 201, resp.text
    trace = resp.json()["route_trace"]
    assert trace["partition"] == "ref2va" and trace["tool_id"] == "h3.ref2va.multi_character"
    assert trace["extra"]["pictures"][0] == "still-approved"

    # Override per render (job options) and per shot (stored on the shot).
    resp = await client.post("/api/jobs/", json={**job_body, "options": {"multi_character_route": "fl2va"}})
    assert resp.status_code == 201, resp.text
    assert resp.json()["route_trace"]["partition"] == "fl2va"
    upd = await client.patch(f"{base}/{shot['id']}", json={"multi_character_route": "fl2va"})
    assert upd.json()["multi_character_route"] == "fl2va" and upd.json()["character_ids"] == [tara, deb]
    resp = await client.post("/api/jobs/", json=job_body)
    assert resp.json()["route_trace"]["partition"] == "fl2va"
    upd = await client.patch(f"{base}/{shot['id']}", json={"multi_character_route": "ref2va"})
    assert upd.json()["multi_character_route"] == "ref2va"
    assert (await client.post("/api/jobs/", json=job_body)).json()["route_trace"]["partition"] == "ref2va"

    # Unlink the keyframe, then delete the shot.
    upd = await client.patch(f"{base}/{shot['id']}", json={"keyframe_id": ""})
    assert upd.status_code == 200 and upd.json()["keyframe_id"] is None
    assert upd.json()["character_ids"] == [tara, deb]
    assert (await client.delete(f"{base}/{shot['id']}")).status_code == 204
    assert (await client.get(f"{base}/{shot['id']}")).status_code == 404

    # A keyframe from another project cannot be linked.
    other = await _project(client, db_session, h3_profile, tmp_path / "o", monkeypatch, seed=False)
    resp = await client.post(f"/api/projects/{other.pid}/videoclips/", json={
        "track_id": other.track_id, "start_ms": 0, "end_ms": 5167, "frames": 124, "keyframe_id": kf_id})
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_shot_with_one_character_stays_single(client, db_session, h3_profile, tmp_path, monkeypatch,
                                                    single_user, dispatched):
    env = await _project(client, db_session, h3_profile, tmp_path, monkeypatch)
    deb = await _character(client, env.pid, "Deb")
    shot = (await client.post(f"/api/projects/{env.pid}/videoclips/", json={
        "track_id": env.track_id, "start_ms": 0, "end_ms": 5167, "frames": 124, "character_ids": [deb],
        "first_frame_asset_id": "still-deb", "positive_prompt": "Deb smiles"})).json()
    assert shot["character_ids"] == [deb] and shot["keyframe_id"] is None
    resp = await client.post("/api/jobs/", json={"project_id": env.pid, "type": "video_generation",
                                                 "source_entity_type": "videoclip", "source_entity_id": shot["id"]})
    assert resp.status_code == 201, resp.text
    assert resp.json()["route_trace"]["tool_id"] != "h3.ref2va.multi_character"


# --------------------------------------------------------------------------- item 1

@pytest.mark.asyncio
async def test_keyframe_character_picker_round_trip(client, db_session, h3_profile, tmp_path, monkeypatch,
                                                    single_user):
    env = await _project(client, db_session, h3_profile, tmp_path, monkeypatch, seed=False)
    deb, lance = await _character(client, env.pid, "Deb"), await _character(client, env.pid, "Lance")
    kf_id = await _keyframe(db_session, env.pid, [])
    url = f"/api/projects/{env.pid}/keyframes/{kf_id}"
    resp = await client.patch(url, json={"character_ids": [lance, deb]})
    assert resp.status_code == 200, resp.text
    assert resp.json()["character_ids"] == [lance, deb]
    assert (await client.get(url)).json()["character_ids"] == [lance, deb]
    resp = await client.patch(url, json={"character_ids": []})
    assert resp.status_code == 200 and resp.json()["character_ids"] == []
    bad = await client.patch(url, json={"character_ids": ["ghost"]})
    assert bad.status_code == 422 and _err(bad) == "unknown_character"


# --------------------------------------------------------------------------- item 5: edit jobs and cancel

@pytest.mark.asyncio
async def test_inpaint_outpaint_fields_and_cancel(client, db_session, h3_profile, tmp_path, monkeypatch,
                                                  single_user, dispatched):
    env = await _project(client, db_session, h3_profile, tmp_path, monkeypatch, seed=False)
    kf_id = await _keyframe(db_session, env.pid, [])
    body = {"project_id": env.pid, "source_entity_type": "keyframe", "source_entity_id": kf_id}

    resp = await client.post("/api/jobs/", json={**body, "type": "inpaint", "params": {"source_asset_id": "s1"}})
    assert resp.status_code == 422 and _err(resp) == "mask_required"
    resp = await client.post("/api/jobs/", json={**body, "type": "outpaint", "params": {}})
    assert resp.status_code == 422 and _err(resp) == "source_asset_required"

    resp = await client.post("/api/jobs/", json={**body, "type": "inpaint", "params": {
        "source_asset_id": "s1", "mask_asset_id": "m1", "positive_prompt": "a red scarf", "denoise_strength": 1.0,
        "model_path": "/etc/passwd"}})
    assert resp.status_code == 201, resp.text
    sent = dispatched[-1]["args"][1]
    assert (sent["mode"], sent["source_asset_id"], sent["mask_asset_id"], sent["positive_prompt"]) == (
        "inpaint", "s1", "m1", "a red scarf")
    assert sent.get("model_path") != "/etc/passwd"  # only the edit keys pass through
    inpaint_id = resp.json()["id"]

    resp = await client.post("/api/jobs/", json={**body, "type": "outpaint", "params": {
        "source_asset_id": "s1", "positive_prompt": "more sky", "expand_direction": "up", "expand_amount": 128}})
    assert resp.status_code == 201, resp.text
    sent = dispatched[-1]["args"][1]
    assert (sent["mode"], sent["expand_direction"], sent["expand_amount"]) == ("outpaint", "up", 128)

    # Cancel is DELETE /jobs/{id}.
    assert (await client.delete(f"/api/jobs/{inpaint_id}")).status_code == 204
    job = (await client.get(f"/api/jobs/{inpaint_id}")).json()
    assert job["status"] == "cancelled"
    assert (await client.delete(f"/api/jobs/{inpaint_id}")).status_code == 400  # already cancelled


# --------------------------------------------------------------------------- items 4 and 5: exports

@pytest.mark.skipif(not media.available(), reason="ffmpeg not installed")
@pytest.mark.asyncio
async def test_png_sequence_export_and_download_without_token(client, db_session, test_engine, h3_profile,
                                                              tmp_path, monkeypatch, single_user, dispatched):
    from backend.tasks.finishing_tasks import execute_render
    from backend.tests.unit.test_services.test_media_and_worker import make_clip

    env = await _project(client, db_session, h3_profile, tmp_path, monkeypatch)
    clips_dir = tmp_path / "storage" / "outputs" / env.pid / "clips"
    clips_dir.mkdir(parents=True)
    src = make_clip(clips_dir / "a.mp4", seconds=1)
    asset = Asset(project_id=env.pid, type="video", subtype="clip", storage_path=str(src), mime_type="video/mp4",
                  file_size_bytes=1)
    db_session.add(asset)
    await db_session.commit()
    shot = (await client.post(f"/api/projects/{env.pid}/videoclips/", json={
        "track_id": env.track_id, "start_ms": 0, "end_ms": 1000, "frames": 124})).json()
    from backend.models.video_clip import VideoClip

    row = await db_session.get(VideoClip, shot["id"])
    row.output_asset_id = asset.id
    await db_session.commit()

    bad = await client.post(f"/api/projects/{env.pid}/render", json={"resolution": "1024x576",
                                                                       "export_format": "gif"})
    assert bad.status_code == 422
    resp = await client.post(f"/api/projects/{env.pid}/render", json={"resolution": "1024x576",
                                                                        "export_format": "png_sequence"})
    assert resp.status_code == 202, resp.text
    sent = dispatched[-1]
    assert sent["task"] == "finishing.render_timeline" and sent["args"][1]["export_format"] == "png_sequence"
    with Session(create_engine(str(test_engine.url).replace("+aiosqlite", ""))) as s:
        out = execute_render(s, *sent["args"])
    assert out["status"] == "done", out
    export = await db_session.get(Asset, out["asset_id"])
    assert export.subtype == "export" and export.mime_type == "application/zip"
    assert export.storage_path.endswith(".zip")

    # Item 4: the export downloads with a real name and no token.
    dl = await client.get(f"/api/projects/{env.pid}/assets/{export.id}/download")
    assert dl.status_code == 200
    disp = dl.headers["content-disposition"]
    assert disp.startswith("attachment") and ".zip" in disp and "png_sequence_" in disp
    names = zipfile.ZipFile(io.BytesIO(dl.content)).namelist()
    assert names and all(n.startswith("frame_") and n.endswith(".png") for n in names)
    # Media (a thumbnail or a clip) loads inline with no token, and only from its own project.
    thumb = await client.get(f"/api/projects/{env.pid}/assets/{asset.id}/download")
    assert thumb.status_code == 200 and thumb.headers["content-disposition"].startswith("inline")
    other = await _project(client, db_session, h3_profile, tmp_path / "o", monkeypatch, seed=False)
    assert (await client.get(f"/api/projects/{other.pid}/assets/{asset.id}/download")).status_code == 404
    # Files outside the storage roots are still refused.
    outside = Asset(project_id=env.pid, type="video", subtype="clip", storage_path=str(make_clip(
        tmp_path / "outside.mp4", seconds=1)), mime_type="video/mp4", file_size_bytes=1)
    db_session.add(outside)
    await db_session.commit()
    assert (await client.get(f"/api/projects/{env.pid}/assets/{outside.id}/download")).status_code == 403
    job = (await db_session.execute(select(Job).where(Job.id == sent["args"][0]))).scalar_one()
    await db_session.refresh(job)
    assert job.route_trace["asset_id"] == export.id


@pytest.mark.asyncio
async def test_picker_routes_the_still_to_flux_and_back(client, db_session, h3_profile, tmp_path, monkeypatch,
                                                         single_user, dispatched):
    """Item 1: Generate on a keyframe uses the existing still routes. Plain T2I takes the C15 default (Z-Image
    here); picking a character with a keeper FLUX LoRA moves the still to FLUX with that LoRA; clearing moves it back."""
    import json

    from backend.dependencies import get_or_create_local_user
    from backend.image_registry import seed_image_registry
    from backend.models.model_registry import ModelRegistry

    flux_dir = tmp_path / "flux"
    flux_dir.mkdir()
    (flux_dir / "model_index.json").write_text(json.dumps({"_class_name": "FluxPipeline"}))
    images = tmp_path / "images"
    (images / "Z-Image-Turbo").mkdir(parents=True)
    monkeypatch.setattr(get_settings(), "FLUX1_DEV_DIR", str(flux_dir))
    monkeypatch.setattr(get_settings(), "FLUX_LORA_ROOT", str(tmp_path / "loras"))
    monkeypatch.setattr(get_settings(), "IMAGE_MODEL_ROOT", str(images))
    await seed_image_registry(db_session, (await get_or_create_local_user(db_session)).id)
    await db_session.commit()

    async def row(key):
        return (await db_session.execute(select(ModelRegistry).where(ModelRegistry.machine_key == key))).scalar_one()

    flux, zimage = await row("flux1_dev"), await row("z_image_turbo")
    assert (await client.patch(f"/api/models/{flux.id}",
                               json={"license_authorization_status": "recorded"})).status_code == 200
    env = await _project(client, db_session, h3_profile, tmp_path, monkeypatch, seed=False)
    deb = await _character(client, env.pid, "Deb")
    assert (await client.post(f"/api/characters/{deb}/loras", json={
        "name": "DEB", "storage_path": "FRIENDS/DEB.safetensors", "trigger": "DEB", "strength": 1.0, "seed": 1101,
        "is_keeper": True, "base_model": "FLUX.1 Dev"})).status_code == 201

    kf = (await client.post(f"/api/projects/{env.pid}/keyframes/", json={"prompt": "a kitchen"})).json()
    assert kf["model_id"] == zimage.id
    gen = {"project_id": env.pid, "type": "image_generation", "source_entity_type": "keyframe",
           "source_entity_id": kf["id"]}
    assert (await client.post("/api/jobs/", json=gen)).status_code == 201
    assert dispatched[-1]["args"][1]["machine_key"] == "z_image_turbo"

    url = f"/api/projects/{env.pid}/keyframes/{kf['id']}"
    picked = (await client.patch(url, json={"character_ids": [deb]})).json()
    assert picked["character_ids"] == [deb] and picked["model_id"] == flux.id
    assert (await client.post("/api/jobs/", json=gen)).status_code == 201
    sent = dispatched[-1]["args"][1]
    assert sent["machine_key"] == "flux1_dev" and sent["positive_prompt"].startswith("DEB")

    cleared = (await client.patch(url, json={"character_ids": []})).json()
    assert cleared["character_ids"] == [] and cleared["model_id"] == zimage.id
    assert (await client.post("/api/jobs/", json=gen)).status_code == 201
    assert dispatched[-1]["args"][1]["machine_key"] == "z_image_turbo"
