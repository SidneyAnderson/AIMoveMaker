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
