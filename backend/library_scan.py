"""Recursive library scan with header-only classification (PRD addendum v1.4 LIB-01 to LIB-04, IMPORT-04/05).

Nothing here loads weights: safetensors files are classified from their JSON header only (A14.1 target: under
2 seconds per readable header). Directory layouts are recognised from `model_index.json` (a Diffusers pipeline),
a component folder (`config.json` + weights), or a `manifest.json` written by `phase0/modelopt_convert.py`
(ModelOpt NVFP4 checkpoint).

Classes (LIB-03): standard_diffusers, comfyui_packed, comfyui_quant, lora, companion, unknown.
"""
import json
import os
import re
import struct
import time
from pathlib import Path

JUNK_SUFFIXES = (".crdownload", ".tmp", ".part")  # LIB-02
WEIGHT_SUFFIXES = (".safetensors", ".pth", ".pt", ".bin", ".gguf")
COMPONENT_ROLES = {"text_encoder": "text_encoder", "vae": "video_vae", "audio_vae": "audio_vae",
                   "transformer": "generator", "transformer_ref": "generator", "latent_upscaler": "latent_upscaler"}
MAX_HEADER_BYTES = 100_000_000

_LORA_KEY = re.compile(r"(lora_A|lora_B|lora_down|lora_up|lora\.(up|down))")
_PACKED_H3 = re.compile(r"(^|\.)blocks\.\d+\.attn\.qkv_proj|adaln_basis|adaln_t_table|adaln_mean")


def read_safetensors_header(path: str) -> tuple[dict, dict]:
    """Return (tensors, metadata) from the header without reading weights."""
    with open(path, "rb") as fh:
        (n,) = struct.unpack("<Q", fh.read(8))
        if n <= 0 or n > MAX_HEADER_BYTES:
            raise ValueError("not a safetensors header")
        header = json.loads(fh.read(n))
    metadata = header.pop("__metadata__", None) or {}
    return header, metadata


def is_comfy_quantized(tensors: dict) -> bool:
    """True only when the tensors themselves are quantized: ComfyUI `comfy_quant` markers, `weight_scale` /
    `scale_weight` side tensors, or int8 weights. Training metadata that merely names a ConvRot base (a LoRA trained
    on `minimax_h3_*_int8_convrot`, `ss_minimax_h3_convrot_int8`) does not count: such LoRAs are plain float."""
    for k, v in tensors.items():
        if k.endswith((".comfy_quant", ".weight_scale", ".scale_weight")):
            return True
        if isinstance(v, dict) and str(v.get("dtype", "")).upper() == "I8":
            return True
    return False


def classify_header(tensors: dict, metadata: dict) -> dict:
    keys = list(tensors)
    out = {"tensor_count": len(keys), "quant_format": None, "notes": None}
    dtypes = {str(v.get("dtype", "")).upper() for v in tensors.values() if isinstance(v, dict)}
    quantized = is_comfy_quantized(tensors)
    if quantized and not any(_LORA_KEY.search(k) for k in keys):
        out.update(detected_layout="comfyui_quant", role="generator",
                   notes="ComfyUI-quantized H3 (int8 / ConvRot / fp8 scaled): import dequantizes it to BF16, undoes "
                         "the rotation and renames it to Diffusers (lossy relative to the BF16 original).")
    elif any(_LORA_KEY.search(k) for k in keys):
        layout = "kohya" if any(k.startswith("lora_unet_") for k in keys) else (
            "comfyui" if any(k.startswith("diffusion_model.") for k in keys) else "diffusers")
        rank = sorted({min(v["shape"]) for k, v in tensors.items()
                       if ("lora_A" in k or "lora_down" in k) and isinstance(v, dict) and v.get("shape")})
        out.update(detected_layout="lora", role=None,
                   notes=f"LoRA keys: {layout}; ranks {rank[:4]}; AdaLN keys: "
                         f"{sum('adaln' in k.lower() for k in keys)}"
                         + ("; ComfyUI-quantized tensors (dequantized on import)" if quantized else ""))
    elif any(_PACKED_H3.search(k) for k in keys):
        out.update(detected_layout="comfyui_packed", role="generator",
                   notes="ComfyUI-packed H3 (fused qkv_proj / pruned AdaLN): import converts it (IMPORT-06).")
    elif any(k.startswith("transformer_blocks.") for k in keys):
        out.update(detected_layout="standard_diffusers", role="generator")
    else:
        out.update(detected_layout="unknown", role=None)
    if out["quant_format"] is None and dtypes:
        out["quant_format"] = {"BF16": "bf16", "F16": "fp16", "F8_E4M3": "fp8"}.get(next(iter(dtypes)), None) \
            if len(dtypes) == 1 else None
    return out


