import uuid
from datetime import datetime, timezone

from sqlalchemy import JSON, Boolean, DateTime, Enum, Float, ForeignKey, Integer, String, Text

from sqlalchemy.orm import Mapped, mapped_column

from backend.core_video import CORE_VIDEO_MODELS, H3_BASE_VARIANTS, H3_PARTITIONS, VISIBILITY
from backend.database import Base

LAYOUTS = ("standard_diffusers", "comfyui_packed", "comfyui_quant", "unknown")
DISPOSITIONS = ("pending", "deleted", "kept_moved", "kept_in_place", "not_applicable")

class ModelRegistry(Base):
    __tablename__ = "model_registry"

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid.uuid4())
    )
    name: Mapped[str] = mapped_column(String(255), unique=True, nullable=False)
    display_name: Mapped[str] = mapped_column(String(255), nullable=False)
    # Plain-text "what this is and when the app uses it". NULL = not written yet (the app fills it, see
    # backend/descriptions.py); "" = cleared by the user, never refilled.
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    type: Mapped[str] = mapped_column(
        Enum("image", "video", "audio", name="model_type_enum"), nullable=False
    )
    architecture: Mapped[str] = mapped_column(String(100), nullable=False)
    version: Mapped[str | None] = mapped_column(String(50), nullable=True)
    vram_floor_mb: Mapped[int] = mapped_column(Integer, nullable=False)
    vram_recommended_mb: Mapped[int] = mapped_column(Integer, nullable=False)
    supports_cpu_offload: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    supports_fp8: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    supports_fp16: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    min_compute_capability: Mapped[str | None] = mapped_column(String(10), nullable=True)
    param_schema: Mapped[dict | None] = mapped_column(JSON, default=dict, nullable=False)
    compatible_lora_architectures: Mapped[list | None] = mapped_column(
        JSON, default=list, nullable=False
    )
    lora_weight_min: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    lora_weight_max: Mapped[float] = mapped_column(Float, default=2.0, nullable=False)
    max_lora_stack_size: Mapped[int] = mapped_column(Integer, default=5, nullable=False)
    storage_path: Mapped[str] = mapped_column(Text, nullable=False)
    source_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    hf_repo_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    civitai_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    file_size_bytes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    sha256_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    added_by: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id"), nullable=False
    )
    added_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        nullable=False,
    )
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    # --- Multi-user library (v1.4 A4.4, A6.3.1) ---
    visibility: Mapped[str] = mapped_column(
        Enum(*VISIBILITY, name="visibility_enum"), default="global", nullable=False
    )
    owner_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("users.id"), nullable=True)
    core_video_model: Mapped[str | None] = mapped_column(
        Enum(*CORE_VIDEO_MODELS, name="core_video_model_enum"), nullable=True
    )
    base_model: Mapped[str | None] = mapped_column(String(255), nullable=True)
    role: Mapped[str] = mapped_column(
        Enum("generator", "text_encoder", "video_vae", "audio_vae", "latent_upscaler", "other",
             "asr", "aligner", "tts", "segmenter", "upscaler",
             name="model_role_enum"),
        default="generator",
        nullable=False,
    )
    layout: Mapped[str] = mapped_column(
        Enum(*LAYOUTS, name="model_layout_enum"), default="standard_diffusers", nullable=False
    )
    quant_format: Mapped[str | None] = mapped_column(
        Enum("bf16", "fp16", "fp8", "nvfp4", "other", name="quant_format_enum"), nullable=True
    )
    lora_compatibility_notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Roles (or model ids) this checkpoint needs to generate (LIB-05), e.g. ["text_encoder", "video_vae", "audio_vae"].
    companion_requirements: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    source_layout: Mapped[str | None] = mapped_column(
        Enum(*LAYOUTS, name="model_layout_enum"), nullable=True
    )
    source_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    import_job_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("jobs.id"), nullable=True)
    original_disposition: Mapped[str] = mapped_column(
        Enum(*DISPOSITIONS, name="original_disposition_enum"), default="not_applicable", nullable=False
    )
    original_archive_path: Mapped[str | None] = mapped_column(Text, nullable=True)  # server-side only

    # --- Shipped pack and Phase 0 measurements (v1.4 A18.4, v1.5 B2-06) ---
    machine_key: Mapped[str | None] = mapped_column(String(100), unique=True, nullable=True)
    h3_partition: Mapped[str | None] = mapped_column(
        Enum(*H3_PARTITIONS, name="h3_partition_enum"), nullable=True
    )
    h3_base_variant: Mapped[str | None] = mapped_column(
        Enum(*H3_BASE_VARIANTS, name="h3_base_variant_enum"), nullable=True
    )
    fits_target_vram: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    peak_vram_gb: Mapped[float | None] = mapped_column(Float, nullable=True)
    load_time_sec: Mapped[float | None] = mapped_column(Float, nullable=True)
    phase0_result: Mapped[str | None] = mapped_column(String(255), nullable=True)
    license_spdx_or_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    license_authorization_status: Mapped[str] = mapped_column(
        Enum("not_required", "required_missing", "recorded", name="license_auth_status_enum"),
        default="not_required",
        nullable=False,
    )
    image_role: Mapped[str | None] = mapped_column(
        Enum("t2i", "edit", "both", "training_base", name="image_role_enum"), nullable=True
    )
    # v1.6 C6: sizes this checkpoint may be asked to render. Empty means the row has no whitelist yet.
    allowed_resolutions: Mapped[list | None] = mapped_column(JSON, nullable=True)
