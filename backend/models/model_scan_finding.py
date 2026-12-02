"""One artifact found by a library scan (v1.4 LIB-03, LIB-04). Offered for registration or import, never run."""
import uuid
from datetime import datetime, timezone

from sqlalchemy import BigInteger, DateTime, Enum, Float, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from backend.database import Base

FINDING_LAYOUTS = ("standard_diffusers", "comfyui_packed", "comfyui_quant", "lora", "companion", "unknown")


class ModelScanFinding(Base):
    __tablename__ = "model_scan_findings"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    scan_job_id: Mapped[str] = mapped_column(String(36), ForeignKey("jobs.id", ondelete="CASCADE"), nullable=False)
    root_id: Mapped[str] = mapped_column(String(36), ForeignKey("model_scan_roots.id"), nullable=False)
    path: Mapped[str] = mapped_column(Text, nullable=False)  # server-side only
    relative_path: Mapped[str] = mapped_column(Text, nullable=False)
    size_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    mtime: Mapped[float | None] = mapped_column(Float, nullable=True)
    detected_layout: Mapped[str] = mapped_column(
        Enum(*FINDING_LAYOUTS, name="finding_layout_enum"), nullable=False
    )
    role: Mapped[str | None] = mapped_column(String(50), nullable=True)
    quant_format: Mapped[str | None] = mapped_column(String(20), nullable=True)
    tensor_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    registered_model_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("model_registry.id"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False
    )
