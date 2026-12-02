"""ModelImport (PRD addendum v1.4 Section A6.3.2): one Import Model run, from intake to disposition."""
import uuid
from datetime import datetime, timezone

from sqlalchemy import JSON, Boolean, DateTime, Enum, ForeignKey, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from backend.database import Base

IMPORT_STATUSES = ("staged", "detecting", "converting", "quantizing", "safety_gate", "awaiting_disposition",
                   "registered", "failed", "cancelled")
IMPORT_LAYOUTS = ("standard_diffusers", "comfyui_packed", "comfyui_quant", "lora", "unknown")


class ModelImport(Base):
    __tablename__ = "model_imports"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    job_id: Mapped[str] = mapped_column(String(36), ForeignKey("jobs.id"), nullable=False)
    imported_by: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"), nullable=False)
    source: Mapped[str] = mapped_column(Enum("civitai", "local", "huggingface", name="import_source_enum"),
                                        nullable=False)
    source_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    civitai_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    civitai_version_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    local_path: Mapped[str | None] = mapped_column(Text, nullable=True)  # server-side only (the original)
    detected_layout: Mapped[str | None] = mapped_column(Enum(*IMPORT_LAYOUTS, name="import_layout_enum"),
                                                        nullable=True)
    target_quant: Mapped[str] = mapped_column(Enum("fp8", "nvfp4", "none", name="import_target_quant_enum"),
                                              default="none", nullable=False)
    target_runtime: Mapped[str] = mapped_column(Enum("diffusers", "sglang", name="import_runtime_enum"),
                                                default="diffusers", nullable=False)
    status: Mapped[str] = mapped_column(Enum(*IMPORT_STATUSES, name="import_status_enum"), default="staged",
                                        nullable=False)
    model_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("model_registry.id"), nullable=True)
    lora_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("lora_registry.id"), nullable=True)
    gate_passed: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    gate_log: Mapped[str | None] = mapped_column(Text, nullable=True)  # no secrets
    error_code: Mapped[str | None] = mapped_column(String(100), nullable=True)
    # Request options and intake metadata kept after the original is gone (IMPORT-16): name, display_name,
    # visibility, core_video_model, lora_compatibility_notes, civitai file name / author notes, header summary.
    options: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    source_metadata: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    artifact_path: Mapped[str | None] = mapped_column(Text, nullable=True)  # converted artifact, server-side only
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc), nullable=False
    )
