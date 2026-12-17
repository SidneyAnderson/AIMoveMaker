"""Phase 4 audio and mask jobs on the `gpu_audio` queue (Note v1.0 N5 to N7; v1.5 B7-01).

Each Celery task takes the GPU mutex and calls an `execute_*` body that takes a session and an optional engine
factory, so the bodies run in tests without Redis, a GPU or model weights. A tool whose weights are not registered
fails the job with `missing_model_piece`; nothing returns a placeholder result.
"""
import os
import wave
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from loguru import logger
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.celery_app import celery_app
from backend.config import get_settings
from backend.engines import media
from backend.pipelines.adapters.base import RoutingError

EngineFactory = Callable[..., object]


def _now():
    return datetime.now(timezone.utc)


def default_factory(kind: str, model_dir: str, **kw):
    from backend.engines import audio_tools as t

    if kind == "kokoro":
        from backend.engines.kokoro_tts import KokoroTTS

        return KokoroTTS(model_dir, **kw)
    return {"whisper": t.WhisperASR, "qwen3_asr": t.Qwen3ASR, "aligner": t.Qwen3Aligner, "tts": t.VoxCPM2TTS,
            "segmenter": t.Sam31Masker}[kind](model_dir, **kw)


def _tool(session: Session, machine_key: str) -> str:
    from backend.audio_registry import AUDIO_TOOL_PACK
    from backend.models.model_registry import ModelRegistry

    row = session.execute(select(ModelRegistry).where(ModelRegistry.machine_key == machine_key)).scalar_one_or_none()
    if row is None or not row.is_active or not row.storage_path or not Path(row.storage_path).exists():
        repo = next((s["hf_repo_id"] for s in AUDIO_TOOL_PACK if s["machine_key"] == machine_key), None)
        hint = " It is gated: the owner must accept its license on Hugging Face first." if machine_key == "sam3_1" else ""
        raise RoutingError("missing_model_piece", f"{machine_key} is not registered and active.{hint}",
                           {"machine_key": machine_key, "hf_repo_id": repo})
    return row.storage_path


def _asset_path(session: Session, project_id: str, asset_id: str | None) -> str:
    from backend.models.asset import Asset

    a = session.get(Asset, asset_id) if asset_id else None
    if a is None or a.project_id != project_id or not Path(a.storage_path).exists():
        raise RoutingError("source_asset_required", "The source asset is missing from this project.",
                           {"asset_id": asset_id})
    return a.storage_path


def _finish(session: Session, job, trace: dict, publish) -> None:
    job.status, job.progress_pct, job.completed_at, job.route_trace = "done", 100, _now(), trace
    session.commit()
    if publish:
        publish(job.id, 100, 100, 100)


def _fail(session: Session, job, code: str, msg: str) -> dict:
    job.status, job.error_code, job.error_msg, job.completed_at = "failed", code, msg[:1000], _now()
    session.commit()
    return {"status": "failed", "error_code": code}


def _run(session: Session, job_id: str, body: Callable[..., dict], publish) -> dict:
    from backend.models.job import Job

    job = session.get(Job, job_id)
    if job.status == "cancelled":
        return {"status": "cancelled"}  # cancelled while it waited in the queue: do not start it
    job.status, job.started_at, job.progress_pct = "running", _now(), 0
    session.commit()
    from backend.services.job_progress import JobCancelled, job_progress

    with job_progress(job_id) as reporter:
        try:
            reporter.stage_update("starting", pct=0)
            trace = body(job)
        except JobCancelled:
            # The row already says cancelled (the user did it): leave it so and keep nothing.
            session.rollback()
            reporter.finish("cancelled")
            logger.info(f"Audio job {job_id} was cancelled; it stopped at its next progress report")
            return {"status": "cancelled"}
        except RoutingError as exc:
            reporter.finish("failed")
            return _fail(session, job, exc.error_code, exc.message)
        except Exception as exc:  # noqa: BLE001
            logger.exception(f"Audio job {job_id} failed")
            reporter.finish("failed")
            return _fail(session, job, "runtime_load_failed", f"{type(exc).__name__}: {exc}")
        _finish(session, job, trace, publish)
        reporter.finish("done")
    return {"status": "done", **{k: v for k, v in trace.items() if k in ("cues", "assets")}}


def _out_dir(project_id: str, job_id: str, kind: str) -> Path:
    d = Path(get_settings().STORAGE_BASE_PATH) / "outputs" / project_id / kind / job_id
    d.mkdir(parents=True, exist_ok=True)
    return d


