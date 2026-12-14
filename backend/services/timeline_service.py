"""Timeline, track, video clip, and audio clip service."""
from datetime import datetime, timezone

from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models.audio_clip import AudioClip
from backend.models.timeline import Timeline
from backend.models.track import Track
from backend.models.video_clip import VideoClip


# ---------------------------------------------------------------------------
# Timeline
# ---------------------------------------------------------------------------

async def get_timeline(db: AsyncSession, project_id: str) -> Timeline:
    result = await db.execute(
        select(Timeline).where(Timeline.project_id == project_id)
    )
    timeline = result.scalar_one_or_none()
    if timeline is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Timeline not found for this project",
        )
    return timeline


async def update_timeline(db: AsyncSession, project_id: str, data: dict) -> Timeline:
    timeline = await get_timeline(db, project_id)
    for key, value in data.items():
        if value is not None and hasattr(timeline, key):
            setattr(timeline, key, value)
    await db.flush()
    return timeline


# ---------------------------------------------------------------------------
# Tracks
# ---------------------------------------------------------------------------

async def list_tracks(db: AsyncSession, project_id: str) -> tuple[list[Track], int]:
    timeline = await get_timeline(db, project_id)
    result = await db.execute(
        select(Track)
        .where(Track.timeline_id == timeline.id)
        .order_by(Track.order)
    )
    tracks = list(result.scalars().all())
    return tracks, len(tracks)


async def create_track(
    db: AsyncSession, project_id: str, track_type: str, name: str
) -> Track:
    timeline = await get_timeline(db, project_id)

    # Get next order
    result = await db.execute(
        select(func.max(Track.order)).where(Track.timeline_id == timeline.id)
    )
    max_order = result.scalar() or -1

    track = Track(
        timeline_id=timeline.id,
        type=track_type,
        name=name,
        order=max_order + 1,
    )
    db.add(track)
    await db.flush()
    return track


async def get_track(db: AsyncSession, track_id: str) -> Track:
    result = await db.execute(select(Track).where(Track.id == track_id))
    track = result.scalar_one_or_none()
    if track is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Track not found"
        )
    return track


async def update_track(db: AsyncSession, track_id: str, data: dict) -> Track:
    track = await get_track(db, track_id)
    for key, value in data.items():
        if value is not None and hasattr(track, key):
            setattr(track, key, value)
    await db.flush()
    return track


async def delete_track(db: AsyncSession, track_id: str) -> None:
    track = await get_track(db, track_id)
    await db.delete(track)
    await db.flush()


# ---------------------------------------------------------------------------
# Video Clips
# ---------------------------------------------------------------------------

async def list_video_clips(
    db: AsyncSession, project_id: str
) -> tuple[list[VideoClip], int]:
    timeline = await get_timeline(db, project_id)
    result = await db.execute(
        select(VideoClip)
        .join(Track, Track.id == VideoClip.track_id)
        .where(Track.timeline_id == timeline.id)
        .order_by(VideoClip.order)
    )
    clips = list(result.scalars().all())
    return clips, len(clips)


async def create_video_clip(db: AsyncSession, data: dict) -> VideoClip:
    # Verify track exists and is video type
    track = await get_track(db, data["track_id"])
    if track.type != "video":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Track must be of type 'video'",
        )

    # Get next order
    result = await db.execute(
        select(func.max(VideoClip.order)).where(VideoClip.track_id == track.id)
    )
    max_order = result.scalar() or -1

    clip = VideoClip(order=max_order + 1, **data)
    db.add(clip)

    # Auto-extend timeline duration
    tl_result = await db.execute(
        select(Timeline).where(Timeline.id == track.timeline_id)
    )
    timeline = tl_result.scalar_one()
    if clip.end_ms > timeline.duration_ms:
        timeline.duration_ms = clip.end_ms

    await db.flush()
    return clip


async def get_video_clip(db: AsyncSession, clip_id: str) -> VideoClip:
    result = await db.execute(select(VideoClip).where(VideoClip.id == clip_id))
    clip = result.scalar_one_or_none()
    if clip is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Video clip not found"
        )
    return clip


MIN_CLIP_MS = 42  # one frame at 24 fps


def _bad(message: str, code: str = "validation_error"):
    from backend.api_errors import raise_api_error

    raise_api_error(422, code, message)


async def _check_placement(db: AsyncSession, clip, data: dict, kind: str) -> None:
    """Timeline editing: a clip moves only to a track of its own kind on the same timeline, its in-point and
    fades stay inside it, and it keeps at least one frame."""
    new_track = data.get("track_id")
    if new_track and new_track != clip.track_id:
        old, track = await get_track(db, clip.track_id), await get_track(db, new_track)
        if track.timeline_id != old.timeline_id:
            _bad("A clip can only move to a track on its own timeline.", "track_not_in_project")
        if track.type != kind:
            _bad(f"A {kind} clip can only go on a {kind} track.", "track_type_mismatch")
    start = data.get("start_ms", clip.start_ms)
    end = data.get("end_ms", clip.end_ms)
    if start is not None and start < 0:
        _bad("start_ms must be 0 or more.")
    if start is not None and end is not None and end - start < MIN_CLIP_MS:
        _bad("A clip must be at least one frame long.")
    for key in ("source_in_ms", "trim_in_ms", "fade_in_ms", "fade_out_ms"):
        if data.get(key) is not None and int(data[key]) < 0:
            _bad(f"{key} must be 0 or more.")
    if data.get("volume") is not None and not 0.0 <= float(data["volume"]) <= 4.0:
        _bad("volume must be between 0 and 4.")
    fades = int(data.get("fade_in_ms", getattr(clip, "fade_in_ms", 0)) or 0) + \
        int(data.get("fade_out_ms", getattr(clip, "fade_out_ms", 0)) or 0)
    if start is not None and end is not None and fades > end - start:
        _bad("The fades are longer than the clip.")


