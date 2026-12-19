"""Trailer features: audio tracks and mix, text overlays, VO generation, script import, large-group notes."""
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, File, Form, UploadFile, status
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from backend.database import get_db
from backend.dependencies import get_current_active_user
from backend.models.user import User
from backend.services import trailer_service as svc

router = APIRouter(prefix="/projects/{project_id}/trailer", tags=["Trailer: audio, callouts, script import"])
UserDep = Annotated[User, Depends(get_current_active_user)]
DbDep = Annotated[AsyncSession, Depends(get_db)]


async def _jobs(db, user, jobs) -> list[dict]:
    from backend.routers.jobs import _job_payload

    return [await _job_payload(db, user, j) for j in jobs]


# ------------------------------------------------------------------------------------------------- audio
class AudioPatch(BaseModel):
    start_ms: int | None = Field(default=None, ge=0)
    end_ms: int | None = Field(default=None, ge=0)
    gain_db: float | None = None
    fade_in_ms: int | None = Field(default=None, ge=0)
    fade_out_ms: int | None = Field(default=None, ge=0)
    trim_in_ms: int | None = Field(default=None, ge=0)
    kind: Literal["vo", "music", "sfx"] | None = None


class MixPatch(BaseModel):
    clip_audio_gain_db: float | None = None
    clip_audio_muted: bool | None = None
    music_duck_db: float | None = None


@router.get("/audio")
async def audio_overview(project_id: str, user: UserDep, db: DbDep):
    return JSONResponse(jsonable_encoder(await svc.audio_overview(db, user, project_id)))


@router.post("/audio/upload", status_code=status.HTTP_201_CREATED)
async def audio_upload(project_id: str, user: UserDep, db: DbDep, file: UploadFile = File(...),
                       kind: Literal["vo", "music", "sfx"] = Form("music"), start_ms: int = Form(0),
                       gain_db: float = Form(0.0), fade_in_ms: int = Form(0), fade_out_ms: int = Form(0),
                       end_ms: int | None = Form(None), trim_in_ms: int = Form(0), clip_id: str | None = Form(None)):
    """Upload a VO, music or SFX file onto the timeline (or onto an existing VO line with clip_id)."""
    content = await file.read()
    clip = await svc.upload_audio(db, user, project_id, filename=file.filename or "audio", content=content,
                                  content_type=file.content_type, kind=kind, start_ms=start_ms, gain_db=gain_db,
                                  fade_in_ms=fade_in_ms, fade_out_ms=fade_out_ms, end_ms=end_ms,
                                  trim_in_ms=trim_in_ms, clip_id=clip_id or None)
    return JSONResponse(jsonable_encoder(clip), status_code=status.HTTP_201_CREATED)


@router.patch("/audio/{clip_id}")
async def audio_patch(project_id: str, clip_id: str, body: AudioPatch, user: UserDep, db: DbDep):
    return JSONResponse(jsonable_encoder(await svc.update_audio(db, user, project_id, clip_id,
                                                                body.model_dump(exclude_unset=True))))


