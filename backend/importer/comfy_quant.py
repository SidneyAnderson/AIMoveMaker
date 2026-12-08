"""ComfyUI-format H3 sources to Diffusers (Import Model; Sid's Dec 7, 2026 direction: convert, never reject).

Two jobs, both run in the import worker (torch and safetensors are imported lazily):

1. Dequantize ComfyUI quantized weights back to dense tensors.
   - `int8_tensorwise` (stock ComfyUI, comfy-kitchen): `<layer>.weight` int8 [out, in], `<layer>.weight_scale` fp32
     [out, 1] and a `<layer>.comfy_quant` uint8 JSON marker, e.g.
     `{"format": "int8_tensorwise", "convrot": true, "convrot_groupsize": 256}`.
   - ConvRot rotates the weight along the input axis before quantizing: `W_rot = W @ blockdiag(H)^T`, with `H` the
     normalized regular Hadamard (Kronecker powers of a 4x4 block, comfy-kitchen `_build_hadamard`). `H` is symmetric
     and orthogonal, so the original basis is `W = W_rot @ blockdiag(H)`; the un-rotation itself is exact.
   - fp8 with a scale (`float8_e4m3fn` marker, or the older `scale_weight` key) is `weight.float() * scale`.
   Dequantized weights carry the int8/fp8 rounding error of the quantized file; the result is marked lossy.
2. Rename ComfyUI / musubi-tuner (`lora_unet_`) / `diffusion_model.` module names to the Diffusers
   `MiniMaxH3Transformer3DModel` names (fused `attn.qkv_proj` split into `to_q`/`to_k`/`to_v`, `mlp.fc1`'s
   `[gate; value]` halves swapped to Diffusers' SwiGLU `[value; gate]`, `transformer.` prefix on LoRAs).

QKV order: ComfyUI-layout files store the fused projection as `[q_all; k_all; v_all]` (checked on December 8, 2026:
Comfy-Org `minimax_h3_fl2va_int8_convrot` refiner qkv rows equal the Diffusers `to_q` rows). The raw MiniMax release is
per-head interleaved `(heads, 3, head_dim)`; `qkv_order="interleaved"` handles that one.
"""
from __future__ import annotations

import json
import math
import re
from pathlib import Path

from backend.importer.convert import ImportStepError

NUM_HEADS, HEAD_DIM = 56, 128
SHARD_BYTES = 5 * 1024 ** 3
QUANT_SIDE_SUFFIXES = (".comfy_quant", ".weight_scale", ".scale_weight", ".input_scale")
SUPPORTED_FORMATS = ("int8_tensorwise", "float8_e4m3fn", "float8_e5m2")

_MUSUBI_MODULES = [
    (r"blocks_(\d+)_attn_(qkv|out)_proj", r"blocks.\1.attn.\2_proj"),
    (r"blocks_(\d+)_mlp_fc([12])", r"blocks.\1.mlp.fc\2"),
    (r"blocks_(\d+)_adaln_proj_linear", r"blocks.\1.adaln_proj.linear"),
    (r"token_refiner_blocks_(\d+)_attn_(qkv|out)_proj", r"token_refiner.blocks.\1.attn.\2_proj"),
    (r"token_refiner_blocks_(\d+)_mlp_fc([12])", r"token_refiner.blocks.\1.mlp.fc\2"),
    (r"(video|audio)_patch_proj", r"\1_patch_proj"),
    (r"condition_proj", "condition_proj"),
    (r"time_embedder_proj_(in|out)", r"time_embedder.proj_\1"),
    (r"final_layer_adaln_proj_linear", "final_layer.adaln_proj.linear"),
    (r"final_layer_(video|audio)_out", r"final_layer.\1_out"),
]
_STANDALONE = {
    "video_patch_proj": "proj_in", "audio_patch_proj": "audio_proj_in", "condition_proj": "context_embedder",
    "time_embedder.proj_in": "time_embedder.linear_1", "time_embedder.proj_out": "time_embedder.linear_2",
    "final_layer.adaln_proj.linear": "norm_out.linear", "final_layer.norm": "norm_out.norm",
    "final_layer.video_out": "proj_out", "final_layer.audio_out": "audio_proj_out",
    "token_refiner.final_norm": "token_refiner.final_norm",
}
_IN_BLOCK = {"attn.out_proj": "attn.to_out.0", "attn.q_norm": "attn.norm_q", "attn.k_norm": "attn.norm_k",
             "mlp.fc1": "ff.net.0.proj", "mlp.fc2": "ff.net.2", "adaln_proj.linear": "adaln_proj.linear",
             "norm1": "norm1", "norm2": "norm2", "attn.qkv_proj": "attn.qkv_proj"}
