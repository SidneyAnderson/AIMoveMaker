"""Core-operation routing contract (PRD addendum v1.4 Section A19; BUILD_GUIDE Phase 1; v1.5 B1-03).

The user-facing video contract is the five CoreOperation values. A FamilyAdapter turns an operation plus a
ShotRequest into an internal route (RouteTrace) and, from Phase 3 on, runs it. Internal route names never reach
Creative or Viewer payloads (CORE-03); callers redact `RouteTrace` and `mode` for those roles.
"""
from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Protocol, runtime_checkable

from backend.core_video import CORE_OPERATIONS, INTERNAL_ROUTE_NAMES


class CoreOperation(str, Enum):
    generate_shot = "generate_shot"
    continue_shot = "continue_shot"
    edit_shot = "edit_shot"
    keep_consistent = "keep_consistent"
    restore_refine = "restore_refine"


assert tuple(o.value for o in CoreOperation) == CORE_OPERATIONS


class RoutingError(Exception):
    """A request the router refuses, carrying the addendum error_code (A8.7, A19.1)."""

    def __init__(self, error_code: str, message: str, detail: dict | None = None):
        super().__init__(message)
        self.error_code = error_code
        self.message = message
        self.detail = detail or {}


class EngineNotReady(RoutingError):
    """The family's engine is not implemented yet (H3 video lands in Phase 3)."""


def parse_core_operation(value: str | None) -> CoreOperation:
    """CORE-01: only the five values are accepted; internal route names are rejected by name."""
    if value in CORE_OPERATIONS:
        return CoreOperation(value)
    hint = " Internal route names are not operations." if value in INTERNAL_ROUTE_NAMES else ""
    raise RoutingError("unknown_core_operation",
                       f"Unknown core operation '{value}'. Use one of {list(CORE_OPERATIONS)}.{hint}")


@dataclass
class ShotRequest:
    """What the user supplied for one operation (A19.1 table). Asset ids are project assets."""
    project_id: str
    base_variant: str | None = None
    prompt: str | None = None
    first_frame_asset_id: str | None = None   # Generate from a keyframe
    last_frame_asset_id: str | None = None    # optional end keyframe
    source_asset_id: str | None = None        # source shot for continue / edit / restore / optional for consistency
    edit_in_ms: int | None = None
    edit_out_ms: int | None = None
    reference_asset_ids: list[str] = field(default_factory=list)  # ordered (GEN-06)
    lora_stack: list[dict] = field(default_factory=list)
    width: int | None = None
    height: int | None = None
    frames: int | None = None
    fps: int | None = None
    seed: int | None = None
    clip_id: str | None = None                # the VideoClip the result is written to (Phase 3)
    steps: int | None = None                  # override of the base variant's default steps
    # Operation options (Phase 3): previews (Seed Hunter count), overlap_frames (continue), upscale_factor and
    # rife_multiplier (restore_refine), voice_reference_asset_id (dialogue clone, Ref2VA audio reference).
    options: dict = field(default_factory=dict)


@dataclass
class RouteTrace:
    """CORE-06: what ran. Stored on the Job; omitted from Creative/Viewer payloads."""
    tool_id: str
    native: bool
    phase0_gate: str | None = None
    fallback_reason: str | None = None
    mode: str | None = None          # internal route written to VideoClip.mode
    partition: str | None = None     # H3: fl2va | ref2va
    base_variant: str | None = None  # H3: turbo4 | turbo8 | quality (v1.5 B2-03)
    steps: int | None = None
    # v1.6: subject/picture map, warnings, resize. Empty for routes that do not use it.
    extra: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        data = asdict(self)
        if not data.get("extra"):
            data.pop("extra", None)
        return data


@dataclass
class RenderedFile:
    """One file a run produced, before it becomes an Asset row."""
    path: str
    kind: str = "video"              # video | image | audio
    role: str = "output"             # output | preview | still
    subtype: str = "clip"            # Asset.subtype: clip, preview, continuation, upscaled, first_frame, last_frame
    seed: int | None = None
    width: int | None = None
    height: int | None = None
    duration_ms: int | None = None


@dataclass
class RouteResult:
    trace: RouteTrace
    output_asset_ids: list[str] = field(default_factory=list)
    files: list[RenderedFile] = field(default_factory=list)
    metrics: dict = field(default_factory=dict)   # peak_reserved_gb, render_s, load_s, frames, ...


@runtime_checkable
class FamilyAdapter(Protocol):
    family: str

    def plan(self, operation: CoreOperation, request: ShotRequest) -> RouteTrace:
        """Validate the request for the operation and choose the internal route (native or fallback)."""
        ...

    def run(self, operation: CoreOperation, request: ShotRequest, ctx=None) -> RouteResult:
        """Execute the planned route on the GPU worker (Phase 3). ctx carries the session, job and output dir."""
        ...


def require_inputs(operation: CoreOperation, request: ShotRequest) -> None:
    """A8.7 `source_asset_required`, the same on every family."""
    missing = None
    if operation in (CoreOperation.continue_shot, CoreOperation.edit_shot, CoreOperation.restore_refine) \
            and not request.source_asset_id:
        missing = "a source shot"
    elif operation is CoreOperation.edit_shot and (
            request.edit_in_ms is None or request.edit_out_ms is None or request.edit_out_ms <= request.edit_in_ms):
        missing = "an in/out range (edit_in_ms < edit_out_ms)"
    elif operation is CoreOperation.keep_consistent and not request.reference_asset_ids:
        missing = "one or more reference images"
    if missing:
        raise RoutingError("source_asset_required", f"{operation.value} requires {missing}.",
                           {"core_operation": operation.value})