@router.delete("/audio/{clip_id}", status_code=status.HTTP_204_NO_CONTENT)
async def audio_delete(project_id: str, clip_id: str, user: UserDep, db: DbDep):
    await svc.delete_audio(db, user, project_id, clip_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/mix")
async def mix_get(project_id: str, user: UserDep, db: DbDep):
    await svc._project(db, user, project_id)
    return svc.mix_payload(await svc.get_mix(db, project_id))


@router.patch("/mix")
async def mix_patch(project_id: str, body: MixPatch, user: UserDep, db: DbDep):
    return await svc.update_mix(db, user, project_id, body.model_dump(exclude_unset=True))


# ------------------------------------------------------------------------------------------------- overlays
class OverlayBody(BaseModel):
    text: str = Field(default="", max_length=500)  # empty only with a style.backdrop (validate_overlay)
    start_ms: int = Field(ge=0)
    duration_ms: int = Field(gt=0)
    position: str = "lower_third"
    x: float | None = None
    y: float | None = None
    style: dict = Field(default_factory=dict)
    fade_in_ms: int = Field(default=250, ge=0)
    fade_out_ms: int = Field(default=250, ge=0)
    kind: Literal["callout", "title", "caption"] = "callout"
    enabled: bool = True


class OverlayPatch(BaseModel):
    text: str | None = Field(default=None, max_length=500)
    start_ms: int | None = Field(default=None, ge=0)
    duration_ms: int | None = Field(default=None, gt=0)
    position: str | None = None
    x: float | None = None
    y: float | None = None
    style: dict | None = None
    fade_in_ms: int | None = Field(default=None, ge=0)
    fade_out_ms: int | None = Field(default=None, ge=0)
    kind: Literal["callout", "title", "caption"] | None = None
    enabled: bool | None = None


@router.get("/overlays")
async def overlays_list(project_id: str, user: UserDep, db: DbDep):
    return {"items": await svc.list_overlays(db, user, project_id)}


@router.post("/overlays", status_code=status.HTTP_201_CREATED)
async def overlays_create(project_id: str, body: OverlayBody, user: UserDep, db: DbDep):
    return JSONResponse(await svc.create_overlay(db, user, project_id, body.model_dump()),
                        status_code=status.HTTP_201_CREATED)


@router.patch("/overlays/{overlay_id}")
async def overlays_patch(project_id: str, overlay_id: str, body: OverlayPatch, user: UserDep, db: DbDep):
    return await svc.update_overlay(db, user, project_id, overlay_id, body.model_dump(exclude_unset=True))


@router.delete("/overlays/{overlay_id}", status_code=status.HTTP_204_NO_CONTENT)
async def overlays_delete(project_id: str, overlay_id: str, user: UserDep, db: DbDep):
    await svc.delete_overlay(db, user, project_id, overlay_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/overlays/{overlay_id}/preview.png")
async def overlays_preview(project_id: str, overlay_id: str, user: UserDep, db: DbDep):
    return Response(await svc.overlay_preview_png(db, user, project_id, overlay_id), media_type="image/png")


# ------------------------------------------------------------------------------------------------- VO generation
class VoLine(BaseModel):
    text: str = Field(min_length=1, max_length=2000)
    start_ms: int | None = Field(default=None, ge=0)
    clip_id: str | None = None
    line_id: str | None = None
    voice: str | None = None
    speed: float | None = Field(default=None, gt=0.3, lt=3.0)


class VoBody(BaseModel):
    lines: list[VoLine] = Field(default_factory=list, max_length=200)
    all_unrendered: bool = False   # voice every VO line on the timeline that has a script and no audio yet
    engine: Literal["voxcpm2", "kokoro"] = "kokoro"
    voice: str | None = None
    speed: float = Field(default=1.0, gt=0.3, lt=3.0)
    voice_asset_id: str | None = None


@router.get("/vo/engines")
async def vo_engines(project_id: str, user: UserDep, db: DbDep):
    """Which local TTS engines are registered and active, and Kokoro's installed voices."""
    from sqlalchemy import select

    from backend.audio_registry import KOKORO_KEY, TTS_KEY
    from backend.engines.kokoro_tts import list_voices
    from backend.models.model_registry import ModelRegistry

    await svc._project(db, user, project_id)
    out = []
    for engine, key in (("kokoro", KOKORO_KEY), ("voxcpm2", TTS_KEY)):
        row = (await db.execute(select(ModelRegistry).where(ModelRegistry.machine_key == key))).scalar_one_or_none()
        active = bool(row and row.is_active)
        out.append({"engine": engine, "machine_key": key, "active": active,
                    "voices": list_voices(row.storage_path) if active and engine == "kokoro" else [],
                    "voice_cloning": engine == "voxcpm2"})
    return {"engines": out}


@router.post("/vo/generate", status_code=status.HTTP_202_ACCEPTED)
async def vo_generate(project_id: str, body: VoBody, user: UserDep, db: DbDep):
    lines = [ln.model_dump() for ln in body.lines]
    if body.all_unrendered:
        lines += await svc.unrendered_vo_lines(db, project_id)
    res = await svc.generate_vo(db, user, project_id, lines=lines,
                                engine=body.engine, voice=body.voice, speed=body.speed,
                                voice_asset_id=body.voice_asset_id)
    return JSONResponse(jsonable_encoder({"jobs": await _jobs(db, user, res["jobs"]), "clips": res["clips"]}),
                        status_code=status.HTTP_202_ACCEPTED)


# ------------------------------------------------------------------------------------------------- script import
class ScriptSource(BaseModel):
    name: str | None = None
    text: str
    as_beat: int | None = Field(default=None, ge=0, le=999)
    beat_offset: int = 0
    title: str | None = None


class PreviewBody(BaseModel):
    sources: list[ScriptSource] = Field(min_length=1, max_length=20)
    split_long_shots: bool = True
    max_shot_ms: int = Field(default=14375, ge=1000, le=600000)
    default_beat_ms: int = Field(default=10000, ge=1000, le=600000)
    extra_characters: list[str] = Field(default_factory=list)


class ImportBody(BaseModel):
    plan: dict
    create_shots: bool = True
    create_vo: bool = True
    create_callouts: bool = True
    offset_ms: int | None = Field(default=None, ge=0)


@router.post("/script/preview")
async def script_preview(project_id: str, body: PreviewBody, user: UserDep, db: DbDep):
    """Parse one or more beat-sheet markdown files. Nothing is created; confirm with /script/import."""
    opts = body.model_dump(exclude={"sources"})
    return JSONResponse(jsonable_encoder(await svc.preview_import(
        db, user, project_id, [s.model_dump() for s in body.sources], opts)))


@router.post("/script/import", status_code=status.HTTP_201_CREATED)
async def script_import(project_id: str, body: ImportBody, user: UserDep, db: DbDep):
    res = await svc.apply_import(db, user, project_id, body.plan, create_shots=body.create_shots,
                                 create_vo=body.create_vo, create_callouts=body.create_callouts,
                                 offset_ms=body.offset_ms)
    return JSONResponse(jsonable_encoder(res), status_code=status.HTTP_201_CREATED)


# ------------------------------------------------------------------------------------------------- route notes
@router.get("/route-notes")
async def route_notes(project_id: str, user: UserDep, db: DbDep):
    """Shots whose cast is larger than Ref2VA takes: they render on FL2VA from a composed group still."""
    from sqlalchemy import select

    from backend.models.timeline import Timeline
    from backend.models.track import Track
    from backend.models.video_clip import VideoClip
    from backend.pipelines.adapters.h3 import large_group_note

    await svc._project(db, user, project_id)
    rows = (await db.execute(select(VideoClip).join(Track, Track.id == VideoClip.track_id)
                             .join(Timeline, Timeline.id == Track.timeline_id)
                             .where(Timeline.project_id == project_id).order_by(VideoClip.start_ms))).scalars().all()
    items = []
    for c in rows:
        named = len(c.character_ids or []) or len(((c.params or {}).get("script_import") or {})
                                                  .get("characters_named") or [])
        has_still = bool(c.first_frame_asset_id or (c.params or {}).get("approved_still_asset_id"))
        note = large_group_note(named, has_still=has_still)
        if note:
            items.append({"clip_id": c.id, "start_ms": c.start_ms, "characters": named, **note})
    return {"items": items}
