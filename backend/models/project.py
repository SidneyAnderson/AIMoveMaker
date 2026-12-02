import uuid
from datetime import datetime, timezone

from sqlalchemy import DateTime, Enum, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from backend.core_video import CORE_VIDEO_MODELS, H3_BASE_VARIANTS
from backend.database import Base


class Project(Base):
    __tablename__ = "projects"

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid.uuid4())
    )
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    state: Mapped[str] = mapped_column(
        Enum(
            "draft",
            "creative_active",
            "pending_handoff",
            "eng_active",
            "pending_return",
            "completed",
            name="project_state_enum",
        ),
        default="draft",
        nullable=False,
    )
    created_by: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id"), nullable=False
    )
    global_negative_prompt: Mapped[str | None] = mapped_column(Text, nullable=True)
    auto_save_interval_s: Mapped[int | None] = mapped_column(Integer, nullable=True)
    fps: Mapped[int] = mapped_column(Integer, default=24, nullable=False)
    resolution_w: Mapped[int] = mapped_column(Integer, default=1280, nullable=False)
    resolution_h: Mapped[int] = mapped_column(Integer, default=720, nullable=False)
    # Core video family lock (PROFILE-01/02). Required for new projects; null only on projects created before
    # Phase 1, which stay "unassigned" until an Admin assigns them once (v1.5 B2-04).
    core_video_model: Mapped[str | None] = mapped_column(
        Enum(*CORE_VIDEO_MODELS, name="core_video_model_enum"), nullable=True
    )
    workflow_profile_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("workflow_profiles.id"), nullable=True
    )
    # Which converted H3 base checkpoint pair the adapter loads (v1.5 B2-02).
    h3_base_variant: Mapped[str | None] = mapped_column(
        Enum(*H3_BASE_VARIANTS, name="h3_base_variant_enum"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
        nullable=False,
    )

    # Relationships
    members = relationship("ProjectMember", back_populates="project", cascade="all, delete-orphan")
    storyboard = relationship("Storyboard", back_populates="project", uselist=False, cascade="all, delete-orphan")
    timeline = relationship("Timeline", back_populates="project", uselist=False, cascade="all, delete-orphan")
    handoffs = relationship("HandoffRecord", back_populates="project", cascade="all, delete-orphan")
    snapshots = relationship("Snapshot", back_populates="project", cascade="all, delete-orphan")
    assets = relationship("Asset", back_populates="project", cascade="all, delete-orphan")
    batches = relationship("Batch", back_populates="project", cascade="all, delete-orphan")
    workflow_profile = relationship("WorkflowProfile", lazy="joined")

    @property
    def workflow_profile_key(self) -> str | None:
        return self.workflow_profile.profile_key if self.workflow_profile else None

    @property
    def workflow_profile_display_name(self) -> str | None:
        return self.workflow_profile.display_name if self.workflow_profile else None
