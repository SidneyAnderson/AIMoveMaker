"""Timeline render with seam finishing (PRD addendum v1.4 A10, EDIT-01 to EDIT-08; Phase 5).

Renders the first visible, unmuted video track (clips in time order, with their audio), applies seam grades and
transitions and the optional cadence limiter, mixes the unmuted audio tracks at their offsets, and writes MP4 H.264
with 48 kHz stereo AAC (EDIT-07). CPU only (ffmpeg); runs on the `default` queue. Compositing several video tracks
is not part of v1 or the addendum and is not done here.
"""
import os
import subprocess
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from loguru import logger
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.celery_app import celery_app
from backend.config import get_settings
from backend.finishing import RenderAudio, RenderClip, place_on_timeline, render_timeline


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
                                    end_ms=r.end_ms, grades=[], cadence=bool(r.cadence_limit_enabled),
                                    source_in_ms=int(r.source_in_ms or 0),
                                    volume=float(r.volume if r.volume is not None else 1.0),
                                    fade_in_ms=int(r.fade_in_ms or 0), fade_out_ms=int(r.fade_out_ms or 0)))
        place_on_timeline(clips)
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
    rows = []
    for t in tracks:
        if t.type != "audio" or t.muted:
            continue
        for a in session.execute(select(AudioClip).where(AudioClip.track_id == t.id)).scalars().all():
            if a.output_asset_id:
                rows.append(a)
    # Trailer feature 1: fades, trim and music ducking under VO (ProjectMix.music_duck_db).
    from backend.models.text_overlay import ProjectMix

    mix = session.get(ProjectMix, project_id)
    duck_db = float(mix.music_duck_db) if mix else 0.0
    vo_windows = [(a.start_ms, a.end_ms) for a in rows if audio_kind(a) == "vo" and a.end_ms > a.start_ms]
    for a in rows:
        p = a.params or {}
        kind = audio_kind(a)
        audio.append(RenderAudio(path=session.get(Asset, a.output_asset_id).storage_path,
                                 start_ms=a.start_ms, volume=float(a.volume if a.volume is not None else 1.0),
                                 end_ms=a.end_ms if a.end_ms and a.end_ms > a.start_ms else None,
                                 fade_in_ms=int(a.fade_in_ms or 0), fade_out_ms=int(a.fade_out_ms or 0),
                                 trim_in_ms=int(a.trim_in_ms or 0), kind=kind,
                                 duck_windows=vo_windows if kind == "music" and duck_db else None,
                                 duck_db=duck_db if kind == "music" else 0.0))
    return clips, audio, notes


def png_sequence_zip(video: Path, fps: int = 24) -> Path:
    """Audit item 5: the rendered timeline as numbered PNG frames in one ZIP beside it; the MP4 is removed."""
    import shutil
    import tempfile
    import zipfile

    video = Path(video)
    target = video.with_name(video.stem.replace("render_", "png_sequence_") + ".zip")
    with tempfile.TemporaryDirectory(dir=video.parent) as tmp:
        result = subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(video), "-vf", f"fps={fps}",
                                 str(Path(tmp) / "frame_%05d.png")], capture_output=True, text=True)
        if result.returncode != 0:
            raise RuntimeError(result.stderr.strip()[-300:] or "ffmpeg failed")
        frames = sorted(Path(tmp).glob("frame_*.png"))
        if not frames:
            raise RuntimeError("ffmpeg wrote no frames")
        with zipfile.ZipFile(target, "w", zipfile.ZIP_STORED) as zf:  # PNGs are already compressed
            for frame in frames:
                zf.write(frame, frame.name)
    video.unlink(missing_ok=True)
    shutil.rmtree(Path(tmp), ignore_errors=True)
    return target


def audio_kind(a) -> str:
    """vo / music / sfx. Uploaded or generated VO is stored as subtype tts with params.kind = 'vo'."""
    kind = (a.params or {}).get("kind")
    if kind in ("vo", "music", "sfx"):
        return kind
    return {"tts": "vo", "lipsync": "vo", "music": "music", "sfx": "sfx"}.get(a.subtype, "sfx")


def load_overlays(session: Session, project_id: str) -> list:
    """Trailer feature 2: enabled text overlays in time order."""
    from backend.models.text_overlay import TextOverlay
    from backend.overlays import Overlay

    rows = session.execute(select(TextOverlay).where(TextOverlay.project_id == project_id)
                           .order_by(TextOverlay.start_ms)).scalars().all()
    return [Overlay(text=r.text, start_ms=r.start_ms, duration_ms=r.duration_ms, position=r.position, x=r.x, y=r.y,
                    style=r.style or {}, fade_in_ms=r.fade_in_ms, fade_out_ms=r.fade_out_ms)
            for r in rows if r.enabled and r.duration_ms > 0]


