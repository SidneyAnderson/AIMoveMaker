"""MiniMax H3 adapter: route plan for the five core operations (v1.5 Section B4).

Native routes: FL2VA (`transformer/`, workflows t2va / fl2va) for generate; Ref2VA (`transformer_ref/`, workflow
ref2va) for continue, edit and keep-consistent when Phase 0 gate `h3_ref2va` passes. restore_refine is fallback-only
(Context-IR and Regenerate-2K are not in the open release). Fallbacks use only H3 plus ffmpeg / RIFE / the registered
spatial upscaler (CORE-04, CORE-05) and never call ComfyUI or another family.

plan() chooses the route (Phase 1); run() executes it through engines.h3_worker on the Diffusers ModularPipeline +
ModelOpt NVFP4 runtime (Phase 3, v1.5 B5).
"""
from backend.config import get_settings
from backend.core_video import H3_DEFAULT_BASE_VARIANT, H3_VARIANT_DEFAULT_STEPS
from backend.pipelines.adapters.base import (
    CoreOperation, EngineNotReady, RouteResult, RouteTrace, RoutingError, ShotRequest, require_inputs,
)
from backend.pipelines.adapters.gates import gate_passed

REF2VA_GATE = "h3_ref2va"
MULTI_GATE = "ref2va_multi_character"


# Pictures a Ref2VA multi-character shot may carry: the approved still plus five portraits is the largest case measured
# at 1344x768 (6 references, 28.18 GB, PRD/results/v1.6_GPU_Test_Run_2026-12-07.md).
MAX_MULTI_PICTURES = 6


def _multi_character_trace(request, trace):
    """C7-03 / C13-03 (owner decision December 7, 2026: "Yes, turn it on"). Two or more named characters route to
    Ref2VA keep_consistent by default: Picture 1 is the approved still and Pictures 2.. are the portraits in order.

    FL2VA stays available: options["multi_character_route"] = "fl2va" (the suggestion a memory failure gives) renders
    the shot from the approved still on FL2VA, and the dropped references are recorded. If
    REF2VA_MULTI_CHARACTER_AVAILABLE is turned off an Engineer can still ask for Ref2VA with ref2va_multi_override
    (marked profile_unverified). A Ref2VA shot that does not fit fails insufficient_memory or insufficient_vram; it
    is never re-routed to FL2VA silently.
    """
    options = request.options or {}
    characters = list(options.get("characters") or [])
    if len(characters) < 2:
        return None
    from backend.still_routing import h3_subject_map

    approved = options.get("approved_still_asset_id") or request.first_frame_asset_id
    mapping = h3_subject_map(characters, approved)
    gate = bool(get_settings().REF2VA_MULTI_CHARACTER_AVAILABLE)
    want_fl2va = str(options.get("multi_character_route") or "").lower() == "fl2va"
    override = bool(options.get("ref2va_multi_override"))
    if (gate and not want_fl2va) or (override and not gate):
        pictures = [p for p in [approved, *[c.get("portrait_asset_id") for c in characters]] if p]
        needed = max(len(pictures), len(characters) + 1)   # every named character needs a picture slot
        if needed > MAX_MULTI_PICTURES:
            if override and not gate:
                # An Engineer forced unverified Ref2VA: refuse rather than drop anyone or re-route.
                raise RoutingError(
                    "reference_limit",
                    f"{needed} pictures is more than the {MAX_MULTI_PICTURES} measured for Ref2VA at 1344x768. "
                    "Name fewer characters, or render this shot on FL2VA (options multi_character_route=fl2va).",
                    {"pictures": needed, "limit": MAX_MULTI_PICTURES, "suggested_route": "fl2va"})
            return _large_group_trace(request, trace, characters, approved, mapping, gate, needed)
        built = trace("h3.ref2va.multi_character", True, "ref2va", "ref2va", gate=MULTI_GATE)
        built.extra = {**mapping, "pictures": pictures, "ref2va_multi_character_available": gate,
                       "profile_unverified": not gate, "suggested_route_on_failure": "fl2va"}
        if not gate:
            built.fallback_reason = "profile_unverified"
        return built
    built = trace("h3.fl2va", True, "fl2va", "fl2va")
    dropped = bool(request.reference_asset_ids)
    built.extra = {**mapping, "pictures": [approved] if approved else [],
                   "ref2va_multi_character_available": gate, "references_dropped": dropped,
                   "route_chosen": "fl2va" if want_fl2va else "gate_off"}
    if dropped:
        built.fallback_reason = "references_dropped"
    return built


