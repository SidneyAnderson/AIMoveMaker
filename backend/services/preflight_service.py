"""Missing-piece preflight (v1.4 LIB-05, LIB-06, GEN-04, A7.3) for H3 (v1.5 B4 to B6).

Before a generate / continuation / preview job is queued, the route the adapter picked must have its generator
checkpoint and every companion role it declares, all present and active. The VRAM estimate is the Phase 0 measured
peak of that checkpoint; LoRA and unmeasured-parameter notes are warnings, not failures.
"""
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core_video import VRAM_PASS_LINE_GB
from backend.models.model_registry import ModelRegistry
from backend.models.project import Project
from backend.models.video_clip import VideoClip
from backend.models.workflow_profile import WorkflowProfile
from backend.pipelines.adapters import CoreOperation
from backend.profile_validator import validate_against_profile
from backend.services.routing_service import plan_for_clip

# Measured run-time LoRA cost with the in-place add (v1.5 B6-03): about 0.3 GB per LoRA on FL2VA, up to 0.9 GB on
# Ref2VA for three rank-32 LoRAs. Used only for the warning text, not as a gate.
_REF2VA_THREE_LORA_PEAK_GB = 28.40
_MEASURED_VIDEO_REF_FRAMES = 48  # v1.5 B4-04: Edit shot with a 2 s span, 28.67 GB


_COMBINED_WEIGHT_WARN = 1.5  # v1.5 B6-06: reported by hosting services, not measured here


async def lora_compat_warnings(db: AsyncSession, operation: CoreOperation, stack: list, trace,
                               generator: ModelRegistry | None) -> list[dict]:
    """LORA-04 / LORA-05, Phase 4 Note N4-03. Warnings only: a weight is never changed here."""
    from backend.config import get_settings
    from backend.models.lora_registry import LoRARegistry
    from backend.services.routing_service import entry_slot

    out: list[dict] = []
    stage12_total = 0.0
    for entry in stack or []:
        lora = await db.get(LoRARegistry, (entry or {}).get("lora_id"))
        if lora is None:
            continue
        name, slot = lora.display_name, entry_slot(entry, lora)
        weight = float(entry.get("weight", entry.get("strength", entry.get("scale", 1.0))))
        if slot == "stage12":
            stage12_total += weight
        if trace.partition and lora.target_partition in ("fl2va", "ref2va") and lora.target_partition != trace.partition:
            out.append({"code": "lora_partition_mismatch", "severity": "warning", "lora_id": lora.id,
                        "message": f"{name} was made for the other H3 model part; this shot uses a different one, "
                                   "so it may attach to nothing or behave unexpectedly."})
        for note, where in ((lora.lora_compatibility_notes, "LoRA"),
                            (getattr(generator, "lora_compatibility_notes", None), "checkpoint")):
            if note:
                out.append({"code": "lora_compatibility_note", "severity": "warning", "lora_id": lora.id,
                            "message": f"{where} note for {name}: {note}"})
        if lora.recommended_weight is not None and weight > lora.recommended_weight:
            out.append({"code": "lora_strength_warning", "severity": "warning", "lora_id": lora.id,
                        "message": f"{name} is at {weight:g}; its recommended weight is {lora.recommended_weight:g}."})
        if slot == "upscale":
            if entry.get("override") and operation is not CoreOperation.restore_refine:
                out.append({"code": "lora_strength_warning", "severity": "warning", "lora_id": lora.id,
                            "message": f"{name} is an Upscale LoRA applied outside Stage-2 by override (LORA-03)."})
            elif not get_settings().H3_LATENT_UPSCALER_AVAILABLE:
                out.append({"code": "lora_slot_unused", "severity": "warning", "lora_id": lora.id,
                            "message": f"{name} is in the Upscale slot, but Stage-2 runs the spatial fallback, "
                                       "which uses no LoRAs."})
    if stage12_total > _COMBINED_WEIGHT_WARN:
        out.append({"code": "lora_strength_warning", "severity": "warning",
                    "message": f"Combined LoRA weight is {stage12_total:g}; hosting services report broken motion "
                               f"above about {_COMBINED_WEIGHT_WARN:g} (not measured here)."})
    return out


