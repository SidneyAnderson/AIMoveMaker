import uuid
from datetime import datetime, timezone

from sqlalchemy import JSON, Boolean, DateTime, Enum, ForeignKey, Integer, String, Text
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
    # Asset library (save/load, December 7, 2026): version and lineage of every generated or uploaded file.
    version: Mapped[int] = mapped_column(Integer, default=1, server_default="1", nullable=False)
    parent_asset_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    lineage: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    thumbnail_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    label: Mapped[str | None] = mapped_column(String(255), nullable=True)
    origin: Mapped[str] = mapped_column(String(20), default="generated", server_default="generated", nullable=False)
    entity_type: Mapped[str | None] = mapped_column(String(20), nullable=True)
    entity_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    input_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        nullable=False,
    )

    # Relationships
    project = relationship("Project", back_populates="assets")