async def _extend_timeline(db: AsyncSession, track_id: str, end_ms: int) -> None:
    track = await get_track(db, track_id)
    timeline = (await db.execute(select(Timeline).where(Timeline.id == track.timeline_id))).scalar_one()
    if end_ms > timeline.duration_ms:
        timeline.duration_ms = end_ms


async def update_video_clip(db: AsyncSession, clip_id: str, data: dict) -> VideoClip:
    clip = await get_video_clip(db, clip_id)
    await _check_placement(db, clip, data, "video")
    for key, value in data.items():
        if value is not None and hasattr(clip, key):
            setattr(clip, key, value)
    await _extend_timeline(db, clip.track_id, clip.end_ms)
    await db.flush()
    return clip


async def delete_video_clip(db: AsyncSession, clip_id: str) -> None:
    clip = await get_video_clip(db, clip_id)
    await db.delete(clip)
    await db.flush()


# ---------------------------------------------------------------------------
# Audio Clips
# ---------------------------------------------------------------------------

async def list_audio_clips(
    db: AsyncSession, project_id: str
) -> tuple[list[AudioClip], int]:
    timeline = await get_timeline(db, project_id)
    result = await db.execute(
        select(AudioClip)
        .join(Track, Track.id == AudioClip.track_id)
        .where(Track.timeline_id == timeline.id)
        .order_by(AudioClip.order)
    )
    clips = list(result.scalars().all())
    return clips, len(clips)


async def create_audio_clip(db: AsyncSession, data: dict) -> AudioClip:
    track = await get_track(db, data["track_id"])
    if track.type != "audio":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Track must be of type 'audio'",
        )

    result = await db.execute(
        select(func.max(AudioClip.order)).where(AudioClip.track_id == track.id)
    )
    max_order = result.scalar() or -1

    clip = AudioClip(order=max_order + 1, **data)
    db.add(clip)

    # Auto-extend timeline duration
    tl_result = await db.execute(
        select(Timeline).where(Timeline.id == track.timeline_id)
    )
    timeline = tl_result.scalar_one()
    if clip.end_ms > timeline.duration_ms:
        timeline.duration_ms = clip.end_ms

    await db.flush()
    return clip


async def get_audio_clip(db: AsyncSession, clip_id: str) -> AudioClip:
    result = await db.execute(select(AudioClip).where(AudioClip.id == clip_id))
    clip = result.scalar_one_or_none()
    if clip is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Audio clip not found"
        )
    return clip


async def update_audio_clip(db: AsyncSession, clip_id: str, data: dict) -> AudioClip:
    clip = await get_audio_clip(db, clip_id)
    await _check_placement(db, clip, data, "audio")
    for key, value in data.items():
        if value is not None and hasattr(clip, key):
            setattr(clip, key, value)
    await _extend_timeline(db, clip.track_id, clip.end_ms)
    await db.flush()
    return clip


# Columns a split never copies: identity, timestamps, the render job, and the seam into the new clip (a split is a
# hard cut of the same take).
_SPLIT_SKIP = {"id", "created_at", "updated_at", "job_id", "seam_grade", "seam_transition"}


async def split_clip(db: AsyncSession, project_id: str, kind: str, clip_id: str, at_ms: int) -> dict:
    """Cut a clip in two at a timeline time (timeline editing, December 13, 2026).

    Both halves play the same rendered file: the right half starts at the cut and its in-point moves by the same
    amount, so nothing is re-rendered. The left half keeps the fade-in, the right half the fade-out."""
    if kind not in ("video", "audio"):
        _bad("kind must be video or audio.")
    model = VideoClip if kind == "video" else AudioClip
    clip = await get_video_clip(db, clip_id) if kind == "video" else await get_audio_clip(db, clip_id)
    track = await get_track(db, clip.track_id)
    timeline = await get_timeline(db, project_id)
    if track.timeline_id != timeline.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Clip not found")
    at = int(at_ms)
    if not clip.start_ms + MIN_CLIP_MS <= at <= clip.end_ms - MIN_CLIP_MS:
        _bad("The cut must be inside the clip, at least one frame from each end.", "split_out_of_range")
    offset = at - clip.start_ms
    values = {c.name: getattr(clip, c.name) for c in model.__table__.columns if c.name not in _SPLIT_SKIP}
    in_key = "source_in_ms" if kind == "video" else "trim_in_ms"
    values.update(start_ms=at, end_ms=clip.end_ms, fade_in_ms=0,
                  params={**(clip.params or {}), "split_from": clip.id})
    values[in_key] = int(getattr(clip, in_key) or 0) + offset
    max_order = (await db.execute(select(func.max(model.order)).where(model.track_id == clip.track_id))).scalar()
    values["order"] = (max_order if max_order is not None else -1) + 1
    right = model(**values)
    clip.end_ms, clip.fade_out_ms = at, 0
    db.add(right)
    await db.flush()
    return {"kind": kind, "left_id": clip.id, "right_id": right.id, "at_ms": at}


async def delete_audio_clip(db: AsyncSession, clip_id: str) -> None:
    clip = await get_audio_clip(db, clip_id)
    await db.delete(clip)
    await db.flush()
