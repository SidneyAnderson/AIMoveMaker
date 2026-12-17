import uuid
from datetime import datetime, timezone

from sqlalchemy import JSON, Boolean, DateTime, Enum, Float, ForeignKey, Integer, String, Text

from sqlalchemy.orm import Mapped, mapped_column, relationship

from backend.core_video import CORE_OPERATIONS, VIDEO_MODES
from backend.database import Base

class VideoClip(Base):
    __tablename__ = "video_clips"

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid.uuid4())
    )
    track_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("tracks.id", ondelete="CASCADE"), nullable=False
    )
    start_ms: Mapped[int] = mapped_column(Integer, nullable=False)
    end_ms: Mapped[int] = mapped_column(Integer, nullable=False)
    order: Mapped[int] = mapped_column(Integer, nullable=False)
    source_asset_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("assets.id"), nullable=True
    )
    output_asset_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("assets.id"), nullable=True
    )
    job_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("jobs.id"), nullable=True
    )
    render_state: Mapped[str] = mapped_column(
        Enum("unrendered", "rendering", "done", "error", name="render_state_enum"),
        default="unrendered",
        nullable=False,
    )
    # Internal route actually executed; set by the adapter, never by the client (v1.4 A8.4).
    mode: Mapped[str] = mapped_column(
        Enum(*VIDEO_MODES, name="video_mode_enum"),
        default="i2v",
        nullable=False,
    )
    # User-facing operation (v1.4 A19). Required on clips created after Phase 1.
    core_operation: Mapped[str | None] = mapped_column(
        Enum(*CORE_OPERATIONS, name="core_operation_enum"), nullable=True
    )
    reference_asset_ids: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    first_frame_asset_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("assets.id"), nullable=True
    )
    last_frame_asset_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("assets.id"), nullable=True
    )
    force_audio_asset_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("assets.id"), nullable=True
    )
    force_audio_mode: Mapped[str] = mapped_column(
        Enum("off", "mux_only", "latent_lock", name="force_audio_mode_enum"), default="off", nullable=False
    )
    video_shift: Mapped[float | None] = mapped_column(Float, nullable=True)
    audio_shift: Mapped[float | None] = mapped_column(Float, nullable=True)
    output_audio_asset_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("assets.id"), nullable=True
    )
    # Edit part of shot: in/out range in ms within the source shot (A19.1).
    # Timeline editing (December 13, 2026): where playback starts inside the rendered file, and the shot's own
    # sound in the mix. A head trim or a split moves source_in_ms; the file is never cut.
    source_in_ms: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    volume: Mapped[float] = mapped_column(Float, default=1.0, server_default="1.0", nullable=False)
    fade_in_ms: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    fade_out_ms: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    edit_in_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    edit_out_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    model_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("model_registry.id"), nullable=True
    )
    lora_stack: Mapped[list | None] = mapped_column(JSON, default=list, nullable=False)
    positive_prompt: Mapped[str | None] = mapped_column(Text, nullable=True)
    negative_prompt: Mapped[str | None] = mapped_column(Text, nullable=True)
    seed: Mapped[int] = mapped_column(Integer, default=-1, nullable=False)
    frames: Mapped[int | None] = mapped_column(Integer, nullable=True)
    fps: Mapped[int | None] = mapped_column(Integer, nullable=True)
    motion_strength: Mapped[float | None] = mapped_column(Float, nullable=True)
    steps: Mapped[int | None] = mapped_column(Integer, nullable=True)
    cfg_scale: Mapped[float | None] = mapped_column(Float, nullable=True)
    params: Mapped[dict | None] = mapped_column(JSON, default=dict, nullable=False)

    # Phase 4 (Note v1.0 N1, N2): structured H3 prompt (committed and draft buffers) and RefMods.
    structured_prompt_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    structured_prompt_draft_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    refmods_json: Mapped[list | None] = mapped_column(JSON, nullable=True)

    # Phase 3: Seed Hunter previews, Stage 2 and continuation lineage (v1.4 A9.5).
    preview_seed_base: Mapped[int | None] = mapped_column(Integer, nullable=True)        # a in a, a+1000, a+2000
    preview_asset_ids: Mapped[list | None] = mapped_column(JSON, default=list, nullable=True)
    promoted_preview_index: Mapped[int | None] = mapped_column(Integer, nullable=True)
    stage2_seed: Mapped[int | None] = mapped_column(Integer, nullable=True)
    stage1_cache_key: Mapped[str | None] = mapped_column(String(255), nullable=True)   # server side, never in API
    continuation_of_clip_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("video_clips.id"), nullable=True
    )
    overlap_frames: Mapped[int | None] = mapped_column(Integer, nullable=True)           # 5, 22, 39 or 56
    extension_index: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    drift_ack: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0", nullable=False)
    stale: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0", nullable=False)

    # Phase 5 seam finishing (v1.4 A10.2.1).
    seam_grade: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    seam_transition: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    cadence_limit_enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0", nullable=False)
    spatial_upscale: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    seam_grade_required: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0", nullable=False)
    # v1.6 C6-06: the rendered media is a withdrawn size and should be rendered again. The file is unchanged.
    needs_rerender: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0", nullable=False)
    # v1.6 C2-04: characters this shot names, in order. Subject/Picture mapping is stored on the job route_trace.
    character_ids: Mapped[list | None] = mapped_column(JSON, nullable=True)
    # Incremental re-render: the input hash and inputs the current output was rendered from (stale detection).
    rendered_input_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    rendered_inputs: Mapped[dict | None] = mapped_column(JSON, nullable=True)

    @property
    def stage1_cached(self) -> bool:
        return bool(self.stage1_cache_key)

    # ControlNet
    cn_enabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    cn_type: Mapped[str | None] = mapped_column(
        Enum("depth", "canny", "pose", "reference", name="cn_type_enum", create_constraint=False),
        nullable=True,
    )
    cn_control_asset_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("assets.id"), nullable=True
    )
    cn_strength: Mapped[float | None] = mapped_column(Float, nullable=True)
    cn_start_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    cn_end_pct: Mapped[float | None] = mapped_column(Float, nullable=True)

    # RIFE
    rife_enabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    rife_multiplier: Mapped[str] = mapped_column(
        Enum("2x", "4x", name="rife_multiplier_enum"), default="2x", nullable=False
    )
    scene_cut_detect: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    interp_blend_mode: Mapped[str | None] = mapped_column(String(50), nullable=True)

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
    track = relationship("Track", back_populates="video_clips")
    model = relationship("ModelRegistry", foreign_keys=[model_id])
