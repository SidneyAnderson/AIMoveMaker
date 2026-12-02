"""Workflow profiles (v1.4 A5.4; v1.5 B3) and the API side of the shared profile validator."""
from fastapi import status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api_errors import raise_api_error
from backend.models.workflow_profile import WorkflowProfile
from backend.profile_validator import ProfileIssue, first_error, validate_against_profile


async def list_profiles(db: AsyncSession, core_video_model: str | None = None) -> list[WorkflowProfile]:
    q = select(WorkflowProfile).order_by(WorkflowProfile.profile_key)
    if core_video_model:
        q = q.where(WorkflowProfile.core_video_model == core_video_model)
    return list((await db.execute(q)).scalars().all())


async def get_profile(db: AsyncSession, profile_id: str) -> WorkflowProfile:
    profile = await db.get(WorkflowProfile, profile_id)
    if profile is None:
        raise_api_error(status.HTTP_404_NOT_FOUND, "not_found", "Workflow profile not found")
    return profile


def enforce_profile(profile: WorkflowProfile, **params) -> list[ProfileIssue]:
    """Raise HTTP 422 on the first error; return the warnings."""
    issues = validate_against_profile(profile, **params)
    err = first_error(issues)
    if err:
        raise_api_error(status.HTTP_422_UNPROCESSABLE_ENTITY, err.error_code, err.message, err.detail)
    return [i for i in issues if i.severity == "warning"]
