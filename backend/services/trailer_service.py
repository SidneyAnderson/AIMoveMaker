"""Trailer features on the API side: audio tracks and mix, text overlays, VO generation, script import.

Kept apart from the storyboard / timeline services so it composes with them: shots and keyframes made by the
importer are ordinary VideoClip and Keyframe rows, and the render task picks up audio, mix and overlays itself.
"""
from __future__ import annotations

import math
import os
import uuid

from fastapi import status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api_errors import raise_api_error
from backend.config import get_settings
from backend.models.asset import Asset
from backend.models.audio_clip import AudioClip
from backend.models.character import Character, CharacterLoRA
from backend.models.keyframe import Keyframe
from backend.models.storyboard import Storyboard
from backend.models.text_overlay import ProjectMix, TextOverlay
from backend.models.timeline import Timeline
from backend.models.track import Track
from backend.models.user import User
from backend.models.video_clip import VideoClip
from backend.overlays import POSITIONS, validate_overlay

AUDIO_KINDS = {"vo": ("tts", "VO"), "music": ("music", "Music"), "sfx": ("sfx", "SFX")}
AUDIO_EXTS = {".wav", ".mp3", ".flac", ".ogg", ".m4a", ".aac", ".opus", ".aiff", ".aif"}
MAX_AUDIO_BYTES = 500 * 1024 * 1024
TTS_ENGINES = ("voxcpm2", "kokoro")


def db_to_gain(db: float) -> float:
    return float(10 ** (float(db) / 20))


def gain_to_db(g: float) -> float:
    return round(20 * math.log10(g), 2) if g and g > 0 else -96.0


async def _project(db: AsyncSession, user: User, project_id: str):
    from backend.services.media_tools_service import _project as check

    return await check(db, user, project_id)


async def _timeline(db: AsyncSession, project_id: str) -> Timeline:
    tl = (await db.execute(select(Timeline).where(Timeline.project_id == project_id))).scalars().first()
    if tl is None:
        raise_api_error(status.HTTP_404_NOT_FOUND, "not_found", "The project has no timeline.")
    return tl


async def ensure_track(db: AsyncSession, tl: Timeline, kind: str, name: str) -> Track:
    rows = (await db.execute(select(Track).where(Track.timeline_id == tl.id, Track.type == kind)
                             .order_by(Track.order))).scalars().all()
    for t in rows:
        if t.name == name or (kind == "video" and rows):
            return t
    count = (await db.execute(select(func.count()).select_from(Track).where(Track.timeline_id == tl.id))).scalar()
    track = Track(timeline_id=tl.id, type=kind, name=name, order=int(count or 0))
    db.add(track)
    await db.flush()
    return track


def _extend(tl: Timeline, end_ms: int) -> None:
    if end_ms > (tl.duration_ms or 0):
        tl.duration_ms = int(end_ms)


async def _next_order(db: AsyncSession, model, track_id: str) -> int:
    v = (await db.execute(select(func.max(model.order)).where(model.track_id == track_id))).scalar()
    return (v if v is not None else -1) + 1


def audio_kind_of(clip: AudioClip) -> str:
    from backend.tasks.finishing_tasks import audio_kind

    return audio_kind(clip)


async def audio_clip_payload(db: AsyncSession, clip: AudioClip) -> dict:
    track = await db.get(Track, clip.track_id)
    asset = await db.get(Asset, clip.output_asset_id) if clip.output_asset_id else None
    p = clip.params or {}
    return {"id": clip.id, "track_id": clip.track_id, "track_name": track.name if track else None,
            "kind": audio_kind_of(clip), "subtype": clip.subtype, "start_ms": clip.start_ms, "end_ms": clip.end_ms,
            "gain_db": gain_to_db(clip.volume), "volume": clip.volume, "fade_in_ms": clip.fade_in_ms,
            "fade_out_ms": clip.fade_out_ms, "trim_in_ms": int(p.get("trim_in_ms") or 0),
            "render_state": clip.render_state, "asset_id": clip.output_asset_id,
            "source_duration_ms": asset.duration_ms if asset else None,
            "filename": p.get("original_filename"), "script": p.get("script"), "line_id": p.get("line_id"),
            "muted": bool(track.muted) if track else False}


