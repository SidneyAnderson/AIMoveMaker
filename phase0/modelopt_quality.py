#!/usr/bin/env python3
"""
Phase 0 quality test: NVIDIA ModelOpt NVFP4 against the bf16 ("native") model, optionally with a LoRA.

Run in the ModelOpt virtualenv (~/.venvs/aimm-modelopt). For one image model it:
  1. renders a fixed set of test prompts at bf16 (the reference), and again with the LoRA if one is given,
  2. for each NVFP4 variant: reloads the bf16 transformer, calibrates it on a separate prompt set,
     renders the same prompts and seeds, scores each image against bf16, then attaches the LoRA and
     scores the LoRA images against bf16 + LoRA,
  3. compresses the calibrated weights to real NVFP4 storage and measures peak VRAM and speed,
  4. writes side-by-side grids and phase0/results/modelopt_<model_key>.json.

Quality numbers come from the calibrated (simulated) quantization, which computes the same values the
deployed format does. Speed numbers come from the compressed model in plain PyTorch.

Owner decision (2026-11-29): the recipe is NVFP4 weights-only with AWQ ("weight_only_awq"); variants
that quantize activations to 4 bits washed images out on FLUX 3 Klein.
"""
import argparse
import copy
import gc
import json
import math
import time
from datetime import datetime, timezone
from pathlib import Path

import torch
import torch.nn.functional as F

RESULTS = Path(__file__).parent / "results"
SAMPLES = RESULTS / "samples" / "modelopt"

TEST_PROMPTS = [
    "A weathered fisherman mending nets on a wooden dock at dawn, soft fog over the harbor, 35mm film, shallow depth of field",
    "Interior of a 1970s diner at night, neon reflections on chrome, a waitress pouring coffee, cinematic lighting",
    "A lone rider on horseback crossing a red desert canyon at golden hour, wide anamorphic shot",
    "Close-up portrait of an elderly woman with freckles and silver hair, window light, film grain",
    "A rain-soaked city street at night, people with umbrellas, reflections in puddles, teal and orange grade",
    "A medieval castle on a cliff above stormy seas, lightning in the distance, epic matte painting style",
]
CALIB_PROMPTS = [
    "A child flying a kite on a grassy hill, summer afternoon",
    "Macro photograph of a dew drop on a spider web",
    "A busy Tokyo intersection seen from above at dusk",
    "An astronaut floating inside a space station module",
    "A golden retriever running through autumn leaves",
    "A bowl of ramen on a wooden table, steam rising, top-down",
    "Snow-covered pine forest under the northern lights",
    "A jazz trio performing in a dim smoky club",
    "Old library with tall bookshelves and a rolling ladder",
    "A sailboat on a calm turquoise sea near white cliffs",
    "Street market in Marrakech with spices and lanterns",
    "A vintage red sports car on a coastal mountain road",
    "Portrait of a young man in a denim jacket, overcast light",
    "A waterfall in a lush tropical jungle, long exposure",
    "Futuristic city skyline with flying vehicles at sunset",
    "A cat sleeping on a sunny windowsill with potted plants",
]
# Layers kept at bf16: input embedders, timestep conditioning, modulation, text projection, final projection.
KEEP_BF16 = ["*embedder*", "*modulation*", "*norm_out*", "*proj_out*", "*x_embedders*", "*context_embedder*",
             "*img_in*", "*txt_in*", "*time_embed*", "*time_mod_proj*", "*projector*"]


# ---------------------------------------------------------------------------
# Model adapters
# ---------------------------------------------------------------------------

