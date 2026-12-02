"""Timeline render with seam finishing (PRD addendum v1.4 A10, EDIT-01 to EDIT-08; Phase 5).

Renders the first visible, unmuted video track (clips in time order, with their audio), applies seam grades and
transitions and the optional cadence limiter, mixes the unmuted audio tracks at their offsets, and writes MP4 H.264
with 48 kHz stereo AAC (EDIT-07). CPU only (ffmpeg); runs on the `default` queue. Compositing several video tracks
is not part of v1 or the addendum and is not done here.
"""
import os
from datetime import datetime, timezone
from pathlib import Path

from loguru import logger
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.celery_app import celery_app
from backend.config import get_settings
from backend.finishing import RenderAudio, RenderClip, render_timeline


def _now():
    return datetime.now(timezone.utc)


def build_render_plan(session: Session, project_id: str) -> tuple[list[RenderClip], list[RenderAudio], list[str]]:
    from backend.models.asset import Asset
    from backend.models.audio_clip import AudioClip
    from backend.models.timeline import Timeline
    from backend.models.track import Track
    from backend.models.video_clip import VideoClip

    notes = []
    tl = session.execute(select(Timeline).where(Timeline.project_id == project_id)).scalars().first()
    tracks = session.execute(select(Track).where(Track.timeline_id == tl.id).order_by(Track.order)).scalars().all()
    video_tracks = [t for t in tracks if t.type == "video" and t.visible and not t.muted]
    if len(video_tracks) > 1:
        notes.append(f"rendered the first of {len(video_tracks)} video tracks; tracks are not composited")
    clips: list[RenderClip] = []
    if video_tracks:
        rows = session.execute(select(VideoClip).where(VideoClip.track_id == video_tracks[0].id)
                               .order_by(VideoClip.start_ms, VideoClip.order)).scalars().all()
        rows = [r for r in rows if r.output_asset_id]
        for r in rows:
            clips.append(RenderClip(path=session.get(Asset, r.output_asset_id).storage_path, start_ms=r.start_ms,
                                    end_ms=r.end_ms, grades=[], cadence=bool(r.cadence_limit_enabled)))
        for i, r in enumerate(rows):
            grade = r.seam_grade if (r.seam_grade or {}).get("enabled", bool(r.seam_grade)) else None
            if i == 0:
                continue  # the first clip has no seam at its start
            applied = (grade or {}).get("applied_to", "incoming")
            if grade and applied in ("incoming", "both"):
                clips[i].grades.append(grade)
            if grade and applied in ("outgoing", "both"):
                clips[i - 1].grades.append(grade)
            tr = r.seam_transition if (r.seam_transition or {}).get("type", "none") != "none" else None
            clips[i].transition_in = tr
            clips[i - 1].transition_out = tr
    audio = []
    for t in tracks:
        if t.type != "audio" or t.muted:
            continue
        for a in session.execute(select(AudioClip).where(AudioClip.track_id == t.id)).scalars().all():
            if a.output_asset_id:
                audio.append(RenderAudio(path=session.get(Asset, a.output_asset_id).storage_path,
                                         start_ms=a.start_ms, volume=float(a.volume or 1.0)))
    return clips, audio, notes


def execute_render(session: Session, job_id: str, params: dict) -> dict:
    from backend.models.asset import Asset
    from backend.models.job import Job

    job = session.get(Job, job_id)
    job.status, job.started_at = "running", _now()
    session.commit()
    try:
        clips, audio, notes = build_render_plan(session, params["project_id"])
        w, h = (int(v) for v in str(params.get("resolution") or "1920x1080").split("x"))
        out = Path(get_settings().STORAGE_BASE_PATH) / "outputs" / params["project_id"] / "exports" / \
            f"render_{job_id[:12]}.mp4"
        info = render_timeline(clips, audio, str(out), size=(w, h), fps=int(params.get("fps") or 24),
                               native_audio_rate=bool(params.get("native_audio_rate")))
    except Exception as exc:  # noqa: BLE001
        logger.exception(f"Render {job_id} failed")
        job.status, job.error_code, job.error_msg, job.completed_at = "failed", "render_error", str(exc)[:1000], _now()
        session.commit()
        return {"status": "failed", "error_code": "render_error"}
    asset = Asset(project_id=params["project_id"], job_id=job_id, type="video", subtype="export",
                  storage_path=str(out), mime_type="video/mp4", width=info["width"], height=info["height"],
                  duration_ms=int(info["duration_s"] * 1000), file_size_bytes=os.path.getsize(out))
    session.add(asset)
    session.flush()
    job.status, job.progress_pct, job.completed_at = "done", 100, _now()
    job.route_trace = {"tool_id": "finishing.render_timeline", "clips": len(clips), "audio_clips": len(audio),
                       "notes": notes, **info, "asset_id": asset.id}
    session.commit()
    return {"status": "done", "asset_id": asset.id, **info}


@celery_app.task(name="finishing.render_timeline", queue="default")
def render_timeline_task(job_id: str, params: dict) -> dict:
    from backend.tasks.h3_tasks import _session

    with _session() as session:
        return execute_render(session, job_id, params)
