"""Project core-model lock: v1.4 A5.7 acceptance criteria as amended by v1.5 B10."""
import uuid

import pytest
from sqlalchemy import select

from backend.models.keyframe import Keyframe
from backend.models.project import Project
from backend.models.storyboard import Storyboard
from backend.models.timeline import Timeline
from backend.models.track import Track
from backend.models.video_clip import VideoClip
from backend.tests.conftest import act_as, make_user


def _err(resp) -> str:
    return resp.json()["detail"]["error_code"]


@pytest.mark.asyncio
async def test_create_requires_core_model_and_profile(client, db_session, h3_profile):
    admin = await make_user(db_session)
    await db_session.commit()
    act_as(admin)
    before = (await db_session.execute(select(Project))).scalars().all()

    resp = await client.post("/api/projects/", json={"title": "No lock"})
    assert resp.status_code == 422 and _err(resp) == "core_model_required"
    after = (await db_session.execute(select(Project))).scalars().all()
    assert len(after) == len(before)  # no row inserted


@pytest.mark.asyncio
async def test_only_minimax_h3_is_accepted(client, db_session, h3_profile):
    admin = await make_user(db_session)
    await db_session.commit()
    act_as(admin)
    for family in ("ltx_2_5", "wan_bernini"):
        resp = await client.post("/api/projects/", json={
            "title": "Dropped family", "core_video_model": family, "workflow_profile_id": h3_profile.id})
        assert resp.status_code == 422, family
        assert _err(resp) == "core_model_required"


@pytest.mark.asyncio
async def test_create_h3_project_defaults(client, db_session, h3_profile):
    admin = await make_user(db_session)
    await db_session.commit()
    act_as(admin)
    resp = await client.post("/api/projects/", json={
        "title": "H3 film", "core_video_model": "minimax_h3", "workflow_profile_id": h3_profile.id})
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["core_video_model"] == "minimax_h3"
    assert body["workflow_profile_key"] == "h3_default"
    assert body["h3_base_variant"] == "turbo8"  # v1.5 B10; default turbo8 since v1.6 C17-06
    # v1.6 C6: the default canvas is the trained 1344x768. It is offered and not VRAM-verified.
    assert (body["fps"], body["resolution_w"], body["resolution_h"]) == (24, 1344, 768)


@pytest.mark.asyncio
async def test_profile_must_match_family_and_fps_must_be_legal(client, db_session, h3_profile):
    admin = await make_user(db_session)
    await db_session.commit()
    act_as(admin)
    resp = await client.post("/api/projects/", json={
        "title": "Bad profile", "core_video_model": "minimax_h3", "workflow_profile_id": str(uuid.uuid4())})
    assert resp.status_code == 422 and _err(resp) == "profile_model_mismatch"
    resp = await client.post("/api/projects/", json={
        "title": "Bad fps", "core_video_model": "minimax_h3", "workflow_profile_id": h3_profile.id, "fps": 30})
    assert resp.status_code == 422 and _err(resp) == "profile_limit_violation"
    resp = await client.post("/api/projects/", json={
        "title": "Bad variant", "core_video_model": "minimax_h3", "workflow_profile_id": h3_profile.id,
        "h3_base_variant": "lightx2v4"})
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_core_model_and_profile_are_immutable(client, db_session, h3_profile):
    admin = await make_user(db_session)
    await db_session.commit()
    act_as(admin)
    pid = (await client.post("/api/projects/", json={
        "title": "Locked", "core_video_model": "minimax_h3", "workflow_profile_id": h3_profile.id})).json()["id"]
    for field, value in (("core_video_model", "minimax_h3"), ("workflow_profile_id", h3_profile.id)):
        resp = await client.patch(f"/api/projects/{pid}", json={field: value})
        assert resp.status_code == 409 and _err(resp) == "core_model_immutable"
    # Base variant is the same family; an Admin may change it (v1.5 B2-03).
    resp = await client.patch(f"/api/projects/{pid}", json={"h3_base_variant": "quality"})
    assert resp.status_code == 200 and resp.json()["h3_base_variant"] == "quality"


