"""Shipped MiniMax H3 registry pack and its Phase 0 measurements (AGENTS.md "Model Registry Seed"; v1.5 B2-06, B5).

One generator row per (base variant, partition) plus three companions. Phase 0 rules (AGENTS.md):
- Measurements (fits_target_vram, peak_vram_gb, load_time_sec) are copied only from results whose status is
  `pass` or `fail_vram`. `gated_no_access`, `error` or a missing file leave the row unmeasured.
- A generator row is active only when its checkpoint exists and its Phase 0 result is `pass`. Companions are active
  when their files exist. Nothing is marked as fitting without a measurement.
"""
import json
from pathlib import Path

from loguru import logger
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.config import get_settings
from backend.core_video import H3_MAX_USER_LORAS
from backend.descriptions import builtin_description
from backend.models.model_registry import ModelRegistry
from backend.pipelines.adapters.gates import _results_dir

H3_COMPANIONS = ["text_encoder", "video_vae", "audio_vae"]
_VARIANT_FOLDER = {"turbo4": "-turbo4", "turbo8": "-turbo8", "quality": ""}
_VARIANT_RESULT = {"turbo4": ("_turbo4", "__4step"), "turbo8": ("_turbo8", "__8step"), "quality": ("", "")}
_VARIANT_LABEL = {"turbo4": "4-step turbo", "turbo8": "8-step turbo", "quality": "quality (20 steps)"}


def _generator_specs() -> list[dict]:
    specs = []
    for variant in ("turbo4", "turbo8", "quality"):
        for partition, key, subfolder in (("fl2va", "minimax_h3", "transformer"),
                                          ("ref2va", "h3_ref2va", "transformer_ref")):
            tag, steps = _VARIANT_RESULT[variant]
            specs.append({
                "machine_key": f"minimax_h3_{variant}_{partition}",
                "display_name": f"MiniMax H3 {_VARIANT_LABEL[variant]} ({'FL2VA' if partition == 'fl2va' else 'Ref2VA'})",
                "role": "generator", "h3_partition": partition, "h3_base_variant": variant,
                "converted_rel": f"{subfolder}-modelopt-nvfp4{_VARIANT_FOLDER[variant]}/modelopt_nvfp4.pth",
                "phase0_result": f"{key}__nvfp4__modelopt_nvfp4{tag}__te_modelopt_nvfp4{steps}.json",
                "companion_requirements": list(H3_COMPANIONS),
            })
    return specs


COMPANION_SPECS = [
    {"machine_key": "minimax_h3_text_encoder", "display_name": "MiniMax H3 text encoder (Qwen3-VL, NVFP4)",
     "role": "text_encoder", "converted_rel": "text_encoder-modelopt-nvfp4/modelopt_nvfp4.pth"},
    {"machine_key": "minimax_h3_video_vae", "display_name": "MiniMax H3 video VAE", "role": "video_vae",
     "model_rel": "vae"},
    {"machine_key": "minimax_h3_audio_vae", "display_name": "MiniMax H3 audio VAE", "role": "audio_vae",
     "model_rel": "audio_vae"},
]


def minimax_license_status() -> str:
    """v1.4 IMG-GATE-01: MiniMax H3 and H3-Image need written authorization in the excluded territories (including
    the United States). The deployment records it with MINIMAX_AUTHORIZATION_RECORDED=true."""
    return "recorded" if get_settings().MINIMAX_AUTHORIZATION_RECORDED else "required_missing"


def phase0_measurement(fname: str) -> dict | None:
    """The result file, only if its status carries a VRAM measurement (pass or fail_vram)."""
    try:
        data = json.loads((_results_dir() / fname).read_text())
    except (OSError, ValueError):
        return None
    return data if data.get("status") in ("pass", "fail_vram") else None


def _path(base: str, rel: str) -> str:
    return str(Path(base) / rel) if base else ""


async def seed_h3_registry(session: AsyncSession, admin_id: str) -> dict:
    """Create or refresh the H3 pack. Idempotent (rows are matched by machine_key). Returns counts."""
    settings = get_settings()
    counts = {"created": 0, "updated": 0, "active": 0}
    specs = [*_generator_specs(), *COMPANION_SPECS]
    for spec in specs:
        if "converted_rel" in spec:
            storage = _path(settings.H3_CONVERTED_DIR, spec["converted_rel"])
            quant = "nvfp4"
        else:
            storage = _path(settings.H3_MODEL_DIR, spec["model_rel"])
            quant = "bf16"
        exists = bool(storage) and Path(storage).exists()

        measured = phase0_measurement(spec["phase0_result"]) if spec.get("phase0_result") else None
        fields = {
            "name": spec["machine_key"], "display_name": spec["display_name"], "type": "video",
            "architecture": "minimax_h3", "version": None, "vram_floor_mb": 0, "vram_recommended_mb": 0,
            "supports_cpu_offload": False, "supports_fp8": False, "supports_fp16": False,
            "min_compute_capability": "sm_120" if quant == "nvfp4" else None,
            "max_lora_stack_size": H3_MAX_USER_LORAS if spec["role"] == "generator" else 0,
            "storage_path": storage, "hf_repo_id": "MiniMaxAI/MiniMax-H3", "visibility": "global",
            "owner_id": admin_id, "core_video_model": "minimax_h3", "base_model": "MiniMax-H3", "role": spec["role"],
            "layout": "standard_diffusers", "quant_format": quant,
            "companion_requirements": spec.get("companion_requirements", []),
            "h3_partition": spec.get("h3_partition"), "h3_base_variant": spec.get("h3_base_variant"),
            "original_disposition": "not_applicable",
            "license_spdx_or_name": "MiniMax-H3 Community License",
            "license_authorization_status": minimax_license_status(),
        }
        if measured:
            fields.update(fits_target_vram=bool(measured.get("vram_fit")),
                          peak_vram_gb=measured.get("peak_vram_gb"), load_time_sec=measured.get("load_time_sec"),
                          phase0_result=spec["phase0_result"])
            mb = int(round((measured.get("peak_vram_gb") or 0) * 1024))
            fields.update(vram_floor_mb=mb, vram_recommended_mb=mb)
        elif spec.get("phase0_result"):
            # No measurement (missing, gated_no_access, error): back to unknown, even if an earlier seed had one.
            fields.update(fits_target_vram=False, peak_vram_gb=None, load_time_sec=None, phase0_result=None)
        if spec["role"] == "generator":
            fields["is_active"] = exists and bool(measured) and measured.get("status") == "pass"
        else:
            fields["is_active"] = exists

        row = (await session.execute(
            select(ModelRegistry).where(ModelRegistry.machine_key == spec["machine_key"]))).scalar_one_or_none()
        if row is None:
            session.add(ModelRegistry(machine_key=spec["machine_key"], added_by=admin_id,
                                      description=builtin_description(spec["machine_key"]), **fields))
            counts["created"] += 1
        else:
            for k, v in fields.items():
                setattr(row, k, v)
            if row.description is None:  # fill only when empty: never overwrite text the user wrote or cleared
                row.description = builtin_description(spec["machine_key"])
            counts["updated"] += 1
        counts["active"] += int(fields["is_active"])
    await session.flush()
    logger.info("H3 registry pack seeded", extra=counts)
    return counts
