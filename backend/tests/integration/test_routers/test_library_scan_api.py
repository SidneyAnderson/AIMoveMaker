"""Scan roots and scans: roles (A4.2), path allow-list (INSTALL-06), system-scoped job (LIB-07)."""
import os
import time

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from backend.config import get_settings
from backend.models.project import Project
from backend.models.project_member import ProjectMember
from backend.services.library_service import run_scan_job
from backend.tests.conftest import act_as, make_user
from backend.tests.unit.test_services.test_library_scan import T, write_safetensors


def _err(resp) -> str:
    return resp.json()["detail"]["error_code"]


@pytest.mark.asyncio
async def test_scan_root_rules_and_scan(client, db_session, test_engine, tmp_path, monkeypatch):
    lib = tmp_path / "library"
    (lib / "loras").mkdir(parents=True)
    write_safetensors(lib / "loras" / "insta.safetensors", {"lora_unet_blocks_0_mlp_fc1.lora_down.weight":
                                                             T([16, 5376])})
    old = time.time() - 3600
    os.utime(lib / "loras" / "insta.safetensors", (old, old))
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    monkeypatch.setattr(get_settings(), "LIBRARY_ALLOWED_ROOTS", str(lib))

    admin = await make_user(db_session)
    creative = await make_user(db_session, role="user")
    engineer = await make_user(db_session, role="user")
    project = Project(title="P", created_by=admin.id, fps=24, resolution_w=1024, resolution_h=576)
    db_session.add(project)
    await db_session.flush()
    db_session.add(ProjectMember(project_id=project.id, user_id=engineer.id, role="engineer", assigned_by=admin.id))
    await db_session.commit()

    act_as(admin)
    for bad in (str(outside), str(lib / ".." / "elsewhere"), "relative/path"):
        resp = await client.post("/api/models/scan-roots", json={"path": bad})
        assert resp.status_code == 422 and _err(resp) == "path_traversal", bad
    root = (await client.post("/api/models/scan-roots", json={"path": str(lib)})).json()
    assert root["visibility_default"] == "global"

    act_as(engineer)
    resp = await client.post("/api/models/scan-roots", json={"path": str(lib)})
    assert resp.status_code == 403 and _err(resp) == "insufficient_role"  # mutate: Admin only
    assert [r["id"] for r in (await client.get("/api/models/scan-roots")).json()] == [root["id"]]
    started = await client.post("/api/models/scans", json={"root_id": root["id"]})
    assert started.status_code == 202
    job_id = started.json()["job_id"]
    job = (await client.get(f"/api/jobs/{job_id}")).json()
    assert (job["type"], job["project_id"], job["celery_queue"]) == ("model_scan", None, "import_cpu")

    act_as(creative)
    resp = await client.post("/api/models/scans", json={})
    assert resp.status_code == 403 and _err(resp) == "insufficient_role"

    sync_url = str(test_engine.url).replace("+aiosqlite", "")
    with Session(create_engine(sync_url)) as s:
        assert run_scan_job(s, job_id) == 1

    act_as(engineer)
    assert (await client.get(f"/api/jobs/{job_id}")).json()["status"] == "done"
    findings = (await client.get(f"/api/models/scans/{job_id}/findings")).json()
    assert [(f["relative_path"], f["detected_layout"]) for f in findings] == [("loras/insta.safetensors", "lora")]
    assert str(tmp_path) not in str(findings)  # no absolute server paths
