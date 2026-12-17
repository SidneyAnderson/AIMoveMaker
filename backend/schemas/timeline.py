"""Timeline, track, video clip, and audio clip schemas."""
from datetime import datetime

from pydantic import BaseModel


# --- Timeline ---

class TimelineUpdate(BaseModel):
    duration_ms: int | None = None
    fps: int | None = None
    resolution_w: int | None = None
    resolution_h: int | None = None


class TimelineResponse(BaseModel):
    id: str
    project_id: str
    duration_ms: int
    fps: int
    resolution_w: int
    resolution_h: int
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


# --- Tracks ---

class TrackCreate(BaseModel):
    type: str  # video, audio, controlnet
    name: str


class TrackUpdate(BaseModel):
    name: str | None = None
    order: int | None = None
    muted: bool | None = None
    locked: bool | None = None
    visible: bool | None = None


class TrackResponse(BaseModel):
    id: str
    timeline_id: str
    type: str
    name: str
    order: int
    muted: bool
    locked: bool
    visible: bool

    model_config = {"from_attributes": True}


class TrackListResponse(BaseModel):
    items: list[TrackResponse]
    total: int
    page: int = 1
    page_size: int = 100
    pages: int = 1


# --- Video Clips ---

class VideoClipCreate(BaseModel):
    track_id: str
    start_ms: int
    end_ms: int
    source_asset_id: str | None = None
    mode: str | None = None
    model_id: str | None = None
    lora_stack: list | None = None
    positive_prompt: str | None = None
    negative_prompt: str | None = None
    seed: int = -1
    frames: int | None = None
    fps: int | None = None
    motion_strength: float | None = None
    steps: int | None = None
    cfg_scale: float | None = None
    params: dict | None = None
    cn_enabled: bool = False
    cn_type: str | None = None
    cn_control_asset_id: str | None = None
    cn_strength: float | None = None
    cn_start_pct: float | None = None
    cn_end_pct: float | None = None
    rife_enabled: bool = False
    rife_multiplier: str = "2x"
    scene_cut_detect: bool = True
    # v1.4 A8.4 / A19: user-facing operation and its inputs. `mode` is an internal route set by the adapter.
    core_operation: str | None = None
    reference_asset_ids: list[str] | None = None
    first_frame_asset_id: str | None = None
    last_frame_asset_id: str | None = None
    force_audio_asset_id: str | None = None
    force_audio_mode: str | None = None
    video_shift: float | None = None
    audio_shift: float | None = None
    edit_in_ms: int | None = None
    edit_out_ms: int | None = None
    structured_prompt_json: dict | None = None
    structured_prompt_draft_json: dict | None = None
    refmods_json: list | None = None
    seam_grade: dict | None = None
    seam_transition: dict | None = None
    cadence_limit_enabled: bool | None = None
    spatial_upscale: dict | None = None
    # Audit P0 items 2 and 3 (December 7, 2026): the keyframe the shot is made from (its selected still becomes the
    # first frame), the characters the shot names (two or more route to Ref2VA keep_consistent, PR #27) and the
    # per-shot override of that default ("fl2va").
    keyframe_id: str | None = None
    character_ids: list[str] | None = None
    multi_character_route: str | None = None


class VideoClipUpdate(BaseModel):
    track_id: str | None = None
    start_ms: int | None = None
    end_ms: int | None = None
    order: int | None = None
    source_in_ms: int | None = None
    volume: float | None = None
    fade_in_ms: int | None = None
    fade_out_ms: int | None = None
    source_asset_id: str | None = None
    mode: str | None = None
    model_id: str | None = None
    lora_stack: list | None = None
    positive_prompt: str | None = None
    negative_prompt: str | None = None
    seed: int | None = None
    frames: int | None = None
    fps: int | None = None
    motion_strength: float | None = None
    steps: int | None = None
    cfg_scale: float | None = None
    params: dict | None = None
    cn_enabled: bool | None = None
    cn_type: str | None = None
    cn_control_asset_id: str | None = None
    cn_strength: float | None = None
    cn_start_pct: float | None = None
    cn_end_pct: float | None = None
    rife_enabled: bool | None = None
    rife_multiplier: str | None = None
    scene_cut_detect: bool | None = None
    # v1.4 A8.4 / A19: user-facing operation and its inputs. `mode` is an internal route set by the adapter.
    core_operation: str | None = None
    reference_asset_ids: list[str] | None = None
    first_frame_asset_id: str | None = None
    last_frame_asset_id: str | None = None
    force_audio_asset_id: str | None = None
    force_audio_mode: str | None = None
    video_shift: float | None = None
    audio_shift: float | None = None
    edit_in_ms: int | None = None
    edit_out_ms: int | None = None
    structured_prompt_json: dict | None = None
    structured_prompt_draft_json: dict | None = None
    refmods_json: list | None = None
    seam_grade: dict | None = None
    seam_transition: dict | None = None
    cadence_limit_enabled: bool | None = None
    spatial_upscale: dict | None = None
    # Audit P0 items 2 and 3 (December 7, 2026): the keyframe the shot is made from (its selected still becomes the
    # first frame), the characters the shot names (two or more route to Ref2VA keep_consistent, PR #27) and the
    # per-shot override of that default ("fl2va").
    keyframe_id: str | None = None
    character_ids: list[str] | None = None
    multi_character_route: str | None = None