class Flux3:
    key = "flux_3_image_klein"
    steps, guidance = 16, None

    def __init__(self, model_dir):
        from diffusers import ModularPipeline
        self.model_dir = model_dir
        pipe = ModularPipeline.from_pretrained(model_dir)
        blocks = pipe.blocks
        blocks.sub_blocks.pop("prompt_upsampler")  # skipped on 32 GB per addendum R14
        pipe = blocks.init_pipeline(model_dir)
        pipe.load_components(names=["transformer", "text_encoder", "tokenizer", "vae"], dtype=torch.bfloat16)
        for name in ("transformer", "text_encoder", "vae"):
            getattr(pipe, name).to("cuda")
        self.pipe = pipe

    @property
    def transformer(self):
        return self.pipe.transformer

    def reload_transformer(self):
        from diffusers import Flux3Transformer2DModel
        self.pipe.transformer.to("cpu"); gc.collect(); torch.cuda.empty_cache()
        t = Flux3Transformer2DModel.from_pretrained(self.model_dir, subfolder="transformer",
                                                    torch_dtype=torch.bfloat16).to("cuda")
        self.pipe.update_components(transformer=t); gc.collect(); torch.cuda.empty_cache()
        return t

    def render(self, prompt, seed, steps, size):
        gen = torch.Generator("cpu").manual_seed(seed)
        return self.pipe(prompt=prompt, height=size, width=size, num_inference_steps=steps,
                         generator=gen, output="images")[0]

    def load_lora(self, path):
        # Flux3LoraLoaderMixin converts original-format (diffusion_model.*) keys on load.
        self.pipe.load_lora_weights(path, adapter_name="test_lora")

    def unload_lora(self):
        self.pipe.unload_lora_weights()


class Krea2:
    key = "krea_2_turbo"
    steps, guidance = 8, 0.0

    def __init__(self, model_dir):
        from diffusers import Krea2Pipeline
        self.model_dir = model_dir
        # bf16 transformer (25.6 GB) + text encoder (8.9 GB) exceed the card together, so move whole
        # components on and off; the transformer alone fits.
        self.pipe = Krea2Pipeline.from_pretrained(model_dir, torch_dtype=torch.bfloat16)
        self.pipe.enable_model_cpu_offload()

    @property
    def transformer(self):
        return self.pipe.transformer

    def reload_transformer(self):
        from diffusers import Krea2Pipeline, Krea2Transformer2DModel
        self.pipe = None; gc.collect(); torch.cuda.empty_cache()
        t = Krea2Transformer2DModel.from_pretrained(self.model_dir, subfolder="transformer",
                                                    torch_dtype=torch.bfloat16)
        self.pipe = Krea2Pipeline.from_pretrained(self.model_dir, transformer=t, torch_dtype=torch.bfloat16)
        self.pipe.enable_model_cpu_offload()
        return t

    def render(self, prompt, seed, steps, size):
        gen = torch.Generator("cpu").manual_seed(seed)
        return self.pipe(prompt=prompt, height=size, width=size, num_inference_steps=steps,
                         guidance_scale=self.guidance, generator=gen).images[0]

    def load_lora(self, path):
        self.pipe.load_lora_weights(path, adapter_name="test_lora")

    def unload_lora(self):
        self.pipe.unload_lora_weights()


MODELS = {"flux3": (Flux3, "/mnt/a/CodeModels/models/flux-3-image-klein"),
          "krea2": (Krea2, "/mnt/a/CodeModels/models/Krea-2-Turbo")}


# ---------------------------------------------------------------------------
# Scoring and quantization
# ---------------------------------------------------------------------------

def to_tensor(img):
    import numpy as np
    return torch.from_numpy(np.asarray(img.convert("RGB"), dtype="float32") / 255.0).permute(2, 0, 1)


def psnr(a, b):
    mse = F.mse_loss(a, b).item()
    return float("inf") if mse == 0 else 10 * math.log10(1.0 / mse)


def ssim(a, b, win=11, sigma=1.5):
    """Mean SSIM over RGB with a Gaussian window (Wang et al. 2004 constants)."""
    coords = torch.arange(win, dtype=torch.float32) - win // 2
    g = torch.exp(-(coords ** 2) / (2 * sigma ** 2)); g = g / g.sum()
    k = (g[:, None] * g[None, :]).expand(3, 1, win, win)
    a, b = a[None], b[None]
    mu_a = F.conv2d(a, k, groups=3); mu_b = F.conv2d(b, k, groups=3)
    s_aa = F.conv2d(a * a, k, groups=3) - mu_a ** 2
    s_bb = F.conv2d(b * b, k, groups=3) - mu_b ** 2
    s_ab = F.conv2d(a * b, k, groups=3) - mu_a * mu_b
    c1, c2 = 0.01 ** 2, 0.03 ** 2
    m = ((2 * mu_a * mu_b + c1) * (2 * s_ab + c2)) / ((mu_a ** 2 + mu_b ** 2 + c1) * (s_aa + s_bb + c2))
    return m.mean().item()


