"""Header-only detection for Import Model (v1.4 IMPORT-04, IMPORT-05, LORA-07, LORA-08; v1.5 B6-01).

No weights are loaded: safetensors headers and directory markers only. Returns what the pipeline needs to choose a
branch: layout, role, LoRA key layout, ranks, AdaLN-targeted keys, a partition hint and a family hint.
"""
import json
import re
from pathlib import Path

from backend.library_scan import _directory_finding, classify_header, is_comfy_quantized, read_safetensors_header

PRUNED_MARKERS = ("adaln_t_table", "adaln_basis", "adaln_mean")

H3_KEY = re.compile(r"(transformer_blocks\.\d+|blocks[._]\d+[._](attn|mlp)|token_refiner|refiner_blocks|"
                    r"qkv_proj|adaln)")


def _lora_details(tensors: dict, name_hint: str) -> dict:
    keys = list(tensors)
    if any(k.startswith("lora_unet_") for k in keys):
        layout = "kohya"
    elif any(k.startswith(("diffusion_model.", "model.diffusion_model.")) for k in keys):
        layout = "comfyui"
    elif any(k.startswith("base_model.model.") for k in keys):
        layout = "peft"
    else:
        layout = "diffusers"
    ranks = sorted({min(v["shape"]) for k, v in tensors.items()
                    if ("lora_A" in k or "lora_down" in k) and isinstance(v, dict) and v.get("shape")})
    adaln = sum("adaln" in k.lower() for k in keys)
    family = "minimax_h3" if sum(bool(H3_KEY.search(k)) for k in keys) >= max(1, len(keys) // 4) else None
    hint = name_hint.lower()
    partition = "ref2va" if ("ref2v" in hint or "transformer_ref" in json.dumps(keys[:50])) else "both"
    return {"key_layout": layout, "ranks": ranks[:8], "adaln_keys": adaln, "family_hint": family,
            "partition_hint": partition, "tensor_count": len(keys), "comfy_quant": is_comfy_quantized(tensors)}


def detect(path: str) -> dict:
    """Classify an intake file or directory. Raises ValueError if it cannot be read."""
    p = Path(path)
    if p.is_dir():
        found = _directory_finding(p)
        if not found:
            raise ValueError("Directory is not a Diffusers component, pipeline or converted checkpoint.")
        layout = found["detected_layout"]
        return {"layout": "standard_diffusers" if layout in ("standard_diffusers", "companion") else layout,
                "role": found["role"], "quant_format": found["quant_format"], "notes": found["notes"],
                "is_dir": True, "component": p.name}
    if p.suffix != ".safetensors":
        raise ValueError("Only .safetensors files or Diffusers folders can be imported.")
    tensors, metadata = read_safetensors_header(str(p))
    c = classify_header(tensors, metadata)
    out = {"layout": c["detected_layout"], "role": c["role"], "quant_format": c["quant_format"],
           "notes": c["notes"], "tensor_count": c["tensor_count"], "is_dir": False,
           "metadata_keys": sorted(metadata)[:20], "comfy_quantized": is_comfy_quantized(tensors),
           "pruned": any(m in k for k in tensors for m in PRUNED_MARKERS)}
    if c["detected_layout"] == "lora":
        out["lora"] = _lora_details(tensors, p.name)
    return out


def lora_compatibility_notes(lora: dict) -> str:
    notes = [f"Source key layout {lora['key_layout']}", f"ranks {lora['ranks']}"]
    if lora["adaln_keys"]:
        notes.append(f"{lora['adaln_keys']} AdaLN-targeted keys: behaviour on converted H3 bases is untested "
                     "(LORA-08 / v1.5 B6-05)")
    return "; ".join(notes)
