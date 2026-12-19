"""Keyframes router with auth."""
from typing import Annotated

from fastapi import APIRouter, Depends, status
from sqlalchemy.ext.asyncio import AsyncSession

from backend.database import get_db
from backend.dependencies import get_current_active_user
from backend.models.user import User
from backend.schemas.storyboard import (
    CharacterCompositeRequest,
    FacePassRequest,
    ItemEditRequest,
    KeyframeCreate,
    KeyframeListResponse,
    KeyframeResponse,
    KeyframeUpdate,
)
from backend.services.storyboard_service import (
    create_keyframe,
    delete_keyframe,
    get_keyframe,
    list_keyframes,
    update_keyframe,
)

router = APIRouter(prefix="/projects/{project_id}/keyframes", tags=["Keyframes"])


@router.get("/", response_model=KeyframeListResponse)
async def list_keyframes_endpoint(
    project_id: str,
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    keyframes, total = await list_keyframes(db, project_id)
    return KeyframeListResponse(items=keyframes, total=total)


@router.post("/", response_model=KeyframeResponse, status_code=status.HTTP_201_CREATED)
async def create_keyframe_endpoint(
    project_id: str,
    body: KeyframeCreate,
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    from backend.services.routing_service import validate_prompt_fields

    data = body.model_dump()
    validate_prompt_fields(data)
    return await create_keyframe(db, project_id, current_user.id, data)


@router.get("/{keyframe_id}", response_model=KeyframeResponse)
async def get_keyframe_endpoint(
    project_id: str,
    keyframe_id: str,
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    return await get_keyframe(db, keyframe_id)


@router.patch("/{keyframe_id}", response_model=KeyframeResponse)
async def update_keyframe_endpoint(
    project_id: str,
    keyframe_id: str,
    body: KeyframeUpdate,
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    from backend.services.routing_service import validate_prompt_fields

    data = body.model_dump(exclude_unset=True)
    validate_prompt_fields(data)
    return await update_keyframe(db, keyframe_id, data)


@router.post("/{keyframe_id}/structured-prompt/commit", response_model=KeyframeResponse)
async def commit_keyframe_prompt_endpoint(
    project_id: str,
    keyframe_id: str,
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """Phase 4 Note N1-02: validate the draft buffer and make it the committed structured prompt."""
    from backend.services.prompt_ide_service import commit_draft
    from backend.services.storyboard_service import get_keyframe

    keyframe = await get_keyframe(db, keyframe_id)
    await commit_draft(keyframe, 0)
    await db.flush()
    await db.refresh(keyframe)
    return keyframe


@router.post("/{keyframe_id}/item-edit", status_code=status.HTTP_202_ACCEPTED)
async def item_edit_endpoint(
    project_id: str,
    keyframe_id: str,
    body: ItemEditRequest,
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """Add or remove items with FLUX 3 Image Klein (v1.6 C5-05). Does not run the face detail pass."""
    from backend.services.job_service import start_item_edit

    return await start_item_edit(db, current_user.id, project_id, keyframe_id, body.model_dump())


@router.post("/{keyframe_id}/face-pass", status_code=status.HTTP_202_ACCEPTED)
async def face_pass_endpoint(
    project_id: str,
    keyframe_id: str,
    body: FacePassRequest,
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """Redraw one face on the still with FLUX.1 Dev inpaint and that character's keeper LoRA (v1.6 C5, route B).

    The face is cropped with a margin, redrawn at 1024x1024 and pasted back through a feathered mask, so a small
    face in a group still gets the LoRA's full resolution. The result joins the keyframe's candidates and is
    selected; the source stays one click away."""
    from backend.services.job_service import start_face_pass

    return await start_face_pass(db, current_user.id, project_id, keyframe_id, body.model_dump())


@router.post("/{keyframe_id}/character-composite", status_code=status.HTTP_202_ACCEPTED)
async def character_composite_endpoint(
    project_id: str,
    keyframe_id: str,
    body: CharacterCompositeRequest,
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """Put a main character into the still at full LoRA likeness: rendered alone with their keeper FLUX LoRA, cut
    out with SAM 3.1, placed into person_box, and blended at the edges only, so the face is the solo render's.
    The result joins the keyframe's candidates and is selected; the source stays one click away."""
    from backend.services.job_service import start_character_composite

    return await start_character_composite(db, current_user.id, project_id, keyframe_id, body.model_dump())


@router.delete("/{keyframe_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_keyframe_endpoint(
    project_id: str,
    keyframe_id: str,
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    await delete_keyframe(db, project_id, keyframe_id)
    return None