def clip_audio_gain(session: Session, project_id: str) -> float:
    from backend.models.text_overlay import ProjectMix

    mix = session.get(ProjectMix, project_id)
    if mix is None:
        return 1.0
    if mix.clip_audio_muted:
        return 0.0
    return float(10 ** (float(mix.clip_audio_gain_db or 0.0) / 20))


def native_size_for(target: tuple[int, int], native_h: int) -> tuple[int, int]:
    """The size to render at before a RelayVSR export upscale: the project's height, at the target's aspect ratio,
    so the upscale to the target is uniform."""
    w, h = target
    return max(2, int(round(w * native_h / h / 2)) * 2), max(2, int(native_h // 2) * 2)


@contextmanager
def _no_gpu_section():
    yield


def execute_render(session: Session, job_id: str, params: dict, *, upscale_runner=None,
                   gpu_section: Callable = _no_gpu_section, progress: Callable[[int, str], None] | None = None) -> dict:
    """Render the timeline. With params["upscale"] == "relayvsr" (v1.5 B11-09) the timeline is rendered at the
    project's own size, with every grade and transition, and the finished video is then upscaled to the export
    size by RelayVSR inside `gpu_section` (the GPU mutex, with the H3 model off the card). The audio of the render
    is carried over untouched."""
    from backend.models.asset import Asset
    from backend.models.job import Job

    job = session.get(Job, job_id)
    job.status, job.started_at = "running", _now()
    session.commit()
    upscale_info = None
    from backend.services.job_progress import job_progress

    progress_cm = job_progress(job_id)
    reporter = progress_cm.__enter__()
    reporter.stage_update("preparing export", pct=0)
    outer_progress = progress

    def progress(pct: int, message: str) -> None:  # noqa: F811 - every progress note becomes the stage label
        reporter.stage_update(message, pct=pct, reset_steps=False)
        if outer_progress:
            outer_progress(pct, message)

    def clip_progress(done: int, total: int) -> None:
        if done >= total:
            reporter.stage_update("joining clips and mixing audio", pct=80, reset_steps=False)
            return
        if reporter._units != total or not (reporter.stage or "").startswith("rendering clip"):
            reporter.phase(f"rendering clip {done + 1} of {total}", base=5, span=75, units=total)
        reporter.step(done, total, stage=f"rendering clip {done + 1} of {total}")
    try:

        try:
            clips, audio, notes = build_render_plan(session, params["project_id"])
            overlays = load_overlays(session, params["project_id"])
            base_gain = clip_audio_gain(session, params["project_id"])
            w, h = (int(v) for v in str(params.get("resolution") or "1920x1080").split("x"))
            out = Path(get_settings().STORAGE_BASE_PATH) / "outputs" / params["project_id"] / "exports" / \
                f"render_{job_id[:12]}.mp4"
            fps = int(params.get("fps") or 24)
            native_h = int(params.get("native_h") or 0)
            if params.get("upscale") == "relayvsr" and 0 < native_h < h:
                from backend.engines import relayvsr

                native = out.with_name(f"render_{job_id[:12]}_native.mp4")
                video = out.with_name(f"render_{job_id[:12]}_video.mp4")
                if progress:
                    progress(5, "render at the project size")
                base = render_timeline(clips, audio, str(native), size=native_size_for((w, h), native_h), fps=fps,
                                       native_audio_rate=bool(params.get("native_audio_rate")), clip_audio_gain=base_gain,
                                       clip_progress=clip_progress)
                with gpu_section():
                    upscale_info = relayvsr.upscale(str(native), str(video), final_size=(w, h), progress=progress,
                                                    runner=upscale_runner)
                # Upscaled picture, the render's own audio stream (EDIT-07: 48 kHz stereo AAC, or the native rate).
                mux = subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(video), "-i", str(native), "-map", "0:v",
                                      "-map", "1:a?", "-c", "copy", "-movflags", "+faststart", str(out)],
                                     capture_output=True, text=True)
                if mux.returncode != 0:
                    raise RuntimeError(f"could not join the upscaled picture and the audio: {mux.stderr.strip()[-300:]}")
                for f in (native, video):
                    f.unlink(missing_ok=True)
                info = {**base, "width": w, "height": h}
                upscale_info = {**upscale_info, "rendered_at": f"{base['width']}x{base['height']}"}
            else:
                info = render_timeline(clips, audio, str(out), size=(w, h), fps=fps,
                                       native_audio_rate=bool(params.get("native_audio_rate")), clip_audio_gain=base_gain,
                                       clip_progress=clip_progress)
                if params.get("upscale") == "relayvsr":
                    notes.append("the export size is not larger than the project size, so nothing was upscaled")
            overlay_info = None
            if overlays:
                # Burned after any upscale so the text is drawn at the export size, not upscaled.
                from backend.overlays import burn_overlays

                titled = out.with_name(f"render_{job_id[:12]}_titled.mp4")
                overlay_info = burn_overlays(str(out), str(titled), overlays, (info["width"], info["height"]), fps=fps)
                os.replace(titled, out)
        except Exception as exc:  # noqa: BLE001
            logger.exception(f"Render {job_id} failed")
            code = getattr(exc, "error_code", None) or "render_error"
            message = getattr(exc, "message", None) or str(exc)
            job.status, job.error_code, job.error_msg, job.completed_at = "failed", code, message[:1000], _now()
            session.commit()
            return {"status": "failed", "error_code": code}
        mime = "video/mp4"
        if params.get("export_format") == "png_sequence":
            try:
                out = png_sequence_zip(out, fps=int(params.get("fps") or 24))
            except Exception as exc:  # noqa: BLE001
                logger.exception(f"Render {job_id}: PNG sequence failed")
                job.status, job.error_code, job.error_msg, job.completed_at = (
                    "failed", "render_error", f"PNG sequence failed: {exc}"[:1000], _now())
                session.commit()
                return {"status": "failed", "error_code": "render_error"}
            mime = "application/zip"
            notes.append("exported as a PNG sequence (one ZIP)")
        asset = Asset(project_id=params["project_id"], job_id=job_id, type="video", subtype="export",
                      storage_path=str(out), mime_type=mime, width=info["width"], height=info["height"],
                      duration_ms=int(info["duration_s"] * 1000), file_size_bytes=os.path.getsize(out))
        session.add(asset)
        session.flush()
        job.status, job.progress_pct, job.completed_at = "done", 100, _now()
        job.route_trace = {"tool_id": "finishing.render_timeline", "clips": len(clips), "audio_clips": len(audio),
                           "notes": notes, **info, "asset_id": asset.id,
                           **({"upscale": upscale_info} if upscale_info else {}),
                           **({"text_overlays": overlay_info} if overlay_info else {}),
                           **({"clip_audio_gain": round(base_gain, 4)} if base_gain != 1.0 else {})}
        session.commit()
        reporter.finish("done")
        return {"status": "done", "asset_id": asset.id, **info}

    finally:
        progress_cm.__exit__(None, None, None)