def score(ref, img):
    a, b = to_tensor(ref), to_tensor(img)
    return {"psnr": round(psnr(a, b), 2), "ssim": round(ssim(a, b), 4)}


def mean_scores(scores):
    return {"psnr_mean": round(sum(s["psnr"] for s in scores) / len(scores), 2),
            "ssim_mean": round(sum(s["ssim"] for s in scores) / len(scores), 4)}


def quant_config(name: str):
    import modelopt.torch.quantization as mtq
    base = {"awq": mtq.NVFP4_AWQ_LITE_CFG, "plain": mtq.NVFP4_DEFAULT_CFG,
            "weight_only": mtq.W4A16_NVFP4_CFG, "weight_only_awq": mtq.W4A16_NVFP4_CFG,
            "svdquant": mtq.NVFP4_SVDQUANT_DEFAULT_CFG}[name]
    cfg = copy.deepcopy(base)
    if name == "weight_only_awq":
        # 4-bit weights, bf16 activations, AWQ calibration: the recipe in the owner's ComfyUI
        # H3 text-encoder file (pre_quant_scale present, no input scales).
        cfg["algorithm"] = "awq_lite"
    qc = cfg["quant_cfg"]
    extra = [{"quantizer_name": pat, "enable": False} for pat in KEEP_BF16]
    if isinstance(qc, list):
        qc.extend(extra)
    else:  # older dict form
        for pat in KEEP_BF16:
            qc[pat] = {"enable": False}
    return cfg


def render_set(model, prompts, steps, size, tag, out_dir):
    imgs = []
    for i, p in enumerate(prompts):
        img = model.render(p, 42, steps, size)
        img.save(out_dir / f"p{i}_{tag}.png"); imgs.append(img)
    return imgs


