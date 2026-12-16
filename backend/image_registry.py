"""Keyframe image-model pack and default resolution (PRD addendum v1.4 Section A18; v1.6 Section C1).

Pack (IMG-01): krea_2_turbo, krea_2_raw, z_image_turbo, flux_3_image_klein, flux_3_image_klein_base,
minimax_h3_image, and flux1_dev (v1.6, not a global default). Rows are inactive until their weights exist.
flux1_dev reads a configured local Diffusers folder (FLUX1_DEV_DIR). The gated Hugging Face repo is not
downloaded here. Phase 0 measurements are copied only from pass/fail_vram results (AGENTS.md).

Gates: a row can be a live default only when it is active, its license gate is not `required_missing`
and it fits the 32 GB budget. An explicit pick of an unmeasured row is allowed and marked unverified.
A measured fail_vram row stays blocked.
"""
from pathlib import Path

from fastapi import status
from loguru import logger
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api_errors import raise_api_error
from backend.config import get_settings
from backend.h3_registry import minimax_license_status, phase0_measurement
from backend.descriptions import builtin_description
from backend.models.model_registry import ModelRegistry
from backend.models.project import Project
from backend.models.workflow_profile import WorkflowProfile
from backend.resolutions import allowed_resolutions, model_offered_for_canvas

# v1.6 C15 (owner, December 6, 2026): text-to-image for plates, backgrounds, props and non-character shots is
# MiniMax-H3-Image first when it is installed, acknowledged and fits; else Z-Image Turbo. Krea 2 Turbo is no
# longer a default; it stays an optional Admin-acknowledged model. FLUX.1 Dev is used only for a named Character
# with a FLUX LoRA (C1-05). Klein stays the edit default.
T2I_FALLBACK = "z_image_turbo"                   # IMG-03, C15-02
GLOBAL_T2I_DEFAULT = "z_image_turbo"             # C15-02 (was krea_2_turbo, IMG-02)
GLOBAL_EDIT_DEFAULT = "flux_3_image_klein"       # IMG-04, C15-03
H3_IMAGE = "minimax_h3_image"                    # IMG-05, C15-01
OPTIONAL_T2I = ("krea_2_turbo",)                 # C15-04: explicit pick only, never a default

IMAGE_MODEL_PACK = [
    {"machine_key": "krea_2_turbo", "display_name": "Krea 2 Turbo", "image_role": "t2i", "folder": "Krea-2-Turbo",
     "hf_repo_id": "krea/Krea-2-Turbo", "license": "Krea 2 Community License", "gate": "acknowledge",
     "phase0": "krea_2_turbo.json", "base_model": "Krea 2"},
    {"machine_key": "krea_2_raw", "display_name": "Krea 2 Raw (LoRA training base)", "image_role": "training_base",
     "folder": "Krea-2-Raw", "hf_repo_id": "krea/Krea-2-Raw", "license": "Krea 2 Community License",
     "gate": "acknowledge", "phase0": None, "base_model": "Krea 2"},
    {"machine_key": "z_image_turbo", "display_name": "Z-Image-Turbo", "image_role": "t2i", "folder": "Z-Image-Turbo",
     "hf_repo_id": "Tongyi-MAI/Z-Image-Turbo", "license": "Apache-2.0", "gate": None,
     "phase0": "z_image_turbo.json", "base_model": "Z-Image"},
    {"machine_key": "flux_3_image_klein", "display_name": "FLUX 3 Image Klein", "image_role": "both",
     "folder": "flux-3-image-klein", "hf_repo_id": "black-forest-labs/flux-3-image-klein",
     "license": "FLUX Kommunity License v.1.0", "gate": "acknowledge", "phase0": "flux_3_image_klein.json",
     "base_model": "Flux.3 Klein"},
    {"machine_key": "flux_3_image_klein_base", "display_name": "FLUX 3 Image Klein base (LoRA training base)",
     "image_role": "training_base", "folder": "flux-3-image-klein-base",
     "hf_repo_id": "black-forest-labs/flux-3-image-klein-base", "license": "FLUX Kommunity License v.1.0",
     "gate": "acknowledge", "phase0": None, "base_model": "Flux.3 Klein-base"},
    {"machine_key": H3_IMAGE, "display_name": "MiniMax-H3-Image", "image_role": "both", "folder": "MiniMax-H3-Image",
     "hf_repo_id": "MiniMaxAI/MiniMax-H3-Image", "license": "MiniMax-H3-Image Community License",
     "gate": "minimax", "phase0": "minimax_h3_image__modelopt_nvfp4__te_modelopt_nvfp4.json", "base_model": "MiniMax H3 Image"},
    # v1.6 C1. Not a global default. Inactive until a local Diffusers folder is configured. License is
    # Admin-acknowledged per deployment (the owner accepted it on December 6, 2026; the row still starts
    # required_missing until that acknowledgement is recorded in this install).
    {"machine_key": "flux1_dev", "display_name": "FLUX.1 Dev", "image_role": "t2i", "folder": "FLUX.1-dev",
     "hf_repo_id": "black-forest-labs/FLUX.1-dev", "license": "FLUX.1 [dev] Non-Commercial License",
     "gate": "acknowledge", "phase0": None, "base_model": "FLUX.1 Dev", "local": "flux",
     "pipeline": "FluxPipeline"},
]