# --- captions (N5) ------------------------------------------------------------------------------------------------
def execute_transcription(session: Session, job_id: str, params: dict, publish=None,
                          engine_factory: EngineFactory | None = None) -> dict:
    from backend.audio_registry import ALIGNER_KEY, ASR_ENGINES
    from backend.engines.audio_tools import restore_punctuation, words_to_cues
    from backend.models.caption_cue import CaptionCue

    factory = engine_factory or default_factory
    s = get_settings()

    def body(job):
        engine = params.get("engine") or "whisper"
        if engine not in ASR_ENGINES:
            raise RoutingError("profile_limit_violation", f"Unknown speech engine {engine}.")
        src = _asset_path(session, job.project_id, params["asset_id"])
        model_dir = _tool(session, ASR_ENGINES[engine])
        aligner_dir = _tool(session, ALIGNER_KEY) if params.get("align", True) else None
        from backend.services.job_progress import report_stage

        report_stage("extracting audio", pct=5)
        wav = media.extract_audio(src, str(_out_dir(job.project_id, job.id, "audio") / "speech_16k.wav"))
        duration = media.audio_duration(wav)
        report_stage(f"transcribing ({engine})", pct=15)
        if engine == "qwen3_asr":
            asr = factory("qwen3_asr", model_dir, aligner_dir=aligner_dir)
            result = asr.transcribe(wav, params.get("language"), duration)
        else:
            asr = factory("whisper", model_dir)
            result = asr.transcribe(wav, params.get("language"), duration)
            if aligner_dir and result.text:
                asr.unload()
                aligner = factory("aligner", aligner_dir)
                result.words = restore_punctuation(
                    result.text, aligner.align(wav, result.text, params.get("language") or "English", duration))
                result.aligned_by = "qwen3_forced_aligner"
                aligner.unload()
        asr.unload()
        cues = words_to_cues(result.words, s.CAPTION_MAX_CHARS, s.CAPTION_MAX_S) if result.words else (
            [{"start_ms": 0, "end_ms": int(duration * 1000), "text": result.text, "words": []}] if result.text else [])
        offset = int(params.get("offset_ms") or 0)
        for c in cues:
            session.add(CaptionCue(track_id=params["track_id"], start_ms=c["start_ms"] + offset,
                                   end_ms=c["end_ms"] + offset, text=c["text"],
                                   words_json=[{**w, "start_ms": w["start_ms"] + offset,
                                                "end_ms": w["end_ms"] + offset} for w in c["words"]],
                                   language=result.language, source_asset_id=params["asset_id"], job_id=job.id))
        return {"tool_id": f"asr.{engine}", "aligned_by": result.aligned_by, "language": result.language,
                "cues": len(cues), "words": len(result.words), "duration_s": round(duration, 2)}
    return _run(session, job_id, body, publish)


# --- narration (N6) -----------------------------------------------------------------------------------------------
def _write_wav(samples, sample_rate: int, path: Path) -> None:
    import numpy as np

    arr = np.asarray(samples, dtype=np.float32).reshape(-1)
    pcm = (np.clip(arr, -1.0, 1.0) * 32767).astype("<i2")
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(int(sample_rate))
        w.writeframes(pcm.tobytes())


def execute_narration(session: Session, job_id: str, params: dict, publish=None,
                      engine_factory: EngineFactory | None = None) -> dict:
    from backend.audio_registry import TTS_KEY
    from backend.models.asset import Asset
    from backend.models.audio_clip import AudioClip

    factory = engine_factory or default_factory

    def body(job):
        clip = session.get(AudioClip, params["audio_clip_id"])
        voice = _asset_path(session, job.project_id, params["voice_asset_id"]) if params.get("voice_asset_id") \
            else None
        engine = params.get("engine") or "voxcpm2"
        if engine == "kokoro":
            from backend.audio_registry import KOKORO_KEY

            tts = factory("kokoro", _tool(session, KOKORO_KEY), voice=params.get("voice"),
                          speed=float(params.get("speed") or 1.0))
        else:
            tts = factory("tts", _tool(session, TTS_KEY))
        out = _out_dir(job.project_id, job.id, "audio")
        voice_wav = media.extract_audio(voice, str(out / "voice_16k.wav")) if voice else None
        ids = []
        from backend.services.job_progress import report_stage

        takes = max(1, min(int(params.get("takes") or 1), 3))
        report_stage(f"loading {engine} voice model", pct=5)
        for i in range(takes):
            path = out / f"take_{i + 1}.wav"
            report_stage(f"generating voice take {i + 1} of {takes}" if takes > 1 else "generating voice",
                         pct=10 + int(80 * i / takes))
            _write_wav(tts.generate(params["text"], voice_wav), tts.sample_rate, path)
            report_stage(f"saving take {i + 1} of {takes}" if takes > 1 else "saving", pct=10 + int(80 * (i + 1) / takes))
            asset = Asset(project_id=job.project_id, job_id=job.id, type="audio", subtype="dialogue",
                          storage_path=str(path), mime_type="audio/wav", file_size_bytes=os.path.getsize(path),
                          duration_ms=int(media.audio_duration(str(path)) * 1000))
            session.add(asset)
            session.flush()
            ids.append(asset.id)
        sample_rate = tts.sample_rate  # read before unload releases the model
        tts.unload()
        clip.output_asset_id = ids[0]
        clip.render_state = "done"
        clip.params = {**(clip.params or {}), "script": params["text"], "takes": ids,
                       "voice_asset_id": params.get("voice_asset_id"), "tts_engine": engine,
                       **({"voice": params.get("voice")} if params.get("voice") else {})}
        if params.get("fit_clip"):
            # Trailer VO lines: the clip ends where the generated line ends (no cut-off, no dead air).
            first = session.get(Asset, ids[0])
            if first is not None and first.duration_ms:
                clip.end_ms = clip.start_ms + int(first.duration_ms)
        stage = getattr(tts, "stage", None)
        return {"tool_id": f"tts.{engine}", "assets": ids, **({"stage": stage} if stage else {}), "voice_cloned": bool(voice), "sample_rate": sample_rate,
                **({"voice": params.get("voice")} if engine == "kokoro" else {})}
    return _run(session, job_id, body, publish)


