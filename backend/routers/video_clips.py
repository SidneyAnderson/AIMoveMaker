"""VideoClips router with auth.

Phase 1 (v1.4 A5 PROFILE-04, A8.4, A19 CORE-01/03; v1.5): clips carry a user-facing `core_operation`; the API checks
them against the project's lock, and `mode` (an internal route) is left out of Creative and Viewer responses.
"""
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, status
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from backend.database import get_db
from backend.services import shot_service
from backend.dependencies import get_current_active_user
from backend.models.user import User
from backend.schemas.timeline import VideoClipCreate, VideoClipListResponse, VideoClipResponse, VideoClipUpdate
from backend.services.project_service import get_project
from backend.services.routing_service import can_see_internal_routes, validate_clip
from backend.services.timeline_service import (
    create_video_clip, delete_video_clip, get_video_clip,
    list_video_clips, update_video_clip,
)

router = APIRouter(prefix="/projects/{project_id}/videoclips", tags=["Video Clips"])

INTERNAL_FIELDS = {"mode"}


def _clip_payload(clip, internal: bool) -> dict:
    data = VideoClipResponse.model_validate(clip).model_dump()
    if not internal:
        for key in INTERNAL_FIELDS:
            data.pop(key, None)
    return jsonable_encoder(data)


@router.get("/", response_model=VideoClipListResponse)
async def list_video_clips_endpoint(
    project_id: str,
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    clips, total = await list_video_clips(db, project_id)
    internal = await can_see_internal_routes(db, current_user, project_id)
    return JSONResponse({"items": [_clip_payload(c, internal) for c in clips], "total": total, "page": 1,
                         "page_size": 100, "pages": 1})


@router.post("/", response_model=VideoClipResponse, status_code=status.HTTP_201_CREATED)
async def create_video_clip_endpoint(
    project_id: str,
    body: VideoClipCreate,
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    project = await get_project(db, project_id)
    data = body.model_dump()
    await validate_clip(db, project, data)
    data = {k: v for k, v in data.items() if v is not None}
    clip = await create_video_clip(db, data)
    internal = await can_see_internal_routes(db, current_user, project_id)
    return JSONResponse(_clip_payload(clip, internal), status_code=status.HTTP_201_CREATED)


@router.get("/{clip_id}", response_model=VideoClipResponse)
async def get_video_clip_endpoint(
    project_id: str,
    clip_id: str,
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    clip = await get_video_clip(db, clip_id)
    return JSONResponse(_clip_payload(clip, await can_see_internal_routes(db, current_user, project_id)))


@router.patch("/{clip_id}", response_model=VideoClipResponse)
async def update_video_clip_endpoint(
    project_id: str,
    clip_id: str,
    body: VideoClipUpdate,
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    project = await get_project(db, project_id)
    data = body.model_dump(exclude_unset=True)
    await validate_clip(db, project, data)
    clip = await update_video_clip(db, clip_id, data)
    return JSONResponse(_clip_payload(clip, await can_see_internal_routes(db, current_user, project_id)))


class PromotePreviewBody(BaseModel):
    index: int = Field(ge=0)


class RerollUpscaleBody(BaseModel):
    upscale_factor: float | None = Field(default=None, gt=1, le=4)
    rife_multiplier: Literal["2x", "4x"] | None = None
    priority: Literal["high", "medium", "normal", "low"] = "normal"


class ContinueBody(BaseModel):
    prompt: str | None = None
    frames: int | None = None
    overlap_frames: int | None = Field(default=None, ge=1, le=120)
    previews: bool = False
    priority: Literal["high", "medium", "normal", "low"] = "normal"


async def _job_json(db, user, job) -> dict:
    from backend.routers.jobs import _job_payload

    return await _job_payload(db, user, job)


@router.post("/{clip_id}/promote-preview", response_model=VideoClipResponse)
async def promote_preview_endpoint(
    project_id: str,
    clip_id: str,
    body: PromotePreviewBody,
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """Seed Hunter: make preview `index` the clip's output and pin its seed."""
    clip = await shot_service.promote_preview(db, project_id, clip_id, body.index)
    return JSONResponse(_clip_payload(clip, await can_see_internal_routes(db, current_user, project_id)))


@router.post("/{clip_id}/reroll-upscale", status_code=status.HTTP_201_CREATED)
async def reroll_upscale_endpoint(
    project_id: str,
    clip_id: str,
    body: RerollUpscaleBody,
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """Stage 2: finishing on the clip's output (Restore / refine route; the previous output is kept in params)."""
    job = await shot_service.reroll_upscale(db, current_user.id, project_id, clip_id, body.upscale_factor,
                                            body.rife_multiplier, body.priority)
    return JSONResponse({"job": await _job_json(db, current_user, job)}, status_code=status.HTTP_201_CREATED)


@router.post("/{clip_id}/continue", status_code=status.HTTP_201_CREATED)
async def continue_endpoint(
    project_id: str,
    clip_id: str,
    body: ContinueBody,
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """Continue shot: a new clip right after this one, conditioned on its last frames."""
    clip, job = await shot_service.continue_clip(db, current_user.id, project_id, clip_id, body.prompt, body.frames,
                                                 body.overlap_frames, body.priority, body.previews)
    internal = await can_see_internal_routes(db, current_user, project_id)
    return JSONResponse({"clip": _clip_payload(clip, internal), "job": await _job_json(db, current_user, job),
                         "drift_warning": shot_service.drift_warning(clip)}, status_code=status.HTTP_201_CREATED)


@router.delete("/{clip_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_video_clip_endpoint(
    project_id: str,
    clip_id: str,
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    await delete_video_clip(db, clip_id)
    return None
