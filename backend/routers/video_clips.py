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
    from backend.services.shot_link_service import shot_link_fields

    data = VideoClipResponse.model_validate(clip).model_dump()
    data.update(shot_link_fields(clip))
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
    from backend.services.shot_link_service import apply_shot_links

    project = await get_project(db, project_id)
    data = body.model_dump()
    data = await apply_shot_links(db, project_id, data)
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
    from backend.services.shot_link_service import apply_shot_links

    project = await get_project(db, project_id)
    data = body.model_dump(exclude_unset=True)
    if any(k in data for k in ("keyframe_id", "character_ids", "multi_character_route", "params")):
        current = await get_video_clip(db, clip_id)
        data = await apply_shot_links(db, project_id, data, existing_params=current.params or {},
                                      existing_character_ids=current.character_ids)
    await validate_clip(db, project, data)
    if any(k in data for k in ("seam_grade", "seam_transition", "spatial_upscale")):
        from backend.services.finishing_service import validate_seam_patch

        await validate_seam_patch(db, await get_video_clip(db, clip_id), data)
    clip = await update_video_clip(db, clip_id, data)
    return JSONResponse(_clip_payload(clip, await can_see_internal_routes(db, current_user, project_id)))


Priority = Literal["high", "medium", "normal", "low"]


class PreviewsBody(BaseModel):
    seed: int | None = Field(default=None, ge=0)
    frames: int | None = None
    megapixels: float | None = None
    priority: Priority = "normal"


class PromoteBody(BaseModel):
    index: int = Field(ge=0, le=2)


class UpscaleLatentBody(BaseModel):
    spatial_fallback: bool = False   # PREVIEW-05: the labeled fallback while the latent upscaler is not ported
    seed: int | None = Field(default=None, ge=0)
    priority: Priority = "normal"


class ContinueBody(BaseModel):
    overlap_frames: int | None = None   # 5, 22, 39 or 56 (CONT-01); default 5
    acknowledge_drift: bool = False
    quality_base: bool | None = None    # CONT-03: True = quality base, Turbo off; None = the server default
    prompt: str | None = None
    frames: int | None = None
    priority: Priority = "normal"


class QualityResetBody(BaseModel):
    method: Literal["camera_away", "pinned_last_frame"]
    asset_id: str | None = None


async def _job_json(db, user, job) -> dict:
    from backend.routers.jobs import _job_payload

    return await _job_payload(db, user, job)


@router.post("/{clip_id}/previews", status_code=status.HTTP_202_ACCEPTED)
async def previews_endpoint(
    project_id: str,
    clip_id: str,
    body: PreviewsBody,
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """Stage-1: three takes for seeds a, a+1000, a+2000 (v1.4 A9.1)."""
    job = await shot_service.start_previews(db, current_user, project_id, clip_id, body.seed, body.frames,
                                            body.megapixels, body.priority)
    return JSONResponse({"job": await _job_json(db, current_user, job)}, status_code=status.HTTP_202_ACCEPTED)


@router.post("/{clip_id}/previews/promote", response_model=VideoClipResponse)
async def promote_endpoint(
    project_id: str,
    clip_id: str,
    body: PromoteBody,
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """PREVIEW-04: one take becomes the clip's output; the other takes stay."""
    clip = await shot_service.promote_preview(db, current_user, project_id, clip_id, body.index)
    return JSONResponse(_clip_payload(clip, await can_see_internal_routes(db, current_user, project_id)))


@router.post("/{clip_id}/upscale-latent", status_code=status.HTTP_202_ACCEPTED)
async def upscale_latent_endpoint(
    project_id: str,
    clip_id: str,
    body: UpscaleLatentBody,
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """Stage-2 on the promoted take (v1.4 A9.2)."""
    job = await shot_service.upscale_latent(db, current_user, project_id, clip_id, body.spatial_fallback, body.seed,
                                            body.priority)
    return JSONResponse({"job": await _job_json(db, current_user, job)}, status_code=status.HTTP_202_ACCEPTED)


@router.post("/{clip_id}/continue", status_code=status.HTTP_202_ACCEPTED)
async def continue_endpoint(
    project_id: str,
    clip_id: str,
    body: ContinueBody,
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """Continue shot: a new clip right after this one, conditioned on its last overlap (v1.4 A9.3)."""
    clip, job = await shot_service.continue_clip(
        db, current_user, project_id, clip_id, overlap_frames=body.overlap_frames,
        acknowledge_drift=body.acknowledge_drift, prompt=body.prompt, frames=body.frames, priority=body.priority,
        quality_base=body.quality_base)
    internal = await can_see_internal_routes(db, current_user, project_id)
    return JSONResponse({"clip": _clip_payload(clip, internal), "job": await _job_json(db, current_user, job)},
                        status_code=status.HTTP_202_ACCEPTED)


@router.post("/{clip_id}/quality-reset", response_model=VideoClipResponse)
async def quality_reset_endpoint(
    project_id: str,
    clip_id: str,
    body: QualityResetBody,
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """CONT-05: the next continuation redraws from a reference sheet or starts from a pinned still."""
    clip = await shot_service.quality_reset(db, current_user, project_id, clip_id, body.method, body.asset_id)
    return JSONResponse(_clip_payload(clip, await can_see_internal_routes(db, current_user, project_id)))


@router.post("/{clip_id}/structured-prompt/commit", response_model=VideoClipResponse)
async def commit_structured_prompt_endpoint(
    project_id: str,
    clip_id: str,
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """Phase 4 Note N1-02: validate the draft buffer and make it the committed structured prompt."""
    from backend.services.prompt_ide_service import commit_draft

    clip = await get_video_clip(db, clip_id)
    await commit_draft(clip, len(clip.reference_asset_ids or []))
    await db.flush()
    await db.refresh(clip)
    return JSONResponse(_clip_payload(clip, await can_see_internal_routes(db, current_user, project_id)))


@router.get("/{clip_id}/lora-check")
async def lora_check_endpoint(
    project_id: str,
    clip_id: str,
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """LORA-04 / Note N4-03: compatibility and strength warnings for the clip's LoRA stack. Never changes weights."""
    from backend.models.model_registry import ModelRegistry
    from backend.services.preflight_service import lora_compat_warnings
    from backend.services.routing_service import plan_for_clip

    project = await get_project(db, project_id)
    clip = await get_video_clip(db, clip_id)
    operation, request, trace = plan_for_clip(project, clip)
    generator = None
    if trace.partition:
        from sqlalchemy import select

        key = f"{project.core_video_model}_{trace.base_variant}_{trace.partition}"
        generator = (await db.execute(select(ModelRegistry).where(ModelRegistry.machine_key == key))
                     ).scalar_one_or_none()
    warnings = await lora_compat_warnings(db, operation, request.lora_stack, trace, generator)
    return JSONResponse({"warnings": warnings})


@router.delete("/{clip_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_video_clip_endpoint(
    project_id: str,
    clip_id: str,
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    await delete_video_clip(db, clip_id)
    return None
