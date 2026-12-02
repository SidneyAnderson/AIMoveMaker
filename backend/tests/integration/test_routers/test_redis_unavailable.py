"""v1.4 A4.6: with Redis unreachable, jobs are refused fast (503 redis_unavailable), none is left queued, and the
health check fails."""
import time

import pytest
from sqlalchemy import func, select

from backend import task_dispatch
from backend.config import get_settings
from backend.models.job import Job
from backend.models.project_member import ProjectMember
from backend.models.project import Project
from backend.tests import conftest
from backend.tests.conftest import act_as, make_user


@pytest.fixture
def redis_down(monkeypatch):
    monkeypatch.setattr(get_settings(), "REDIS_URL", "redis://127.0.0.1:1/0")  # nothing listens on port 1
    monkeypatch.setattr(task_dispatch, "dispatch", conftest.REAL_DISPATCH)


@pytest.mark.asyncio
async def test_scan_refused_when_redis_down(client, db_session, redis_down):
    admin = await make_user(db_session)
    project = Project(title="P", created_by=admin.id, fps=24, resolution_w=1024, resolution_h=576)
    db_session.add(project)
    await db_session.flush()
    db_session.add(ProjectMember(project_id=project.id, user_id=admin.id, role="engineer", assigned_by=admin.id))
    await db_session.commit()
    before = (await db_session.execute(select(func.count()).select_from(Job))).scalar()

    act_as(admin)
    t0 = time.monotonic()
    resp = await client.post("/api/models/scans", json={})
    assert time.monotonic() - t0 < 5  # refused fast, no broker retry loop
    assert resp.status_code == 503 and resp.json()["detail"]["error_code"] == "redis_unavailable"
    after = (await db_session.execute(select(func.count()).select_from(Job))).scalar()
    assert after == before  # the job row was rolled back

    health = await client.get("/api/health")
    assert health.status_code == 503 and health.json()["error_code"] == "redis_unavailable"


@pytest.mark.asyncio
async def test_dispatch_records_queue(client, db_session, dispatched):
    admin = await make_user(db_session)
    await db_session.commit()
    act_as(admin)
    assert (await client.post("/api/models/scans", json={})).status_code == 202
    assert dispatched[-1]["task"] == "import.scan_library" and dispatched[-1]["queue"] == "import_cpu"
