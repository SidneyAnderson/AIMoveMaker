"""H3 core-operation task on the `gpu_h3` queue (v1.4 GEN-01, QUEUE-03; v1.5 B4 to B7).

`run_core_operation` takes the GPU mutex (released in `finally`) and calls `execute_job`, which runs the adapter on
the H3 worker and records the outcome: Asset rows for every rendered file, the clip's output (or its Seed Hunter
previews), the executed route and its measured peak on the Job. `execute_job` takes a session and an optional
runtime factory so it can be exercised without Redis or a GPU.
"""
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from loguru import logger
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from backend.celery_app import celery_app
from backend.config import get_settings
from backend.gpu_mutex import GpuMutexTimeout, gpu_mutex
from backend.pipelines.adapters import RoutingError, ShotRequest, get_adapter, parse_core_operation
from backend.services.job_progress import JobCancelled
from backend.tasks.generation_tasks import _publish_progress, _update_job_status


def _redis():
    import redis

    return redis.Redis.from_url(get_settings().REDIS_URL)


def _session() -> Session:
    url = get_settings().DATABASE_URL.replace("+aiosqlite", "").replace("+asyncpg", "+psycopg2")
    return Session(create_engine(url))


def _now():
    return datetime.now(timezone.utc)


MULTI_CHARACTER_TOOL = "h3.ref2va.multi_character"
FL2VA_SUGGESTION = (" This shot names several characters and ran on Ref2VA. Nothing was re-routed: to render it on "
                    "FL2VA from the approved still instead, submit it again with options multi_character_route=fl2va.")


def _fail(session: Session, job, clip, code: str, msg: str) -> dict:
    if code in ("insufficient_memory", "insufficient_vram") \
            and (job.route_trace or {}).get("tool_id") == MULTI_CHARACTER_TOOL:
        # C13-03 / C16-03: a multi-character shot that does not fit fails cleanly and says what to do. No silent fallback.
        job.route_trace = {**job.route_trace, "suggested_route": "fl2va", "silent_fallback": False}
        msg = msg.rstrip()[:1000 - len(FL2VA_SUGGESTION)] + FL2VA_SUGGESTION
    job.status, job.error_code, job.error_msg, job.completed_at = "failed", code, msg[:1000], _now()
    if clip is not None:
        clip.render_state = "error"
    session.commit()
    return {"status": "failed", "error_code": code}


def mark_descendants_stale(session: Session, clip_id: str) -> int:
    """CONT-06: continuations made from a segment that was re-rendered are stale."""
    from backend.models.video_clip import VideoClip

    count, frontier = 0, [clip_id]
    while frontier:
        children = session.query(VideoClip).filter(VideoClip.continuation_of_clip_id.in_(frontier)).all()
        frontier = []
        for child in children:
            if not child.stale:
                child.stale = True
                count += 1
            frontier.append(child.id)
    return count


