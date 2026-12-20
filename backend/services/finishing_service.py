"""Seam finishing, render preflight and timeline render on the API side (v1.4 A10; Phase 5)."""
from fastapi import status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api_errors import raise_api_error
from backend.finishing import seam_preview, validate_seam_grade, validate_seam_transition
from backend.models.asset import Asset
from backend.models.job import Job
from backend.models.model_registry import ModelRegistry
from backend.models.project import Project
from backend.models.timeline import Timeline
from backend.models.track import Track
from backend.models.user import User
from backend.models.video_clip import VideoClip
from backend.services.shot_service import require_engineer_active

SEAM_FIELDS = ("seam_grade", "seam_transition")


async def previous_clip(db: AsyncSession, clip: VideoClip) -> VideoClip | None:
    """The clip this one abuts at its start on the same track (the outgoing side of its seam)."""
    rows = (await db.execute(select(VideoClip).where(VideoClip.track_id == clip.track_id, VideoClip.id != clip.id,
                                                     VideoClip.start_ms < clip.start_ms))).scalars().all()
    return max(rows, key=lambda c: (c.start_ms, c.order), default=None)


async def validate_seam_patch(db: AsyncSession, clip: VideoClip, data: dict) -> None:
    problems = validate_seam_grade(data.get("seam_grade")) + validate_seam_transition(data.get("seam_transition"))
    up = data.get("spatial_upscale")
    if up is not None and (not isinstance(up, dict) or not isinstance(up.get("target_h", 1080), int)
                           or not 144 <= up.get("target_h", 1080) <= 4320):
        problems.append("spatial_upscale.target_h must be an integer from 144 to 4320.")
    if problems:
        raise_api_error(422, "profile_limit_violation", "Seam settings are out of range.", {"problems": problems})
    if any(data.get(k) for k in SEAM_FIELDS) and await previous_clip(db, clip) is None:
        raise_api_error(422, "seam_not_applicable", "This clip has no neighbor before it, so it has no seam.")


async def _load(db: AsyncSession, user: User, project_id: str, clip_id: str | None = None):
    project = await db.get(Project, project_id)
    if project is None:
        raise_api_error(status.HTTP_404_NOT_FOUND, "not_found", "Project not found.")
    await require_engineer_active(db, user, project)
    if clip_id is None:
        return project, None
    clip = await db.get(VideoClip, clip_id)
    track = await db.get(Track, clip.track_id) if clip else None
    tl = await db.get(Timeline, track.timeline_id) if track else None
    if clip is None or tl is None or tl.project_id != project_id:
        raise_api_error(status.HTTP_404_NOT_FOUND, "not_found", "Video clip not found in this project.")
    return project, clip


async def _path(db: AsyncSession, asset_id: str | None) -> str | None:
    a = await db.get(Asset, asset_id) if asset_id else None
    return a.storage_path if a else None


async def preview_seam(db: AsyncSession, user: User, project_id: str, clip_id: str, grade: dict | None) -> dict:
    """A10.3 seam-preview: outgoing last, incoming first, and the graded frame. `grade` previews unsaved sliders."""
    _, clip = await _load(db, user, project_id, clip_id)
    prev = await previous_clip(db, clip)
    if prev is None:
        raise_api_error(422, "seam_not_applicable", "This clip has no neighbor before it, so it has no seam.")
    a, b = await _path(db, prev.output_asset_id), await _path(db, clip.output_asset_id)
    if not a or not b:
        raise_api_error(422, "source_asset_required", "Both clips at the seam need rendered output.")
    problems = validate_seam_grade(grade)
    if problems:
        raise_api_error(422, "profile_limit_violation", "Seam settings are out of range.", {"problems": problems})
    return {"outgoing_clip_id": prev.id, "incoming_clip_id": clip.id,
            **seam_preview(a, b, grade if grade is not None else clip.seam_grade)}


async def render_preflight(db: AsyncSession, project_id: str) -> dict:
    """EDIT-06: unrendered clips, stale continuation descendants, ungraded seams."""
    tl = (await db.execute(select(Timeline).where(Timeline.project_id == project_id))).scalars().first()
    tracks = (await db.execute(select(Track).where(Track.timeline_id == tl.id))).scalars().all() if tl else []
    video_ids = [t.id for t in tracks if t.type == "video"]
    clips = (await db.execute(select(VideoClip).where(VideoClip.track_id.in_(video_ids)))).scalars().all() \
        if video_ids else []
    warnings = []
    for c in sorted(clips, key=lambda c: (c.track_id, c.start_ms)):
        if not c.output_asset_id:
            warnings.append({"code": "unrendered_clip", "clip_id": c.id, "message": "This clip has no rendered output."})
        if c.stale:
            warnings.append({"code": "stale_continuation", "clip_id": c.id,
                             "message": "Made from a segment that was re-rendered; continue it again."})
        if c.seam_grade_required and not (c.seam_grade or {}).get("enabled", bool(c.seam_grade)):
            warnings.append({"code": "seam_ungraded", "clip_id": c.id,
                             "message": "This continuation seam has not been graded."})
    return {"ok": not any(w["code"] == "unrendered_clip" for w in warnings), "warnings": warnings,
            "clips": len(clips)}


class UpscaleRefused(Exception):
    def __init__(self, status_code: int, error_code: str, message: str, detail: dict | None = None):
        super().__init__(message)
        self.status_code, self.error_code, self.message, self.detail = status_code, error_code, message, detail