def timed(model, steps, size, n=2):
    torch.cuda.synchronize(); t0 = time.time()
    for i in range(n):
        model.render(TEST_PROMPTS[i], 42, steps, size)
    torch.cuda.synchronize()
    return round((time.time() - t0) / n, 2)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", choices=list(MODELS), default="flux3")
    ap.add_argument("--model-dir", default=None)
    ap.add_argument("--model-key", default=None, help="Results name; defaults to the model's key")
    ap.add_argument("--variants", nargs="+", default=["weight_only_awq"])
    ap.add_argument("--lora", default=None, help="Path to a LoRA safetensors file to test on bf16 and on each variant")
    ap.add_argument("--steps", type=int, default=None)
    ap.add_argument("--size", type=int, default=1024)
    ap.add_argument("--calib-steps", type=int, default=None)
    args = ap.parse_args()

    import modelopt.torch.quantization as mtq
    from PIL import Image

    cls, default_dir = MODELS[args.model]
    model = cls(args.model_dir or default_dir)
    key = args.model_key or model.key
    steps = args.steps or model.steps
    calib_steps = args.calib_steps or steps
    out_dir = SAMPLES / key
    out_dir.mkdir(parents=True, exist_ok=True)
    report = {"model_key": key, "model": args.model, "test_date": datetime.now(timezone.utc).isoformat(),
              "pytorch": torch.__version__, "steps": steps, "size": args.size, "lora": args.lora,
              "test_prompts": TEST_PROMPTS, "calibration_prompts": len(CALIB_PROMPTS),
              "kept_bf16": KEEP_BF16, "variants": {}}

    # 1. bf16 reference, with and without the LoRA
    torch.cuda.reset_peak_memory_stats()
    refs = render_set(model, TEST_PROMPTS, steps, args.size, "bf16", out_dir)
    report["bf16"] = {"peak_vram_gb": round(torch.cuda.max_memory_reserved() / 1e9, 2),
                      "sec_per_image": timed(model, steps, args.size)}
    lora_refs = None
    if args.lora:
        try:
            model.load_lora(args.lora)
            lora_refs = render_set(model, TEST_PROMPTS, steps, args.size, "bf16_lora", out_dir)
            report["bf16"]["lora_effect_vs_bf16"] = mean_scores([score(r, l) for r, l in zip(refs, lora_refs)])
            model.unload_lora()
        except Exception as exc:  # noqa: BLE001
            report["bf16"]["lora_error"] = f"{type(exc).__name__}: {str(exc)[:500]}"
            print("LoRA on bf16 failed:", exc, flush=True)
    print("bf16:", report["bf16"], flush=True)

    grids = {i: [refs[i]] + ([lora_refs[i]] if lora_refs else []) for i in range(len(TEST_PROMPTS))}
    columns = ["bf16"] + (["bf16+lora"] if lora_refs else [])

    for variant in args.variants:
        print(f"=== {variant}", flush=True)
        t = model.reload_transformer()
        calib = lambda _m: [model.render(p, 7, calib_steps, args.size) for p in CALIB_PROMPTS]  # noqa: E731
        t0 = time.time()
        try:
            mtq.quantize(t, quant_config(variant), forward_loop=calib)
        except Exception as exc:  # noqa: BLE001
            report["variants"][variant] = {"status": "error", "error": f"{type(exc).__name__}: {str(exc)[:500]}"}
            print("quantize failed:", exc, flush=True)
            continue
        entry = {"status": "ok", "calibration_sec": round(time.time() - t0, 1)}
        imgs = render_set(model, TEST_PROMPTS, steps, args.size, variant, out_dir)
        per = [score(r, im) for r, im in zip(refs, imgs)]
        entry.update(mean_scores(per)); entry["per_prompt"] = per
        for i, im in enumerate(imgs):
            grids[i].append(im)
        columns.append(variant)
        if lora_refs:
            try:
                model.load_lora(args.lora)
                limgs = render_set(model, TEST_PROMPTS, steps, args.size, f"{variant}_lora", out_dir)
                entry["lora_vs_bf16_lora"] = mean_scores([score(r, l) for r, l in zip(lora_refs, limgs)])
                entry["lora_effect_vs_variant"] = mean_scores([score(a, b) for a, b in zip(imgs, limgs)])
                for i, im in enumerate(limgs):
                    grids[i].append(im)
                columns.append(f"{variant}+lora")
                model.unload_lora()
            except Exception as exc:  # noqa: BLE001
                entry["lora_error"] = f"{type(exc).__name__}: {str(exc)[:500]}"
                print("LoRA on quantized model failed:", exc, flush=True)
        try:
            mtq.compress(t)
            gc.collect(); torch.cuda.empty_cache(); torch.cuda.reset_peak_memory_stats()
            entry["compressed_sec_per_image"] = timed(model, steps, args.size)
            entry["compressed_peak_vram_gb"] = round(torch.cuda.max_memory_reserved() / 1e9, 2)
            entry["transformer_bytes_gb"] = round(sum(
                b.numel() * b.element_size() for b in list(t.parameters()) + list(t.buffers())) / 1e9, 2)
        except Exception as exc:  # noqa: BLE001
            entry["compress_error"] = f"{type(exc).__name__}: {str(exc)[:400]}"
        report["variants"][variant] = entry
        print(variant, {k: v for k, v in entry.items() if k != "per_prompt"}, flush=True)

    for i, row in grids.items():
        w, h = row[0].size
        grid = Image.new("RGB", (w * len(row), h))
        for j, img in enumerate(row):
            grid.paste(img, (j * w, 0))
        grid.save(out_dir / f"grid_p{i}.jpg", quality=90)
    report["grid_columns"] = columns
    (RESULTS / f"modelopt_{key}.json").write_text(json.dumps(report, indent=2))
    print("written", RESULTS / f"modelopt_{key}.json", flush=True)


if __name__ == "__main__":
    main()
