"""Job and batch service — CRUD, dispatch, VRAM gating."""
from datetime import datetime, timezone

from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models.batch import Batch
from backend.models.job import Job
from backend.models.model_registry import ModelRegistry


# ---------------------------------------------------------------------------
# Jobs
# ---------------------------------------------------------------------------

async def list_jobs(
    db: AsyncSession,
    project_id: str | None = None,
    status_filter: str | None = None,
    type_filter: str | None = None,
    skip: int = 0,
    limit: int = 100,
) -> tuple[list[Job], int]:
    q = select(Job)
    cq = select(func.count()).select_from(Job)

    if project_id:
        q = q.where(Job.project_id == project_id)
        cq = cq.where(Job.project_id == project_id)
    if status_filter:
        q = q.where(Job.status == status_filter)
        cq = cq.where(Job.status == status_filter)
    if type_filter:
        q = q.where(Job.type == type_filter)
        cq = cq.where(Job.type == type_filter)

    total = (await db.execute(cq)).scalar() or 0
    result = await db.execute(
        q.order_by(Job.queued_at.desc()).offset(skip).limit(limit)
    )
    return list(result.scalars().all()), total


# Job types that run on the project's video family (v1.4 GEN-01, A11.2).
VIDEO_JOB_TYPES = {"video_generation", "video_preview", "video_continuation", "latent_upscale", "video_upscale"}


async def _create_family_video_job(db: AsyncSession, user_id: str, data: dict) -> Job:
    """Route a video job through the project's family adapter (v1.4 A19; v1.5 B4, B7).

    The project must be assigned (409 core_model_required, v1.5 B2-04). The adapter plans the internal route from the
    clip's core_operation; the job records celery_queue, core_operation and route_trace, and is sent to the family's
    GPU queue. It is never sent to the v1 LTX/WAN task (v1.5 B1-06).
    """
    from dataclasses import asdict

    from backend.api_errors import raise_api_error
    from backend.core_video import FAMILY_QUEUE
    from backend.models.project import Project
    from backend.models.video_clip import VideoClip
    from backend.services.project_service import require_core_model_assigned
    from backend.services.routing_service import plan_for_clip

    project = await db.get(Project, data["project_id"])
    if project is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Project not found")
    require_core_model_assigned(project)
    if data.get("source_entity_type") != "videoclip":
        raise_api_error(422, "source_asset_required", "Video jobs must reference a video clip.")
    clip = await db.get(VideoClip, data["source_entity_id"])
    if clip is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Video clip not found")

    # Phase 3: a run may override the clip's operation (reroll-upscale runs restore_refine on the clip's output) and
    # its options; Seed Hunter previews only for video_preview jobs.
    override = data.pop("operation_override", None)
    extra = data.pop("options", None) or {}
    operation, request, trace = plan_for_clip(project, clip, operation_override=override)
    overrides = {k: extra.pop(k) for k in ("seed", "frames", "width", "height", "steps") if extra.get(k) is not None}
    request.options.update(extra)
    if data.get("type") == "video_preview":
        from backend.config import get_settings

        # PREVIEW-01: three Stage-1 takes at the preview size (0.2 to 0.4 MP) unless the body sets a size.
        request.options["previews"] = 3
        request.width, request.height = (int(v) for v in get_settings().H3_PREVIEW_SIZE.split("x"))
    else:
        request.options.pop("previews", None)
    for key, value in overrides.items():  # A9.6 bodies: seed, frames, size
        setattr(request, key, value)

    from backend.config import get_settings as _settings
    from backend.h3_prompt import weighted_refmods

    if weighted_refmods(clip.refmods_json) and not _settings().H3_REFMODS_AVAILABLE:  # Note N2-02, v1.4 R6
        raise_api_error(status.HTTP_409_CONFLICT, "capability_unavailable",
                        "Weighted RefMods need the H3 RefMods port, which is not available yet. Set the weights "
                        "to 1.0 to use them as plain references.",
                        {"refmods": [m.get("slot") for m in weighted_refmods(clip.refmods_json)]})

    from backend.services.preflight_service import preflight_clip

    pre = await preflight_clip(db, project, clip)  # LIB-06: no GPU job when a piece is missing
    if any(p.get("reason") == "license_authorization_required" for p in pre["missing_pieces"]):
        raise_api_error(status.HTTP_403_FORBIDDEN, "license_authorization_required",
                        "MiniMax H3 needs a recorded license authorization for this deployment before generating.")
    if not pre["ok"]:
        raise_api_error(status.HTTP_409_CONFLICT, "missing_model_piece",
                        "Required model pieces are missing for this operation.",
                        {"missing_pieces": pre["missing_pieces"]})
    if pre["vram_estimate_mb"]:
        data["vram_estimate_mb"] = pre["vram_estimate_mb"]
    offer_id = data.pop("vastai_offer_id", None)
    if data.get("gpu_target") == "vastai":  # v1 6.4: never dispatched to the cloud without the user's confirmation
        if not data.get("user_ack"):
            raise_api_error(422, "vastai_ack_required", "Confirm the Vast.ai offer and its cost before sending.")
        if not offer_id:
            raise_api_error(422, "vastai_ack_required", "Choose one of the Vast.ai offers to send the job to.")
        from datetime import datetime as _dt, timezone as _tz

        from backend import secrets_store
        from backend.config import get_settings as _gs

        key, _ = secrets_store.resolve("VASTAI_API_KEY", None)
        if not key or not _gs().VASTAI_SSH_KEY_PATH:
            raise_api_error(status.HTTP_409_CONFLICT, "vastai_not_configured",
                            "Vast.ai needs the Admin's API key and SSH key path before jobs can burst.")
        data["user_ack_at"] = _dt.now(_tz.utc)
    data.update(celery_queue=FAMILY_QUEUE[project.core_video_model], core_operation=operation.value,
                route_trace=trace.to_dict())
    job = Job(user_id=user_id, **data)
    db.add(job)
    await db.flush()
    clip.job_id = job.id
    await db.flush()

    from backend import task_dispatch

    priority = {"high": 9, "medium": 7, "normal": 5, "low": 2}.get(job.priority, 5)
    # 503 redis_unavailable when the queue is down; the transaction then rolls back (A4.6).
    if job.gpu_target == "vastai":
        job.celery_queue = "default"  # the local GPU is not used; the instance runs the job
        task_dispatch.dispatch("vastai.run_core_operation",
                               [job.id, project.core_video_model, operation.value, asdict(request), offer_id],
                               queue="default", priority=priority)
        return job
    task_dispatch.dispatch("h3.run_core_operation",
                           [job.id, project.core_video_model, operation.value, asdict(request)],
                           queue=job.celery_queue, priority=priority)
    return job