async def preflight_clip(db: AsyncSession, project: Project, clip: VideoClip) -> dict:
    operation, request, trace = plan_for_clip(project, clip)
    missing: list[dict] = []
    warnings: list[dict] = []
    lora_warnings: list[dict] = []
    vram_gb = None

    generator = None
    if trace.partition:  # restore_refine runs on finishing tools only and needs no generator
        key = f"{project.core_video_model}_{trace.base_variant}_{trace.partition}"
        generator = (await db.execute(select(ModelRegistry).where(ModelRegistry.machine_key == key))
                     ).scalar_one_or_none()
        if generator is None or not generator.is_active:
            reason = "not registered" if generator is None else (
                "Phase 0 measurement pending" if not generator.phase0_result else "inactive")
            missing.append({"role": "generator", "machine_key": key, "reason": reason})
        else:
            vram_gb = generator.peak_vram_gb
            if generator.license_authorization_status == "required_missing":  # IMG-GATE-01 / A18.5
                missing.append({"role": "generator", "reason": "license_authorization_required"})
            for role in generator.companion_requirements or []:
                found = (await db.execute(select(ModelRegistry).where(
                    ModelRegistry.core_video_model == project.core_video_model, ModelRegistry.role == role,
                    ModelRegistry.is_active == True))).scalars().first()  # noqa: E712
                if found is None:
                    missing.append({"role": role, "reason": "no active companion"})

    profile = await db.get(WorkflowProfile, project.workflow_profile_id)
    for issue in validate_against_profile(profile, width=request.width, height=request.height,
                                          frames=request.frames, fps=request.fps):
        warnings.append({"code": issue.error_code, "message": issue.message, "severity": issue.severity})

    stack = request.lora_stack or []
    lora_warnings += await lora_compat_warnings(db, operation, stack, trace, generator)
    if stack and trace.partition == "ref2va":
        lora_warnings.append({"code": "lora_strength_warning", "severity": "warning",
                              "message": f"Ref2VA with user LoRAs is the tightest VRAM case: three rank-32 LoRAs "
                                         f"measured {_REF2VA_THREE_LORA_PEAK_GB} GB against the "
                                         f"{VRAM_PASS_LINE_GB} GB line."})
    # v1.5 B4-04: Ref2VA with a video reference peaked 28.67 GB for a 2 s span; longer spans or added LoRAs are
    # unmeasured.
    ref_frames = None
    if trace.partition == "ref2va":
        if operation is CoreOperation.continue_shot:
            ref_frames = request.options.get("overlap_frames") or 22
        elif operation is CoreOperation.edit_shot and request.edit_out_ms is not None:
            ref_frames = round((request.edit_out_ms - (request.edit_in_ms or 0)) * 24 / 1000)
        elif operation is CoreOperation.keep_consistent and request.source_asset_id:
            ref_frames = 125  # the whole source shot as a video reference
    if ref_frames is not None and (ref_frames > _MEASURED_VIDEO_REF_FRAMES or stack):
        warnings.append({"code": "profile_unverified", "severity": "warning",
                         "message": f"Ref2VA with a {ref_frames}-frame video reference"
                                    f"{' and user LoRAs' if stack else ''} is unmeasured; the measured case (a "
                                    f"{_MEASURED_VIDEO_REF_FRAMES}-frame span, no LoRAs) peaked at 28.67 GB against "
                                    f"the {VRAM_PASS_LINE_GB} GB line."})
    if operation is CoreOperation.continue_shot and trace.base_variant in ("turbo4", "turbo8"):
        lora_warnings.append({"code": "lora_continuation_warning", "severity": "warning",
                              "message": "Continuation on a turbo base: Seed Hunter v3 continues with turbo off "
                                         "(CONT-03). Switching continuation to the quality base is an owner "
                                         "decision (v1.5 B5-04, setting H3_CONTINUE_QUALITY_BASE)."})

    return {
        "ok": not missing,
        "core_operation": operation.value,
        "missing_pieces": missing,
        "vram_estimate_mb": int(round(vram_gb * 1024)) if vram_gb else None,
        "warnings": warnings,
        "lora_warnings": lora_warnings,
        "route_trace": trace.to_dict(),
    }