async def _audio_clip_in_project(db: AsyncSession, project_id: str, clip_id: str) -> AudioClip:
    clip = await db.get(AudioClip, clip_id)
    track = await db.get(Track, clip.track_id) if clip else None
    tl = await db.get(Timeline, track.timeline_id) if track else None
    if clip is None or tl is None or tl.project_id != project_id:
        raise_api_error(status.HTTP_404_NOT_FOUND, "not_found", "Audio clip not found in this project.")
    return clip


# ------------------------------------------------------------------------------------------------- audio tracks
async def upload_audio(db: AsyncSession, user: User, project_id: str, *, filename: str, content: bytes,
                       content_type: str | None, kind: str, start_ms: int = 0, gain_db: float = 0.0,
                       fade_in_ms: int = 0, fade_out_ms: int = 0, end_ms: int | None = None, trim_in_ms: int = 0,
                       clip_id: str | None = None) -> dict:
    """Trailer feature 1: store an uploaded VO / music / SFX file and put it on the timeline (or attach it to an
    existing unrendered clip, e.g. a VO line the script importer laid out)."""
    from backend.engines import media

    await _project(db, user, project_id)
    if kind not in AUDIO_KINDS:
        raise_api_error(422, "validation_error", f"kind must be one of {list(AUDIO_KINDS)}.")
    ext = os.path.splitext(filename or "")[1].lower()
    if ext not in AUDIO_EXTS and not (content_type or "").startswith("audio/"):
        raise_api_error(422, "validation_error", f"Upload an audio file ({', '.join(sorted(AUDIO_EXTS))}).")
    if not content:
        raise_api_error(422, "validation_error", "The file is empty.")
    if len(content) > MAX_AUDIO_BYTES:
        raise_api_error(413, "validation_error", "Audio uploads are limited to 500 MB.")
    if start_ms < 0 or fade_in_ms < 0 or fade_out_ms < 0 or trim_in_ms < 0:
        raise_api_error(422, "validation_error", "Times must be 0 or more.")
    if not -60.0 <= gain_db <= 24.0:
        raise_api_error(422, "validation_error", "gain_db must be between -60 and +24.")
    asset_id = str(uuid.uuid4())
    folder = os.path.join(get_settings().STORAGE_BASE_PATH, "assets", project_id, "audio")
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, f"{asset_id}{ext or '.bin'}")
    with open(path, "wb") as f:
        f.write(content)
    try:
        dur_ms = int(media.audio_duration(path) * 1000)
    except Exception:  # noqa: BLE001
        dur_ms = 0
    if dur_ms <= 0:
        os.remove(path)
        raise_api_error(422, "validation_error", "Could not read that file as audio.")
    subtype, track_name = AUDIO_KINDS[kind]
    asset = Asset(id=asset_id, project_id=project_id, type="audio", subtype=subtype, storage_path=path,
                  mime_type=content_type or "audio/wav", duration_ms=dur_ms, file_size_bytes=len(content))
    db.add(asset)
    await db.flush()
    tl = await _timeline(db, project_id)
    usable = max(1, dur_ms - trim_in_ms)
    if clip_id:
        clip = await _audio_clip_in_project(db, project_id, clip_id)
        clip.output_asset_id, clip.render_state = asset.id, "done"
        start_ms = clip.start_ms
        clip.end_ms = int(end_ms) if end_ms else start_ms + usable
        clip.params = {**(clip.params or {}), "kind": kind, "original_filename": filename, "trim_in_ms": trim_in_ms}
        if gain_db:
            clip.volume = db_to_gain(gain_db)
        clip.fade_in_ms, clip.fade_out_ms = fade_in_ms or clip.fade_in_ms, fade_out_ms or clip.fade_out_ms
    else:
        track = await ensure_track(db, tl, "audio", track_name)
        clip = AudioClip(track_id=track.id, start_ms=start_ms, end_ms=int(end_ms) if end_ms else start_ms + usable,
                         order=await _next_order(db, AudioClip, track.id), output_asset_id=asset.id,
                         render_state="done", subtype=subtype, volume=db_to_gain(gain_db), fade_in_ms=fade_in_ms,
                         fade_out_ms=fade_out_ms, params={"kind": kind, "original_filename": filename,
                                                          "trim_in_ms": trim_in_ms})
        db.add(clip)
    if clip.end_ms <= clip.start_ms:
        raise_api_error(422, "validation_error", "end_ms must be after start_ms.")
    _extend(tl, clip.end_ms)
    await db.flush()
    return await audio_clip_payload(db, clip)


