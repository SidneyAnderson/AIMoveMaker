"""Seed Hunter review and continuity on H3 clips (PRD addendum v1.4 Section A9; v1.5 B4, B5-04).

- start_previews: Stage-1, three takes for seeds a, a+1000, a+2000 at 0.2 to 0.4 MP (PREVIEW-01, 02).
- promote_preview: one take becomes the clip's output; the others stay (PREVIEW-04). Descendants go stale (CONT-06).
- upscale_latent: Stage-2 on the promoted take. The H3 3D latent upscaler is not ported (PREVIEW-08, TBD), so the
  Engineer must choose the labeled spatial fallback (PREVIEW-05); first/last stills are exported (PREVIEW-06).
- continue_clip: next segment conditioned on the last 5 / 22 / 39 / 56 frames, video and audio (CONT-01). The
  lineage counter stops at the drift limit until acknowledged or reset (CONT-04).
- quality_reset: camera-away redraw from a reference sheet, or a pinned still for the next continuation (CONT-05).
- dialogue_clone: an audio clip's output becomes the voice reference of a Ref2VA shot (BUILD_GUIDE Phase 3).

All of these are Engineer + EngActive, or Admin (A9.6).
"""
import math

from fastapi import status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api_errors import raise_api_error
from backend.config import get_settings
from backend.models.asset import Asset
from backend.models.audio_clip import AudioClip
from backend.models.project import Project
from backend.models.project_member import ProjectMember
from backend.models.user import User
from backend.models.video_clip import VideoClip
from backend.services.job_service import create_job

REF2VA_OPERATIONS = {"continue_shot", "edit_shot", "keep_consistent"}
LEGAL_OVERLAPS = (22, 39, 56)  # CONT-01 as measured: Ref2VA needs a reference of at least 13 frames (v1.5 B4-03)
FPS = 24


async def require_engineer_active(db: AsyncSession, user: User, project: Project) -> None:
    if user.global_role == "admin":
        return
    roles = set((await db.execute(select(ProjectMember.role).where(
        ProjectMember.project_id == project.id, ProjectMember.user_id == user.id))).scalars().all())
    if "engineer" not in roles or project.state != "eng_active":
        raise_api_error(status.HTTP_403_FORBIDDEN, "insufficient_role",
                        "Only the project's Engineer while the project is in Engineering, or an Admin, can do this.")


async def _load(db: AsyncSession, user: User, project_id: str, clip_id: str) -> tuple[Project, VideoClip]:
    from backend.models.timeline import Timeline
    from backend.models.track import Track

    project = await db.get(Project, project_id)
    clip = await db.get(VideoClip, clip_id)
    track = await db.get(Track, clip.track_id) if clip else None
    timeline = await db.get(Timeline, track.timeline_id) if track else None
    if project is None or clip is None or timeline is None or timeline.project_id != project_id:
        raise_api_error(status.HTTP_404_NOT_FOUND, "not_found", "Video clip not found in this project.")
    await require_engineer_active(db, user, project)
    return project, clip


def preview_size(megapixels: float | None) -> str | None:
    """16:9 size in multiples of 32 (an H3 pipeline rule) closest to the requested megapixels."""
    if megapixels is None:
        return None
    if not 0.2 <= megapixels <= 2.0:
        raise_api_error(422, "profile_limit_violation", "Preview megapixels must be between 0.2 and 2.0.",
                        {"limit": "megapixels", "value": megapixels})
    w = max(32, round(math.sqrt(megapixels * 1e6 * 16 / 9) / 32) * 32)
    return f"{w}x{max(32, round(w * 9 / 16 / 32) * 32)}"


async def _check_frames(db: AsyncSession, project: Project, frames: int | None) -> None:
    if frames is not None:
        from backend.services.routing_service import validate_clip

        await validate_clip(db, project, {"frames": frames, "fps": FPS})


