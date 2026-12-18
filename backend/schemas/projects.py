"""Project schemas."""
from datetime import datetime

from pydantic import BaseModel


class ProjectCreate(BaseModel):
    title: str
    description: str | None = None
    # v1.4 A12.2: required. Optional here so the service can answer with error_code core_model_required.
    core_video_model: str | None = None
    workflow_profile_id: str | None = None
    h3_base_variant: str | None = None  # v1.5 B2-02; default turbo8 since v1.6 C17-06
    # Default to the profile's first verified resolution and fps when omitted.
    fps: int | None = None
    resolution_w: int | None = None
    resolution_h: int | None = None
    global_negative_prompt: str | None = None


class ProjectUpdate(BaseModel):
    title: str | None = None
    description: str | None = None
    state: str | None = None
    fps: int | None = None
    resolution_w: int | None = None
    resolution_h: int | None = None
    global_negative_prompt: str | None = None
    auto_save_interval_s: int | None = None
    # Accepted only so the API can reject them with core_model_immutable (v1.4 A5.4).
    core_video_model: str | None = None
    workflow_profile_id: str | None = None
    h3_base_variant: str | None = None  # Admin MAY change (v1.5 B2-03)


class ProjectAssignCoreModel(BaseModel):
    """One-time assignment for a project created before Phase 1 (v1.5 B2-04)."""
    core_video_model: str
    workflow_profile_id: str
    h3_base_variant: str | None = None


class ProjectClone(BaseModel):
    """v1.4 A5.4 POST /projects/{id}/clone."""
    title: str
    core_video_model: str
    workflow_profile_id: str
    h3_base_variant: str | None = None
    fps: int | None = None
    resolution_w: int | None = None
    resolution_h: int | None = None


class ProjectResponse(BaseModel):
    id: str
    title: str
    description: str | None = None
    state: str
    created_by: str
    global_negative_prompt: str | None = None
    auto_save_interval_s: int | None = None
    fps: int
    resolution_w: int
    resolution_h: int
    core_video_model: str | None = None
    workflow_profile_id: str | None = None
    workflow_profile_key: str | None = None
    workflow_profile_display_name: str | None = None
    h3_base_variant: str | None = None
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class ProjectListResponse(BaseModel):
    items: list[ProjectResponse]
    total: int
    page: int = 1
    page_size: int = 100
    pages: int = 1


# --- Project Members ---

class ProjectMemberCreate(BaseModel):
    user_id: str
    role: str  # creative, engineer, viewer


class ProjectMemberResponse(BaseModel):
    id: str
    project_id: str
    user_id: str
    role: str
    assigned_by: str
    assigned_at: datetime

    model_config = {"from_attributes": True}


class ProjectMemberListResponse(BaseModel):
    items: list[ProjectMemberResponse]
    total: int
    page: int = 1
    page_size: int = 100
    pages: int = 1


# --- Handoffs ---

class HandoffCreate(BaseModel):
    direction: str  # creative_to_eng, eng_to_creative
    notes: str | None = None


class HandoffResponse(BaseModel):
    id: str
    project_id: str
    direction: str
    initiated_by: str
    accepted_by: str | None = None
    initiated_at: datetime
    accepted_at: datetime | None = None
    notes: str | None = None

    model_config = {"from_attributes": True}


class HandoffListResponse(BaseModel):
    items: list[HandoffResponse]
    total: int
    page: int = 1
    page_size: int = 100
    pages: int = 1