async def update_audio(db: AsyncSession, user: User, project_id: str, clip_id: str, data: dict) -> dict:
    await _project(db, user, project_id)
    clip = await _audio_clip_in_project(db, project_id, clip_id)
    if "gain_db" in data and data["gain_db"] is not None:
        if not -60.0 <= float(data["gain_db"]) <= 24.0:
            raise_api_error(422, "validation_error", "gain_db must be between -60 and +24.")
        clip.volume = db_to_gain(data["gain_db"])
    for k in ("start_ms", "end_ms", "fade_in_ms", "fade_out_ms"):
        if data.get(k) is not None:
            if int(data[k]) < 0:
                raise_api_error(422, "validation_error", f"{k} must be 0 or more.")
            setattr(clip, k, int(data[k]))
    params = dict(clip.params or {})
    if data.get("trim_in_ms") is not None:
        params["trim_in_ms"] = max(0, int(data["trim_in_ms"]))
    if data.get("kind") is not None:
        if data["kind"] not in AUDIO_KINDS:
            raise_api_error(422, "validation_error", f"kind must be one of {list(AUDIO_KINDS)}.")
        params["kind"] = data["kind"]
    clip.params = params
    if clip.end_ms <= clip.start_ms:
        raise_api_error(422, "validation_error", "end_ms must be after start_ms.")
    if clip.fade_in_ms + clip.fade_out_ms > clip.end_ms - clip.start_ms:
        raise_api_error(422, "validation_error", "The fades are longer than the clip.")
    _extend(await _timeline(db, project_id), clip.end_ms)
    await db.flush()
    return await audio_clip_payload(db, clip)


async def delete_audio(db: AsyncSession, user: User, project_id: str, clip_id: str) -> None:
    await _project(db, user, project_id)
    clip = await _audio_clip_in_project(db, project_id, clip_id)
    await db.delete(clip)
    await db.flush()


async def get_mix(db: AsyncSession, project_id: str) -> ProjectMix:
    mix = await db.get(ProjectMix, project_id)
    if mix is None:
        mix = ProjectMix(project_id=project_id, clip_audio_gain_db=0.0, clip_audio_muted=0, music_duck_db=0.0)
        db.add(mix)
        await db.flush()
    return mix


def mix_payload(mix: ProjectMix) -> dict:
    return {"clip_audio_gain_db": mix.clip_audio_gain_db, "clip_audio_muted": bool(mix.clip_audio_muted),
            "music_duck_db": mix.music_duck_db}


async def audio_overview(db: AsyncSession, user: User, project_id: str) -> dict:
    await _project(db, user, project_id)
    tl = await _timeline(db, project_id)
    tracks = (await db.execute(select(Track).where(Track.timeline_id == tl.id, Track.type == "audio")
                               .order_by(Track.order))).scalars().all()
    out = []
    for t in tracks:
        clips = (await db.execute(select(AudioClip).where(AudioClip.track_id == t.id)
                                  .order_by(AudioClip.start_ms))).scalars().all()
        out.append({"id": t.id, "name": t.name, "muted": t.muted,
                    "clips": [await audio_clip_payload(db, c) for c in clips]})
    return {"tracks": out, "mix": mix_payload(await get_mix(db, project_id)), "duration_ms": tl.duration_ms}