def flux_storage_dir(settings=None) -> str:
    settings = settings or get_settings()
    if settings.FLUX1_DEV_DIR:
        return settings.FLUX1_DEV_DIR
    if settings.IMAGE_MODEL_ROOT:
        return str(Path(settings.IMAGE_MODEL_ROOT) / "FLUX.1-dev")
    return ""


def _weights_present(path: str, *, diffusers_index: bool) -> bool:
    if not path or not Path(path).exists():
        return False
    if diffusers_index:
        return (Path(path) / "model_index.json").is_file()
    return True


async def seed_image_registry(session: AsyncSession, admin_id: str) -> dict:
    """Create or refresh the image pack (idempotent by machine_key). An Admin-recorded license acknowledgement on an
    existing row is kept; the seed never downgrades it."""
    settings = get_settings()
    counts = {"created": 0, "updated": 0, "active": 0}
    for spec in IMAGE_MODEL_PACK:
        if spec.get("local") == "flux":
            storage = flux_storage_dir(settings)
            exists = _weights_present(storage, diffusers_index=True)
        else:
            storage = str(Path(settings.IMAGE_MODEL_ROOT) / spec["folder"]) if settings.IMAGE_MODEL_ROOT else ""
            exists = _weights_present(storage, diffusers_index=False)
        measured = phase0_measurement(spec["phase0"]) if spec["phase0"] else None
        license_status = {"acknowledge": "required_missing", "minimax": minimax_license_status(),
                          None: "not_required"}[spec["gate"]]
        fields = {
            "name": spec["machine_key"], "display_name": spec["display_name"], "type": "image",
            "architecture": spec["machine_key"], "vram_floor_mb": 0, "vram_recommended_mb": 0,
            "storage_path": storage, "hf_repo_id": spec["hf_repo_id"], "visibility": "global",
            "owner_id": admin_id, "base_model": spec["base_model"], "role": "generator", "layout":
            "standard_diffusers", "image_role": spec["image_role"], "license_spdx_or_name": spec["license"],
            "is_active": exists, "original_disposition": "not_applicable",
            "allowed_resolutions": allowed_resolutions(spec["machine_key"]),
        }
        if measured:
            mb = int(round((measured.get("peak_vram_gb") or 0) * 1024))
            fields.update(fits_target_vram=bool(measured.get("vram_fit")), peak_vram_gb=measured.get("peak_vram_gb"),
                          load_time_sec=measured.get("load_time_sec"), phase0_result=spec["phase0"],
                          vram_floor_mb=mb, vram_recommended_mb=mb)
        else:
            fields.update(fits_target_vram=False, peak_vram_gb=None, load_time_sec=None, phase0_result=None)

        row = (await session.execute(
            select(ModelRegistry).where(ModelRegistry.machine_key == spec["machine_key"]))).scalar_one_or_none()
        if row is None:
            session.add(ModelRegistry(machine_key=spec["machine_key"], added_by=admin_id,
                                      description=builtin_description(spec["machine_key"]),
                                      license_authorization_status=license_status, **fields))
            counts["created"] += 1
        else:
            for k, v in fields.items():
                setattr(row, k, v)
            if row.description is None:  # fill only when empty: never overwrite text the user wrote or cleared
                row.description = builtin_description(spec["machine_key"])
            if spec["gate"] == "minimax" or row.license_authorization_status != "recorded":
                row.license_authorization_status = license_status
            counts["updated"] += 1
        counts["active"] += int(exists)
    await session.flush()
    logger.info("Image model pack seeded", extra=counts)
    return counts


def runtime_ready(machine_key: str, settings=None) -> bool:
    """Whether the image worker can run this model on this install. MiniMax-H3-Image needs its components at the
    configured precisions (bf16 vendor shards, or the NVFP4 checkpoints the installer converts); until they exist
    every job on it would fail image_runtime_unavailable, so it is not offered as a pick or a default."""
    if machine_key != H3_IMAGE:
        return True
    from backend.engines.h3_image_runtime import H3ImageUnavailable, checkpoints_from_settings

    s = settings or get_settings()
    try:
        checkpoints_from_settings(str(Path(s.IMAGE_MODEL_ROOT or "") / "MiniMax-H3-Image"), s)
    except H3ImageUnavailable:
        return False
    return True


