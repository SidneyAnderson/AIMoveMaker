"""Owner decisions of December 2, 2026 (v1.5 B2-03, B5-04)."""
import pytest
from sqlalchemy import select

from backend.models.job import Job
from backend.models.video_clip import VideoClip
from backend.tests.integration.test_routers.test_phase3_operations import (
    _asset, _clip, _run_last, _setup, refs_passthrough,  # noqa: F401
)
from backend.tests.unit.test_services.test_media_and_worker import make_clip


@pytest.mark.asyncio
async def test_continuation_chooses_turbo_or_quality(client, db_session, test_engine, h3_profile, tmp_path,
                                                     monkeypatch, dispatched, refs_passthrough):  # noqa: F811
    env = await _setup(client, db_session, h3_profile, tmp_path, monkeypatch)
    src = await _asset(db_session, env.pid, make_clip(tmp_path / "s.mp4", seconds=124 / 24), kind="video",
                       subtype="clip", mime="video/mp4")
    root = await _clip(client, env, core_operation="generate_shot", positive_prompt="x")
    row = await db_session.get(VideoClip, root["id"])
    row.output_asset_id = src
    await db_session.commit()
    url = f"/api/projects/{env.pid}/videoclips/{root['id']}/continue"

    turbo = (await client.post(url, json={})).json()
    job = (await db_session.execute(select(Job).where(Job.id == turbo["job"]["id"]))).scalar_one()
    assert (job.route_trace["base_variant"], job.route_trace["steps"]) == ("turbo8", 8)  # the default base (v1.6 C17-06)

    quality = (await client.post(url, json={"quality_base": True})).json()
    assert dispatched[-1]["args"][3]["options"]["continue_quality_base"] is True
    job = (await db_session.execute(select(Job).where(Job.id == quality["job"]["id"]))).scalar_one()
    assert (job.route_trace["base_variant"], job.route_trace["steps"]) == ("quality", 12)
    log: list = []
    assert (await _run_last(test_engine, dispatched, log))["status"] == "done"
    assert log[-1]["steps"] == 12 and log[-1]["ckpt"].endswith("transformer_ref-modelopt-nvfp4/modelopt_nvfp4.pth")

    pre = (await client.post(f"/api/projects/{env.pid}/preflight", json={"clip_id": quality["clip"]["id"]})).json()
    assert not any(w["code"] == "lora_continuation_warning" for w in pre["lora_warnings"])
    pre = (await client.post(f"/api/projects/{env.pid}/preflight", json={"clip_id": turbo["clip"]["id"]})).json()
    assert any(w["code"] == "lora_continuation_warning" for w in pre["lora_warnings"])


@pytest.mark.asyncio
async def test_admin_changes_base_variant_after_creation(client, db_session, h3_profile, tmp_path, monkeypatch):
    from backend.tests.conftest import act_as

    env = await _setup(client, db_session, h3_profile, tmp_path, monkeypatch)
    act_as(env.admin)
    resp = await client.patch(f"/api/projects/{env.pid}", json={"h3_base_variant": "quality"})
    assert resp.status_code == 200, resp.text
    assert resp.json()["h3_base_variant"] == "quality"