async def update_mix(db: AsyncSession, user: User, project_id: str, data: dict) -> dict:
    await _project(db, user, project_id)
    mix = await get_mix(db, project_id)
    if data.get("clip_audio_gain_db") is not None:
        if not -60.0 <= float(data["clip_audio_gain_db"]) <= 12.0:
            raise_api_error(422, "validation_error", "clip_audio_gain_db must be between -60 and +12.")
        mix.clip_audio_gain_db = float(data["clip_audio_gain_db"])
    if data.get("clip_audio_muted") is not None:
        mix.clip_audio_muted = int(bool(data["clip_audio_muted"]))
    if data.get("music_duck_db") is not None:
        if not 0.0 <= float(data["music_duck_db"]) <= 30.0:
            raise_api_error(422, "validation_error", "music_duck_db must be between 0 and 30.")
        mix.music_duck_db = float(data["music_duck_db"])
    await db.flush()
    return mix_payload(mix)


# ------------------------------------------------------------------------------------------------ text overlays
def overlay_payload(o: TextOverlay) -> dict:
    return {"id": o.id, "text": o.text, "start_ms": o.start_ms, "duration_ms": o.duration_ms,
            "position": o.position, "x": o.x, "y": o.y, "style": o.style or {}, "fade_in_ms": o.fade_in_ms,
            "fade_out_ms": o.fade_out_ms, "kind": o.kind, "source": o.source, "enabled": bool(o.enabled)}


async def list_overlays(db: AsyncSession, user: User, project_id: str) -> list[dict]:
    await _project(db, user, project_id)
    rows = (await db.execute(select(TextOverlay).where(TextOverlay.project_id == project_id)
                             .order_by(TextOverlay.start_ms))).scalars().all()
    return [overlay_payload(o) for o in rows]


def _check_overlay(data: dict) -> None:
    problems = validate_overlay(data)
    if problems:
        raise_api_error(422, "validation_error", " ".join(problems), {"problems": problems,
                                                                      "positions": list(POSITIONS)})


async def create_overlay(db: AsyncSession, user: User, project_id: str, data: dict, source: str = "manual") -> dict:
    await _project(db, user, project_id)
    _check_overlay(data)
    o = TextOverlay(project_id=project_id, text=data["text"].strip(), start_ms=int(data["start_ms"]),
                    duration_ms=int(data["duration_ms"]), position=data.get("position") or "lower_third",
                    x=data.get("x"), y=data.get("y"), style=data.get("style") or {},
                    fade_in_ms=int(data.get("fade_in_ms", 250)), fade_out_ms=int(data.get("fade_out_ms", 250)),
                    kind=data.get("kind") or "callout", source=source, enabled=int(data.get("enabled", True)))
    db.add(o)
    await db.flush()
    return overlay_payload(o)


async def _overlay(db: AsyncSession, project_id: str, overlay_id: str) -> TextOverlay:
    o = await db.get(TextOverlay, overlay_id)
    if o is None or o.project_id != project_id:
        raise_api_error(status.HTTP_404_NOT_FOUND, "not_found", "Text overlay not found in this project.")
    return o


async def update_overlay(db: AsyncSession, user: User, project_id: str, overlay_id: str, data: dict) -> dict:
    await _project(db, user, project_id)
    o = await _overlay(db, project_id, overlay_id)
    merged = {**overlay_payload(o), **{k: v for k, v in data.items() if v is not None}}
    _check_overlay(merged)
    for k in ("text", "start_ms", "duration_ms", "position", "x", "y", "style", "fade_in_ms", "fade_out_ms", "kind"):
        if k in data and data[k] is not None:
            setattr(o, k, data[k])
    if data.get("enabled") is not None:
        o.enabled = int(bool(data["enabled"]))
    await db.flush()
    return overlay_payload(o)


async def delete_overlay(db: AsyncSession, user: User, project_id: str, overlay_id: str) -> None:
    await _project(db, user, project_id)
    await db.delete(await _overlay(db, project_id, overlay_id))
    await db.flush()


