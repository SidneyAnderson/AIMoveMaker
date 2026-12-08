"""LoRA Registry router with auth. Visibility and family filtering: v1.4 A4.4, A7.1 LORA-01/02/10, A7.3."""
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, File, UploadFile, status
from fastapi.responses import FileResponse
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api_errors import raise_api_error
from backend.database import get_db
from backend.dependencies import get_current_active_user
from backend.models.user import User
from backend.schemas.models import (
    LoRAMergeRequest, LoRARegistryCreate, LoRARegistryListResponse, LoRARegistryResponse, LoRARegistryUpdate,
)
from backend.lora_previews import MAX_BYTES
from backend.services import lora_media_service
from backend.services import lora_cleanup
from backend.services.registry_service import (
    _check_can_manage, get_lora, list_loras, register_lora, update_lora,
)

router = APIRouter(prefix="/loras", tags=["LoRA Registry"])


@router.get("/", response_model=LoRARegistryListResponse)
async def list_loras_endpoint(
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
    architecture: str | None = None,
    core_video_model: str | None = None,
    base_model: str | None = None,
    target_partition: str | None = None,
    project_id: str | None = None,
    nsfw: bool | None = None,
):
    """`nsfw=false` is the SFW tab, `nsfw=true` the NSFW tab; sfw_count / nsfw_count are the tab counts."""
    counts: dict = {}
    loras, total = await list_loras(db, architecture=architecture, user=current_user,
                                    core_video_model=core_video_model, base_model=base_model,
                                    target_partition=target_partition, project_id=project_id,
                                    nsfw=nsfw, counts=counts)
    return LoRARegistryListResponse(items=loras, total=total, **counts)


@router.post("/refresh-civitai")
async def refresh_all_civitai_endpoint(
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
    force: bool = False,
):
    """Backfill rating and preview for every Civitai LoRA that lacks them (Admin). Idempotent."""
    if current_user.global_role != "admin":
        raise_api_error(status.HTTP_403_FORBIDDEN, "insufficient_role", "Only an Admin can refresh all LoRAs.")
    results = await lora_media_service.backfill_civitai(db, current_user.id, force=force)
    await db.commit()
    return {"results": results}


@router.post("/", response_model=LoRARegistryResponse, status_code=status.HTTP_201_CREATED)
async def register_lora_endpoint(
    body: LoRARegistryCreate,
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    return await register_lora(db, current_user.id, body.model_dump(), user=current_user)


# --- Duplicates and merge (owner request December 8, 2026) ---

@router.get("/duplicates")
async def list_duplicate_loras_endpoint(
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """Groups of LoRA rows that are the same file or the same content, with a suggested row to keep."""
    return {"groups": await lora_cleanup.find_duplicate_groups(db, current_user)}


@router.get("/{lora_id}/references")
async def lora_references_endpoint(
    lora_id: str,
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """What references this LoRA, and whether it can be deleted."""
    lora = await get_lora(db, lora_id, current_user)
    return await lora_cleanup.lora_references(db, lora.id)


@router.post("/merge")
async def merge_loras_endpoint(
    body: LoRAMergeRequest,
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """Merge duplicate LoRA rows into `keep_id`: repoint character links, imports, shots, keyframes and history to the
    kept row, then remove the duplicates from the library. Refused unless the rows are the same file or content."""
    result = await lora_cleanup.merge_loras(db, current_user, body.keep_id, body.merge_ids)
    await db.commit()
    return result


@router.get("/{lora_id}", response_model=LoRARegistryResponse)
async def get_lora_endpoint(
    lora_id: str,
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    return await get_lora(db, lora_id, current_user)


@router.patch("/{lora_id}", response_model=LoRARegistryResponse)
async def update_lora_endpoint(
    lora_id: str,
    body: LoRARegistryUpdate,
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    return await update_lora(db, lora_id, body.model_dump(exclude_unset=True), current_user)


@router.delete("/{lora_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_lora_endpoint(
    lora_id: str,
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """Remove the LoRA from the library (soft delete). 409 resource_in_use while a character, shot, keyframe, prompt
    template or queued/running job references it. The LoRA file on disk is never deleted."""
    await lora_cleanup.delete_lora_checked(db, lora_id, current_user)
    return None


# --- Content rating preview image (owner request December 8, 2026) ---

@router.get("/{lora_id}/preview")
async def get_lora_preview_endpoint(
    lora_id: str,
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """The preview image file. The browser blurs it for NSFW LoRAs; this endpoint always returns the original."""
    lora = await get_lora(db, lora_id, current_user)
    if not lora.preview_path or not Path(lora.preview_path).is_file():
        raise_api_error(status.HTTP_404_NOT_FOUND, "not_found", "This LoRA has no preview image.")
    return FileResponse(lora.preview_path, media_type=lora.preview_media_type or "image/jpeg",
                        headers={"Cache-Control": "private, no-cache"})


@router.put("/{lora_id}/preview", response_model=LoRARegistryResponse)
async def put_lora_preview_endpoint(
    lora_id: str,
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
    file: UploadFile = File(...),
):
    """Upload or replace the preview (JPEG, PNG, WebP or GIF, up to 8 MB). An uploaded preview is never replaced by
    a Civitai refresh."""
    lora = await get_lora(db, lora_id, current_user)
    _check_can_manage(current_user, lora, "change")
    data = await file.read(MAX_BYTES + 1)
    try:
        lora_media_service.store_preview(lora, data, "upload")
    except ValueError as exc:
        raise_api_error(status.HTTP_422_UNPROCESSABLE_ENTITY, "profile_limit_violation", str(exc))
    await db.commit()
    return lora


@router.delete("/{lora_id}/preview", response_model=LoRARegistryResponse)
async def delete_lora_preview_endpoint(
    lora_id: str,
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    lora = await get_lora(db, lora_id, current_user)
    _check_can_manage(current_user, lora, "change")
    lora_media_service.clear_preview(lora)
    await db.commit()
    return lora


@router.post("/{lora_id}/refresh-civitai")
async def refresh_lora_civitai_endpoint(
    lora_id: str,
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
    force_preview: bool = False,
):
    """Re-read this LoRA's Civitai page for its rating and a preview (a user-set rating or uploaded preview stays)."""
    lora = await get_lora(db, lora_id, current_user)
    _check_can_manage(current_user, lora, "change")
    result = await lora_media_service.refresh_from_civitai(db, lora, current_user.id, force_preview=force_preview)
    await db.commit()
    return {**result, "lora": LoRARegistryResponse.model_validate(lora).model_dump(mode="json")}
