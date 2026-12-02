"""Seed Hunter and continuation actions on clips (BUILD_GUIDE Phase 3; v1.5 B4, B5-04).

- promote_preview: pick one of a clip's Seed Hunter previews as its output (and pin its seed).
- reroll_upscale: Stage 2 finishing on the clip's output (restore_refine: ffmpeg lanczos, optional RIFE).
- continue_clip: a new clip after the source on the same track, routed as continue_shot (Ref2VA on the source's
  last frames when the h3_ref2va gate passes). drift_counter counts continuations since the last fresh shot.
- dialogue_clone: use an audio clip's output as the voice reference of a Ref2VA shot (H3 audio reference).
"""
from fastapi import status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api_errors import raise_api_error
from backend.config import get_settings
from backend.models.asset import Asset
from backend.models.audio_clip import AudioClip
from backend.models.project import Project
from backend.models.video_clip import VideoClip
from backend.services.job_service import create_job

REF2VA_OPERATIONS = {"continue_shot", "edit_shot", "keep_consistent"}
FPS = 24


async def _clip(db: AsyncSession, project_id: str, clip_id: str) -> VideoClip:
    from backend.models.track import Track

    clip = await db.get(VideoClip, clip_id)
    track = await db.get(Track, clip.track_id) if clip else None
    timeline_project = None
    if track is not None:
        from backend.models.timeline import Timeline

        timeline = await db.get(Timeline, track.timeline_id)
        timeline_project = timeline.project_id if timeline else None
    if clip is None or timeline_project != project_id:
        raise_api_error(status.HTTP_404_NOT_FOUND, "not_found", "Video clip not found in this project.")
    return clip


async def promote_preview(db: AsyncSession, project_id: str, clip_id: str, index: int) -> VideoClip:
    clip = await _clip(db, project_id, clip_id)
    previews = clip.preview_seeds_json or []
    if not 0 <= index < len(previews):
        raise_api_error(422, "preview_not_found", f"This clip has {len(previews)} previews; index {index} is not one.",
                        {"count": len(previews)})
    pick = previews[index]
    clip.selected_preview = index
    clip.output_asset_id = pick["asset_id"]
    if pick.get("seed") is not None:
        clip.seed = int(pick["seed"])
    clip.render_state = "done"
    await db.flush()
    await db.refresh(clip)
    return clip


async def reroll_upscale(db: AsyncSession, user_id: str, project_id: str, clip_id: str,
                         upscale_factor: float | None, rife_multiplier: str | None, priority: str):
    clip = await _clip(db, project_id, clip_id)
    if not clip.output_asset_id:
        raise_api_error(422, "source_asset_required", "Render or promote a preview before upscaling.")
    options = {"upscale_factor": upscale_factor or get_settings().H3_RESTORE_UPSCALE_FACTOR}
    if rife_multiplier:
        options["rife_multiplier"] = rife_multiplier
    return await create_job(db, user_id, {
        "project_id": project_id, "type": "video_upscale", "source_entity_type": "videoclip",
        "source_entity_id": clip.id, "priority": priority, "operation_override": "restore_refine",
        "options": options})


async def continue_clip(db: AsyncSession, user_id: str, project_id: str, clip_id: str, prompt: str | None,
                        frames: int | None, overlap_frames: int | None, priority: str, previews: bool):
    src = await _clip(db, project_id, clip_id)
    if not src.output_asset_id:
        raise_api_error(422, "source_asset_required", "The shot to continue has no rendered output yet.")
    project = await db.get(Project, project_id)
    from backend.services.routing_service import validate_clip

    n = frames or 124
    await validate_clip(db, project, {"frames": n, "fps": FPS, "core_operation": "continue_shot"})
    later = (await db.execute(select(VideoClip).where(VideoClip.track_id == src.track_id,
                                                     VideoClip.order > src.order))).scalars().all()
    for c in later:  # make room right after the source
        c.order += 1
    new = VideoClip(
        track_id=src.track_id, start_ms=src.end_ms, end_ms=src.end_ms + round(n * 1000 / FPS), order=src.order + 1,
        core_operation="continue_shot", source_asset_id=src.output_asset_id,
        positive_prompt=prompt if prompt is not None else src.positive_prompt, frames=n, fps=FPS,
        lora_stack=list(src.lora_stack or []), reference_asset_ids=list(src.reference_asset_ids or []),
        seed=-1, params={}, overlap_frames=overlap_frames or get_settings().H3_CONTINUE_OVERLAP_FRAMES,
        drift_counter=(src.drift_counter or 0) + 1)
    db.add(new)
    await db.flush()
    job = await create_job(db, user_id, {
        "project_id": project_id, "type": "video_preview" if previews else "video_continuation",
        "source_entity_type": "videoclip", "source_entity_id": new.id, "priority": priority})
    await db.refresh(new)
    return new, job


def drift_warning(clip: VideoClip) -> dict | None:
    limit = get_settings().H3_DRIFT_WARN_AFTER
    if (clip.drift_counter or 0) >= limit:
        return {"code": "continuation_drift", "message": (
            f"This shot is continuation {clip.drift_counter} in a row. Long chains can drift; consider a fresh "
            "Generate shot from a keyframe."), "drift_counter": clip.drift_counter, "warn_after": limit}
    return None


async def dialogue_clone(db: AsyncSession, project_id: str, audio_clip_id: str, video_clip_id: str):
    audio = await db.get(AudioClip, audio_clip_id)
    asset = await db.get(Asset, audio.output_asset_id) if audio and audio.output_asset_id else None
    if audio is None or asset is None or asset.project_id != project_id or asset.type != "audio":
        raise_api_error(422, "source_asset_required", "The voice clip needs rendered audio in this project.")
    clip = await _clip(db, project_id, video_clip_id)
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