def relayvsr_params(native_h: int, resolution: str) -> dict:
    """The render params for a RelayVSR export (v1.5 B11-09), shared by the export and the re-render. Raises
    UpscaleRefused when the export is not larger than the project or the upscaler is not installed."""
    from backend.engines import relayvsr
    from backend.pipelines.adapters.base import RoutingError
    from backend.tasks.finishing_tasks import native_size_for

    w, h = (int(v) for v in resolution.split("x"))
    if not native_h or h <= native_h:
        raise UpscaleRefused(422, "profile_limit_violation",
                             "The RelayVSR upscale needs an export size larger than the project size.",
                             {"limit": "upscale_target", "source_h": native_h, "target_h": h})
    reason = relayvsr.unavailable_reason()
    if reason is not None:
        raise UpscaleRefused(status.HTTP_409_CONFLICT, "missing_model_piece",
                             f"The RelayVSR upscaler is not available: {reason}.",
                             {"missing_pieces": [{"role": "upscaler", "reason": reason}]})
    try:
        plan = relayvsr.plan(*native_size_for((w, h), native_h), target_h=h)
    except RoutingError as exc:
        raise UpscaleRefused(422, exc.error_code, exc.message, exc.detail or None)
    return {"upscale": "relayvsr", "native_h": native_h, "plan": plan.as_dict()}


async def start_render(db: AsyncSession, user: User, project_id: str, *, resolution: str, fps: int,
                       native_audio_rate: bool, block_on_stale: bool, upscale: str = "none",
                       export_format: str = "mp4") -> tuple[Job, dict]:
    project, _ = await _load(db, user, project_id)
    pre = await render_preflight(db, project_id)
    unrendered = sum(1 for w in pre["warnings"] if w["code"] == "unrendered_clip")
    if pre["clips"] - unrendered <= 0:
        raise_api_error(422, "source_asset_required", "No rendered video clips on the timeline.")
    if block_on_stale and any(w["code"] == "stale_continuation" for w in pre["warnings"]):
        raise_api_error(status.HTTP_409_CONFLICT, "stale_continuation",
                        "The timeline has stale continuation clips.", {"warnings": pre["warnings"]})
    params = {"project_id": project_id, "resolution": resolution, "fps": fps, "native_audio_rate": native_audio_rate,
              "export_format": export_format}
    task, queue = "finishing.render_timeline", "default"
    if upscale == "relayvsr":
        # v1.5 B11-09: render at the project's own size, then RelayVSR to the export size, in the gpu_h3 worker.
        try:
            params.update(relayvsr_params(int(project.resolution_h or 0), resolution))
        except UpscaleRefused as exc:
            raise_api_error(exc.status_code, exc.error_code, exc.message, exc.detail)
        task, queue = "h3.render_timeline_upscaled", "gpu_h3"
    job = Job(user_id=user.id, project_id=project_id, type="render", source_entity_type="project",
              source_entity_id=project_id, celery_queue=queue, priority="normal")
    db.add(job)
    await db.flush()
    from backend import task_dispatch

    task_dispatch.dispatch(task, [job.id, params], queue=queue, priority=5)
    return job, pre


async def spatial_upscale(db: AsyncSession, user: User, project_id: str, clip_id: str, target_h: int,
                          model_id: str | None):
    """EDIT-05: a registered upscaler model when one is given; otherwise the labeled ffmpeg lanczos fallback."""
    _, clip = await _load(db, user, project_id, clip_id)
    if not clip.output_asset_id:
        raise_api_error(422, "source_asset_required", "Render the clip before upscaling it.")
    from backend.engines import relayvsr

    options: dict = {"upscale_target_h": target_h}
    if model_id == "lanczos":
        options["upscaler"] = "lanczos"   # the user asked for the plain resize
    elif model_id:
        row = await db.get(ModelRegistry, model_id)
        if row is None or not row.is_active or row.machine_key != "relayvsr_x2":
            raise_api_error(status.HTTP_409_CONFLICT, "missing_model_piece", "That upscaler model is not available.",
                            {"missing_pieces": [{"role": "upscaler", "model_id": model_id}]})
        if relayvsr.unavailable_reason() is not None:
            raise_api_error(status.HTTP_409_CONFLICT, "missing_model_piece", "RelayVSR is registered but cannot run.",
                            {"missing_pieces": [{"role": "upscaler", "reason": relayvsr.unavailable_reason()}]})
    # Refuse targets the plan cannot reach (more than 8x, or not larger than the source) before queueing.
    asset = await db.get(Asset, clip.output_asset_id)
    if asset is not None and asset.height and asset.width:
        from backend.pipelines.adapters.base import RoutingError

        try:
            plan = relayvsr.plan(asset.width, asset.height, target_h=target_h)
        except RoutingError as exc:
            raise_api_error(422, exc.error_code, exc.message, exc.detail or None)
        options["plan"] = plan.as_dict()
    clip.spatial_upscale = {"enabled": True, "model_id": model_id, "target_h": target_h}
    from backend.services.job_service import create_job

    return await create_job(db, user.id, {
        "project_id": project_id, "type": "video_upscale", "source_entity_type": "videoclip",
        "source_entity_id": clip.id, "priority": "normal", "operation_override": "restore_refine",
        "options": options})
