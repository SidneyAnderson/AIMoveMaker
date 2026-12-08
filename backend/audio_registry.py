"""Audio and mask tool pack (Phase 4 Note v1.0 N5 to N7).

One registry row per tool. A row is active only when its folder exists under AUDIO_MODEL_ROOT; nothing is downloaded
here and no VRAM figure is recorded without a measurement (AGENTS.md). SAM 3.1 is gated on Hugging Face (manual):
its row stays inactive until the owner accepts the license and the weights are placed in the folder.
"""
from pathlib import Path

from loguru import logger
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.config import get_settings
from backend.descriptions import builtin_description
from backend.models.model_registry import ModelRegistry

AUDIO_TOOL_PACK = [
    {"machine_key": "whisper_large_v3_turbo", "display_name": "Whisper large-v3 turbo (speech to text)",
     "role": "asr", "folder": "whisper-large-v3-turbo", "hf_repo_id": "openai/whisper-large-v3-turbo",
     "license": "MIT", "type": "audio"},
    {"machine_key": "qwen3_asr_1_7b", "display_name": "Qwen3-ASR 1.7B (speech to text)", "role": "asr",
     "folder": "Qwen3-ASR-1.7B", "hf_repo_id": "Qwen/Qwen3-ASR-1.7B", "license": "Apache-2.0", "type": "audio"},
    {"machine_key": "qwen3_forced_aligner_0_6b", "display_name": "Qwen3 ForcedAligner 0.6B (word timing)",
     "role": "aligner", "folder": "Qwen3-ForcedAligner-0.6B", "hf_repo_id": "Qwen/Qwen3-ForcedAligner-0.6B",
     "license": "Apache-2.0", "type": "audio"},
    {"machine_key": "voxcpm2", "display_name": "VoxCPM2 (narration and voice cloning)", "role": "tts",
     "folder": "VoxCPM2", "hf_repo_id": "openbmb/VoxCPM2", "license": "Apache-2.0", "type": "audio"},
    # Trailer feature 5: lightweight local narration (the voices of the Producer's preview herald stems).
    {"machine_key": "kokoro_82m", "display_name": "Kokoro-82M (narration, preset voices)", "role": "tts",
     "folder": "Kokoro-82M", "hf_repo_id": "hexgrad/Kokoro-82M", "license": "Apache-2.0", "type": "audio"},
    {"machine_key": "sam3_1", "display_name": "SAM 3.1 (masks)", "role": "segmenter", "folder": "sam3.1",
     "hf_repo_id": "facebook/sam3.1", "license": "SAM License (gated on Hugging Face)", "type": "image"},
    # The spatial video upscaler (v1.4 EDIT-05). Its folder is UPSCALER_MODEL_DIR, and it is active only when the
    # weights, the LightX2V checkout and its Python environment all exist (engines/relayvsr.py).
    {"machine_key": "relayvsr_x2", "display_name": "RelayVSR X2 (video upscaler)", "role": "upscaler",
     "folder": None, "hf_repo_id": "lightx2v/RelayVSR_X2", "license": "Apache-2.0", "type": "video"},
]
ASR_ENGINES = {"whisper": "whisper_large_v3_turbo", "qwen3_asr": "qwen3_asr_1_7b"}
ALIGNER_KEY, TTS_KEY, SEGMENTER_KEY = "qwen3_forced_aligner_0_6b", "voxcpm2", "sam3_1"
KOKORO_KEY = "kokoro_82m"


def tool_dir(spec: dict) -> str:
    if spec["machine_key"] == "relayvsr_x2":
        return get_settings().UPSCALER_MODEL_DIR
    root = get_settings().AUDIO_MODEL_ROOT
    return str(Path(root) / spec["folder"]) if root else ""


async def seed_audio_registry(session: AsyncSession, admin_id: str) -> dict:
    counts = {"created": 0, "updated": 0, "active": 0}
    for spec in AUDIO_TOOL_PACK:
        storage = tool_dir(spec)
        exists = bool(storage) and Path(storage).exists() and any(Path(storage).iterdir())
        if spec["machine_key"] == "relayvsr_x2":
            from backend.engines import relayvsr

            exists = relayvsr.unavailable_reason() is None
        fields = {
            "name": spec["machine_key"], "display_name": spec["display_name"], "type": spec["type"],
            "architecture": spec["machine_key"], "vram_floor_mb": 0, "vram_recommended_mb": 0,
            "storage_path": storage, "hf_repo_id": spec["hf_repo_id"], "visibility": "global", "owner_id": admin_id,
            "role": spec["role"], "layout": "standard_diffusers", "license_spdx_or_name": spec["license"],
            "is_active": exists, "original_disposition": "not_applicable", "fits_target_vram": False,
        }
        row = (await session.execute(
            select(ModelRegistry).where(ModelRegistry.machine_key == spec["machine_key"]))).scalar_one_or_none()
        if row is None:
            session.add(ModelRegistry(machine_key=spec["machine_key"], added_by=admin_id,
                                      description=builtin_description(spec["machine_key"]),
                                      license_authorization_status="not_required", **fields))
            counts["created"] += 1
        else:
            for k, v in fields.items():
                setattr(row, k, v)
            if row.description is None:  # fill only when empty: never overwrite text the user wrote or cleared
                row.description = builtin_description(spec["machine_key"])
            counts["updated"] += 1
        counts["active"] += int(exists)
    await session.flush()
    logger.info("Audio tool pack seeded", extra=counts)
    return counts