def _directory_finding(path: Path) -> dict | None:
    manifest = path / "manifest.json"
    if manifest.is_file() and (path / "modelopt_nvfp4.pth").is_file():
        try:
            m = json.loads(manifest.read_text())
        except (OSError, ValueError):
            m = {}
        role = COMPONENT_ROLES.get(m.get("subfolder", ""), "other")
        notes = f"ModelOpt NVFP4 ({m.get('class', '?')})"
        if m.get("merged_lora"):
            notes += f"; merged LoRA {m['merged_lora']}"
        return {"detected_layout": "standard_diffusers" if role == "generator" else "companion", "role": role,
                "quant_format": "nvfp4", "tensor_count": None, "notes": notes,
                "size_bytes": (path / "modelopt_nvfp4.pth").stat().st_size}
    if (path / "model_index.json").is_file():
        return {"detected_layout": "standard_diffusers", "role": "pipeline", "quant_format": None,
                "tensor_count": None, "notes": "Diffusers pipeline (model_index.json)", "size_bytes": None}
    if (path / "config.json").is_file() and path.name in COMPONENT_ROLES and any(
            f.suffix in WEIGHT_SUFFIXES for f in path.iterdir() if f.is_file()):
        role = COMPONENT_ROLES[path.name]
        return {"detected_layout": "standard_diffusers" if role == "generator" else "companion", "role": role,
                "quant_format": None, "tensor_count": None, "notes": f"Diffusers component folder '{path.name}'",
                "size_bytes": sum(f.stat().st_size for f in path.iterdir() if f.is_file())}
    return None


def scan_root(root: str, quiet_s: float = 30.0, now: float | None = None) -> list[dict]:
    """Walk `root` recursively and return one finding per artifact (directory layout or loose weight file)."""
    now = time.time() if now is None else now
    findings: list[dict] = []
    root_path = Path(root)
    for dirpath, dirnames, filenames in os.walk(root_path):
        current = Path(dirpath)
        found = _directory_finding(current)
        if found:
            findings.append({"path": str(current), "relative_path": str(current.relative_to(root_path)),
                             "mtime": current.stat().st_mtime, **found})
            if found["role"] != "pipeline":
                dirnames[:] = []  # a component or converted checkpoint owns everything below it
                continue
            # A pipeline folder: keep walking so each component (text encoder, VAEs, transformers) is classified.
        for name in filenames:
            p = current / name
            if name.endswith(JUNK_SUFFIXES):
                continue
            try:
                st = p.stat()
            except OSError:
                continue
            if now - st.st_mtime < quiet_s:  # LIB-02: still being written
                continue
            if p.suffix != ".safetensors":
                continue
            base = {"path": str(p), "relative_path": str(p.relative_to(root_path)), "size_bytes": st.st_size,
                    "mtime": st.st_mtime}
            try:
                findings.append({**base, **classify_header(*read_safetensors_header(str(p)))})
            except (OSError, ValueError, struct.error):
                findings.append({**base, "detected_layout": "unknown", "role": None, "quant_format": None,
                                 "tensor_count": None, "notes": "Unreadable safetensors header"})
    return findings