@pytest.mark.asyncio
async def test_legacy_project_assign_once(client, db_session, h3_profile):
    admin = await make_user(db_session)
    legacy = Project(title="Before Phase 1", created_by=admin.id, fps=24, resolution_w=1344, resolution_h=768)
    db_session.add(legacy)
    await db_session.commit()
    act_as(admin)

    got = (await client.get(f"/api/projects/{legacy.id}")).json()
    assert got["core_video_model"] is None
    body = {"core_video_model": "minimax_h3", "workflow_profile_id": h3_profile.id}
    resp = await client.post(f"/api/projects/{legacy.id}/assign-core-model", json=body)
    assert resp.status_code == 200 and resp.json()["core_video_model"] == "minimax_h3"
    assert resp.json()["h3_base_variant"] == "turbo8"
    resp = await client.post(f"/api/projects/{legacy.id}/assign-core-model", json=body)
    assert resp.status_code == 409 and _err(resp) == "core_model_immutable"


@pytest.mark.asyncio
async def test_clone_copies_metadata_and_clears_outputs(client, db_session, h3_profile, tmp_path):
    from backend.models.asset import Asset

    admin = await make_user(db_session)
    await db_session.commit()
    act_as(admin)
    src_id = (await client.post("/api/projects/", json={
        "title": "Source", "core_video_model": "minimax_h3", "workflow_profile_id": h3_profile.id})).json()["id"]

    still = tmp_path / "still.png"
    still.write_bytes(b"png")
    video = tmp_path / "shot.mp4"
    video.write_bytes(b"mp4")
    img = Asset(project_id=src_id, type="image", subtype="still", storage_path=str(still), mime_type="image/png",
                file_size_bytes=3)
    out = Asset(project_id=src_id, type="video", subtype="clip", storage_path=str(video), mime_type="video/mp4",
                file_size_bytes=3)
    db_session.add_all([img, out])
    sb = (await db_session.execute(select(Storyboard).where(Storyboard.project_id == src_id))).scalar_one()
    db_session.add(Keyframe(storyboard_id=sb.id, index=0, positive_prompt="a fox", selected_asset_id=img.id,
                            candidate_asset_ids=[img.id], created_by=admin.id))
    tl = (await db_session.execute(select(Timeline).where(Timeline.project_id == src_id))).scalar_one()
    track = Track(timeline_id=tl.id, type="video", name="V1", order=0)
    db_session.add(track)
    await db_session.flush()
    db_session.add(VideoClip(track_id=track.id, start_ms=0, end_ms=5000, order=0, output_asset_id=out.id,
                             render_state="done", core_operation="generate_shot", first_frame_asset_id=img.id))
    await db_session.commit()

    resp = await client.post(f"/api/projects/{src_id}/clone", json={
        "title": "Clone", "core_video_model": "minimax_h3", "workflow_profile_id": h3_profile.id,
        "h3_base_variant": "turbo8"})
    assert resp.status_code == 201, resp.text
    new_id = resp.json()["id"]
    assert resp.json()["h3_base_variant"] == "turbo8"

    db_session.expire_all()
    new_sb = (await db_session.execute(select(Storyboard).where(Storyboard.project_id == new_id))).scalar_one()
    kf = (await db_session.execute(select(Keyframe).where(Keyframe.storyboard_id == new_sb.id))).scalar_one()
    assert kf.positive_prompt == "a fox"
    new_asset = await db_session.get(Asset, kf.selected_asset_id)
    assert new_asset.project_id == new_id and new_asset.storage_path != str(still)  # own copy of the file
    new_tl = (await db_session.execute(select(Timeline).where(Timeline.project_id == new_id))).scalar_one()
    new_track = (await db_session.execute(select(Track).where(Track.timeline_id == new_tl.id))).scalar_one()
    clip = (await db_session.execute(select(VideoClip).where(VideoClip.track_id == new_track.id))).scalar_one()
    assert clip.render_state == "unrendered" and clip.output_asset_id is None  # stale outputs not reused
    assert clip.core_operation == "generate_shot"
    assert clip.first_frame_asset_id == kf.selected_asset_id  # inputs copied once and shared within the clone


@pytest.mark.asyncio
async def test_workflow_profiles_list_hides_internal_routes(client, db_session, h3_profile):
    viewer = await make_user(db_session, role="user")
    await db_session.commit()
    act_as(viewer)
    resp = await client.get("/api/workflow-profiles/", params={"core_video_model": "minimax_h3"})
    assert resp.status_code == 200
    items = resp.json()["items"]
    assert [p["profile_key"] for p in items] == ["h3_default"]
    assert "supported_modes" not in items[0]
    for name in ("t2va", "fl2va", "ref2va"):
        assert name not in resp.text