async def create_job(db: AsyncSession, user_id: str, data: dict) -> Job:
    """Create a job with VRAM profiling and dispatch to Celery."""
    if data.get("type") in VIDEO_JOB_TYPES:
        return await _create_family_video_job(db, user_id, data)
    # VRAM profiling gate (per PRD §6.1.3)
    model_id = data.get("model_id")
    vram_estimate = None
    if model_id:
        result = await db.execute(
            select(ModelRegistry).where(ModelRegistry.id == model_id)
        )
        model = result.scalar_one_or_none()
        if model:
            try:
                from backend.hardware_profile import estimate_vram_mb, check_vram_sufficient

                vram_estimate = estimate_vram_mb(
                    model_vram_floor_mb=model.vram_floor_mb,
                    width=data.get("width", 512),
                    height=data.get("height", 512),
                    frames=data.get("frames", 1),
                    lora_count=len(data.get("lora_stack", [])),
                )
                data["vram_estimate_mb"] = vram_estimate

                is_sufficient, vram_info = check_vram_sufficient(vram_estimate)
                if not is_sufficient:
                    # Flag for Vast.ai routing — frontend must show confirmation
                    data["gpu_target"] = "vastai"
            except Exception:
                pass  # Hardware profile unavailable, proceed with local

    job = Job(user_id=user_id, **data)
    db.add(job)
    await db.flush()

    # Dispatch to Celery queue. Redis down: 503 redis_unavailable and the job row rolls back (v1.4 A4.6).
    from backend import task_dispatch
    from backend.tasks.generation_tasks import TASK_REGISTRY, _get_queue

    task_name = TASK_REGISTRY.get(job.type)
    if task_name:
        task_dispatch.dispatch(task_name, [job.id, data], queue=_get_queue(job.priority))

    return job


async def get_job(db: AsyncSession, job_id: str) -> Job:
    result = await db.execute(select(Job).where(Job.id == job_id))
    job = result.scalar_one_or_none()
    if job is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Job not found"
        )
    return job


async def cancel_job(db: AsyncSession, job_id: str, user_id: str, is_admin: bool) -> None:
    job = await get_job(db, job_id)

    if job.status not in ("queued", "running"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Cannot cancel job with status '{job.status}'",
        )
    if not is_admin and job.user_id != user_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Can only cancel your own jobs",
        )

    job.status = "cancelled"
    job.completed_at = datetime.now(timezone.utc)
    await db.flush()
    if job.gpu_target == "vastai" and job.vastai_instance_id:
        # A cancelled cloud job must stop costing money: destroy its instance now (owner rule, December 2, 2026).
        from backend.integrations.vastai_vm import VastError
        from backend.services import paid_services

        try:
            await paid_services.terminate(db, job.vastai_instance_id)
        except VastError as exc:
            from backend.api_errors import raise_api_error

            raise_api_error(status.HTTP_503_SERVICE_UNAVAILABLE, exc.error_code,
                            "The job was cancelled but its Vast.ai instance could not be destroyed. Destroy it in "
                            "the Vast.ai console.", {"instance_id": job.vastai_instance_id})


# ---------------------------------------------------------------------------
# Batches
# ---------------------------------------------------------------------------

async def list_batches(
    db: AsyncSession,
    project_id: str | None = None,
    skip: int = 0,
    limit: int = 100,
) -> tuple[list[Batch], int]:
    q = select(Batch)
    cq = select(func.count()).select_from(Batch)
    if project_id:
        q = q.where(Batch.project_id == project_id)
        cq = cq.where(Batch.project_id == project_id)
    total = (await db.execute(cq)).scalar() or 0
    result = await db.execute(
        q.order_by(Batch.created_at.desc()).offset(skip).limit(limit)
    )
    return list(result.scalars().all()), total


async def create_batch(
    db: AsyncSession, user_id: str, project_id: str, name: str, job_ids: list[str]
) -> Batch:
    batch = Batch(
        project_id=project_id,
        name=name,
        created_by=user_id,
        job_count=len(job_ids),
    )
    db.add(batch)
    await db.flush()

    # Link jobs to batch
    if job_ids:
        result = await db.execute(select(Job).where(Job.id.in_(job_ids)))
        for job in result.scalars().all():
            job.batch_id = batch.id
        await db.flush()

    return batch


async def get_batch(db: AsyncSession, batch_id: str) -> Batch:
    result = await db.execute(select(Batch).where(Batch.id == batch_id))
    batch = result.scalar_one_or_none()
    if batch is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Batch not found"
        )
    return batch
