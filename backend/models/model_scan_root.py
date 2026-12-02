"""ModelScanRoot (PRD addendum v1.4 Section A6.3.3)."""
import uuid
from datetime import datetime, timezone

from sqlalchemy import Boolean, DateTime, Enum, ForeignKey, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from backend.core_video import VISIBILITY
from backend.database import Base


class ModelScanRoot(Base):
    __tablename__ = "model_scan_roots"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    # Server-side path. Shown only to Admin/Engineer who manage roots (A6.3.3).
    path: Mapped[str] = mapped_column(Text, nullable=False)
    visibility_default: Mapped[str] = mapped_column(
        Enum(*VISIBILITY, name="visibility_enum"), default="global", nullable=False
    )
    owner_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("users.id"), nullable=True)
    created_by: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False
    )
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
