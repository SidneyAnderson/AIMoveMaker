"""Character registry API (v1.6 C2-06)."""
from typing import Annotated

from fastapi import APIRouter, Depends, status
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from backend.database import get_db
from backend.dependencies import get_current_active_user
from backend.models.user import User
from backend.schemas.characters import (
    CharacterCreate, CharacterListResponse, CharacterLoRACreate, CharacterLoRAUpdate, CharacterResponse,
    CharacterUpdate,
)
from backend.services import character_service
from backend.still_routing import StackLimit

router = APIRouter(prefix="/characters", tags=["Characters"])


@router.get("/", response_model=CharacterListResponse)
async def list_characters(
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
    project_id: str | None = None,
):
    items = await character_service.list_characters(db, current_user, project_id)
    return {"items": items, "total": len(items)}


@router.post("/", response_model=CharacterResponse, status_code=status.HTTP_201_CREATED)
async def create_character(
    body: CharacterCreate,
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    return await character_service.create_character(db, current_user, body.model_dump())


@router.get("/{character_id}", response_model=CharacterResponse)
async def get_character(
    character_id: str,
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    return await character_service.character_payload(db, await character_service.get_character(db, character_id))


@router.patch("/{character_id}", response_model=CharacterResponse)
async def update_character(
    character_id: str,
    body: CharacterUpdate,
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    return await character_service.update_character(
        db, current_user, character_id, body.model_dump(exclude_unset=True))


@router.delete("/{character_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_character(
    character_id: str,
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    await character_service.delete_character(db, current_user, character_id)


@router.post("/{character_id}/loras", status_code=status.HTTP_201_CREATED)
async def add_lora(
    character_id: str,
    body: CharacterLoRACreate,
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    return await character_service.add_lora(db, current_user, character_id, body.model_dump())


@router.patch("/{character_id}/loras/{link_id}")
async def update_lora(
    character_id: str,
    link_id: str,
    body: CharacterLoRAUpdate,
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    return await character_service.update_lora_link(
        db, current_user, character_id, link_id, body.model_dump(exclude_unset=True))


@router.delete("/{character_id}/loras/{link_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_lora(
    character_id: str,
    link_id: str,
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """Unlink a LoRA from a character. The LoRA stays in the library and its file stays on disk."""
    await character_service.remove_lora_link(db, current_user, character_id, link_id)


@router.post("/{character_id}/test-render")
async def test_render(
    character_id: str,
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """Plan one still from the stored trigger, strength and seed. Does not download weights."""
    payload = await character_service.character_payload(db, await character_service.get_character(db, character_id))
    try:
        plan = character_service.test_render_plan(payload)
    except StackLimit as exc:
        from backend.api_errors import raise_api_error
        raise_api_error(422, exc.error_code, exc.message)
    return JSONResponse({"route_trace": plan["route_trace"], "prompt": plan["prompt"], "queued": False})