def large_group_note(n_characters: int, has_still: bool = True) -> dict | None:
    """What the UI shows for a shot whose cast is larger than Ref2VA takes (approved still + portraits > 6)."""
    pictures = n_characters + 1
    if n_characters < 2 or pictures <= MAX_MULTI_PICTURES:
        return None
    msg = (f"{n_characters} characters need {pictures} pictures; Ref2VA takes at most {MAX_MULTI_PICTURES} "
           f"(the still plus {MAX_MULTI_PICTURES - 1} portraits). This shot renders on FL2VA from a composed group "
           "still that shows everyone; nobody is dropped from the prompt, but identity comes from the still, "
           "not from portraits.")
    if not has_still:
        msg += " Generate or pick the group still first."
    return {"code": "large_group_fl2va", "pictures": pictures, "limit": MAX_MULTI_PICTURES,
            "route": "fl2va", "group_still_required": True, "message": msg}


def _large_group_trace(request, trace, characters, approved, mapping, gate, n_pictures):
    """Trailer feature 4: a cast larger than Ref2VA's six pictures routes explicitly to FL2VA from a composed group
    still, whether the shot's multi_character_route is unset or "ref2va" (the editor's default) (the approved still on the shot). Every character stays in route_trace and in the subject map; no
    portrait is sent, and that is recorded. Without a group still the shot is refused, never rendered short."""
    if not approved:
        raise RoutingError(
            "group_still_required",
            f"{len(characters)} characters is more than Ref2VA's {MAX_MULTI_PICTURES} pictures, so this shot renders "
            "on FL2VA from a composed group still. Generate or approve a still that shows the whole group first.",
            {"pictures": n_pictures, "limit": MAX_MULTI_PICTURES, "route": "fl2va"})
    built = trace("h3.fl2va", True, "fl2va", "fl2va")
    built.fallback_reason = "large_group"
    built.extra = {**mapping, "pictures": [approved], "ref2va_multi_character_available": gate,
                   "route_chosen": "large_group_fl2va", "large_group": True,
                   "characters_in_shot": [c.get("name") for c in characters],
                   "pictures_requested": n_pictures, "picture_limit": MAX_MULTI_PICTURES,
                   "portraits_not_sent": [c.get("name") for c in characters if c.get("portrait_asset_id")],
                   "references_dropped": bool(request.reference_asset_ids),
                   "note": large_group_note(len(characters))["message"]}
    return built


def _audio_lock_trace(request: ShotRequest, trace):
    """GEN-H3-06 latent_lock (December 13, 2026): the forced audio conditions the render as a Ref2VA <Audio 1>,
    with the first frame (or the first reference image) as <Picture 1>; H3 needs a picture beside audio. The
    original file is muxed back on afterwards, so the soundtrack is bit-exact and the picture follows it."""
    opts = request.options or {}
    if opts.get("force_audio_mode") != "latent_lock" or not opts.get("force_audio_asset_id"):
        return None
    if not (request.first_frame_asset_id or request.reference_asset_ids):
        raise RoutingError("source_asset_required",
                           "Locking audio into the shot needs a first frame or a reference image as <Picture 1>.",
                           {"core_operation": "generate_shot", "force_audio_mode": "latent_lock"})
    if not get_settings().H3_FORCE_AUDIO_LATENT_LOCK:
        return trace("h3.fl2va.audio_mux", False, "fl2va", "fl2va",
                     reason="Audio lock is turned off (H3_FORCE_AUDIO_LATENT_LOCK); the audio is muxed on instead.")
    if not gate_passed(REF2VA_GATE):
        return trace("h3.fl2va.audio_mux", False, "fl2va", "fl2va", REF2VA_GATE,
                     f"Phase 0 gate {REF2VA_GATE} has not passed; the audio is muxed on instead.")
    return trace("h3.ref2va.audio_lock", True, "ref2va", "ref2va", gate=REF2VA_GATE)