def execute_job(session: Session, job_id: str, family: str, operation: str, request: dict,
                publish: Callable | None = None, runtime_factory: Callable | None = None,
                upscale_runner: Callable | None = None) -> dict:
    """Run one core operation for a Job. The caller holds the GPU mutex."""
    from backend.engines.h3_worker import RunContext
    from backend.models.asset import Asset
    from backend.models.job import Job
    from backend.models.video_clip import VideoClip

    s = get_settings()
    job = session.get(Job, job_id)
    if job is not None and job.status == "cancelled":
        # Cancelled while it waited in the queue (DELETE /jobs/{id}): do not take the GPU for it (NaughtyList run).
        return {"status": "cancelled"}
    req = ShotRequest(**request)
    clip = session.get(VideoClip, req.clip_id) if req.clip_id else None
    job.status, job.started_at, job.progress_pct = "running", _now(), 0
    captured = None
    state_before = clip.render_state if clip is not None else None
    if clip is not None:
        clip.render_state = "rendering"
        from backend.services.incremental_render import capture_before_render

        captured = capture_before_render(session, clip)  # save/load: the inputs this render is made from
    session.commit()

    from backend.services.job_progress import job_progress

    progress_cm = job_progress(job_id)
    reporter = progress_cm.__enter__()
    stage_log, result = None, None
    try:
        reporter.stage_update("starting", pct=0)

        def progress(pct: int, note: str) -> None:
            # Stage label (loading H3, upscaling ...) plus the percent; the denoise steps report through the reporter.
            reporter.stage_update(note, pct=pct, reset_steps=False)
            logger.info(f"H3 job {job_id}: {pct}% {note}")

        out_dir = Path(s.STORAGE_BASE_PATH) / "outputs" / req.project_id / "video" / job_id
        from backend.engines.h3_runtime import RenderNotFinite
        from backend.model_manager import InsufficientMemory, get_model_manager

        stage_log = get_model_manager().start_job()  # v1.6 C16: RAM budget fixed at job start
        ctx = RunContext(session=session, job_id=job_id, project_id=req.project_id, out_dir=str(out_dir),
                         progress=progress, runtime_factory=runtime_factory, upscale_runner=upscale_runner)
        try:
            result = get_adapter(family).run(parse_core_operation(operation), req, ctx)
        except RoutingError as exc:
            return _fail(session, job, clip, exc.error_code, exc.message)
        except (InsufficientMemory, RenderNotFinite) as exc:
            job.route_trace = {**(job.route_trace or {}), "stages": list(stage_log.stages)}
            return _fail(session, job, clip, exc.error_code, str(exc))
        except Exception as exc:  # noqa: BLE001
            logger.exception(f"H3 job {job_id} failed")
            job.route_trace = {**(job.route_trace or {}), "stages": list(stage_log.stages)}  # C16-05, failures too
            code = "insufficient_vram" if "out of memory" in str(exc).lower() else "runtime_load_failed"
            return _fail(session, job, clip, code, f"{type(exc).__name__}: {exc}")

        reporter.check_cancelled(force=True)  # cancelled during the last steps: keep nothing
        assets = []
        for f in result.files:
            asset = Asset(project_id=req.project_id, job_id=job_id, type=f.kind, subtype=f.subtype, storage_path=f.path,
                          mime_type="image/png" if f.kind == "image" else "video/mp4", width=f.width, height=f.height,
                          duration_ms=f.duration_ms, file_size_bytes=os.path.getsize(f.path))
            session.add(asset)
            session.flush()
            assets.append((f, asset))

        trace = result.trace.to_dict()
        trace["metrics"] = result.metrics
        trace["stages"] = list(stage_log.stages)
        trace["ram_budget_gb"] = round(stage_log.job_ram_budget / 1024**3, 2)
        peak = result.metrics.get("peak_reserved_gb")
        if clip is not None:
            clip.mode = result.trace.mode or clip.mode
            previews = [(f, a) for f, a in assets if f.role == "preview"]
            if previews:  # PREVIEW-02: takes are stored on the clip, not yet its output
                clip.preview_asset_ids = [a.id for _, a in previews]
                clip.preview_seed_base = previews[0][0].seed
                clip.promoted_preview_index = None
                clip.stage1_cache_key = None  # latents are not cached until the latent upscaler lands (PREVIEW-07, TBD)
            else:
                out = next((a for f, a in assets if f.role == "output"), None)
                if out and operation == "restore_refine" and clip.output_asset_id:
                    clip.params = {**(clip.params or {}), "pre_restore_asset_id": clip.output_asset_id}
                clip.output_asset_id = out.id if out else clip.output_asset_id
                seed = next((f.seed for f, _ in assets if f.role == "output" and f.seed is not None), None)
                if seed is not None:
                    clip.params = {**(clip.params or {}), "rendered_seed": seed}
            if result.metrics.get("overlap_frames"):
                clip.overlap_frames = result.metrics["overlap_frames"]
            if req.options.get("stage2"):
                clip.stage2_seed = req.options.get("stage2_seed")
            clip.render_state = "done"
            clip.stale = False
            mark_descendants_stale(session, clip.id)
            from backend.services.incremental_render import on_shot_rendered

            on_shot_rendered(session, clip, job, assets, captured)  # input hash + asset versions and lineage
        job.status, job.progress_pct, job.completed_at = "done", 100, _now()
        job.route_trace = trace
        job.vram_actual_mb = int(peak * 1000) if peak else None
        session.commit()
        reporter.finish("done")
        return {"status": "done", "outputs": [a.id for _, a in assets]}

    except JobCancelled:
        return _cancelled(session, job_id, clip, state_before, stage_log, result, reporter)
    finally:
        progress_cm.__exit__(None, None, None)


def _cancelled(session: Session, job_id: str, clip, state_before, stage_log, result, reporter) -> dict:
    """The user cancelled the shot while it rendered. The row stays `cancelled` (the API set it), the shot goes back
    to the state it had before this render, and files a finished render left are removed: nothing is attached."""
    from backend.models.job import Job

    session.rollback()
    job = session.get(Job, job_id)
    if job is not None and stage_log is not None:
        job.route_trace = {**(job.route_trace or {}), "stages": list(stage_log.stages)}
    if clip is not None:
        session.refresh(clip)
        if clip.render_state == "rendering":
            clip.render_state = state_before or "unrendered"
    session.commit()
    for f in getattr(result, "files", None) or []:
        try:
            os.remove(f.path)
        except OSError:
            pass
    reporter.finish("cancelled")
    logger.info(f"H3 job {job_id} was cancelled; it stopped at its next progress report")
    return {"status": "cancelled"}

@celery_app.task(name="h3.run_core_operation", queue="gpu_h3", bind=True, max_retries=0)
def run_core_operation(self, job_id: str, family: str, operation: str, request: dict) -> dict:
    settings = get_settings()
    try:
        from backend.gpu_preflight import GpuBusyExternal, check_gpu_preflight, slow_weight_warning

        check_gpu_preflight()
        warning = slow_weight_warning(settings.H3_MODEL_DIR)
        if warning:
            logger.warning(warning)
        with gpu_mutex(_redis(), holder=f"job-{job_id}", ttl_s=settings.GPU_MUTEX_TTL_S,
                       heartbeat_s=settings.GPU_MUTEX_HEARTBEAT_S, wait_s=settings.GPU_MUTEX_WAIT_S):
            with _session() as session:
                return execute_job(session, job_id, family, operation, request, publish=_publish_progress)
    except GpuBusyExternal as exc:
        _update_job_status(job_id, "failed", error_code=exc.error_code, error_msg=str(exc)[:1000])
    except GpuMutexTimeout as exc:
        _update_job_status(job_id, "failed", error_code=exc.error_code, error_msg=str(exc)[:1000])
    except Exception as exc:  # noqa: BLE001
        logger.exception(f"H3 job {job_id} failed outside the run")
        _update_job_status(job_id, "failed", error_code="runtime_load_failed", error_msg=str(exc)[:1000])
    return {"status": "failed"}
