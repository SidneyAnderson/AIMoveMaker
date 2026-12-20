"""Incremental re-render orchestration for the API (see backend/services/incremental_render.py for the rules)."""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy.ext.asyncio import AsyncSession

from backend.api_errors import raise_api_error
from backend.services import incremental_render as inc

FINALIZE_TASK = "rerender.finalize"
FINALIZE_COUNTDOWN_S = 15


async def start_rerender(db: AsyncSession, user, project_id: str, *, render: dict, shot_ids: list[str] | None = None,
                         include_unrendered: bool = True, dry_run: bool = False) -> dict:
    """Re-render only the stale (and, by default, unrendered) shots, reuse the rest, then re-assemble the export."""
    from backend.services.finishing_service import start_render
    from backend.services.job_service import create_job

    status = await db.run_sync(lambda s: inc.project_status(s, project_id))
    shots = status["shots"]
    if not shots:
        raise_api_error(422, "source_asset_required", "The timeline has no shots.")
    if any(s["state"] == "rendering" for s in shots):
        raise_api_error(409, "render_in_progress", "A shot is still rendering. Wait for it, then re-render.")
    if render.get("upscale") == "relayvsr":
        # Refuse a RelayVSR re-render now (no upscaler, or not larger than the project), not after the shots.
        from backend.models.project import Project
        from backend.services.finishing_service import UpscaleRefused, relayvsr_params

        project = await db.get(Project, project_id)
        try:
            relayvsr_params(int(project.resolution_h or 0), render.get("resolution", "1920x1080"))
        except UpscaleRefused as exc:
            raise_api_error(exc.status_code, exc.error_code, exc.message, exc.detail)
    wanted = {"stale", "unrendered"} if include_unrendered else {"stale"}
    todo = [s for s in shots if s["state"] in wanted and (shot_ids is None or s["clip_id"] in shot_ids)]
    reuse = [s for s in shots if s not in todo and s["output_asset_id"]]
    plan = {"project_id": project_id, "user_id": user.id, "render": render,
            "started_at": datetime.now(timezone.utc).isoformat(),
            "rerender": [{"clip_id": s["clip_id"], "state": s["state"], "reasons": s["reasons"]} for s in todo],
            "reuse": [{"clip_id": s["clip_id"], "output_asset_id": s["output_asset_id"]} for s in reuse],
            "skipped": [s["clip_id"] for s in shots if s not in todo and not s["output_asset_id"]]}
    if dry_run:
        return {**plan, "status": "dry_run"}

    from backend.models.video_clip import VideoClip

    shot_jobs: dict[str, str] = {}
    for s in todo:
        clip = await db.get(VideoClip, s["clip_id"])
        await db.run_sync(lambda sess, c=clip: inc.sync_keyframe_still(sess, c))
        job = await create_job(db, user.id, {"project_id": project_id, "type": "video_generation",
                                             "source_entity_type": "videoclip", "source_entity_id": clip.id,
                                             "priority": "normal"})
        shot_jobs[clip.id] = job.id
    await db.flush()
    from backend import task_dispatch

    if shot_jobs:
        plan.update(status="rendering_shots", shot_jobs=shot_jobs)
        inc.write_plan(project_id, plan)
        task_dispatch.dispatch(FINALIZE_TASK, [project_id], queue="default", priority=5)
        return plan
    job, _pre = await start_render(db, user, project_id, resolution=render.get("resolution", "1920x1080"),
                                   fps=int(render.get("fps", 24)),
                                   native_audio_rate=bool(render.get("native_audio_rate", False)),
                                   block_on_stale=False, export_format=render.get("export_format", "mp4"),
                                   upscale=render.get("upscale", "none"))
    plan.update(status="assembling", shot_jobs={}, render_job_id=job.id)
    inc.write_plan(project_id, plan)
    return plan
