"""Captions, narration and masks (Phase 4 Note v1.0 N5 to N7)."""
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, status
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse, PlainTextResponse
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from backend.database import get_db
from backend.dependencies import get_current_active_user
from backend.engines.audio_tools import to_srt, to_vtt
from backend.models.user import User
from backend.services import media_tools_service as svc

router = APIRouter(prefix="/projects/{project_id}", tags=["Captions and media tools"])


def _cue(c) -> dict:
    return {"id": c.id, "track_id": c.track_id, "start_ms": c.start_ms, "end_ms": c.end_ms, "text": c.text,
            "words": c.words_json or [], "language": c.language, "source_asset_id": c.source_asset_id}


async def _job(db, user, job) -> dict:
    from backend.routers.jobs import _job_payload

    return await _job_payload(db, user, job)


class TranscribeBody(BaseModel):
    asset_id: str
    track_id: str | None = None
    offset_ms: int = Field(default=0, ge=0)
    language: str | None = None
    engine: Literal["whisper", "qwen3_asr"] = "whisper"
    align: bool = True


class CueUpdate(BaseModel):
    text: str | None = Field(default=None, min_length=1)
    start_ms: int | None = Field(default=None, ge=0)
    end_ms: int | None = Field(default=None, ge=0)


class NarrateBody(BaseModel):
    text: str = Field(min_length=1, max_length=4000)
    voice_asset_id: str | None = None
    takes: int = Field(default=1, ge=1, le=3)


class MaskBody(BaseModel):
    asset_id: str
    text: str | None = None
    points: list[list[float]] | None = None
    box: list[float] | None = Field(default=None, min_length=4, max_length=4)
    all_matches: bool = False   # True: one mask covering every instance the prompt matched; False: the best one


@router.post("/captions/transcribe", status_code=status.HTTP_202_ACCEPTED)
async def transcribe_endpoint(project_id: str, body: TranscribeBody,
                              current_user: Annotated[User, Depends(get_current_active_user)],
                              db: Annotated[AsyncSession, Depends(get_db)]):
    job, track = await svc.start_transcription(db, current_user, project_id, **body.model_dump())
    return JSONResponse({"job": await _job(db, current_user, job), "track_id": track.id},
                        status_code=status.HTTP_202_ACCEPTED)


@router.get("/captions/{track_id}/cues")
async def list_cues_endpoint(project_id: str, track_id: str,
                             current_user: Annotated[User, Depends(get_current_active_user)],
                             db: Annotated[AsyncSession, Depends(get_db)]):
    return JSONResponse(jsonable_encoder({"items": [_cue(c) for c in await svc.list_cues(db, project_id, track_id)]}))


@router.get("/captions/{track_id}/export")
async def export_endpoint(project_id: str, track_id: str,
                          current_user: Annotated[User, Depends(get_current_active_user)],
                          db: Annotated[AsyncSession, Depends(get_db)],
                          format: Literal["srt", "vtt"] = "srt"):  # noqa: A002
    cues = [{"start_ms": c.start_ms, "end_ms": c.end_ms, "text": c.text}
            for c in await svc.list_cues(db, project_id, track_id)]
    body, media_type = (to_srt(cues), "application/x-subrip") if format == "srt" else (to_vtt(cues), "text/vtt")
    return PlainTextResponse(body, media_type=media_type,
                             headers={"Content-Disposition": f'attachment; filename="captions.{format}"'})


@router.patch("/captions/cues/{cue_id}")
async def update_cue_endpoint(project_id: str, cue_id: str, body: CueUpdate,
                              current_user: Annotated[User, Depends(get_current_active_user)],
                              db: Annotated[AsyncSession, Depends(get_db)]):
    cue = await svc.update_cue(db, current_user, project_id, cue_id, body.model_dump(exclude_unset=True))
    return JSONResponse(jsonable_encoder(_cue(cue)))


@router.post("/audioclips/{audio_clip_id}/narrate", status_code=status.HTTP_202_ACCEPTED)
async def narrate_endpoint(project_id: str, audio_clip_id: str, body: NarrateBody,
                           current_user: Annotated[User, Depends(get_current_active_user)],
                           db: Annotated[AsyncSession, Depends(get_db)]):
    job = await svc.start_narration(db, current_user, project_id, audio_clip_id, **body.model_dump())
    return JSONResponse({"job": await _job(db, current_user, job)}, status_code=status.HTTP_202_ACCEPTED)


@router.post("/masks", status_code=status.HTTP_202_ACCEPTED)
async def mask_endpoint(project_id: str, body: MaskBody,
                        current_user: Annotated[User, Depends(get_current_active_user)],
                        db: Annotated[AsyncSession, Depends(get_db)]):
    job = await svc.start_mask(db, current_user, project_id, **body.model_dump())
    return JSONResponse({"job": await _job(db, current_user, job)}, status_code=status.HTTP_202_ACCEPTED)
