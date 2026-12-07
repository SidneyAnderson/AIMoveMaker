"""Seam finishing and timeline render (PRD addendum v1.4 A10.3; Phase 5)."""
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from backend.database import get_db
from backend.dependencies import get_current_active_user
from backend.models.user import User
from backend.services import finishing_service as svc

router = APIRouter(prefix="/projects/{project_id}", tags=["Finishing"])


async def _job(db, user, job) -> dict:
    from backend.routers.jobs import _job_payload

    return await _job_payload(db, user, job)


class SeamPreviewBody(BaseModel):
    grade: dict | None = None   # unsaved slider values; omitted = the clip's stored seam_grade


class SpatialUpscaleBody(BaseModel):
    target_h: int = Field(default=1080, ge=144, le=4320)
    model_id: str | None = None


class RenderBody(BaseModel):
    resolution: Literal["1280x720", "1920x1080", "2560x1440", "3840x2160", "1024x576", "1344x768"] = "1920x1080"
    fps: Literal[24, 25, 30] = 24
    native_audio_rate: bool = False   # EDIT-07 MAY: keep H3's 32 kHz
    block_on_stale: bool = False
    # v1.5 B11-09: "relayvsr" renders at the project size and upscales the finished video to `resolution`;
    # "none" scales each clip to `resolution` with a plain resize, as before.
    upscale: Literal["none", "relayvsr"] = "none"
    # Audit item 5: "png_sequence" renders the timeline, then packs its frames as PNGs in one ZIP export.
    export_format: Literal["mp4", "png_sequence"] = "mp4"


@router.post("/videoclips/{clip_id}/seam-preview")
async def seam_preview_endpoint(project_id: str, clip_id: str, body: SeamPreviewBody,
                                current_user: Annotated[User, Depends(get_current_active_user)],
                                db: Annotated[AsyncSession, Depends(get_db)]):
    return JSONResponse(await svc.preview_seam(db, current_user, project_id, clip_id, body.grade))


@router.post("/videoclips/{clip_id}/spatial-upscale", status_code=status.HTTP_202_ACCEPTED)
async def spatial_upscale_endpoint(project_id: str, clip_id: str, body: SpatialUpscaleBody,
                                   current_user: Annotated[User, Depends(get_current_active_user)],
                                   db: Annotated[AsyncSession, Depends(get_db)]):
    job = await svc.spatial_upscale(db, current_user, project_id, clip_id, body.target_h, body.model_id)
    return JSONResponse({"job": await _job(db, current_user, job)}, status_code=status.HTTP_202_ACCEPTED)


@router.get("/upscaler")
async def upscaler_status_endpoint(project_id: str,
                                   current_user: Annotated[User, Depends(get_current_active_user)],
                                   db: Annotated[AsyncSession, Depends(get_db)]):
    """Which spatial upscaler a job on this install will use (v1.5 B11-05), so the UI can say so before queueing.
    `project_size` lets the export controls offer the RelayVSR upscale only for sizes above it (B11-09)."""
    from backend.engines import relayvsr
    from backend.models.project import Project

    project = await db.get(Project, project_id)
    reason = relayvsr.unavailable_reason()
    return JSONResponse({
        "project_size": f"{project.resolution_w}x{project.resolution_h}" if project is not None else None,
        "available": reason is None,
        "tool": "relayvsr_x2" if reason is None else "ffmpeg_lanczos",
        "display_name": "RelayVSR X2" if reason is None else "Plain resize (ffmpeg lanczos)",
        "reason": reason,
        "max_factor": 2 ** relayvsr.MAX_PASSES,
        "max_output": f"{relayvsr.MAX_OUTPUT[0]}x{relayvsr.MAX_OUTPUT[1]}",
        "single_piece_max_input": f"{relayvsr.SINGLE_PIECE_MAX[0]}x{relayvsr.SINGLE_PIECE_MAX[1]}",
    })


@router.get("/render-preflight")
async def render_preflight_endpoint(project_id: str, current_user: Annotated[User, Depends(get_current_active_user)],
                                    db: Annotated[AsyncSession, Depends(get_db)]):
    return JSONResponse(await svc.render_preflight(db, project_id))


@router.post("/render", status_code=status.HTTP_202_ACCEPTED)
async def render_endpoint(project_id: str, body: RenderBody,
                          current_user: Annotated[User, Depends(get_current_active_user)],
                          db: Annotated[AsyncSession, Depends(get_db)]):
    job, pre = await svc.start_render(db, current_user, project_id, **body.model_dump())
    return JSONResponse({"job": await _job(db, current_user, job), "warnings": pre["warnings"]},
                        status_code=status.HTTP_202_ACCEPTED)
