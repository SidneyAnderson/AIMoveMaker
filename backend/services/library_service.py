"""Scan roots and library scans (v1.4 LIB-01 to LIB-08, A4.2, A6.4, A12.1).

Roles: GET scan roots and running scans are Admin + Engineer (a user holding the Engineer role on any project);
creating and deleting roots is Admin only. Engineers see shared roots and their own roots, never another user's
directory (A6.3.3). Findings are returned with paths relative to their root.
"""
import time
from datetime import datetime, timezone
from typing import Callable

from fastapi import status
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from backend.api_errors import raise_api_error
from backend.library_paths import is_allowed, validate_library_path
from backend.library_scan import scan_root
from backend.models.job import Job
from backend.models.model_scan_finding import ModelScanFinding
from backend.models.model_scan_root import ModelScanRoot
from backend.models.project_member import ProjectMember
from backend.models.user import User

SCAN_QUIET_PERIOD_S = 30.0  # LIB-02 default


async def is_engineer_anywhere(db: AsyncSession, user: User) -> bool:
    result = await db.execute(select(ProjectMember.id).where(
        ProjectMember.user_id == user.id, ProjectMember.role == "engineer").limit(1))
    return result.scalar_one_or_none() is not None


async def require_library_operator(db: AsyncSession, user: User) -> None:
    if user.global_role == "admin" or await is_engineer_anywhere(db, user):
        return
    raise_api_error(status.HTTP_403_FORBIDDEN, "insufficient_role", "Admin or Engineer role required.")


def require_admin_role(user: User) -> None:
    if user.global_role != "admin":
        raise_api_error(status.HTTP_403_FORBIDDEN, "insufficient_role", "Admin role required.")


async def list_roots(db: AsyncSession, user: User) -> list[ModelScanRoot]:
    await require_library_operator(db, user)
    q = select(ModelScanRoot).where(ModelScanRoot.is_active == True)  # noqa: E712
    if user.global_role != "admin":
        q = q.where(or_(ModelScanRoot.owner_id.is_(None), ModelScanRoot.owner_id == user.id))
    return list((await db.execute(q.order_by(ModelScanRoot.created_at))).scalars().all())


async def create_root(db: AsyncSession, admin: User, data: dict) -> ModelScanRoot:
    require_admin_role(admin)
    path = validate_library_path(data.get("path", ""))
    import os

    if not os.path.isdir(path):
        raise_api_error(422, "path_traversal", "The scan root must be an existing directory.")
    visibility = data.get("visibility_default") or ("user" if data.get("owner_id") else "global")
    root = ModelScanRoot(path=path, visibility_default=visibility, owner_id=data.get("owner_id"),
                         created_by=admin.id)
    db.add(root)
    await db.flush()
    return root


async def delete_root(db: AsyncSession, admin: User, root_id: str) -> None:
    require_admin_role(admin)
    root = await db.get(ModelScanRoot, root_id)
    if root is None:
        raise_api_error(status.HTTP_404_NOT_FOUND, "not_found", "Scan root not found")
    root.is_active = False
    await db.flush()


async def start_scan(db: AsyncSession, user: User, root_id: str | None = None) -> Job:
    """LIB-07: a model_scan Job on import_cpu; progress on /ws/jobs/{job_id}."""
    await require_library_operator(db, user)
    if root_id:
        roots = [r for r in await list_roots(db, user) if r.id == root_id]
        if not roots:
            raise_api_error(status.HTTP_404_NOT_FOUND, "not_found", "Scan root not found")
    job = Job(project_id=None, user_id=user.id, type="model_scan", source_entity_type="library",
              source_entity_id=root_id or "all", celery_queue="import_cpu", priority="low")
    db.add(job)
    await db.flush()
    try:
        from backend.celery_app import celery_app

        celery_app.send_task("import.scan_library", args=[job.id], queue="import_cpu")
    except Exception:
        pass  # Celery not available (e.g., tests); run_scan_job can be called directly
    return job


async def list_findings(db: AsyncSession, user: User, job_id: str) -> list[ModelScanFinding]:
    await require_library_operator(db, user)
    q = select(ModelScanFinding).where(ModelScanFinding.scan_job_id == job_id)
    if user.global_role != "admin":
        visible = [r.id for r in await list_roots(db, user)]
        q = q.where(ModelScanFinding.root_id.in_(visible))
    return list((await db.execute(q.order_by(ModelScanFinding.relative_path))).scalars().all())


def run_scan_job(session: Session, job_id: str,
                 publish: Callable[[str, int, int, int], None] | None = None, now: float | None = None) -> int:
    """Synchronous body of the scan (Celery task and tests). Returns the number of findings recorded."""
    job = session.get(Job, job_id)
    q = select(ModelScanRoot).where(ModelScanRoot.is_active == True)  # noqa: E712
    if job.source_entity_id != "all":
        q = q.where(ModelScanRoot.id == job.source_entity_id)
    roots = list(session.execute(q).scalars().all())
    job.status, job.started_at, job.total_steps = "running", datetime.now(timezone.utc), len(roots)
    session.commit()
    total = 0
    try:
        for i, root in enumerate(roots, start=1):
            if not is_allowed(root.path):  # a root registered under an old allow-list is skipped, not scanned
                continue
            for f in scan_root(root.path, quiet_s=SCAN_QUIET_PERIOD_S, now=now or time.time()):
                session.add(ModelScanFinding(scan_job_id=job_id, root_id=root.id, path=f["path"],
                                             relative_path=f["relative_path"], size_bytes=f.get("size_bytes"),
                                             mtime=f.get("mtime"), detected_layout=f["detected_layout"],
                                             role=f.get("role"), quant_format=f.get("quant_format"),
                                             tensor_count=f.get("tensor_count"), notes=f.get("notes")))
                total += 1
            job.current_step, job.progress_pct = i, int(100 * i / max(1, len(roots)))
            session.commit()
            if publish:
                publish(job_id, job.progress_pct, i, len(roots))
        job.status, job.progress_pct, job.completed_at = "done", 100, datetime.now(timezone.utc)
    except Exception as exc:  # noqa: BLE001
        session.rollback()
        job = session.get(Job, job_id)
        job.status, job.error_code, job.error_msg = "failed", "model_scan_failed", str(exc)[:1000]
        job.completed_at = datetime.now(timezone.utc)
    session.commit()
    return total
