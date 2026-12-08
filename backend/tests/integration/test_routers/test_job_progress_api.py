"""GET /jobs/{id} carries the progress bar fields: stage, step counter, ETA, heartbeat and the stalled flag."""
from datetime import datetime, timedelta, timezone

import pytest

from backend.config import get_settings
from backend.dependencies import LOCAL_USER_ID
from backend.models.job import Job


@pytest.fixture
def single_user(monkeypatch):
    monkeypatch.setattr(get_settings(), "MM_SINGLE_USER", True)


@pytest.mark.asyncio
async def test_job_payload_reports_progress_and_stale_heartbeat(client, db_session, single_user):
    now = datetime.now(timezone.utc)
    fresh = Job(user_id=LOCAL_USER_ID, type="video_generation", source_entity_type="videoclip",
                source_entity_id="clip-1", status="running", progress_pct=42, current_step=2, total_steps=4,
                eta_seconds=210, progress_stage="denoising", started_at=now - timedelta(minutes=5),
                last_progress_at=now - timedelta(seconds=10))
    stale = Job(user_id=LOCAL_USER_ID, type="inpaint", source_entity_type="keyframe", source_entity_id="kf-1",
                status="running", progress_pct=30, progress_stage="face pass: denoising",
                started_at=now - timedelta(minutes=20), last_progress_at=now - timedelta(minutes=6))
    db_session.add_all([fresh, stale])
    await db_session.commit()

    a = (await client.get(f"/api/jobs/{fresh.id}")).json()
    assert a["progress_stage"] == "denoising"
    assert (a["current_step"], a["total_steps"], a["eta_seconds"]) == (2, 4, 210)
    assert a["progress_stale"] is False and a["seconds_since_progress"] < 60

    b = (await client.get(f"/api/jobs/{stale.id}")).json()
    assert b["progress_stale"] is True and b["seconds_since_progress"] >= 300
    assert b["progress_stale_after_s"] == 120

    listed = (await client.get("/api/jobs/")).json()["items"]
    assert {j["id"] for j in listed} >= {fresh.id, stale.id}
    assert all("progress_stale" in j for j in listed)