class MiniMaxH3Adapter:
    family = "minimax_h3"

    def plan(self, operation: CoreOperation, request: ShotRequest) -> RouteTrace:
        require_inputs(operation, request)
        variant = request.base_variant or H3_DEFAULT_BASE_VARIANT
        steps = H3_VARIANT_DEFAULT_STEPS[variant]

        def trace(tool_id: str, native: bool, mode: str | None, partition: str | None,
                  gate: str | None = None, reason: str | None = None) -> RouteTrace:
            return RouteTrace(tool_id=tool_id, native=native, phase0_gate=gate, fallback_reason=reason, mode=mode,
                              partition=partition, base_variant=variant, steps=steps)

        if operation is CoreOperation.generate_shot:
            locked = _audio_lock_trace(request, trace)
            if locked is not None:
                return locked
            multi = _multi_character_trace(request, trace)
            if multi is not None:
                return multi
            if request.first_frame_asset_id or request.last_frame_asset_id:
                return trace("h3.fl2va", True, "fl2va", "fl2va")
            return trace("h3.fl2va.t2va", True, "t2va", "fl2va")

        if operation is CoreOperation.restore_refine:
            return trace("h3.finishing.ffmpeg_rife_upscaler", False, None, None,
                         reason="No native H3 restore: Context-IR and Regenerate-2K are not in the open release.")

        if operation is CoreOperation.continue_shot:
            # CONT-03 / v1.5 B5-04 (owner decision 2026-12-02: both). Each continuation chooses the project's base
            # or the quality base with Turbo off; H3_CONTINUE_QUALITY_BASE is the default when it does not choose.
            quality = request.options.get("continue_quality_base")
            if quality is None:
                quality = get_settings().H3_CONTINUE_QUALITY_BASE
            if quality:
                variant, steps = "quality", get_settings().H3_CONTINUE_QUALITY_STEPS

        ref2va_ok = gate_passed(REF2VA_GATE)
        if ref2va_ok:
            tool = {CoreOperation.continue_shot: "h3.ref2va.continue",
                    CoreOperation.edit_shot: "h3.ref2va.edit",
                    CoreOperation.keep_consistent: "h3.ref2va.reference"}[operation]
            return trace(tool, True, "ref2va", "ref2va", gate=REF2VA_GATE)

        reason = f"Phase 0 gate {REF2VA_GATE} has not passed."
        if operation is CoreOperation.continue_shot:
            return trace("h3.fl2va.last_frame+ffmpeg_concat", False, "fl2va", "fl2va", REF2VA_GATE, reason)
        if operation is CoreOperation.edit_shot:
            return trace("h3.fl2va.span_rerender+ffmpeg_splice", False, "fl2va", "fl2va", REF2VA_GATE, reason)
        # keep_consistent fallback: one reference as the first frame; multi-reference identity is not claimed.
        return trace("h3.fl2va.reference_as_first_frame", False, "fl2va", "fl2va", REF2VA_GATE, reason)

    def run(self, operation: CoreOperation, request: ShotRequest, ctx=None) -> RouteResult:
        """Execute on the gpu_h3 worker (Phase 3). `ctx` is an engines.h3_worker.RunContext; the caller holds the
        GPU mutex. The route is re-planned here so a gate result that changed since the API call is honoured."""
        if ctx is None:
            raise EngineNotReady("engine_not_ready", "The H3 adapter runs only inside the gpu_h3 worker.",
                                 {"core_operation": operation.value})
        from backend.engines.h3_worker import H3Worker

        return H3Worker(ctx).execute(operation, request, self.plan(operation, request))
