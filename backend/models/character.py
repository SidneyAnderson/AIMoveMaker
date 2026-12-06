"""Character and CharacterLoRA (PRD addendum v1.6 Section C2)."""
import uuid
from datetime import datetime, timezone

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from backend.database import Base


class Character(Base):
    """Project character when project_id is set; library character when it is null."""

    __tablename__ = "characters"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    project_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("projects.id", ondelete="CASCADE"), nullable=True)
    owner_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"), nullable=False)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str] = mapped_column(Text, default="", nullable=False)
    portrait_asset_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("assets.id"), nullable=True)
    identity_notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc), nullable=False)

    loras = relationship("CharacterLoRA", back_populates="character", cascade="all, delete-orphan")


class CharacterLoRA(Base):
    """One LoRA link. At most one keeper per character per base_model."""

    __tablename__ = "character_loras"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    character_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("characters.id", ondelete="CASCADE"), nullable=False)
    lora_id: Mapped[str] = mapped_column(String(36), ForeignKey("lora_registry.id"), nullable=False)
    trigger: Mapped[str] = mapped_column(String(255), nullable=False)
    strength: Mapped[float] = mapped_column(Float, default=1.0, nullable=False)
    seed: Mapped[int | None] = mapped_column(Integer, nullable=True)
    is_keeper: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    verified_sample_asset_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("assets.id"), nullable=True)
    known_issues: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Copied from the LoRA row so the keeper constraint can be one index (C2-02).
    base_model: Mapped[str] = mapped_column(String(255), default="", nullable=False)

    character = relationship("Character", back_populates="loras")