_BLOCK = re.compile(r"^(blocks|token_refiner\.blocks)\.(\d+)\.(.+)$")
_DROP = {"rope.inv_freq"}
PRUNED_MARKERS = ("adaln_t_table", "adaln_basis", "adaln_mean")


# ---------------------------------------------------------------------------------------------------------------
# Dequantization
# ---------------------------------------------------------------------------------------------------------------

def build_hadamard(size: int, dtype=None):
    """Normalized regular Hadamard (comfy-kitchen `_build_hadamard`): Kronecker powers of a 4x4 block / sqrt(size)."""
    import torch

    if size < 4 or (size & (size - 1)) or math.log(size, 4) % 1:
        raise ImportStepError("conversion_failed", f"ConvRot group size {size} is not a power of 4.")
    h4 = torch.tensor([[1, 1, 1, -1], [1, 1, -1, 1], [1, -1, 1, 1], [-1, 1, 1, 1]], dtype=torch.float64)
    h = h4
    while h.shape[0] < size:
        h = torch.kron(h, h4)
    return (h / math.sqrt(size)).to(dtype or torch.float32)


def rotate_input_groups(w, group: int):
    """`w @ blockdiag(H)` over the input axis. Applied to a ConvRot weight it restores the original basis (H = H^T,
    H @ H = I); applied to an original weight it gives the rotated one (comfy-kitchen `_rotate_weight`)."""
    out_f, in_f = w.shape
    if in_f % group:
        raise ImportStepError("conversion_failed",
                              f"ConvRot group size {group} does not divide the input width {in_f}.")
    h = build_hadamard(group).to(w.dtype)
    return (w.reshape(out_f, in_f // group, group) @ h).reshape(out_f, in_f)


def parse_marker(raw) -> dict:
    try:
        data = bytes(raw.tolist()) if hasattr(raw, "tolist") else bytes(raw)
        return json.loads(data.decode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise ImportStepError("conversion_failed", f"Unreadable comfy_quant marker ({type(exc).__name__}).") from exc


def dequantize(weight, scale, marker: dict | None, layer: str):
    """Dense fp32 weight from a quantized ComfyUI layer."""
    import torch

    fmt = (marker or {}).get("format") or ("int8_tensorwise" if weight.dtype == torch.int8 else
                                           "float8_e4m3fn" if "float8" in str(weight.dtype) else None)
    if fmt not in SUPPORTED_FORMATS:
        raise ImportStepError("conversion_failed",
                              f"Layer {layer} uses ComfyUI quant format {fmt!r}, which has no dequantizer yet "
                              f"(supported: {', '.join(SUPPORTED_FORMATS)}). The original file is unchanged.")
    w = weight.to(torch.float32)
    if scale is not None:
        s = scale.to(torch.float32)
        w = w * (s if s.ndim == 0 or s.numel() == 1 else s.reshape(-1, *([1] * (w.ndim - 1))))
    if marker and marker.get("convrot"):
        w = rotate_input_groups(w, int(marker.get("convrot_groupsize") or 256))
    return w


class _Reader:
    """Lazy tensor access to one safetensors file with ComfyUI quantization resolved per layer."""

    def __init__(self, path: str):
        from safetensors import safe_open

        self._f = safe_open(path, framework="pt", device="cpu")
        self.keys = set(self._f.keys())
        self.metadata = self._f.metadata() or {}
        self.quantized_layers = {k[: -len(".comfy_quant")] for k in self.keys if k.endswith(".comfy_quant")}
        self.quantized_layers |= {k[: -len(".weight_scale")] for k in self.keys if k.endswith(".weight_scale")}
        self.quantized_layers |= {k[: -len(".scale_weight")] for k in self.keys if k.endswith(".scale_weight")}
        self.dequantized: list[str] = []

    def payload_keys(self) -> list[str]:
        return sorted(k for k in self.keys if not k.endswith(QUANT_SIDE_SUFFIXES))

    def get(self, key: str):
        t = self._f.get_tensor(key)
        layer = key[: -len(".weight")] if key.endswith(".weight") else None
        if layer is None or layer not in self.quantized_layers:
            return t
        marker = parse_marker(self._f.get_tensor(layer + ".comfy_quant")) if layer + ".comfy_quant" in self.keys \
            else None
        scale = None
        for sk in (layer + ".weight_scale", layer + ".scale_weight"):
            if sk in self.keys:
                scale = self._f.get_tensor(sk)
        if scale is None and (marker or {}).get("format") == "int8_tensorwise":
            raise ImportStepError("conversion_failed", f"Layer {layer} is int8 but has no weight_scale tensor.")
        self.dequantized.append(layer)
        return dequantize(t, scale, marker, layer)


def has_comfy_quant(keys) -> bool:
    return any(k.endswith((".comfy_quant", ".weight_scale", ".scale_weight")) for k in keys)


# ---------------------------------------------------------------------------------------------------------------
# Key mapping
# ---------------------------------------------------------------------------------------------------------------

def comfy_module_to_diffusers(module: str) -> str:
    """Map one ComfyUI module path (no `.weight` suffix) to its Diffusers path; `attn.qkv_proj` stays fused here."""
    if module in _STANDALONE:
        return _STANDALONE[module]
    m = _BLOCK.match(module)
    if m:
        group, idx, rest = m.groups()
        if rest not in _IN_BLOCK:
            raise ImportStepError("conversion_failed", f"{module} is not a MiniMax-H3 block module.")
        prefix = "transformer_blocks" if group == "blocks" else "token_refiner.refiner_blocks"
        return f"{prefix}.{idx}.{_IN_BLOCK[rest]}"
    raise ImportStepError("conversion_failed", f"{module} is not a MiniMax-H3 module this converter knows.")


def split_qkv(t, order: str = "concat"):
    """Fused qkv rows -> (q, k, v). `concat` = [q_all; k_all; v_all] (ComfyUI), `interleaved` = (heads, 3, head_dim)."""
    if t.shape[0] % 3:
        raise ImportStepError("conversion_failed", f"Fused qkv has {t.shape[0]} rows, not divisible by 3.")
    if order == "interleaved":
        heads = t.shape[0] // (3 * HEAD_DIM)
        g = t.reshape(heads, 3, HEAD_DIM, *t.shape[1:])
        return tuple(g[:, i].reshape(heads * HEAD_DIM, *t.shape[1:]).contiguous() for i in range(3))
    return tuple(c.contiguous() for c in t.chunk(3, dim=0))


def swap_fc1(t):
    """[gate; value] (ComfyUI) <-> [value; gate] (Diffusers SwiGLU)."""
    import torch

    a, b = t.chunk(2, dim=0)
    return torch.cat([b, a], dim=0).contiguous()


def _unflatten_musubi(module: str) -> str:
    for pattern, repl in _MUSUBI_MODULES:
        if re.fullmatch(pattern, module):
            return re.sub(pattern, repl, module)
    raise ImportStepError("lora_conversion_failed",
                          f"lora_unet_{module} does not name a MiniMax-H3 module (musubi-tuner layout).")


# ---------------------------------------------------------------------------------------------------------------
# LoRA
# ---------------------------------------------------------------------------------------------------------------

_LORA_SUFFIX = re.compile(r"^(?P<mod>.+?)\.(?P<kind>lora_down|lora_up|lora_A|lora_B|alpha)(\.default)?(\.weight)?$")


def is_diffusers_lora(keys) -> bool:
    return all(k.startswith(("transformer.", "transformer_ref.")) or k.startswith(("transformer_blocks.",
                                                                                     "token_refiner.refiner"))
               for k in keys)


def convert_lora(src: str, dst: str, qkv_order: str = "concat") -> dict:
    """Write a Diffusers-named H3 LoRA (`transformer.` prefix, alpha folded into lora_B). Returns provenance."""
    import torch
    from safetensors.torch import save_file

    r = _Reader(src)
    keys = r.payload_keys()
    source_format = ("musubi_kohya" if any(k.startswith("lora_unet_") for k in keys) else
                     "comfyui" if any(k.startswith("diffusion_model.") for k in keys) else
                     "diffusers" if is_diffusers_lora(keys) else "comfyui_bare")
    extra = [k for k in keys if any(t in k for t in ("dora_scale", "hada_", "lokr_", ".diff", "lora_mid"))]
    if extra:
        raise ImportStepError("lora_conversion_failed",
                              f"{len(extra)} tensors are LyCORIS/DoRA terms (e.g. {extra[0]}); only plain LoRA "
                              "down/up pairs convert to Diffusers.")
    out: dict = {}
    if source_format == "diffusers":
        for k in keys:
            t = r.get(k)
            out[k] = t.to(torch.bfloat16) if r.dequantized and t.dtype == torch.float32 else t.contiguous()
    else:
        mods: dict[str, dict] = {}
        for k in keys:
            name = k.removeprefix("diffusion_model.")
            if name.startswith("lora_unet_"):
                flat, _, rest = name.removeprefix("lora_unet_").partition(".")
                name = f"{_unflatten_musubi(flat)}.{rest}"
            m = _LORA_SUFFIX.match(name)
            if not m:
                raise ImportStepError("lora_conversion_failed", f"{k} is not a LoRA down/up/alpha tensor.")
            mods.setdefault(m.group("mod"), {})[m.group("kind")] = k
        for mod, parts in sorted(mods.items()):
            down_k = parts.get("lora_down") or parts.get("lora_A")
            up_k = parts.get("lora_up") or parts.get("lora_B")
            if not (down_k and up_k):
                raise ImportStepError("lora_conversion_failed", f"{mod} is missing its down or up matrix.")
            down, up = r.get(down_k), r.get(up_k)
            rank = down.shape[0]
            if "alpha" in parts:
                scale = float(r.get(parts["alpha"]).float().item()) / rank
                if scale != 1.0:
                    up = (up.float() * scale).to(up.dtype)
            target = comfy_module_to_diffusers(mod)
            if target.endswith("attn.qkv_proj"):
                base = target[: -len("qkv_proj")]
                for name, part in zip(("to_q", "to_k", "to_v"), split_qkv(up, qkv_order)):
                    out[f"transformer.{base}{name}.lora_A.weight"] = down.clone().contiguous()
                    out[f"transformer.{base}{name}.lora_B.weight"] = part
                continue
            if target.endswith("ff.net.0.proj"):
                up = swap_fc1(up)
            out[f"transformer.{target}.lora_A.weight"] = down.contiguous()
            out[f"transformer.{target}.lora_B.weight"] = up.contiguous()
    if r.dequantized:
        out = {k: (v.to(torch.bfloat16) if v.is_floating_point() and v.dtype == torch.float32 else v)
               for k, v in out.items()}
    lossy = bool(r.dequantized)
    # One metadata key: safetensors writes metadata in hash order, and the importer dedups by the artifact's hash.
    meta = {"aimm_conversion": json.dumps({"converted_from": source_format, "dequantized_layers": len(r.dequantized),
                                           "lossy": lossy, "qkv_order": qkv_order}, sort_keys=True)}
    save_file(out, dst, metadata=meta)
    return {"kind": "lora", "source_format": source_format + ("+comfy_quant" if lossy else ""),
            "conversion": (["dequantize_comfy_quant"] if lossy else []) +
                          ([] if source_format == "diffusers" else ["rename_to_diffusers", "split_qkv", "swap_fc1",
                                                                     "fold_alpha"]),
            "dequantized_layers": len(r.dequantized), "output_dtype": "bf16" if lossy else "source",
            "lossy": lossy, "tensors_out": len(out),
            "lossy_note": ("Dequantized from ComfyUI quantized weights: the quantization error of the source file is "
                           "kept, the ConvRot un-rotation is exact." if lossy else
                           "Lossless: renamed and split only, values unchanged (alpha/rank folded into lora_B).")}


# ---------------------------------------------------------------------------------------------------------------
# Full checkpoint
# ---------------------------------------------------------------------------------------------------------------

def is_pruned(keys) -> bool:
    return any(any(m in k for m in PRUNED_MARKERS) for k in keys)


def convert_checkpoint(src: str, out_dir: Path, config_src: Path | None, qkv_order: str = "concat",
                       shard_bytes: int = SHARD_BYTES, progress=None) -> dict:
    """ComfyUI H3 transformer (BF16, int8 ConvRot or fp8 scaled) -> Diffusers component folder in BF16, sharded with
    an index, plus the H3 `config.json`. Streams one tensor at a time. Returns provenance."""
    import torch
    from safetensors.torch import save_file

    r = _Reader(src)
    keys = r.payload_keys()
    if is_pruned(keys):
        raise ImportStepError("conversion_failed",
                              "This is a pruned H3 checkpoint (adaln_t_table / pruned AdaLN). Its weights dequantize, "
                              "but the pruned AdaLN cannot be expanded back to the per-block AdaLN the Diffusers "
                              "transformer needs until that formula is verified (addendum R2). Import the unpruned "
                              "file (minimax_h3_*_int8_convrot or *_bf16) instead. The original is unchanged.")
    out_dir.mkdir(parents=True, exist_ok=True)
    shard: dict = {}
    size = 0
    shards: list[dict] = []
    weight_map: dict[str, str] = {}

    def flush():
        nonlocal shard, size
        if not shard:
            return
        name = f"diffusion_pytorch_model-{len(shards) + 1:05d}.safetensors"
        save_file(shard, str(out_dir / name), metadata={"format": "pt"})
        shards.append({"name": name, "keys": list(shard)})
        for k in shard:
            weight_map[k] = name
        shard, size = {}, 0

    def put(k, t):
        nonlocal size
        t = t.contiguous()
        shard[k] = t
        size += t.numel() * t.element_size()
        if size >= shard_bytes:
            flush()

    for i, k in enumerate(keys):
        if k in _DROP:
            continue
        module, _, suffix = k.rpartition(".")
        before = len(r.dequantized)
        t = r.get(k)
        if len(r.dequantized) > before:  # dequantized just now: fp32 -> bf16
            t = t.to(torch.bfloat16)
        target = comfy_module_to_diffusers(module)
        if target.endswith("attn.qkv_proj"):
            base = target[: -len("qkv_proj")]
            for name, part in zip(("to_q", "to_k", "to_v"), split_qkv(t, qkv_order)):
                put(f"{base}{name}.{suffix}", part)
        else:
            if target.endswith("ff.net.0.proj"):
                t = swap_fc1(t)
            put(f"{target}.{suffix}", t)
        if progress:
            progress(i + 1, len(keys))
    flush()
    # Shard names carry the final count the way Diffusers writes them.
    total = len(shards)
    final_map = {}
    for idx, s in enumerate(shards, 1):
        new = f"diffusion_pytorch_model-{idx:05d}-of-{total:05d}.safetensors"
        (out_dir / s["name"]).rename(out_dir / new)
        for k in s["keys"]:
            final_map[k] = new
    (out_dir / "diffusion_pytorch_model.safetensors.index.json").write_text(json.dumps(
        {"metadata": {"aimm_converted_from": "comfyui"}, "weight_map": final_map}, indent=1))
    if config_src is not None and Path(config_src).is_file():
        (out_dir / "config.json").write_text(Path(config_src).read_text())
    lossy = bool(r.dequantized)
    return {"kind": "checkpoint", "source_format": "comfyui" + ("+comfy_quant" if lossy else ""),
            "conversion": (["dequantize_comfy_quant", "undo_convrot"] if lossy else []) +
                          ["rename_to_diffusers", "split_qkv", "swap_fc1"],
            "dequantized_layers": len(r.dequantized), "output_dtype": "bf16", "lossy": lossy,
            "shards": total, "tensors_out": len(final_map),
            "lossy_note": ("Dequantized from int8/fp8: the quantization error of the source file is kept (it is then "
                           "quantized again to NVFP4 for the app); the ConvRot un-rotation is exact." if lossy else
                           "Renamed and split only, values unchanged.")}