async def overlay_preview_png(db: AsyncSession, user: User, project_id: str, overlay_id: str) -> bytes:
    """One overlay drawn on a transparent frame at the timeline size, so the UI can show it before a render."""
    import tempfile

    from backend.overlays import Overlay, render_overlay_png

    await _project(db, user, project_id)
    o = await _overlay(db, project_id, overlay_id)
    tl = await _timeline(db, project_id)
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "o.png")
        render_overlay_png(Overlay(text=o.text, start_ms=o.start_ms, duration_ms=o.duration_ms, position=o.position,
                                   x=o.x, y=o.y, style=o.style or {}), (tl.resolution_w, tl.resolution_h), path)
        with open(path, "rb") as f:
            return f.read()


# ------------------------------------------------------------------------------------------------ VO generation
async def unrendered_vo_lines(db: AsyncSession, project_id: str) -> list[dict]:
    """VO clips that carry a script (e.g. from the script importer) but no audio yet, in time order."""
    tl = await _timeline(db, project_id)
    rows = (await db.execute(select(AudioClip).join(Track, Track.id == AudioClip.track_id)
                             .where(Track.timeline_id == tl.id, Track.type == "audio")
                             .order_by(AudioClip.start_ms))).scalars().all()
    return [{"text": c.params["script"], "clip_id": c.id, "line_id": c.params.get("line_id")}
            for c in rows if audio_kind_of(c) == "vo" and not c.output_asset_id
            and c.render_state in ("unrendered", "error") and (c.params or {}).get("script")]


async def generate_vo(db: AsyncSession, user: User, project_id: str, *, lines: list[dict], engine: str,
                      voice: str | None, speed: float, voice_asset_id: str | None) -> dict:
    """Trailer feature 5: one narration job per VO line (gpu_audio worker, local TTS only). A line with a clip_id
    re-voices that clip; a line without one gets a new clip on the VO track at start_ms."""
    from backend.audio_registry import KOKORO_KEY, TTS_KEY
    from backend.services.media_tools_service import _asset, _queue, _require_tools

    await _project(db, user, project_id)
    if engine not in TTS_ENGINES:
        raise_api_error(422, "validation_error", f"engine must be one of {list(TTS_ENGINES)}.")
    if not lines:
        raise_api_error(422, "validation_error", "Give at least one line.")
    if engine == "kokoro" and voice_asset_id:
        raise_api_error(422, "validation_error", "Kokoro has preset voices only; voice cloning needs voxcpm2.")
    if voice_asset_id:
        await _asset(db, project_id, voice_asset_id, ("audio", "video"))
    await _require_tools(db, [KOKORO_KEY if engine == "kokoro" else TTS_KEY])
    tl = await _timeline(db, project_id)
    track = await ensure_track(db, tl, "audio", "VO")
    jobs, clips = [], []
    for ln in lines:
        text = str(ln.get("text") or "").strip()
        if not text:
            raise_api_error(422, "validation_error", "Every line needs text.")
        if ln.get("clip_id"):
            clip = await _audio_clip_in_project(db, project_id, ln["clip_id"])
        else:
            start = max(0, int(ln.get("start_ms") or 0))
            words = len(text.split())
            clip = AudioClip(track_id=track.id, start_ms=start, end_ms=start + int(words / 2.2 * 1000) + 400,
                             order=await _next_order(db, AudioClip, track.id), subtype="tts",
                             params={"kind": "vo", "script": text, "line_id": ln.get("line_id")})
            db.add(clip)
            await db.flush()
        clip.render_state = "rendering"
        clip.params = {**(clip.params or {}), "kind": "vo", "script": text}
        params = {"audio_clip_id": clip.id, "text": text, "voice_asset_id": voice_asset_id, "takes": 1,
                  "engine": engine, "voice": voice or ln.get("voice"), "speed": float(ln.get("speed") or speed),
                  "fit_clip": True}
        job = await _queue(db, user, project_id, "dialogue_generation", ("audioclip", clip.id), "audio.narrate",
                           params)
        jobs.append(job)
        clips.append(clip)
    return {"jobs": jobs, "clips": [await audio_clip_payload(db, c) for c in clips]}


