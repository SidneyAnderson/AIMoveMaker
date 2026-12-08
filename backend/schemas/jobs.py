"""Job and batch schemas."""
from datetime import datetime

from pydantic import BaseModel


class JobCreate(BaseModel):
    project_id: str
    type: str  # image_generation, video_generation, etc.
    source_entity_type: str  # keyframe, videoclip, audioclip, project
    source_entity_id: str
    priority: str = "normal"
    gpu_target: str = "local"
    user_ack: bool = False
    vastai_offer_id: str | None = None      # the offer the user confirmed (v1 6.4.1)
    cost_estimate_usd: float | None = None  # shown to the user with the disclaimer before confirming
    # Checked against the model's whitelist, then dropped before the job row is stored (v1.6 C6-08).
    width: int | None = None
    height: int | None = None
    # Shot render options passed to the family adapter, e.g. {"multi_character_route": "fl2va"} (PR #27 override).
    options: dict | None = None
    # Edit inputs for an inpaint or outpaint job on a keyframe (audit item 5): source_asset_id, mask_asset_id,
    # positive_prompt, negative_prompt, denoise_strength, expand_direction, expand_amount, seed. Other keys are dropped.
    params: dict | None = None


class JobResponse(BaseModel):
    id: str
    project_id: str | None = None  # null for system-scoped library jobs
    user_id: str
    batch_id: str | None = None
    type: str
    source_entity_type: str
    source_entity_id: str
    status: str
    priority: str
    queue_position: int | None = None
    gpu_target: str
    vastai_instance_id: str | None = None
    vram_estimate_mb: int | None = None
    vram_actual_mb: int | None = None
    cost_estimate_usd: float | None = None
    cost_actual_usd: float | None = None
    user_ack: bool
    user_ack_at: datetime | None = None
    ack_by: str | None = None
    progress_pct: int
    current_step: int | None = None
    total_steps: int | None = None
    eta_seconds: int | None = None
    progress_stage: str | None = None
    last_progress_at: datetime | None = None
    # Derived (backend.services.job_progress.progress_fields): heartbeat age and the stalled flag.
    seconds_since_progress: int | None = None
    progress_stale: bool = False
    progress_stale_after_s: int | None = None
    server_time: datetime | None = None
    retry_count: int
    max_retries: int
    error_code: str | None = None
    error_msg: str | None = None
    log_stream_id: str | None = None
    celery_queue: str | None = None
    core_operation: str | None = None
    route_trace: dict | None = None  # omitted for Creative / Viewer (CORE-06)
    queued_at: datetime
    started_at: datetime | None = None
    completed_at: datetime | None = None

    model_config = {"from_attributes": True}


class JobListResponse(BaseModel):
    items: list[JobResponse]
    total: int
    page: int = 1
    page_size: int = 100
    pages: int = 1


# --- Batches ---

class BatchCreate(BaseModel):
    project_id: str
    name: str
    job_ids: list[str] = []


class BatchResponse(BaseModel):
    id: str
    project_id: str
    name: str
    created_by: str
    created_at: datetime
    job_count: int
    done_count: int
    failed_count: int
    status: str

    model_config = {"from_attributes": True}


class BatchListResponse(BaseModel):
    items: list[BatchResponse]
    total: int
    page: int = 1
    page_size: int = 100
    pages: int = 1
