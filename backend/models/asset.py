import uuid
from datetime import datetime, timezone

from sqlalchemy import Boolean, DateTime, Enum, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from backend.database import Base


class Asset(Base):
    __tablename__ = "assets"

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid.uuid4())
    )
    project_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("projects.id", ondelete="CASCADE"), nullable=False
    )
    job_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("jobs.id"), nullable=True
    )
    type: Mapped[str] = mapped_column(
        Enum("image", "video", "audio", name="asset_type_enum"), nullable=False
    )
    subtype: Mapped[str] = mapped_column(
        Enum(
            "still", "i2i", "inpaint", "outpaint", "controlnet_frame",
            "clip", "interpolated", "v2v",
            "music", "sfx", "tts", "lipsync",
            "export",
            # v1.4 A8.4 (Phase 3)
            "preview", "dialogue", "continuation", "upscaled", "first_frame", "last_frame",
            name="asset_subtype_enum",
        ),
        nullable=False,
    )
    storage_path: Mapped[str] = mapped_column(Text, nullable=False)
    mime_type: Mapped[str] = mapped_column(String(100), nullable=False)
    width: Mapped[int | None] = mapped_column(Integer, nullable=True)
    height: Mapped[int | None] = mapped_column(Integer, nullable=True)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    file_size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    # v1.6 C6-06: set when the file was rendered at a withdrawn size. The file itself is not rewritten.
    needs_rerender: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0", nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        nullable=False,
    )

    # Relationships
    project = relationship("Project", back_populates="assets")
