"""Timed text overlays (callouts and title cards) burned into the export (trailer feature 2)."""
import uuid
from datetime import datetime, timezone

from sqlalchemy import JSON, DateTime, Float, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from backend.database import Base

POSITIONS = ("top", "upper_third", "center", "lower_third", "bottom", "top_left", "top_right", "bottom_left",
             "bottom_right", "custom")


class TextOverlay(Base):
    __tablename__ = "text_overlays"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    project_id: Mapped[str] = mapped_column(String(36), ForeignKey("projects.id", ondelete="CASCADE"), nullable=False,
                                            index=True)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    start_ms: Mapped[int] = mapped_column(Integer, nullable=False)
    duration_ms: Mapped[int] = mapped_column(Integer, nullable=False)
    position: Mapped[str] = mapped_column(String(32), default="lower_third", nullable=False)
    x: Mapped[float | None] = mapped_column(Float, nullable=True)   # custom position, 0..1 of the frame (centre)
    y: Mapped[float | None] = mapped_column(Float, nullable=True)
    style: Mapped[dict | None] = mapped_column(JSON, default=dict, nullable=True)
    fade_in_ms: Mapped[int] = mapped_column(Integer, default=250, nullable=False)
    fade_out_ms: Mapped[int] = mapped_column(Integer, default=250, nullable=False)
    kind: Mapped[str] = mapped_column(String(32), default="callout", nullable=False)  # callout / title / caption
    source: Mapped[str] = mapped_column(String(32), default="manual", nullable=False)  # manual / script_import
    enabled: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc), nullable=False)


class ProjectMix(Base):
    """Per-project export mix (trailer feature 1): the clips' own sound level and music ducking under VO."""
    __tablename__ = "project_mix"

    project_id: Mapped[str] = mapped_column(String(36), ForeignKey("projects.id", ondelete="CASCADE"),
                                            primary_key=True)
    clip_audio_gain_db: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    clip_audio_muted: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    music_duck_db: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc), nullable=False)
