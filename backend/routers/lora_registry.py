"""LoRA Registry router with auth. Visibility and family filtering: v1.4 A4.4, A7.1 LORA-01/02/10, A7.3."""
from typing import Annotated

from fastapi import APIRouter, Depends, status
from sqlalchemy.ext.asyncio import AsyncSession

from backend.database import get_db
from backend.dependencies import get_current_active_user
from backend.models.user import User
from backend.schemas.models import (
    LoRARegistryCreate, LoRARegistryListResponse, LoRARegistryResponse, LoRARegistryUpdate,
)
from backend.services.registry_service import delete_lora, get_lora, list_loras, register_lora, update_lora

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
):
    loras, total = await list_loras(db, architecture=architecture, user=current_user,
                                    core_video_model=core_video_model, base_model=base_model,
                                    target_partition=target_partition, project_id=project_id)
    return LoRARegistryListResponse(items=loras, total=total)


@router.post("/", response_model=LoRARegistryResponse, status_code=status.HTTP_201_CREATED)
async def register_lora_endpoint(
    body: LoRARegistryCreate,
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    return await register_lora(db, current_user.id, body.model_dump(), user=current_user)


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
    await delete_lora(db, lora_id, current_user)
    return None