# ------------------------------------------------------------------------------------------------ script import
async def project_roster(db: AsyncSession, project_id: str, user: User) -> list[dict]:
    rows = (await db.execute(select(Character).where(
        (Character.project_id == project_id) | ((Character.project_id.is_(None)) & (Character.owner_id == user.id)))
    )).scalars().all()
    roster = []
    for c in rows:
        triggers = (await db.execute(select(CharacterLoRA.trigger).where(CharacterLoRA.character_id == c.id)))\
            .scalars().all()
        aliases = [t for t in triggers if t] + [c.name.split()[-1]] if " " in c.name else [t for t in triggers if t]
        roster.append({"id": c.id, "name": c.name, "aliases": aliases, "portrait_asset_id": c.portrait_asset_id})
    return roster


def _annotate(plan: dict, roster: list[dict]) -> dict:
    from backend.pipelines.adapters.h3 import MAX_MULTI_PICTURES, large_group_note

    by_name = {c["name"]: c for c in roster}
    for b in plan["beats"]:
        for s in b["shots"]:
            s["character_ids"] = [by_name[n]["id"] for n in s["characters"] if n in by_name and by_name[n].get("id")]
            n = len(s["characters"])
            s["route_note"] = large_group_note(n, has_still=False)
            s["route"] = "fl2va (large group)" if s["route_note"] else ("ref2va" if n >= 2 else "fl2va")
    plan["picture_limit"] = MAX_MULTI_PICTURES
    return plan


async def preview_import(db: AsyncSession, user: User, project_id: str, sources: list[dict], options: dict) -> dict:
    from backend.script_import import ParseOptions, Source, parse_sources

    await _project(db, user, project_id)
    if not sources:
        raise_api_error(422, "validation_error", "Give at least one source.")
    srcs = []
    for s in sources:
        text = str(s.get("text") or "")
        if not text.strip():
            raise_api_error(422, "validation_error", f"Source {s.get('name') or '?'} is empty.")
        if len(text) > 2_000_000:
            raise_api_error(413, "validation_error", "A source is limited to 2 MB of text.")
        srcs.append(Source(name=s.get("name") or f"source {len(srcs) + 1}", text=text, as_beat=s.get("as_beat"),
                           beat_offset=int(s.get("beat_offset") or 0), title=s.get("title")))
    roster = await project_roster(db, project_id, user)
    extra = [{"name": n, "aliases": []} for n in options.get("extra_characters") or []]
    opts = ParseOptions(split_long_shots=bool(options.get("split_long_shots", True)),
                        max_shot_ms=int(options.get("max_shot_ms") or 14375),
                        default_beat_ms=int(options.get("default_beat_ms") or 10000),
                        fps=int(options.get("fps") or 24), roster=roster + extra)
    plan = parse_sources(srcs, opts)
    if not plan["beats"]:
        raise_api_error(422, "script_unparsed", "No beats were found. Use 'Beat N' headings, or set as_beat on a "
                        "source to use the whole file as one beat.", {"sources": plan["sources"]})
    tl = await _timeline(db, project_id)
    existing_end = await _video_end(db, tl)
    plan["append_at_ms"] = existing_end
    return _annotate(plan, roster)


async def _video_end(db: AsyncSession, tl: Timeline) -> int:
    v = (await db.execute(select(func.max(VideoClip.end_ms)).join(Track, Track.id == VideoClip.track_id)
                          .where(Track.timeline_id == tl.id))).scalar()
    return int(v or 0)


