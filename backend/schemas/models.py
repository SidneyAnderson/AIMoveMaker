"""Model and LoRA registry schemas."""
from datetime import datetime

from pydantic import BaseModel, Field

DESCRIPTION_FIELD_MAX = 2000


class ModelRegistryCreate(BaseModel):
    name: str
    display_name: str
    description: str | None = Field(default=None, max_length=DESCRIPTION_FIELD_MAX)
    type: str  # image, video, audio
    architecture: str
    version: str | None = None
    vram_floor_mb: int
    vram_recommended_mb: int
    supports_cpu_offload: bool = False
    supports_fp8: bool = False
    supports_fp16: bool = True
    min_compute_capability: str | None = None
    param_schema: dict | None = None
    compatible_lora_architectures: list | None = None
    lora_weight_min: float = 0.0
    lora_weight_max: float = 2.0
    max_lora_stack_size: int = 5
    storage_path: str
    source_url: str | None = None
    hf_repo_id: str | None = None
    civitai_id: str | None = None
    file_size_bytes: int | None = None
    sha256_hash: str | None = None
    # Multi-user library (v1.4 A4.4, A6.3.1). Omitted visibility defaults to global for Admin, user otherwise.
    visibility: str | None = None
    core_video_model: str | None = None
    base_model: str | None = None
    role: str | None = None
    layout: str | None = None
    quant_format: str | None = None
    lora_compatibility_notes: str | None = None
    companion_requirements: list | None = None
    machine_key: str | None = None
    h3_partition: str | None = None
    h3_base_variant: str | None = None


class ModelRegistryUpdate(BaseModel):
    display_name: str | None = None
    description: str | None = Field(default=None, max_length=DESCRIPTION_FIELD_MAX)  # "" clears it
    version: str | None = None
    vram_floor_mb: int | None = None
    vram_recommended_mb: int | None = None
    supports_cpu_offload: bool | None = None
    supports_fp8: bool | None = None
    supports_fp16: bool | None = None
    min_compute_capability: str | None = None
    param_schema: dict | None = None
    compatible_lora_architectures: list | None = None
    lora_weight_min: float | None = None
    lora_weight_max: float | None = None
    max_lora_stack_size: int | None = None
    is_active: bool | None = None
    visibility: str | None = None
    base_model: str | None = None
    lora_compatibility_notes: str | None = None
    license_authorization_status: str | None = None  # Admin only (IMG-GATE-01, IMG-10)


class ModelRegistryResponse(BaseModel):
    id: str
    name: str
    display_name: str
    description: str | None = None
    type: str
    architecture: str
    version: str | None = None
    vram_floor_mb: int
    vram_recommended_mb: int
    supports_cpu_offload: bool
    supports_fp8: bool
    supports_fp16: bool
    min_compute_capability: str | None = None
    param_schema: dict | None = None
    compatible_lora_architectures: list | None = None
    lora_weight_min: float
    lora_weight_max: float
    max_lora_stack_size: int
    # NOTE: storage_path intentionally excluded per PRD 13.11
    source_url: str | None = None
    hf_repo_id: str | None = None
    civitai_id: str | None = None
    file_size_bytes: int | None = None
    sha256_hash: str | None = None
    added_by: str
    added_at: datetime
    is_active: bool
    visibility: str
    owner_id: str | None = None
    core_video_model: str | None = None
    base_model: str | None = None
    role: str
    layout: str
    quant_format: str | None = None
    lora_compatibility_notes: str | None = None
    companion_requirements: list | None = None
    machine_key: str | None = None
    h3_partition: str | None = None
    h3_base_variant: str | None = None
    fits_target_vram: bool
    peak_vram_gb: float | None = None
    load_time_sec: float | None = None
    phase0_result: str | None = None
    license_spdx_or_name: str | None = None
    license_authorization_status: str
    image_role: str | None = None
    allowed_resolutions: list | None = None
    # original_archive_path is server-side only and never returned (A6.3.1)

    model_config = {"from_attributes": True}


class ModelRegistryListResponse(BaseModel):
    items: list[ModelRegistryResponse]
    total: int
    page: int = 1
    page_size: int = 100
    pages: int = 1


# --- LoRA Registry ---

class LoRARegistryCreate(BaseModel):
    name: str
    display_name: str
    description: str | None = Field(default=None, max_length=DESCRIPTION_FIELD_MAX)
    architecture: str
    storage_path: str
    source_url: str | None = None
    hf_repo_id: str | None = None
    civitai_id: str | None = None
    trigger_words: list | None = None
    nsfw_flag: bool = False
    content_rating: str | None = None  # PG, PG-13, R, X, XXX; R and up is NSFW (nsfw_flag follows)
    weight_default: float = 1.0
    file_size_bytes: int | None = None
    sha256_hash: str | None = None
    visibility: str | None = None
    core_video_model: str | None = None
    base_model: str | None = None
    target_partition: str | None = None
    default_slot: str | None = None
    lora_compatibility_notes: str | None = None
    recommended_weight: float | None = None
    key_layout: str | None = None


class LoRARegistryUpdate(BaseModel):
    display_name: str | None = None
    description: str | None = Field(default=None, max_length=DESCRIPTION_FIELD_MAX)  # "" clears it
    content_rating: str | None = None  # override: PG, PG-13, R, X, XXX (nsfw_flag follows unless nsfw_flag is also sent)
    nsfw_flag: bool | None = None  # override: marks the LoRA NSFW or SFW (the rating moves to R or PG-13 to match)
    visibility: str | None = None
    core_video_model: str | None = None
    base_model: str | None = None
    target_partition: str | None = None
    default_slot: str | None = None
    lora_compatibility_notes: str | None = None
    recommended_weight: float | None = None
    key_layout: str | None = None
    is_active: bool | None = None


class LoRARegistryResponse(BaseModel):
    id: str
    name: str
    display_name: str
    description: str | None = None
    architecture: str
    # NOTE: storage_path intentionally excluded per PRD 13.11
    source_url: str | None = None
    hf_repo_id: str | None = None
    civitai_id: str | None = None
    trigger_words: list | None = None
    nsfw_flag: bool
    content_rating: str = "PG"
    rating_source: str = "default"
    has_preview: bool = False
    preview_source: str | None = None
    weight_default: float
    file_size_bytes: int | None = None
    sha256_hash: str | None = None
    added_by: str
    added_at: datetime
    is_active: bool
    visibility: str
    owner_id: str | None = None
    core_video_model: str | None = None
    base_model: str | None = None
    target_partition: str
    default_slot: str
    lora_compatibility_notes: str | None = None
    recommended_weight: float | None = None
    key_layout: str
    converted: bool

    model_config = {"from_attributes": True}


class LoRAMergeRequest(BaseModel):
    keep_id: str
    merge_ids: list[str]


class LoRARegistryListResponse(BaseModel):
    items: list[LoRARegistryResponse]
    total: int
    sfw_count: int = 0  # with the same filters, ignoring the nsfw filter: the numbers on the SFW / NSFW tabs
    nsfw_count: int = 0
    page: int = 1
    page_size: int = 100
    pages: int = 1