def gates_pass(row: ModelRegistry | None) -> bool:
    return bool(row) and row.is_active and row.type == "image" and row.fits_target_vram \
        and row.license_authorization_status != "required_missing" and runtime_ready(row.machine_key)


def explicit_image_ok(row: ModelRegistry | None) -> bool:
    """An explicit pick. Unmeasured rows are allowed (the job warns). A measured fail_vram row is not."""
    if not row or not row.is_active or row.type != "image" or row.image_role == "training_base":
        return False
    if not runtime_ready(row.machine_key):
        return False
    if row.license_authorization_status == "required_missing":
        return False
    if row.phase0_result and not row.fits_target_vram:
        return False
    return True


async def _row(db: AsyncSession, key: str | None) -> ModelRegistry | None:
    if not key:
        return None
    return (await db.execute(select(ModelRegistry).where(ModelRegistry.machine_key == key))).scalar_one_or_none()


async def image_default_candidates(db: AsyncSession, project: Project, is_edit: bool) -> list[str]:
    profile = await db.get(WorkflowProfile, project.workflow_profile_id) if project.workflow_profile_id else None
    keys: list[str] = []
    if is_edit:
        keys.append((profile and profile.default_image_edit_model_key) or GLOBAL_EDIT_DEFAULT)
        return list(dict.fromkeys(keys))
    # C15-01/02: MiniMax-H3-Image first (only when it is active, acknowledged and fits), then Z-Image Turbo.
    keys.append(H3_IMAGE)
    profile_default = profile.default_image_model_key if profile is not None else None
    if profile_default and profile_default not in OPTIONAL_T2I:
        keys.append(profile_default)
    keys += [GLOBAL_T2I_DEFAULT, T2I_FALLBACK]
    return list(dict.fromkeys(keys))


async def resolve_image_default(db: AsyncSession, project: Project, is_edit: bool = False) -> ModelRegistry:
    """IMG-05 / IMG-06 / IMG-07. Raises 409 image_default_unavailable when nothing passes its gates."""
    for key in await image_default_candidates(db, project, is_edit):
        row = await _row(db, key)
        if gates_pass(row):
            return row
    raise_api_error(status.HTTP_409_CONFLICT, "image_default_unavailable",
                    "No default image model is enabled. Pick a registered image model for this keyframe.")


async def check_explicit_image_model(db: AsyncSession, model_id: str) -> None:
    """IMG-06: an explicit model_id is honored only for a registered, active, gate-passing image model."""
    row = await db.get(ModelRegistry, model_id)
    if row is not None and row.license_authorization_status == "required_missing":
        raise_api_error(status.HTTP_403_FORBIDDEN, "license_authorization_required",
                        f"{row.display_name} needs a recorded license authorization before it can be used.")
    if not explicit_image_ok(row):
        raise_api_error(422, "image_default_unavailable",
                        "That image model is not registered, active and available for a still.")


async def live_image_defaults(db: AsyncSession, project: Project) -> dict:
    """For the UI (IMG-03: say which default is live)."""
    out = {}
    for label, is_edit in (("t2i", False), ("edit", True)):
        keys = await image_default_candidates(db, project, is_edit)
        live = None
        for key in keys:
            row = await _row(db, key)
            if gates_pass(row):
                live = {"machine_key": key, "display_name": row.display_name, "model_id": row.id}
                break
        preferred = next((k for k in keys if k != H3_IMAGE), keys[0])  # Z-Image is not a fallback under C15
        out[label] = live
        out[f"{label}_is_fallback"] = bool(live) and live["machine_key"] not in (preferred, H3_IMAGE)
    profile = await db.get(WorkflowProfile, project.workflow_profile_id) if project.workflow_profile_id else None
    legal = list(profile.legal_resolutions or []) if profile is not None else []
    out["project_resolutions"] = [
        {"width": r.get("width"), "height": r.get("height"),
         "label": r.get("label") or f"{r.get('width')}x{r.get('height')}",
         "is_verified": bool(r.get("is_verified")), "aspect": r.get("aspect")}
        for r in legal]
    out["image_resolutions"] = {spec["machine_key"]: allowed_resolutions(spec["machine_key"])
                                for spec in IMAGE_MODEL_PACK}
    out["offered_for_project"] = [
        spec["machine_key"] for spec in IMAGE_MODEL_PACK
        if spec["image_role"] != "training_base"
        and model_offered_for_canvas(spec["machine_key"], project.resolution_w, project.resolution_h)]
    return out
