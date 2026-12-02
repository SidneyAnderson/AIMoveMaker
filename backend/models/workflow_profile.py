"""WorkflowProfile (PRD addendum v1.4 Section A5.3.1; v1.5 Section B3)."""
import uuid
from datetime import datetime, timezone

from sqlalchemy import JSON, Boolean, DateTime, Enum, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from backend.core_video import CORE_VIDEO_MODELS
from backend.database import Base


class WorkflowProfile(Base):
    __tablename__ = "workflow_profiles"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    profile_key: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)
    display_name: Mapped[str] = mapped_column(String(255), nullable=False)
    core_video_model: Mapped[str] = mapped_column(
        Enum(*CORE_VIDEO_MODELS, name="core_video_model_enum"), nullable=False
    )
    # Internal route names the adapter may execute. Not a UI menu (PROFILE-06).
    supported_modes: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    # [{width, height, megapixels?, label, stage?, is_verified?}]. Empty means v1 defaults only.
    legal_resolutions: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    legal_fps: Mapped[list] = mapped_column(JSON, default=lambda: [24], nullable=False)
    frame_count_rule: Mapped[str] = mapped_column(
        Enum("any", "series_17n_plus_5", "custom", name="frame_count_rule_enum"),
        default="any",
        nullable=False,
    )
    custom_frame_rule: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    blocked_combinations: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    scheduler_schema: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    hides_cfg_scale: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    joint_audio: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    native_audio_hz: Mapped[int | None] = mapped_column(Integer, nullable=True)
    is_verified: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    default_image_model_key: Mapped[str | None] = mapped_column(String(100), nullable=True)
    default_image_edit_model_key: Mapped[str | None] = mapped_column(String(100), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
        nullable=False,
    )