class VideoClipResponse(BaseModel):
    id: str
    track_id: str
    start_ms: int
    end_ms: int
    order: int
    source_in_ms: int = 0
    volume: float = 1.0
    fade_in_ms: int = 0
    fade_out_ms: int = 0
    source_asset_id: str | None = None
    output_asset_id: str | None = None
    job_id: str | None = None
    render_state: str
    mode: str | None = None  # omitted for Creative / Viewer (CORE-03)
    model_id: str | None = None
    lora_stack: list | None = None
    positive_prompt: str | None = None
    negative_prompt: str | None = None
    seed: int
    frames: int | None = None
    fps: int | None = None
    motion_strength: float | None = None
    steps: int | None = None
    cfg_scale: float | None = None
    params: dict | None = None
    cn_enabled: bool
    cn_type: str | None = None
    cn_control_asset_id: str | None = None
    cn_strength: float | None = None
    cn_start_pct: float | None = None
    cn_end_pct: float | None = None
    rife_enabled: bool
    rife_multiplier: str
    scene_cut_detect: bool
    interp_blend_mode: str | None = None
    core_operation: str | None = None
    reference_asset_ids: list | None = None
    first_frame_asset_id: str | None = None
    last_frame_asset_id: str | None = None
    force_audio_asset_id: str | None = None
    force_audio_mode: str | None = None
    video_shift: float | None = None
    audio_shift: float | None = None
    output_audio_asset_id: str | None = None
    edit_in_ms: int | None = None
    edit_out_ms: int | None = None
    # v1.4 A9.5. stage1_cache_key stays server side; stage1_cached is returned instead.
    preview_seed_base: int | None = None
    preview_asset_ids: list | None = None
    promoted_preview_index: int | None = None
    stage2_seed: int | None = None
    stage1_cached: bool = False
    continuation_of_clip_id: str | None = None
    overlap_frames: int | None = None
    extension_index: int = 0
    drift_ack: bool = False
    stale: bool = False
    created_at: datetime
    updated_at: datetime
    structured_prompt_json: dict | None = None
    structured_prompt_draft_json: dict | None = None
    refmods_json: list | None = None
    seam_grade: dict | None = None
    seam_transition: dict | None = None
    cadence_limit_enabled: bool = False
    spatial_upscale: dict | None = None
    seam_grade_required: bool = False
    needs_rerender: bool = False
    character_ids: list | None = None

    model_config = {"from_attributes": True}


class VideoClipListResponse(BaseModel):
    items: list[VideoClipResponse]
    total: int
    page: int = 1
    page_size: int = 100
    pages: int = 1


# --- Audio Clips ---

class AudioClipCreate(BaseModel):
    track_id: str
    start_ms: int
    end_ms: int
    subtype: str  # music, sfx, tts, lipsync
    prompt: str | None = None
    model_id: str | None = None
    model_source: str = "local"
    api_provider: str | None = None
    params: dict | None = None
    volume: float = 1.0
    trim_in_ms: int = 0
    fade_in_ms: int = 0
    fade_out_ms: int = 0
    pan: float = 0.0
    loop: bool = False
    sync_to_asset_id: str | None = None
    sync_mode: str = "free"


class AudioClipUpdate(BaseModel):
    track_id: str | None = None
    start_ms: int | None = None
    end_ms: int | None = None
    order: int | None = None
    trim_in_ms: int | None = None
    subtype: str | None = None
    prompt: str | None = None
    model_id: str | None = None
    model_source: str | None = None
    api_provider: str | None = None
    params: dict | None = None
    volume: float | None = None
    fade_in_ms: int | None = None
    fade_out_ms: int | None = None
    pan: float | None = None
    loop: bool | None = None
    sync_to_asset_id: str | None = None
    sync_mode: str | None = None


class AudioClipResponse(BaseModel):
    id: str
    track_id: str
    start_ms: int
    end_ms: int
    order: int
    output_asset_id: str | None = None
    job_id: str | None = None
    render_state: str
    subtype: str
    prompt: str | None = None
    model_id: str | None = None
    model_source: str
    api_provider: str | None = None
    params: dict | None = None
    volume: float
    trim_in_ms: int = 0
    fade_in_ms: int
    fade_out_ms: int
    pan: float
    loop: bool
    sync_to_asset_id: str | None = None
    sync_mode: str
    dialogue_cloned: bool = False
    forced_latent: bool = False
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class AudioClipListResponse(BaseModel):
    items: list[AudioClipResponse]
    total: int
    page: int = 1
    page_size: int = 100
    pages: int = 1
