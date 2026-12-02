"""Workflow profile schemas (v1.4 A5.3.1, A5.4)."""
from datetime import datetime

from pydantic import BaseModel


class WorkflowProfileResponse(BaseModel):
    id: str
    profile_key: str
    display_name: str
    core_video_model: str
    legal_resolutions: list
    legal_fps: list
    frame_count_rule: str
    custom_frame_rule: dict | None = None
    blocked_combinations: list
    scheduler_schema: dict
    hides_cfg_scale: bool
    joint_audio: bool
    native_audio_hz: int | None = None
    is_verified: bool
    notes: str | None = None
    default_image_model_key: str | None = None
    default_image_edit_model_key: str | None = None
    created_at: datetime
    updated_at: datetime
    # supported_modes holds internal route names; it is not returned (CORE-03, PROFILE-06).

    model_config = {"from_attributes": True}


class WorkflowProfileListResponse(BaseModel):
    items: list[WorkflowProfileResponse]
    total: int