async def start_previews(db: AsyncSession, user: User, project_id: str, clip_id: str, seed: int | None,
                         frames: int | None, megapixels: float | None, priority: str = "normal"):
    project, clip = await _load(db, user, project_id, clip_id)
    await _check_frames(db, project, frames)
    options: dict = {"seed": seed, "frames": frames}
    size = preview_size(megapixels)
    if size:
        options["width"], options["height"] = (int(v) for v in size.split("x"))
    return await create_job(db, user.id, {
        "project_id": project_id, "type": "video_preview", "source_entity_type": "videoclip",
        "source_entity_id": clip.id, "priority": priority, "options": options})


async def _mark_descendants_stale(db: AsyncSession, clip_id: str) -> None:
    frontier = [clip_id]
    while frontier:
        children = (await db.execute(select(VideoClip).where(VideoClip.continuation_of_clip_id.in_(frontier)))
                    ).scalars().all()
        frontier = [c.id for c in children]
        for c in children:
            c.stale = True


async def promote_preview(db: AsyncSession, user: User, project_id: str, clip_id: str, index: int) -> VideoClip:
    _, clip = await _load(db, user, project_id, clip_id)
    takes = clip.preview_asset_ids or []
    if not 0 <= index < len(takes):
        raise_api_error(422, "preview_not_found", f"This clip has {len(takes)} previews; index {index} is not one.",
                        {"count": len(takes)})
    changed = clip.output_asset_id != takes[index]
    clip.promoted_preview_index = index
    clip.output_asset_id = takes[index]
    if clip.preview_seed_base is not None:
        clip.seed = clip.preview_seed_base + 1000 * index
    clip.render_state = "done"
    if changed:
        await _mark_descendants_stale(db, clip.id)
    await db.flush()
    await db.refresh(clip)
    return clip


async def upscale_latent(db: AsyncSession, user: User, project_id: str, clip_id: str, spatial_fallback: bool,
                         seed: int | None, priority: str = "normal"):
    _, clip = await _load(db, user, project_id, clip_id)
    if (clip.preview_asset_ids and clip.promoted_preview_index is None) or not clip.output_asset_id:
        raise_api_error(422, "preview_not_promoted", "Promote a preview (or render a single pass) before Stage-2.")
    from backend.engines import relayvsr

    if (not get_settings().H3_LATENT_UPSCALER_AVAILABLE and not spatial_fallback
            and relayvsr.unavailable_reason() is not None):
        # No latent upscaler (not ported, PREVIEW-08) and no RelayVSR installed: only the labeled lanczos is left.
        raise_api_error(409, "missing_model_piece",
                        "No upscaler is installed. Choose the lanczos spatial fallback to continue.",
                        {"missing_pieces": [{"role": "upscaler", "reason": relayvsr.unavailable_reason()}]})
    return await create_job(db, user.id, {
        "project_id": project_id, "type": "latent_upscale", "source_entity_type": "videoclip",
        "source_entity_id": clip.id, "priority": priority, "operation_override": "restore_refine",
        "options": {"stage2": True, "spatial_fallback": spatial_fallback, "stage2_seed": seed}})


