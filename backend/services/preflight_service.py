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
    if stack and trace.partition == "ref2va":
        lora_warnings.append({"code": "lora_strength_warning", "severity": "warning",
                              "message": f"Ref2VA with user LoRAs is the tightest VRAM case: three rank-32 LoRAs "
                                         f"measured {_REF2VA_THREE_LORA_PEAK_GB} GB against the "
                                         f"{VRAM_PASS_LINE_GB} GB line."})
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