# --- masks (N7) ---------------------------------------------------------------------------------------------------
def _np(x):
    import numpy as np

    return x.detach().float().cpu().numpy() if hasattr(x, "detach") else np.asarray(x)


def execute_segmentation(session: Session, job_id: str, params: dict, publish=None,
                         engine_factory: EngineFactory | None = None) -> dict:
    from backend.audio_registry import SEGMENTER_KEY
    from backend.models.asset import Asset

    factory = engine_factory or default_factory

    def body(job):
        import numpy as np
        from PIL import Image

        src = _asset_path(session, job.project_id, params["asset_id"])
        from backend.services.job_progress import report_stage

        report_stage("loading segmentation model", pct=5)
        masker = factory("segmenter", _tool(session, SEGMENTER_KEY))
        report_stage("segmenting", pct=20)
        masks, scores = masker.mask(src, params.get("text"), params.get("points"), params.get("box"))
        masker.unload()
        masks, scores = _np(masks), _np(scores)
        if masks.size == 0:
            raise RoutingError("mask_empty", "SAM 3.1 found nothing matching the prompt.")
        flat = masks.reshape(-1, *masks.shape[-2:])
        if params.get("all_matches"):  # every instance the prompt matched, as one mask
            best = flat.max(axis=0)
        else:
            best = flat[int(np.argmax(scores.reshape(-1)))] if scores.size else flat[0]
        path = _out_dir(job.project_id, job.id, "images") / "mask.png"
        Image.fromarray((np.asarray(best) > 0.5).astype("uint8") * 255).save(path)
        h, w = np.asarray(best).shape
        asset = Asset(project_id=job.project_id, job_id=job.id, type="image", subtype="controlnet_frame",
                      storage_path=str(path), mime_type="image/png", width=w, height=h,
                      file_size_bytes=os.path.getsize(path))
        session.add(asset)
        session.flush()
        return {"tool_id": "segmenter.sam3_1", "assets": [asset.id], "mask_of": params["asset_id"],
                "score": float(scores.max()) if scores.size else None, "instances": int(flat.shape[0]),
                "all_matches": bool(params.get("all_matches")), "coverage": round(float((np.asarray(best) > 0.5).mean()), 4),
                "load_note": getattr(masker, "load_note", None)}
    return _run(session, job_id, body, publish)


# --- Celery wrappers ----------------------------------------------------------------------------------------------
def _with_mutex(job_id: str, fn: Callable[[Session], dict]) -> dict:
    import redis

    from backend.gpu_mutex import GpuMutexTimeout, gpu_mutex
    from backend.tasks.generation_tasks import _update_job_status
    from backend.tasks.h3_tasks import _session

    s = get_settings()
    try:
        with gpu_mutex(redis.Redis.from_url(s.REDIS_URL), holder=f"audio-{job_id}", ttl_s=s.GPU_MUTEX_TTL_S,
                       heartbeat_s=s.GPU_MUTEX_HEARTBEAT_S, wait_s=s.GPU_MUTEX_WAIT_S):
            with _session() as session:
                return fn(session)
    except GpuMutexTimeout as exc:
        _update_job_status(job_id, "failed", error_code=exc.error_code, error_msg=str(exc)[:1000])
    return {"status": "failed"}


def _publish(job_id, pct, step, total):
    from backend.tasks.generation_tasks import _publish_progress

    _publish_progress(job_id, pct, step, total)


@celery_app.task(name="audio.transcribe", queue="gpu_audio")
def transcribe(job_id: str, params: dict) -> dict:
    return _with_mutex(job_id, lambda s: execute_transcription(s, job_id, params, publish=_publish))


@celery_app.task(name="audio.narrate", queue="gpu_audio")
def narrate(job_id: str, params: dict) -> dict:
    return _with_mutex(job_id, lambda s: execute_narration(s, job_id, params, publish=_publish))


@celery_app.task(name="audio.segment", queue="gpu_audio")
def segment(job_id: str, params: dict) -> dict:
    return _with_mutex(job_id, lambda s: execute_segmentation(s, job_id, params, publish=_publish))
