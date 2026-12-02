"""H3 Prompt IDE helpers (Phase 4 Note v1.0 N3; BUILD_GUIDE Phase 4 `POST /api/prompts/expand-scene-plan`)."""
from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api_errors import raise_api_error
from backend.database import get_db
from backend.dependencies import get_current_active_user
from backend.models.project_member import ProjectMember
from backend.models.user import User
from backend.services.project_service import get_project
from backend.services.prompt_ide_service import expand_scene_plan

router = APIRouter(prefix="/prompts", tags=["Prompt IDE"])


class ExpandScenePlanBody(BaseModel):
    project_id: str
    brief: str = Field(min_length=1, max_length=4000)
    structured_prompt: dict | None = None
    shot_count: int | None = Field(default=None, ge=1, le=12)


@router.post("/expand-scene-plan")
async def expand_scene_plan_endpoint(
    body: ExpandScenePlanBody,
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """Propose a structured H3 prompt from a brief. Nothing is saved (N3-02)."""
    await get_project(db, body.project_id)
    if current_user.global_role != "admin":
        member = (await db.execute(select(ProjectMember.id).where(
            ProjectMember.project_id == body.project_id, ProjectMember.user_id == current_user.id))).first()
        if member is None:
            raise_api_error(403, "insufficient_role", "Only project members can expand scene plans.")
    return await expand_scene_plan(body.brief, body.structured_prompt, body.shot_count, current_user.id)
