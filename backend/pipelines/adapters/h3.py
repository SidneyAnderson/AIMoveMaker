"""MiniMax H3 adapter: route plan for the five core operations (v1.5 Section B4).

Native routes: FL2VA (`transformer/`, workflows t2va / fl2va) for generate; Ref2VA (`transformer_ref/`, workflow
ref2va) for continue, edit and keep-consistent when Phase 0 gate `h3_ref2va` passes. restore_refine is fallback-only
(Context-IR and Regenerate-2K are not in the open release). Fallbacks use only H3 plus ffmpeg / RIFE / the registered
spatial upscaler (CORE-04, CORE-05) and never call ComfyUI or another family.

Phase 1 implements plan(). run() lands in Phase 3 with the Diffusers ModularPipeline + ModelOpt NVFP4 worker
(v1.5 B5); until then it raises EngineNotReady.
"""
from backend.core_video import H3_DEFAULT_BASE_VARIANT, H3_VARIANT_DEFAULT_STEPS
from backend.pipelines.adapters.base import (
    CoreOperation, EngineNotReady, RouteResult, RouteTrace, ShotRequest, require_inputs,
)
from backend.pipelines.adapters.gates import gate_passed

REF2VA_GATE = "h3_ref2va"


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
            if request.first_frame_asset_id or request.last_frame_asset_id:
                return trace("h3.fl2va", True, "fl2va", "fl2va")
            return trace("h3.fl2va.t2va", True, "t2va", "fl2va")

        if operation is CoreOperation.restore_refine:
            return trace("h3.finishing.ffmpeg_rife_upscaler", False, None, None,
                         reason="No native H3 restore: Context-IR and Regenerate-2K are not in the open release.")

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

    def run(self, operation: CoreOperation, request: ShotRequest) -> RouteResult:
        raise EngineNotReady("engine_not_ready",
                             "The H3 generation worker lands in Phase 3. The route was planned but not executed.",
                             {"core_operation": operation.value})
