#!/usr/bin/env python3
"""
Phase 0 converter: NVIDIA ModelOpt NVFP4 weights-only, for components too large to calibrate on the GPU.

Run in the ModelOpt virtualenv (~/.venvs/aimm-modelopt). It:
  1. loads one Diffusers component (a transformer or a text encoder) on the CPU in bf16,
  2. inserts NVFP4 weight quantizers with no calibration pass (weights-only NVFP4 needs none; on
     FLUX 3 Klein it scored PSNR 21.7 / SSIM 0.80 against bf16, close to AWQ's 22.3 / 0.81),
     keeping embedders, timestep conditioning, modulation and final projections at bf16,
  3. compresses the whole model to packed 4-bit storage on the CPU, so the bf16 model never has to
     fit on the card (a component larger than RAM leans on swap once),
  4. saves the converted component with mto.save (weights plus the ModelOpt state needed to restore it),
     and writes a small JSON manifest next to it.

AWQ needs forward passes through the full model and is left for a later, offloaded calibration.
This is the Phase 0 spike for the addendum's Import Model "convert and quantize once" step.
"""
import argparse
import gc
import json
import time
from datetime import datetime, timezone
from pathlib import Path

import torch

KEEP_BF16 = ["*embedder*", "*modulation*", "*norm_out*", "*proj_out*", "*x_embedders*", "*context_embedder*",
             "*img_in*", "*txt_in*", "*time_embed*", "*time_mod_proj*", "*projector*",
             "*adaln*", "*lm_head*", "*embed_tokens*", "*patch_embed*", "*caption_projection*",
             "*scale_shift*", "*timestep*", "*visual*"]  # vision tower kept: Ref2VA reads reference images


# Per-class patterns that are quantized after all. MiniMax H3's AdaLN projections hold 13.0 B of its 33.1 B
# parameters (26 GB at bf16, measured 2026-11-29); kept at bf16 the converted transformer is 37.5 GB and
# cannot sit on a 32 GB card. The on-the-fly torchao NVFP4 runs that produced the owner's preferred H3
# clips quantized them too.
# MiniMax-H3-Image runs the same 33.1 B transformer (13.0 B of it in AdaLN projections, counted 2026-12-11), so it
# gets the same treatment. Its per-step output heads (pdd_proj_out) stay bf16 through "*proj_out*".
QUANTIZE_ANYWAY = {"MiniMaxH3Transformer3DModel": ["*adaln*"], "MiniMaxH3ImageTransformer2DModel": ["*adaln*"]}


def keep_patterns(cls_name: str):
    return [p for p in KEEP_BF16 if p not in QUANTIZE_ANYWAY.get(cls_name, [])]


def quant_config(cls_name: str = ""):
    import copy
    import modelopt.torch.quantization as mtq
    cfg = copy.deepcopy(mtq.W4A16_NVFP4_CFG)
    qc = cfg["quant_cfg"]
    keep = keep_patterns(cls_name)
    extra = [{"quantizer_name": pat, "enable": False} for pat in keep]
    qc.extend(extra) if isinstance(qc, list) else qc.update({p: {"enable": False} for p in keep})
    return cfg


def load_component(model_dir: str, subfolder: str, cls_name: str):
    import diffusers
    import transformers
    cls = getattr(diffusers, cls_name, None) or getattr(transformers, cls_name)
    return cls.from_pretrained(model_dir, subfolder=subfolder, torch_dtype=torch.bfloat16,
                               low_cpu_mem_usage=True)


def merge_lora(model, lora_path: str, loader_cls: str, scale: float) -> int:
    """Fold a LoRA into the bf16 weights before quantizing, so it costs no VRAM at run time.

    Used for the H3 turbo (4-step / 8-step) LoRAs: they define a base variant picked once per movie,
    unlike user LoRAs, which stay separate adapters. The pipeline's loader class converts
    ComfyUI-format (diffusion_model.*) files. Returns the number of LoRA tensors applied.
    """
    import diffusers
    loader = getattr(diffusers, loader_cls, None)
    if loader is None:
        from diffusers.loaders import lora_pipeline
        loader = getattr(lora_pipeline, loader_cls)
    state = loader.lora_state_dict(lora_path)
    if isinstance(state, tuple):
        state = state[0]
    # The model here is one partition loaded on its own, so its keys must carry the "transformer." prefix.
    # A file written for the Ref2VA partition names it "transformer_ref."; strip that when converting it.
    state = {("transformer." + k[len("transformer_ref."):] if k.startswith("transformer_ref.") else k): v
             for k, v in state.items()}
    target = next((k[len("transformer."):].split(".lora_A")[0] for k in state
                   if k.startswith("transformer.") and ".lora_A" in k), None)
    if target is None:
        raise SystemExit(f"{lora_path}: no transformer LoRA keys after conversion")
    probe = model.get_submodule(target).weight
    probe_before = probe.detach().float().clone()
    before = bytes_of(model)
    loader.load_lora_into_transformer(state, model, adapter_name="merged")
    model.fuse_lora(lora_scale=scale, adapter_names=["merged"])
    model.unload_lora()
    # Size must be unchanged (H3 keeps some modules in fp32 by design, so no blanket dtype cast here).
    if bytes_of(model) != before:
        raise SystemExit(f"model size changed after merge ({before} -> {bytes_of(model)} bytes)")
    delta = (model.get_submodule(target).weight.detach().float() - probe_before).abs().max().item()
    if delta == 0:
        raise SystemExit(f"LoRA did not change {target}; merge failed")
    print(f"merge check: {target} max |delta| {delta:.3e}", flush=True)
    return len(state)