async def continue_clip(db: AsyncSession, user: User, project_id: str, clip_id: str, *, overlap_frames: int | None,
                        acknowledge_drift: bool, prompt: str | None, frames: int | None, priority: str = "normal",
                        quality_base: bool | None = None):
    project, src = await _load(db, user, project_id, clip_id)
    s = get_settings()
    overlap = overlap_frames or s.H3_CONTINUE_OVERLAP_FRAMES
    if overlap not in LEGAL_OVERLAPS:
        raise_api_error(422, "profile_limit_violation", f"Overlap must be one of {list(LEGAL_OVERLAPS)} frames.",
                        {"limit": "overlap_frames", "value": overlap, "allowed": list(LEGAL_OVERLAPS)})
    if not src.output_asset_id:
        raise_api_error(422, "source_asset_required", "The shot to continue has no rendered output yet.")
    n = frames or 124
    await _check_frames(db, project, n)

    reset = (src.params or {}).get("quality_reset")
    if src.extension_index >= s.H3_DRIFT_LIMIT and not acknowledge_drift and not reset:
        raise_api_error(409, "drift_limit_reached",
                        f"This lineage already has {src.extension_index} continuations. Run a quality reset or "
                        "acknowledge the drift to continue.",
                        {"extension_index": src.extension_index, "drift_limit": s.H3_DRIFT_LIMIT})

    later = (await db.execute(select(VideoClip).where(VideoClip.track_id == src.track_id,
                                                     VideoClip.order > src.order))).scalars().all()
    for c in later:
        c.order += 1
    new = VideoClip(
        track_id=src.track_id, start_ms=src.end_ms, end_ms=src.end_ms + round(n * 1000 / FPS), order=src.order + 1,
        core_operation="continue_shot", source_asset_id=src.output_asset_id, continuation_of_clip_id=src.id,
        positive_prompt=prompt if prompt is not None else src.positive_prompt, frames=n, fps=FPS,
        lora_stack=list(src.lora_stack or []), reference_asset_ids=list(src.reference_asset_ids or []), seed=-1,
        params={} if quality_base is None else {"continue_quality_base": bool(quality_base)},
        overlap_frames=overlap, extension_index=src.extension_index + 1, seam_grade_required=True,
        drift_ack=bool(acknowledge_drift and src.extension_index >= s.H3_DRIFT_LIMIT))
    if reset:  # CONT-05: the reset starts the count again
        new.extension_index = 1
        if reset["method"] == "pinned_last_frame":
            new.last_frame_asset_id = reset["asset_id"]
        else:  # camera_away: redraw from the reference sheet, the source shot as motion reference
            new.core_operation = "keep_consistent"
            new.reference_asset_ids = [reset["asset_id"]]
        src.params = {k: v for k, v in (src.params or {}).items() if k != "quality_reset"}
    db.add(new)
    await db.flush()
    job = await create_job(db, user.id, {
        "project_id": project_id, "type": "video_continuation", "source_entity_type": "videoclip",
        "source_entity_id": new.id, "priority": priority})
    await db.refresh(new)
    return new, job


async def quality_reset(db: AsyncSession, user: User, project_id: str, clip_id: str, method: str,
                        asset_id: str | None) -> VideoClip:
    _, clip = await _load(db, user, project_id, clip_id)
    asset = await db.get(Asset, asset_id) if asset_id else None
    if asset is None or asset.project_id != project_id or asset.type != "image":
        raise_api_error(422, "source_asset_required",
                        "A quality reset needs an image in this project: the reference sheet (camera_away) or an "
                        "upscaled still (pinned_last_frame).")
    clip.params = {**(clip.params or {}), "quality_reset": {"method": method, "asset_id": asset.id}}
    await db.flush()
    await db.refresh(clip)
    return clip


async def dialogue_clone(db: AsyncSession, user: User, project_id: str, audio_clip_id: str, video_clip_id: str):
    _, clip = await _load(db, user, project_id, video_clip_id)
    audio = await db.get(AudioClip, audio_clip_id)
    asset = await db.get(Asset, audio.output_asset_id) if audio and audio.output_asset_id else None
    if audio is None or asset is None or asset.project_id != project_id or asset.type != "audio":
        raise_api_error(422, "source_asset_required", "The voice clip needs rendered audio in this project.")
    if clip.core_operation not in REF2VA_OPERATIONS:
        raise_api_error(422, "voice_reference_unsupported",
                        "A cloned voice conditions Continue shot, Edit shot or Keep consistent, not Generate shot.",
                        {"core_operation": clip.core_operation})
    audio.dialogue_cloned = True
    clip.params = {**(clip.params or {}), "voice_reference_asset_id": asset.id}
    await db.flush()
    await db.refresh(audio)
    await db.refresh(clip)
    return audio, clip