@celery_app.task(name="finishing.render_timeline", queue="default")
def render_timeline_task(job_id: str, params: dict) -> dict:
    from backend.tasks.h3_tasks import _session

    with _session() as session:
        return execute_render(session, job_id, params)


@celery_app.task(name="h3.render_timeline_upscaled", queue="gpu_h3", bind=True, max_retries=0)
def render_timeline_upscaled_task(self, job_id: str, params: dict) -> dict:
    """Timeline export with the RelayVSR upscale (v1.5 B11-09). It runs in the gpu_h3 worker because that is the
    process that holds the warm H3 model: the model is unloaded there, under the GPU mutex, before RelayVSR starts.
    The CPU render at the project size happens before the mutex is taken."""
    from backend.gpu_mutex import gpu_mutex
    from backend.tasks.generation_tasks import _publish_progress
    from backend.tasks.h3_tasks import _redis, _session

    settings = get_settings()

    @contextmanager
    def gpu_section():
        from backend.engines.h3_worker import unload_warm

        with gpu_mutex(_redis(), holder=f"job-{job_id}", ttl_s=settings.GPU_MUTEX_TTL_S,
                       heartbeat_s=settings.GPU_MUTEX_HEARTBEAT_S, wait_s=settings.GPU_MUTEX_WAIT_S):
            unload_warm()
            yield

    def progress(pct: int, message: str) -> None:
        logger.info(f"Export {job_id}: {pct}% {message}")
        _publish_progress(job_id, progress_pct=pct, current_step=pct, total_steps=100)

    with _session() as session:
        # A mutex timeout is raised inside execute_render's own try block and recorded there as gpu_mutex_timeout.
        return execute_render(session, job_id, params, gpu_section=gpu_section, progress=progress)
