import uuid
from datetime import datetime, timezone

from sqlalchemy import JSON, Boolean, DateTime, Enum, Float, ForeignKey, Integer, String, Text

from sqlalchemy.orm import Mapped, mapped_column

from backend.core_video import CORE_VIDEO_MODELS, VISIBILITY
from backend.database import Base
from backend.models.model_registry import DISPOSITIONS

class LoRARegistry(Base):
    __tablename__ = "lora_registry"

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid.uuid4())
    )
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    display_name: Mapped[str] = mapped_column(String(255), nullable=False)
    # Plain-text "what this LoRA is". NULL = not written yet (the app fills it, see backend/descriptions.py);
    # "" = cleared by the user, never refilled.
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    architecture: Mapped[str] = mapped_column(String(100), nullable=False)
    storage_path: Mapped[str] = mapped_column(Text, nullable=False)
    source_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    hf_repo_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    civitai_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    trigger_words: Mapped[list | None] = mapped_column(JSON, default=list, nullable=False)
    nsfw_flag: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    weight_default: Mapped[float] = mapped_column(Float, default=1.0, nullable=False)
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

    # --- Multi-user library and H3 LoRA metadata (v1.4 A7.2) ---
    visibility: Mapped[str] = mapped_column(
        Enum(*VISIBILITY, name="visibility_enum"), default="global", nullable=False
    )
    owner_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("users.id"), nullable=True)
    core_video_model: Mapped[str | None] = mapped_column(
        Enum(*CORE_VIDEO_MODELS, name="core_video_model_enum"), nullable=True
    )
    base_model: Mapped[str | None] = mapped_column(String(255), nullable=True)
    target_partition: Mapped[str] = mapped_column(
        Enum("fl2va", "ref2va", "both", "n_a", name="lora_partition_enum"), default="n_a", nullable=False
    )
    default_slot: Mapped[str] = mapped_column(
        Enum("stage12", "upscale", "vocal", "general", name="lora_slot_enum"), default="general", nullable=False
    )
    lora_compatibility_notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    recommended_weight: Mapped[float | None] = mapped_column(Float, nullable=True)
    key_layout: Mapped[str] = mapped_column(
        Enum("diffusers", "comfyui", "kohya", "peft", "ai_toolkit", "unknown", name="lora_key_layout_enum"),
        default="unknown",
        nullable=False,
    )
    converted: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    original_disposition: Mapped[str] = mapped_column(
        Enum(*DISPOSITIONS, name="original_disposition_enum"), default="not_applicable", nullable=False
    )