async def apply_import(db: AsyncSession, user: User, project_id: str, plan: dict, *, create_shots: bool = True,
                       create_vo: bool = True, create_callouts: bool = True, offset_ms: int | None = None) -> dict:
    """Create what the confirmed preview lists. The plan is the preview, possibly edited in the UI."""
    project = await _project(db, user, project_id)
    tl = await _timeline(db, project_id)
    base = await _video_end(db, tl) if offset_ms is None else int(offset_ms)
    roster_ids = {c["id"] for c in await project_roster(db, project_id, user)}
    created = {"keyframes": [], "shots": [], "vo_clips": [], "overlays": []}
    if create_shots:
        sb = (await db.execute(select(Storyboard).where(Storyboard.project_id == project_id))).scalars().first()
        if sb is None:
            raise_api_error(status.HTTP_404_NOT_FOUND, "not_found", "The project has no storyboard.")
        video = await ensure_track(db, tl, "video", "Video")
        kf_index = (await db.execute(select(func.max(Keyframe.index)).where(Keyframe.storyboard_id == sb.id)))\
            .scalar()
        kf_index = (kf_index if kf_index is not None else -1) + 1
        order = await _next_order(db, VideoClip, video.id)
        fps = int(getattr(project, "fps", None) or 24)
        for b in plan.get("beats") or []:
            for s in b.get("shots") or []:
                start, dur = base + int(s["start_ms"]), int(s["duration_ms"])
                if dur <= 0:
                    raise_api_error(422, "validation_error", "Every shot needs a duration.")
                char_ids = [c for c in (s.get("character_ids") or []) if c in roster_ids]
                meta = {"beat": b.get("number"), "beat_title": b.get("title"), "shot": s.get("label"),
                        "part": s.get("part", 1), "parts": s.get("parts", 1), "source": s.get("source"),
                        "characters_named": s.get("characters") or []}
                kf = Keyframe(storyboard_id=sb.id, index=kf_index, created_by=user.id,
                              positive_prompt=s.get("still_prompt") or s.get("prompt") or b.get("title") or "",
                              character_ids=char_ids or None, params={"script_import": meta,
                                                                      "title": s.get("title")},
                              lora_stack=[], candidate_asset_ids=[])
                db.add(kf)
                await db.flush()
                kf_index += 1
                from backend.script_import.parser import _frames

                frames = int(s.get("frames") or _frames(dur, fps))
                params = {"script_import": meta, "keyframe_id": kf.id, "title": s.get("title")}
                if s.get("route_note"):
                    params["route_note"] = s["route_note"]
                clip = VideoClip(track_id=video.id, start_ms=start, end_ms=start + dur, order=order,
                                 core_operation="generate_shot", mode="fl2va",
                                 positive_prompt=s.get("prompt") or s.get("still_prompt") or "", frames=frames,
                                 fps=fps, character_ids=char_ids or None, params=params, lora_stack=[],
                                 reference_asset_ids=[])
                db.add(clip)
                order += 1
                _extend(tl, start + dur)
                await db.flush()
                created["keyframes"].append(kf.id)
                created["shots"].append(clip.id)
    if create_vo:
        track = None
        for v in plan.get("vo_lines") or []:
            track = track or await ensure_track(db, tl, "audio", "VO")
            start = base + int(v["start_ms"])
            est = int(v.get("est_duration_ms") or 2000)
            clip = AudioClip(track_id=track.id, start_ms=start, end_ms=start + est,
                             order=await _next_order(db, AudioClip, track.id), subtype="tts",
                             params={"kind": "vo", "script": v["text"], "line_id": v.get("id"),
                                     "beat": v.get("beat"), "source": v.get("source")})
            db.add(clip)
            _extend(tl, start + est)
            await db.flush()
            created["vo_clips"].append(clip.id)
    if create_callouts:
        for c in plan.get("callouts") or []:
            data = {"text": c["text"], "start_ms": base + int(c["start_ms"]), "duration_ms": int(c["duration_ms"]),
                    "position": c.get("position") or "lower_third", "style": c.get("style") or {},
                    "kind": c.get("kind") or "callout"}
            _check_overlay(data)
            o = TextOverlay(project_id=project_id, text=data["text"], start_ms=data["start_ms"],
                            duration_ms=data["duration_ms"], position=data["position"], style=data["style"],
                            kind=data["kind"], source="script_import", fade_in_ms=250, fade_out_ms=250, enabled=1)
            db.add(o)
            await db.flush()
            created["overlays"].append(o.id)
    return {"created": created, "offset_ms": base, "timeline_duration_ms": tl.duration_ms}
