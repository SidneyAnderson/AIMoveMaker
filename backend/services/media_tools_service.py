"""Captions, narration and masks on the API side (Phase 4 Note v1.0 N5 to N7).

Jobs go to `gpu_audio` (v1.5 B7-01). A tool whose weights are not registered is refused before queueing with
409 `missing_model_piece` (LIB-06: no GPU job when a piece is missing); the worker checks again.
"""
from fastapi import status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api_errors import raise_api_error
from backend.audio_registry import ALIGNER_KEY, ASR_ENGINES, AUDIO_TOOL_PACK, SEGMENTER_KEY, TTS_KEY
from backend.models.asset import Asset
from backend.models.audio_clip import AudioClip
from backend.models.caption_cue import CaptionCue
from backend.models.job import Job
from backend.models.model_registry import ModelRegistry
from backend.models.project import Project
from backend.models.timeline import Timeline
from backend.models.track import Track
from backend.models.user import User
from backend.services.shot_service import require_engineer_active


async def _project(db: AsyncSession, user: User, project_id: str) -> Project:
    project = await db.get(Project, project_id)
    if project is None:
        raise_api_error(status.HTTP_404_NOT_FOUND, "not_found", "Project not found.")
    await require_engineer_active(db, user, project)
    return project


async def _require_tools(db: AsyncSession, keys: list[str]) -> None:
    missing = []
    for key in keys:
        row = (await db.execute(select(ModelRegistry).where(ModelRegistry.machine_key == key))).scalar_one_or_none()
        if row is None or not row.is_active:
            spec = next((s for s in AUDIO_TOOL_PACK if s["machine_key"] == key), {})
            missing.append({"machine_key": key, "hf_repo_id": spec.get("hf_repo_id"),
                            "reason": "gated: the owner must accept the license on Hugging Face"
                            if key == SEGMENTER_KEY else "weights not registered"})
    if missing:
        raise_api_error(status.HTTP_409_CONFLICT, "missing_model_piece",
                        "Required model pieces are missing for this tool.", {"missing_pieces": missing})


async def _asset(db: AsyncSession, project_id: str, asset_id: str, kinds: tuple[str, ...]) -> Asset:
    asset = await db.get(Asset, asset_id)
    if asset is None or asset.project_id != project_id or asset.type not in kinds:
        raise_api_error(422, "source_asset_required", f"The asset must be a {' or '.join(kinds)} in this project.",
                        {"asset_id": asset_id})
    return asset


async def _queue(db: AsyncSession, user: User, project_id: str, job_type: str, entity: tuple[str, str],
                 task: str, params: dict) -> Job:
    job = Job(user_id=user.id, project_id=project_id, type=job_type, source_entity_type=entity[0],
              source_entity_id=entity[1], celery_queue="gpu_audio", priority="normal")
    db.add(job)
    await db.flush()
    from backend import task_dispatch

    task_dispatch.dispatch(task, [job.id, params], queue="gpu_audio", priority=5)  # 503 rolls the job back
    return job


async def _timeline(db: AsyncSession, project_id: str) -> Timeline:
    tl = (await db.execute(select(Timeline).where(Timeline.project_id == project_id))).scalars().first()
    if tl is None:
        raise_api_error(status.HTTP_404_NOT_FOUND, "not_found", "The project has no timeline.")
    return tl


async def caption_track(db: AsyncSession, project_id: str, track_id: str) -> Track:
    track = await db.get(Track, track_id)
    tl = await db.get(Timeline, track.timeline_id) if track else None
    if track is None or tl is None or tl.project_id != project_id or track.type != "caption":
        raise_api_error(status.HTTP_404_NOT_FOUND, "not_found", "Caption track not found in this project.")
    return track


async def start_transcription(db: AsyncSession, user: User, project_id: str, *, asset_id: str,
                              track_id: str | None, offset_ms: int, language: str | None, engine: str,
                              align: bool) -> tuple[Job, Track]:
    await _project(db, user, project_id)
    if engine not in ASR_ENGINES:
        raise_api_error(422, "profile_limit_violation", f"engine must be one of {list(ASR_ENGINES)}.")
    await _asset(db, project_id, asset_id, ("audio", "video"))
    await _require_tools(db, [ASR_ENGINES[engine]] + ([ALIGNER_KEY] if align else []))
    if track_id:
        track = await caption_track(db, project_id, track_id)
    else:
        tl = await _timeline(db, project_id)
        count = len((await db.execute(select(Track).where(Track.timeline_id == tl.id))).scalars().all())
        track = Track(timeline_id=tl.id, type="caption", name="Captions", order=count)
        db.add(track)
        await db.flush()
    params = {"asset_id": asset_id, "track_id": track.id, "offset_ms": offset_ms, "language": language,
              "engine": engine, "align": align}
    job = await _queue(db, user, project_id, "transcription", ("project", project_id), "audio.transcribe", params)
    return job, track


async def list_cues(db: AsyncSession, project_id: str, track_id: str) -> list[CaptionCue]:
    await caption_track(db, project_id, track_id)
    return list((await db.execute(select(CaptionCue).where(CaptionCue.track_id == track_id)
                                  .order_by(CaptionCue.start_ms))).scalars().all())


async def update_cue(db: AsyncSession, user: User, project_id: str, cue_id: str, data: dict) -> CaptionCue:
    await _project(db, user, project_id)
    cue = await db.get(CaptionCue, cue_id)
    if cue is None:
        raise_api_error(status.HTTP_404_NOT_FOUND, "not_found", "Caption cue not found.")
    await caption_track(db, project_id, cue.track_id)
    for key in ("text", "start_ms", "end_ms"):
        if data.get(key) is not None:
            setattr(cue, key, data[key])
    if cue.end_ms <= cue.start_ms:
        raise_api_error(422, "profile_limit_violation", "A cue must end after it starts.")
    await db.flush()
    await db.refresh(cue)
    return cue


async def start_narration(db: AsyncSession, user: User, project_id: str, audio_clip_id: str, *, text: str,
                          voice_asset_id: str | None, takes: int) -> Job:
    await _project(db, user, project_id)
    clip = await db.get(AudioClip, audio_clip_id)
    track = await db.get(Track, clip.track_id) if clip else None
    tl = await db.get(Timeline, track.timeline_id) if track else None
    if clip is None or tl is None or tl.project_id != project_id:
        raise_api_error(status.HTTP_404_NOT_FOUND, "not_found", "Audio clip not found in this project.")
    if voice_asset_id:
        await _asset(db, project_id, voice_asset_id, ("audio", "video"))
    await _require_tools(db, [TTS_KEY])
    clip.render_state = "rendering"
    return await _queue(db, user, project_id, "dialogue_generation", ("audioclip", clip.id), "audio.narrate",
                        {"audio_clip_id": clip.id, "text": text, "voice_asset_id": voice_asset_id, "takes": takes})


async def start_mask(db: AsyncSession, user: User, project_id: str, *, asset_id: str, text: str | None,
                     points: list | None, box: list | None, all_matches: bool = False) -> Job:
    await _project(db, user, project_id)
    await _asset(db, project_id, asset_id, ("image",))
    if not (text or points or box):
        raise_api_error(422, "source_asset_required", "Give a text, point or box prompt for the mask.")
    await _require_tools(db, [SEGMENTER_KEY])
    return await _queue(db, user, project_id, "segmentation", ("project", project_id), "audio.segment",
                        {"asset_id": asset_id, "text": text, "points": points, "box": box,
                         "all_matches": all_matches})