def top_level_blocks(model):
    """The repeated blocks (ModuleList children) that hold most of the weights."""
    blocks = []
    for name, mod in model.named_modules():
        if isinstance(mod, torch.nn.ModuleList) and len(mod) > 1:
            if not any(name.startswith(b + ".") for b, _ in blocks):
                blocks.append((name, mod))
    return blocks


def bytes_of(model):
    return sum(t.numel() * t.element_size() for t in list(model.parameters()) + list(model.buffers()))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model-dir", required=True)
    ap.add_argument("--subfolder", default="transformer")
    ap.add_argument("--cls", required=True, help="Diffusers or transformers class name")
    ap.add_argument("--out", required=True, help="Output folder for the converted component")
    ap.add_argument("--merge-lora", default=None, help="LoRA file to fold into the bf16 weights before quantizing")
    ap.add_argument("--lora-loader", default="MiniMaxH3LoraLoaderMixin",
                    help="Diffusers LoRA loader class that converts and routes the file")
    ap.add_argument("--lora-scale", type=float, default=1.0)
    args = ap.parse_args()

    import modelopt.torch.opt as mto
    import modelopt.torch.quantization as mtq

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    model = load_component(args.model_dir, args.subfolder, args.cls)
    model.eval()
    bf16_bytes = bytes_of(model)
    print(f"loaded {args.cls} on CPU in {time.time() - t0:.0f} s, {bf16_bytes / 1e9:.1f} GB", flush=True)

    merged_tensors = 0
    if args.merge_lora:
        tm = time.time()
        merged_tensors = merge_lora(model, args.merge_lora, args.lora_loader, args.lora_scale)
        print(f"merged {Path(args.merge_lora).name} ({merged_tensors} tensors, scale {args.lora_scale}) "
              f"in {time.time() - tm:.0f} s", flush=True)

    t1 = time.time()
    mtq.quantize(model, quant_config(args.cls), forward_loop=None)  # weights-only: amax comes from the weights
    print(f"quantizers inserted in {time.time() - t1:.0f} s", flush=True)

    # Compress the whole model once, on the CPU. Compressing block by block registers a separate
    # ModelOpt state per block, which mto.save/restore rejects; CPU compression is bit-identical to GPU
    # compression (checked on 2026-11-29) and needs no VRAM.
    t2 = time.time()
    n = sum(len(ml) for _, ml in top_level_blocks(model))
    mtq.compress(model)
    gc.collect()
    nvfp4_bytes = bytes_of(model)
    kept = sorted(n for n, m in model.named_modules()
                  if hasattr(m, "weight_quantizer") and not m.weight_quantizer.is_enabled)
    print(f"compressed {n} blocks in {time.time() - t2:.0f} s: {bf16_bytes / 1e9:.1f} GB -> {nvfp4_bytes / 1e9:.1f} GB",
          flush=True)

    t3 = time.time()
    mto.save(model, str(out / "modelopt_nvfp4.pth"))
    manifest = {
        "source": args.model_dir, "subfolder": args.subfolder, "class": args.cls,
        "recipe": "ModelOpt W4A16_NVFP4 (weights-only, no AWQ calibration)",
        "merged_lora": Path(args.merge_lora).name if args.merge_lora else None,
        "merged_lora_scale": args.lora_scale if args.merge_lora else None,
        "merged_lora_tensors": merged_tensors or None,
        "kept_bf16_patterns": keep_patterns(args.cls), "kept_bf16_linear_count": len(kept),
        "bf16_gb": round(bf16_bytes / 1e9, 2), "nvfp4_gb": round(nvfp4_bytes / 1e9, 2),
        "blocks_compressed": n, "converted": datetime.now(timezone.utc).isoformat(),
        "modelopt": __import__("importlib.metadata", fromlist=["x"]).version("nvidia-modelopt"),
        "torch": torch.__version__, "seconds_total": round(time.time() - t0, 1),
    }
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2))
    print(f"saved in {time.time() - t3:.0f} s -> {out}", flush=True)
    print(json.dumps(manifest, indent=2), flush=True)


if __name__ == "__main__":
    main()
