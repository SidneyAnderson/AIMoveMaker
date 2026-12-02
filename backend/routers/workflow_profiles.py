"""Workflow profiles router (v1.4 A5.4). Any authenticated user may read."""
from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from backend.database import get_db
from backend.dependencies import get_current_active_user
from backend.models.user import User
from backend.schemas.workflow_profiles import WorkflowProfileListResponse, WorkflowProfileResponse
from backend.services.profile_service import get_profile, list_profiles

router = APIRouter(prefix="/workflow-profiles", tags=["Workflow Profiles"])


@router.get("/", response_model=WorkflowProfileListResponse)
async def list_profiles_endpoint(
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
    core_video_model: str | None = None,
):
    items = await list_profiles(db, core_video_model)
    return WorkflowProfileListResponse(items=items, total=len(items))


@router.get("/{profile_id}", response_model=WorkflowProfileResponse)
async def get_profile_endpoint(
    profile_id: str,
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    return await get_profile(db, profile_id)
