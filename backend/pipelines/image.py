"""Image generation pipeline — T2I, I2I, Inpaint, Outpaint.

Uses HuggingFace Diffusers for all image inference.
No ComfyUI dependency.

v1.6 C3: LoRAs are named adapters for one job and are removed in a finally block. A failed
load fails the job (lora_load_failed) instead of rendering a still that looks plausible without it.
FLUX.1 Dev uses FluxPipeline / FluxInpaintPipeline (C1-03): distilled guidance, no negative prompt.

PRD Section 10.1 Open Items:
  - Real-ESRGAN upscaling: Canvas Resize tool references Real-ESRGAN
    "if model registered". This is DEFERRED to v2 — the outpaint method uses
    standard Diffusers inpainting rather than a dedicated upscaling model.
    To add in v2: register Real-ESRGAN in ModelRegistry, add upscale() method
    that loads the model and processes images. See PRD Section 10.1 Item 2.
"""
import json
import os
import random
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from loguru import logger

from backend.services.job_progress import hook_current_steps, report_stage


@dataclass
class ImageGenResult:
    """Result of an image generation job."""
    output_path: str
    width: int
    height: int
    seed_used: int
    file_size_bytes: int
    mime_type: str = "image/png"


def _resolve_seed(seed: int, seed_mode: str, index: int = 0) -> int:
    """Resolve seed based on mode."""
    if seed_mode == "random" or seed == -1:
        return random.randint(0, 2**32 - 1)
    if seed_mode == "variation":
        return seed + index
    return seed  # fixed


class LoraLoadFailed(Exception):
    """A requested LoRA did not load. The still must not be rendered without it (C3-03)."""

    error_code = "lora_load_failed"

    def __init__(self, name: str, cause: Exception):
        self.lora_name = name
        self.cause = cause
        super().__init__(f"lora_load_failed: {name}")


def _flux_layout(model_path: str) -> bool:
    index = Path(model_path) / "model_index.json"
    if not index.is_file():
        return False
    try:
        data = json.loads(index.read_text())
    except (OSError, json.JSONDecodeError):
        return False
    return "Flux" in str(data.get("_class_name") or "")


def _index_class(model_path: str) -> str:
    """`_class_name` from model_index.json, else from modular_model_index.json ("" when neither exists)."""
    for name in ("model_index.json", "modular_model_index.json"):
        index = Path(model_path) / name
        if index.is_file():
            try:
                return str(json.loads(index.read_text()).get("_class_name") or "")
            except (OSError, json.JSONDecodeError):
                return ""
    return ""


def model_family(model_path: str) -> str:
    """Which Diffusers runtime a registered image folder needs (v1.4 IMG-13, pinned diffusers 0.43.0).

    flux: FLUX.1 Dev (FluxPipeline / FluxInpaintPipeline). zimage: Z-Image-Turbo. krea2: Krea 2.
    flux3_modular: FLUX 3 Image Klein (Flux3 distilled modular blocks; edits are image-conditioned, no mask).
    h3_image: MiniMax-H3-Image (modular; shares the H3 text encoder). sd: the v1 AutoPipeline path.
    """
    cls = _index_class(model_path)
    if cls.startswith("Flux3") or cls.startswith("Flux2Klein"):
        return "flux3_modular"
    if "MiniMaxH3Image" in cls:
        return "h3_image"
    if cls.startswith("ZImage"):
        return "zimage"
    if cls.startswith("Krea2"):
        return "krea2"
    if "Flux" in cls:
        return "flux"
    return "sd"


ACTIVATION_HEADROOM_GB = 4.0


_DTYPE_BYTES = {"F64": 8, "F32": 4, "F16": 2, "BF16": 2, "I64": 8, "I32": 4, "I16": 2, "I8": 1, "U8": 1,
                "F8_E4M3": 1, "F8_E5M2": 1, "BOOL": 1}


def _safetensors_bytes(path: Path, float_bytes: int | None) -> int:
    """Bytes the tensors in one file take once loaded; floating tensors are counted at `float_bytes` (the load dtype)
    when given. Falls back to the file size when the header cannot be read."""
    try:
        with open(path, "rb") as f:
            n = int.from_bytes(f.read(8), "little")
            header = json.loads(f.read(n))
    except Exception:  # noqa: BLE001
        return path.stat().st_size
    total = 0
    for name, meta in header.items():
        if name == "__metadata__":
            continue
        numel = 1
        for d in meta.get("shape", []):
            numel *= int(d)
        dt = meta.get("dtype", "F32")
        size = _DTYPE_BYTES.get(dt, 2)
        if float_bytes and dt in ("F64", "F32", "F16", "BF16"):
            size = float_bytes
        total += numel * size
    return total


def component_sizes_gb(model_path: str, float_bytes: int | None = 2) -> dict[str, float]:
    """Size of each component's weights once loaded (floats in bf16 by default), in GiB. A planning number, not a
    measurement: an fp32 checkpoint loaded in bf16 needs half its file size."""
    sizes: dict[str, float] = {}
    root = Path(model_path)
    if not root.is_dir():
        return sizes
    for sub in root.iterdir():
        if not sub.is_dir():
            continue
        total = sum(_safetensors_bytes(f, float_bytes) for f in sub.glob("*.safetensors"))
        if total:
            sizes[sub.name] = total / 1024**3
    return sizes


def choose_placement(sizes: dict[str, float], free_gb: float, headroom_gb: float = ACTIVATION_HEADROOM_GB) -> str:
    """gpu when every component fits with headroom; model_cpu_offload when the largest one does; else
    leaf-level group offload. FLUX.1 Dev in bf16 is about 33 GB of weights, so on a 32 GB card it takes
    model_cpu_offload (the transformer alone is about 22 GiB)."""
    total = sum(sizes.values())
    largest = max(sizes.values()) if sizes else 0.0
    if total + headroom_gb <= free_gb:
        return "gpu"
    if largest + headroom_gb <= free_gb:
        return "model_cpu_offload"
    return "group_offload"


# A split FLUX transformer keeps one streamed double block (about 0.63 GiB) on the card while it runs.
FLUX_SPLIT_HEADROOM_GB = 3.0


def flux_denoiser_fits(sizes: dict[str, float], free_gb: float) -> bool:
    """The transformer and VAE fit the free VRAM whole, with the planning headroom for activations."""
    from backend.model_manager import VRAM_HEADROOM_GB

    return sum(sizes.values()) + VRAM_HEADROOM_GB <= free_gb


def flux_split_excess_gb(sizes: dict[str, float], free_gb: float) -> float:
    """GB of transformer blocks that stream from RAM so the rest of the denoiser fits the free VRAM."""
    return max(0.0, sum(sizes.values()) + FLUX_SPLIT_HEADROOM_GB - free_gb)


def _is_split(pipe) -> bool:
    return getattr(getattr(pipe, "transformer", None), "_aimm_streamer", None) is not None


def lora_weights_to_card(transformer) -> None:
    """LoRA adapters attached after a split placement sit with their base layer: in RAM for a streamed block, where
    the block streamer does not move them (it moves only the block's own weights). They are small; put them on the
    card so a streamed block runs with its base weights and its adapters on the same device."""
    if transformer is None or getattr(transformer, "_aimm_streamer", None) is None:
        return
    for name, p in transformer.named_parameters():
        if "lora_" in name and p.device.type != "cuda":
            p.data = p.data.to("cuda")


def _adapter_name(lora: dict, index: int) -> str:
    job = str(lora.get("job_id") or uuid.uuid4().hex)
    raw = str(lora.get("name") or lora.get("lora_id") or index)
    slug = "".join(ch if ch.isalnum() else "_" for ch in raw)[:40] or "lora"
    return f"{slug}_{job[:8]}_{index}"


def _get_torch_dtype(precision: str):
    """Get torch dtype from precision string."""
    import torch
    return {
        "fp16": torch.float16,
        "bf16": torch.bfloat16,
        "fp32": torch.float32,
    }.get(precision, torch.float16)


class ImagePipeline:
    """Manages Diffusers image pipelines with model loading and inference."""

    def __init__(self):
        self._pipe = None
        self._current_model_path: str | None = None
        self._controlnet_pipe = None
        self._active_adapters: list[str] = []
        self._is_flux = False
        self._family = "sd"
        self._modular = False
        self.placement: str | None = None

    def _load_pipeline(
        self,
        model_path: str,
        mode: str,
        precision: str = "fp16",
        use_xformers: bool = False,
        controlnet_path: str | None = None,
    ):
        """Load or reuse a Diffusers pipeline."""
        import torch
        from diffusers import (
            AutoPipelineForImage2Image,
            AutoPipelineForInpainting,
            AutoPipelineForText2Image,
            ControlNetModel,
            StableDiffusionControlNetPipeline,
        )

        family = model_family(model_path)
        flux = family == "flux"
        # The v1.4 pack and FLUX.1 Dev are bf16 checkpoints; fp16 overflows FLUX activations.
        dtype = torch.bfloat16 if family != "sd" else _get_torch_dtype(precision)

        # Reuse if same model already loaded for same mode
        if self._pipe is not None and self._current_model_path == f"{model_path}:{mode}":
            return
        # One image model on the card at a time: free the previous pipeline before loading the next.
        self.unload()

        logger.info(f"Loading image pipeline: model={model_path}, family={family}, mode={mode}")
        report_stage(f"loading {family} model")
        self._family = family
        self._modular = False

        if family == "h3_image":
            # generate_t2i and generate_i2i route H3-Image to h3_image_render before reaching here.
            raise RuntimeError(f"image_runtime_unavailable: MiniMax-H3-Image does not support {mode}")
        if family in ("flux3_modular", "flux", "zimage", "krea2") and not controlnet_path:
            self._load_family(model_path, family, mode, dtype)
            return
        if False:
            pass
        elif controlnet_path and mode == "t2i":
            self._is_flux = False
            # ControlNet pipeline
            controlnet = ControlNetModel.from_pretrained(
                controlnet_path, torch_dtype=dtype
            )
            self._pipe = StableDiffusionControlNetPipeline.from_pretrained(
                model_path,
                controlnet=controlnet,
                torch_dtype=dtype,
                safety_checker=None,
            )
        elif mode == "t2i":
            self._pipe = AutoPipelineForText2Image.from_pretrained(
                model_path, torch_dtype=dtype, safety_checker=None,
            )
        elif mode == "i2i":
            self._pipe = AutoPipelineForImage2Image.from_pretrained(
                model_path, torch_dtype=dtype, safety_checker=None,
            )
        elif mode in ("inpaint", "outpaint"):
            self._pipe = AutoPipelineForInpainting.from_pretrained(
                model_path, torch_dtype=dtype, safety_checker=None,
            )

        if self._pipe is not None:
            self._pipe.to("cuda")
            if use_xformers:
                try:
                    self._pipe.enable_xformers_memory_efficient_attention()
                except Exception:
                    logger.debug("xformers not available, skipping")
            self._current_model_path = f"{model_path}:{mode}"
            if not flux:
                self._is_flux = False

    def _load_family(self, model_path: str, family: str, mode: str, dtype) -> None:
        """Load one v1.4-pack image model through the shared model manager (v1.6 C16).

        VRAM first: components that fit go straight to the GPU (device_map, mmap-backed safetensors, no full RAM
        copy). Only the excess is layer-offloaded from RAM, within the RAM budget; otherwise insufficient_memory.
        """
        from backend.model_manager import get_model_manager

        mm = get_model_manager()
        key = ("image", model_path, mode)
        sizes = component_sizes_gb(model_path)
        if family == "flux3_modular":
            sizes = {k: v for k, v in sizes.items() if k in ("transformer", "text_encoder", "vae")}

        def loader():
            with mm.stage(f"{family}_load", sizes) as row:
                pipe = self._build_family(model_path, family, mode, dtype, row)
            return pipe

        self._pipe = mm.acquire(key, loader, release=_release_pipeline)
        self._family = family
        self._modular = family == "flux3_modular"
        self._is_flux = family == "flux"
        self._current_model_path = f"{model_path}:{mode}"

    def _build_family(self, model_path: str, family: str, mode: str, dtype, plan: dict):
        import diffusers
        import torch

        on_gpu = set(plan.get("gpu") or [])
        offload = set(plan.get("cpu") or [])
        self.placement = plan.get("placement")
        if family == "flux3_modular":
            from diffusers import ModularPipeline

            pipe = ModularPipeline.from_pretrained(model_path)
            blocks = pipe.blocks
            if "prompt_upsampler" in blocks.sub_blocks:
                blocks.sub_blocks.pop("prompt_upsampler")
            pipe = blocks.init_pipeline(model_path)
            pipe.load_components(names=["transformer", "text_encoder", "tokenizer", "vae"], dtype=dtype)
            components = {n: getattr(pipe, n, None) for n in ("transformer", "text_encoder", "vae")}
        else:
            names = {
                "flux": ("FluxPipeline", "FluxImg2ImgPipeline", "FluxInpaintPipeline"),
                "zimage": ("ZImagePipeline", "ZImageImg2ImgPipeline", "ZImageInpaintPipeline"),
                "krea2": ("Krea2Pipeline", "Krea2Pipeline", "Krea2Pipeline"),
            }[family]
            cls_name = names[2] if mode in ("inpaint", "outpaint") else names[1] if mode == "i2i" else names[0]
            cls = getattr(diffusers, cls_name)
            if plan.get("placement") == "gpu":
                try:  # stream weights from the mmap'd safetensors straight onto the card
                    pipe = cls.from_pretrained(model_path, torch_dtype=dtype, device_map="cuda")
                    return pipe
                except (TypeError, ValueError, NotImplementedError) as exc:
                    logger.warning(f"device_map load unavailable ({exc}); loading then moving to the GPU")
            pipe = cls.from_pretrained(model_path, torch_dtype=dtype, low_cpu_mem_usage=True)
            components = {n: getattr(pipe, n, None) for n in pipe.components}
        from diffusers.hooks import apply_group_offloading

        for name, module in components.items():
            if not isinstance(module, torch.nn.Module):
                continue
            if name in offload:
                apply_group_offloading(module, onload_device=torch.device("cuda"), offload_device=torch.device("cpu"),
                                       offload_type="leaf_level", use_stream=False, low_cpu_mem_usage=True)
            else:
                module.to("cuda")
        return pipe

    # --- FLUX.1 Dev, resident with the text encoders offloaded (v1.6 C16-06) --------------------------------------
    def _flux_mode(self, model_path: str, sizes: dict, mm) -> str:
        """"resident" when the transformer and VAE fit on the card and only text encoders spill, within the RAM
        budget (like ComfyUI: the diffusion model stays loaded, the text encoder is offloaded). Else "staged"."""
        from backend.model_manager import GIB, InsufficientMemory, free_vram_bytes, plan_stage

        modes = self.__dict__.setdefault("_flux_modes", {})
        if model_path in modes:
            return modes[model_path]
        if mm.resident_key() is not None:  # a FLUX group of the other mode is resident; keep its mode
            return "resident" if mm.resident_key()[0] == "flux_resident" else "staged"
        want = {k: sizes[k] for k in ("transformer", "vae", "text_encoder", "text_encoder_2") if k in sizes}
        try:
            plan = plan_stage("flux_resident", want, vram_free_gb=free_vram_bytes() / GIB,
                              ram_budget_gb=mm.ram_budget_gb())
            ok = set(plan.get("cpu") or []) <= {"text_encoder", "text_encoder_2"} and "transformer" in (
                plan.get("gpu") or [])
        except InsufficientMemory:
            ok = False
        if ok:  # only the resident decision is cached; "staged" is re-planned while nothing is resident
            modes[model_path] = "resident"
        logger.info(f"FLUX memory mode for {model_path}: {'resident' if ok else 'staged'}")
        return "resident" if ok else "staged"

    def _flux_t2i_resident(self, model_path: str, prompt: str, sizes: dict, *, width: int, height: int, steps: int,
                           guidance: float, seed: int, lora_stack, output_dir: str, progress_callback=None):
        import torch
        from diffusers import FluxPipeline
        from diffusers.hooks import apply_group_offloading
        from transformers import AutoTokenizer, CLIPTextModel, T5EncoderModel

        from backend.model_manager import get_model_manager

        mm = get_model_manager()
        want = {k: sizes[k] for k in ("transformer", "vae", "text_encoder", "text_encoder_2") if k in sizes}

        def load_all():
            with mm.stage("flux_load_resident", want) as row:
                gpu = set(row.get("gpu") or [])
                base = FluxPipeline.from_pretrained(model_path, text_encoder=None, text_encoder_2=None,
                                                    tokenizer=None, tokenizer_2=None, torch_dtype=torch.bfloat16,
                                                    device_map="cuda")
                encoders = {}
                for name, cls in (("text_encoder", CLIPTextModel), ("text_encoder_2", T5EncoderModel)):
                    on_gpu = name in gpu
                    m = cls.from_pretrained(os.path.join(model_path, name), dtype=torch.bfloat16,
                                            device_map="cuda" if on_gpu else "cpu")
                    if not on_gpu:  # layer-streamed to the card for each encode; stays in RAM within the budget
                        apply_group_offloading(m, onload_device=torch.device("cuda"),
                                               offload_device=torch.device("cpu"), offload_type="leaf_level",
                                               use_stream=False, low_cpu_mem_usage=True)
                    encoders[name] = m
                row["text_encoders_offloaded"] = sorted(set(encoders) - gpu)
                return FluxPipeline(scheduler=base.scheduler, vae=base.vae, transformer=base.transformer,
                                    text_encoder=encoders["text_encoder"],
                                    tokenizer=AutoTokenizer.from_pretrained(os.path.join(model_path, "tokenizer")),
                                    text_encoder_2=encoders["text_encoder_2"],
                                    tokenizer_2=AutoTokenizer.from_pretrained(os.path.join(model_path, "tokenizer_2")))

        pipe = mm.acquire(("flux_resident", model_path), load_all, release=_release_pipeline)
        self._pipe, self._is_flux, self._family, self._modular = pipe, True, "flux", False
        self._current_model_path = f"{model_path}:t2i"
        self.placement = "gpu_resident_te_offload"
        cached = getattr(self, "_flux_embeds", None)
        if not cached or cached[0] != (model_path, prompt):
            with mm.stage("flux_text_encode", None, check_gpu=False), torch.no_grad():
                pe, pooled, _ids = pipe.encode_prompt(prompt=prompt, prompt_2=None, device="cuda",
                                                      max_sequence_length=512)
                self._flux_embeds = ((model_path, prompt), pe.cpu(), pooled.cpu())
        return self._flux_denoise(pipe, width=width, height=height, steps=steps, guidance=guidance, seed=seed,
                                  lora_stack=lora_stack, output_dir=output_dir, progress_callback=progress_callback)

    def _flux_denoise(self, pipe, *, width, height, steps, guidance, seed, lora_stack, output_dir,
                      progress_callback=None):
        import torch

        from backend.model_manager import get_model_manager

        _key, pe, pooled = self._flux_embeds
        with get_model_manager().stage("flux_denoise_decode", None, check_gpu=False), self._bound_loras(lora_stack):
            generator = torch.Generator(device="cuda").manual_seed(seed)
            kwargs = {}
            if progress_callback:
                def cb(p, i, t, k):
                    progress_callback(i + 1, steps)
                    return k
                kwargs["callback_on_step_end"] = cb
            image = pipe(prompt_embeds=pe.to("cuda"), pooled_prompt_embeds=pooled.to("cuda"), width=width,
                         height=height, num_inference_steps=steps, guidance_scale=guidance, generator=generator,
                         **kwargs).images[0]
        from backend.engines.h3_runtime import check_not_flat

        check_not_flat(image, "the FLUX still")
        os.makedirs(output_dir, exist_ok=True)
        output_path = os.path.join(output_dir, f"{uuid.uuid4()}.png")
        image.save(output_path)
        return ImageGenResult(output_path=output_path, width=image.width, height=image.height, seed_used=seed,
                              file_size_bytes=os.path.getsize(output_path))

    # --- FLUX.1 Dev, staged (v1.6 C16) ---------------------------------------------------------------------------
    def flux_t2i_staged(self, model_path: str, prompt: str, *, width: int, height: int, steps: int,
                        guidance: float, seed: int, lora_stack: list[dict] | None, output_dir: str,
                        progress_callback: Callable | None = None) -> "ImageGenResult":
        """Stage 1 loads only CLIP-L + T5 onto the card, encodes, and frees them. Stage 2 loads the transformer and
        VAE onto the card (about 22 GiB), denoises, decodes. FLUX bf16 weights (about 33 GB) never sit in system RAM:
        both stages stream from the mmap'd safetensors with device_map. Embeddings are cached per prompt so a
        job's candidates reuse one encode and one resident transformer."""
        import torch
        from diffusers import FluxPipeline

        from backend.model_manager import GIB, free_vram_bytes, get_model_manager

        mm = get_model_manager()
        sizes = component_sizes_gb(model_path)
        dkey = ("flux_denoise", model_path)
        rkey = ("flux_resident", model_path)
        if mm.resident_key() not in (rkey, dkey, ("flux_encode", model_path)):
            mm.release_all()  # plan against a card that holds no other model group
        mode = self._flux_mode(model_path, sizes, mm)
        if mode == "resident":
            return self._flux_t2i_resident(model_path, prompt, sizes, width=width, height=height, steps=steps,
                                           guidance=guidance, seed=seed, lora_stack=lora_stack,
                                           output_dir=output_dir, progress_callback=progress_callback)
        if mm.resident_key() == rkey:
            mm.release_all()
        self._flux_encode(model_path, prompt, sizes, mm)
        den_sizes = {k: sizes[k] for k in ("transformer", "vae") if k in sizes}

        def load_denoiser():
            report_stage("loading FLUX transformer")
            if flux_denoiser_fits(den_sizes, free_vram_bytes() / GIB):
                with mm.stage("flux_load_transformer", den_sizes):
                    return FluxPipeline.from_pretrained(model_path, text_encoder=None, text_encoder_2=None,
                                                        tokenizer=None, tokenizer_2=None, torch_dtype=torch.bfloat16,
                                                        device_map="cuda")
            with mm.stage("flux_load_transformer_split") as row:
                return self._flux_split_pipeline(model_path, FluxPipeline, den_sizes, mm, row)

        pipe = mm.acquire(dkey, load_denoiser, release=_release_pipeline)
        self._pipe, self._is_flux, self._family, self._modular = pipe, True, "flux", False
        self._current_model_path = f"{model_path}:t2i"
        self.placement = "gpu_split" if _is_split(pipe) else "gpu_staged"
        return self._flux_denoise(pipe, width=width, height=height, steps=steps, guidance=guidance, seed=seed,
                                  lora_stack=lora_stack, output_dir=output_dir, progress_callback=progress_callback)

    def _flux_encode(self, model_path: str, prompt: str, sizes: dict, mm) -> None:
        """Stage 1 of a staged FLUX run: only CLIP-L and T5 on the card; encode, keep the embeddings per prompt, free
        the encoders before the transformer loads."""
        import torch
        from diffusers import FluxPipeline

        cached = getattr(self, "_flux_embeds", None)
        if cached and cached[0] == (model_path, prompt):
            return
        mm.release_all()  # free any transformer before planning the encode stage
        enc_sizes = {k: sizes[k] for k in ("text_encoder", "text_encoder_2") if k in sizes}

        def load_encoders():
            return FluxPipeline.from_pretrained(model_path, transformer=None, vae=None, torch_dtype=torch.bfloat16,
                                                device_map="cuda")

        report_stage("loading FLUX text encoders")
        with mm.stage("flux_text_encode", enc_sizes):
            enc = mm.acquire(("flux_encode", model_path), load_encoders, release=_release_pipeline)
            with torch.no_grad():
                pe, pooled, _ids = enc.encode_prompt(prompt=prompt, prompt_2=None, device="cuda",
                                                     max_sequence_length=512)
            self._flux_embeds = ((model_path, prompt), pe.cpu(), pooled.cpu())
            del enc
            mm.release_all()  # free the encoders before the transformer loads

    def _flux_split_pipeline(self, model_path: str, cls, sizes: dict, mm, row: dict):
        """VRAM first, then partial residency, the H3 transformer's pattern (v1.6 C16-07): when the FLUX transformer
        and VAE do not fit the free VRAM (December 19, 2026: Unreal Editor held several GB and eight character stills
        failed insufficient_memory), the head of the transformer goes on the card and only its last blocks, about the
        excess, stream from pinned RAM one block at a time. The weights stay bf16, so the pixels do not change; the
        denoise is slower. The transformer is built from its mmap'd shards and is never copied into RAM whole."""
        import torch

        from backend.engines.h3_runtime import _place_split, load_bf16_component
        from backend.model_manager import GIB, InsufficientMemory, free_vram_bytes

        tr_gb, vae_gb = sizes.get("transformer", 0.0), sizes.get("vae", 0.0)
        free = free_vram_bytes() / GIB
        excess = flux_split_excess_gb(sizes, free)
        budget = mm.ram_budget_gb()
        if excess > budget or excess >= tr_gb:
            raise InsufficientMemory("flux_load_transformer", tr_gb + vae_gb, free, budget)
        base = cls.from_pretrained(model_path, transformer=None, text_encoder=None, text_encoder_2=None,
                                   tokenizer=None, tokenizer_2=None, torch_dtype=torch.bfloat16, device_map="cuda")
        transformer = load_bf16_component(model_path, "transformer", "FluxTransformer2DModel")
        streamed, streamer = _place_split(transformer, excess, pinned=min(excess, mm.ram_remaining_gb()))
        if streamer is not None:
            transformer._aimm_streamer = streamer
        row.update({"placement": "split", "streamed_blocks": streamed, "streamed_gb": round(excess, 2),
                    "pinned_gb": round(streamer.nbytes / GIB, 2) if streamer is not None else 0.0})
        logger.info(f"FLUX transformer split: {streamed} blocks ({excess:.1f} GB) stream from RAM")
        return cls(scheduler=base.scheduler, vae=base.vae, transformer=transformer, text_encoder=None,
                   tokenizer=None, text_encoder_2=None, tokenizer_2=None)

    def _flux_inpaint_split(self, model_path: str, prompt: str) -> None:
        """FLUX inpaint (the face pass) when the whole pipeline does not fit: encode the prompt with only the text
        encoders on the card, free them, then load the inpaint pipeline with a split transformer. The prompt goes in
        as embeddings (see _generate_inpaint_loaded)."""
        from diffusers import FluxInpaintPipeline

        from backend.model_manager import get_model_manager

        mm = get_model_manager()
        sizes = component_sizes_gb(model_path)
        self._flux_encode(model_path, prompt, sizes, mm)
        den_sizes = {k: sizes[k] for k in ("transformer", "vae") if k in sizes}

        def load():
            report_stage("loading FLUX transformer")
            with mm.stage("flux_load_inpaint_split") as row:
                return self._flux_split_pipeline(model_path, FluxInpaintPipeline, den_sizes, mm, row)

        pipe = mm.acquire(("flux_inpaint_split", model_path), load, release=_release_pipeline)
        self._pipe, self._is_flux, self._family, self._modular = pipe, True, "flux", False
        # Never reused by _load_pipeline: the next inpaint tries the whole pipeline again, then splits with its prompt.
        self._current_model_path = f"{model_path}:inpaint_split"
        self.placement = "gpu_split"

    def h3_image_render(self, model_path: str, prompt: str, *, width: int, height: int, seed: int,
                        lora_stack: list[dict] | None, output_dir: str,
                        references: list | None = None) -> "ImageGenResult":
        """MiniMax-H3-Image (backend/engines/h3_image_runtime.py): NVFP4 text encoder, released before the NVFP4
        transformer loads; six fixed steps, guidance baked in. The small components (VAE, tokenizer, processor,
        scheduler) stay resident between a job's candidates. No user LoRAs on this model yet: a request with one
        fails the job (C3-03) rather than rendering without it."""
        from backend.engines.h3_image_runtime import H3ImageRuntime, checkpoints_from_settings
        from backend.model_manager import get_model_manager

        if lora_stack:
            label = str(lora_stack[0].get("name") or lora_stack[0].get("lora_id") or "LoRA")
            raise LoraLoadFailed(label, RuntimeError("MiniMax-H3-Image does not load user LoRAs"))
        ckpts = checkpoints_from_settings(model_path)
        mm = get_model_manager()
        key = ("h3_image", model_path)
        if mm.resident_key() != key:
            self.unload()

        def loader():
            report_stage("loading MiniMax-H3-Image")
            rt = H3ImageRuntime(ckpts)
            rt.load()
            return rt

        rt = mm.acquire(key, loader, release=lambda r: r.unload())
        self._pipe, self._family, self._modular, self._is_flux = None, "h3_image", True, False
        self._current_model_path = None
        out = rt.render(prompt, width=width, height=height, seed=seed, references=references)
        self.placement = ", ".join(f"{k}: {v}" for k, v in sorted(out.placements.items())) or "gpu"
        image = out.image
        if image.size != (width, height):  # the pipeline returns the requested size; guard a rounding drift
            from PIL import Image

            image = image.resize((width, height), Image.LANCZOS)
        os.makedirs(output_dir, exist_ok=True)
        output_path = os.path.join(output_dir, f"{uuid.uuid4()}.png")
        image.save(output_path)
        return ImageGenResult(output_path=output_path, width=width, height=height, seed_used=seed,
                              file_size_bytes=os.path.getsize(output_path))

    def _load_loras(self, lora_stack: list[dict]):
        """Load this job's LoRAs as named adapters. Never fuse them onto a warm pipeline (C3-01).

        A load failure unloads anything this call already attached and raises LoraLoadFailed.
        """
        self._unload_adapters()
        if not lora_stack or self._pipe is None:
            return
        loaded: list[tuple[str, float]] = []
        try:
            for index, lora in enumerate(lora_stack):
                lora_path = lora.get("storage_path") or lora.get("lora_id", "")
                name = _adapter_name(lora, index)
                label = lora.get("name") or lora.get("display_name") or name
                weight = float(lora.get("weight", 1.0))
                try:
                    self._pipe.load_lora_weights(lora_path, adapter_name=name)
                except Exception as exc:
                    raise LoraLoadFailed(str(label), exc) from exc
                loaded.append((name, weight))
                logger.info(f"Loaded LoRA adapter {name} (weight={weight})")
            if loaded and hasattr(self._pipe, "set_adapters"):
                self._pipe.set_adapters([n for n, _ in loaded], adapter_weights=[w for _, w in loaded])
            if loaded:
                lora_weights_to_card(getattr(self._pipe, "transformer", None))
            self._active_adapters = [n for n, _ in loaded]
        except Exception:
            self._unload_adapters(extra=[n for n, _ in loaded])
            raise

    def _unload_adapters(self, extra: list[str] | None = None):
        """Remove adapters whether the job succeeded or failed (C3-02)."""
        names = list(dict.fromkeys([*(extra or []), *self._active_adapters]))
        self._active_adapters = []
        pipe = self._pipe
        if pipe is None or not names:
            return
        try:
            if hasattr(pipe, "delete_adapters"):
                pipe.delete_adapters(names)
            elif hasattr(pipe, "unload_lora_weights"):
                pipe.unload_lora_weights()
        except Exception as exc:  # a missing adapter must not hide the original job error
            logger.warning(f"Could not unload LoRA adapters {names}: {exc}")

    def loaded_adapter_names(self) -> list[str]:
        return list(self._active_adapters)

    @contextmanager
    def _bound_loras(self, lora_stack: list[dict] | None):
        self._load_loras(lora_stack or [])
        try:
            yield
        finally:
            self._unload_adapters()

    def generate_t2i(
        self,
        model_path: str,
        positive_prompt: str,
        negative_prompt: str = "",
        width: int = 512,
        height: int = 512,
        steps: int = 30,
        cfg_scale: float = 7.0,
        seed: int = -1,
        seed_mode: str = "random",
        sampler: str | None = None,
        scheduler: str | None = None,
        lora_stack: list[dict] | None = None,
        output_dir: str = "/tmp",
        precision: str = "fp16",
        use_xformers: bool = False,
        progress_callback: Callable | None = None,
        controlnet_path: str | None = None,
        controlnet_image=None,
        controlnet_strength: float = 1.0,
        **kwargs,
    ) -> ImageGenResult:
        """Text-to-Image generation."""
        import torch

        if model_family(model_path) == "h3_image" and not controlnet_path:
            actual_seed = _resolve_seed(seed, seed_mode, kwargs.pop("variation_index", 0))
            return self.h3_image_render(model_path, positive_prompt, width=width, height=height, seed=actual_seed,
                                        lora_stack=lora_stack, output_dir=output_dir)
        if model_family(model_path) == "flux" and not controlnet_path:
            actual_seed = _resolve_seed(seed, seed_mode, kwargs.pop("variation_index", 0))
            guidance = kwargs.pop("guidance_scale", None)
            return self.flux_t2i_staged(model_path, positive_prompt, width=width, height=height, steps=steps,
                                        guidance=cfg_scale if guidance is None else guidance, seed=actual_seed,
                                        lora_stack=lora_stack, output_dir=output_dir,
                                        progress_callback=progress_callback)
        self._load_pipeline(
            model_path, "t2i", precision, use_xformers,
            controlnet_path=controlnet_path
        )
        from backend.model_manager import get_model_manager

        with get_model_manager().stage(f"{self._family}_generate", None, check_gpu=False), \
                self._bound_loras(lora_stack):
            return self._generate_t2i_body(
                positive_prompt, negative_prompt, width, height, steps, cfg_scale, seed, seed_mode,
                scheduler, output_dir, progress_callback, controlnet_image, controlnet_strength, **kwargs)

    def _generate_t2i_body(
        self, positive_prompt, negative_prompt, width, height, steps, cfg_scale, seed, seed_mode,
        scheduler, output_dir, progress_callback, controlnet_image, controlnet_strength, **kwargs,
    ) -> ImageGenResult:
        import torch

        actual_seed = _resolve_seed(seed, seed_mode, kwargs.pop("variation_index", 0))
        generator = torch.Generator(device="cuda").manual_seed(actual_seed)

        # FLUX keeps the pipeline's flow-match Euler scheduler (euler/simple). Do not swap it.
        if scheduler and not self._is_flux:
            self._set_scheduler(scheduler)

        guidance = kwargs.pop("guidance_scale", None)
        gen_kwargs: dict[str, Any] = {
            "prompt": positive_prompt,
            "width": width,
            "height": height,
            "num_inference_steps": steps,
            "generator": generator,
        }
        if self._is_flux or self._family in ("zimage", "krea2"):
            # FLUX: distilled guidance embedding, true CFG off, no negative prompt (C1-03).
            # Z-Image Turbo / Krea 2 Turbo: distilled, guidance 0 per the vendor examples, no negative prompt.
            gen_kwargs["guidance_scale"] = cfg_scale if guidance is None else guidance
        else:
            gen_kwargs["negative_prompt"] = negative_prompt or None
            gen_kwargs["guidance_scale"] = cfg_scale

        if controlnet_image is not None:
            gen_kwargs["image"] = controlnet_image
            gen_kwargs["controlnet_conditioning_scale"] = controlnet_strength

        # Progress callback wrapper
        if progress_callback:
            def callback_on_step_end(pipe, step_index, timestep, callback_kwargs):
                progress_callback(step_index + 1, steps)
                return callback_kwargs
            gen_kwargs["callback_on_step_end"] = callback_on_step_end

        if self._modular:
            hook_current_steps(self._pipe)
            image = self._pipe(prompt=positive_prompt, height=height, width=width, num_inference_steps=steps,
                               generator=generator, output="images")[0]
        else:
            result = self._pipe(**gen_kwargs)
            image = result.images[0]

        # Save output
        os.makedirs(output_dir, exist_ok=True)
        filename = f"{uuid.uuid4()}.png"
        output_path = os.path.join(output_dir, filename)
        image.save(output_path)
        file_size = os.path.getsize(output_path)

        return ImageGenResult(
            output_path=output_path,
            width=width,
            height=height,
            seed_used=actual_seed,
            file_size_bytes=file_size,
        )

    def generate_i2i(
        self,
        model_path: str,
        positive_prompt: str,
        source_image_path: str,
        negative_prompt: str = "",
        denoise_strength: float = 0.75,
        steps: int = 30,
        cfg_scale: float = 7.0,
        seed: int = -1,
        seed_mode: str = "random",
        lora_stack: list[dict] | None = None,
        output_dir: str = "/tmp",
        precision: str = "fp16",
        use_xformers: bool = False,
        progress_callback: Callable | None = None,
        **kwargs,
    ) -> ImageGenResult:
        """Image-to-Image generation."""
        import torch
        from PIL import Image

        if model_family(model_path) == "h3_image":
            # An H3-Image edit: the source is <Picture 1> of the prompt. There is no strength; the edit keeps what
            # the prompt does not change. The output size is the requested one, else the source's.
            source = Image.open(source_image_path).convert("RGB")
            return self.h3_image_render(model_path, positive_prompt,
                                        width=int(kwargs.get("width") or source.width),
                                        height=int(kwargs.get("height") or source.height),
                                        seed=_resolve_seed(seed, seed_mode), lora_stack=lora_stack,
                                        output_dir=output_dir, references=[source])
        self._load_pipeline(model_path, "i2i", precision, use_xformers)
        self._load_loras(lora_stack or [])
        try:
            return self._generate_i2i_loaded(
                positive_prompt, source_image_path, negative_prompt, denoise_strength, steps, cfg_scale,
                seed, seed_mode, output_dir, progress_callback, **kwargs)
        finally:
            self._unload_adapters()

    def _generate_i2i_loaded(
        self, positive_prompt, source_image_path, negative_prompt, denoise_strength, steps, cfg_scale,
        seed, seed_mode, output_dir, progress_callback, **kwargs,
    ) -> ImageGenResult:
        import torch
        from PIL import Image

        source = Image.open(source_image_path).convert("RGB")
        actual_seed = _resolve_seed(seed, seed_mode)
        generator = torch.Generator(device="cuda").manual_seed(actual_seed)

        gen_kwargs: dict[str, Any] = {
            "prompt": positive_prompt,
            "negative_prompt": negative_prompt or None,
            "image": source,
            "strength": denoise_strength,
            "num_inference_steps": steps,
            "guidance_scale": cfg_scale,
            "generator": generator,
        }

        if progress_callback:
            actual_steps = int(steps * denoise_strength)
            def callback_on_step_end(pipe, step_index, timestep, callback_kwargs):
                progress_callback(step_index + 1, actual_steps)
                return callback_kwargs
            gen_kwargs["callback_on_step_end"] = callback_on_step_end

        result = self._pipe(**gen_kwargs)
        image = result.images[0]

        os.makedirs(output_dir, exist_ok=True)
        filename = f"{uuid.uuid4()}.png"
        output_path = os.path.join(output_dir, filename)
        image.save(output_path)
        file_size = os.path.getsize(output_path)

        return ImageGenResult(
            output_path=output_path,
            width=image.width,
            height=image.height,
            seed_used=actual_seed,
            file_size_bytes=file_size,
            mime_type="image/png",
        )

    def generate_inpaint(
        self,
        model_path: str,
        positive_prompt: str,
        source_image_path: str,
        mask_image_path: str,
        negative_prompt: str = "",
        denoise_strength: float = 1.0,
        steps: int = 30,
        cfg_scale: float = 7.0,
        seed: int = -1,
        seed_mode: str = "random",
        lora_stack: list[dict] | None = None,
        output_dir: str = "/tmp",
        precision: str = "fp16",
        use_xformers: bool = False,
        progress_callback: Callable | None = None,
        **kwargs,
    ) -> ImageGenResult:
        """Inpainting — redraws masked region guided by prompt."""
        import torch
        from PIL import Image

        from backend.model_manager import InsufficientMemory, get_model_manager

        try:
            self._load_pipeline(model_path, "inpaint", precision, use_xformers)
        except InsufficientMemory:
            if model_family(model_path) != "flux":
                raise
            self._flux_inpaint_split(model_path, positive_prompt)
        self._load_loras(lora_stack or [])

        try:
            with get_model_manager().stage(f"{self._family}_inpaint_or_edit", None, check_gpu=False):
                return self._generate_inpaint_loaded(
                    positive_prompt, source_image_path, mask_image_path, negative_prompt, denoise_strength,
                    steps, cfg_scale, seed, seed_mode, output_dir, progress_callback, **kwargs)
        finally:
            self._unload_adapters()

    def _generate_inpaint_loaded(
        self, positive_prompt, source_image_path, mask_image_path, negative_prompt, denoise_strength,
        steps, cfg_scale, seed, seed_mode, output_dir, progress_callback, **kwargs,
    ) -> ImageGenResult:
        import torch
        from PIL import Image

        source = Image.open(source_image_path).convert("RGB")
        mask = Image.open(mask_image_path).convert("L")
        actual_seed = _resolve_seed(seed, seed_mode)
        generator = torch.Generator(device="cuda").manual_seed(actual_seed)

        if self._modular:
            # Klein edits are image-conditioned and take no mask. The protect-faces mask (255 = editable) is
            # applied after the edit: pixels outside the editable region are restored from the source (C14-03).
            hook_current_steps(self._pipe)  # modular Klein has no callback_on_step_end; count its denoise loop
            edited = self._pipe(prompt=positive_prompt, image=[source], height=source.height, width=source.width,
                                num_inference_steps=steps, generator=generator, output="images")[0]
            if edited.size != source.size:
                edited = edited.resize(source.size, getattr(Image, "Resampling", Image).LANCZOS)
            image = Image.composite(edited.convert("RGB"), source, mask.resize(source.size))
            os.makedirs(output_dir, exist_ok=True)
            output_path = os.path.join(output_dir, f"{uuid.uuid4()}.png")
            image.save(output_path)
            return ImageGenResult(output_path=output_path, width=image.width, height=image.height,
                                  seed_used=actual_seed, file_size_bytes=os.path.getsize(output_path))

        guidance = kwargs.pop("guidance_scale", None)
        gen_w, gen_h = inpaint_size(source.size)
        gen_kwargs: dict[str, Any] = {
            "prompt": positive_prompt,
            "image": source,
            "mask_image": mask,
            "strength": denoise_strength,
            "num_inference_steps": steps,
            "guidance_scale": (cfg_scale if guidance is None else guidance) if self._is_flux else cfg_scale,
            "generator": generator,
            # Without these FluxInpaintPipeline renders its default 1024x1024 and squashes a 1344x768 still.
            "width": gen_w,
            "height": gen_h,
        }
        if not self._is_flux:
            gen_kwargs["negative_prompt"] = negative_prompt or None
        elif getattr(self._pipe, "text_encoder", None) is None and getattr(self, "_flux_embeds", None):
            _key, pe, pooled = self._flux_embeds   # split pipeline: the prompt was encoded in its own stage
            gen_kwargs.pop("prompt")
            gen_kwargs["prompt_embeds"], gen_kwargs["pooled_prompt_embeds"] = pe.to("cuda"), pooled.to("cuda")

        if progress_callback:
            def callback_on_step_end(pipe, step_index, timestep, callback_kwargs):
                progress_callback(step_index + 1, steps)
                return callback_kwargs
            gen_kwargs["callback_on_step_end"] = callback_on_step_end

        result = self._pipe(**gen_kwargs)
        image = keep_unmasked(source, mask, result.images[0])

        os.makedirs(output_dir, exist_ok=True)
        filename = f"{uuid.uuid4()}.png"
        output_path = os.path.join(output_dir, filename)
        image.save(output_path)
        file_size = os.path.getsize(output_path)

        return ImageGenResult(
            output_path=output_path,
            width=image.width,
            height=image.height,
            seed_used=actual_seed,
            file_size_bytes=file_size,
        )

    def generate_outpaint(
        self,
        model_path: str,
        positive_prompt: str,
        source_image_path: str,
        expand_direction: str = "up",
        expand_amount: int = 192,
        negative_prompt: str = "",
        steps: int = 30,
        cfg_scale: float = 7.0,
        seed: int = -1,
        seed_mode: str = "random",
        lora_stack: list[dict] | None = None,
        output_dir: str = "/tmp",
        precision: str = "fp16",
        use_xformers: bool = False,
        progress_callback: Callable | None = None,
        **kwargs,
    ) -> ImageGenResult:
        """Outpaint as a zoom out (December 19, 2026): the still shrinks inside its own frame, so the result keeps a
        whitelisted size, and `expand_amount` px of new picture is painted on the named side ("all": every side).
        The new margin is one full-strength inpaint on the loaded model, with the job's LoRAs."""
        from PIL import Image

        source = Image.open(source_image_path).convert("RGB")
        canvas, mask = outpaint_canvas(source, expand_direction, int(expand_amount))
        os.makedirs(output_dir, exist_ok=True)
        tag = uuid.uuid4().hex
        canvas_path = os.path.join(output_dir, f"outpaint-canvas-{tag}.png")
        mask_path = os.path.join(output_dir, f"outpaint-mask-{tag}.png")
        canvas.save(canvas_path)
        mask.save(mask_path)
        try:
            return self.generate_inpaint(
                model_path=model_path, positive_prompt=positive_prompt, source_image_path=canvas_path,
                mask_image_path=mask_path, negative_prompt=negative_prompt, denoise_strength=1.0, steps=steps,
                cfg_scale=cfg_scale, seed=seed, seed_mode=seed_mode, lora_stack=lora_stack, output_dir=output_dir,
                precision=precision, use_xformers=use_xformers, progress_callback=progress_callback, **kwargs)
        finally:
            for path in (canvas_path, mask_path):
                if os.path.exists(path):
                    os.remove(path)

    def _set_scheduler(self, scheduler_name: str):
        """Set the scheduler on the pipeline."""
        if self._pipe is None:
            return
        try:
            from diffusers import (
                DDIMScheduler,
                DPMSolverMultistepScheduler,
                EulerAncestralDiscreteScheduler,
                EulerDiscreteScheduler,
                PNDMScheduler,
            )
            schedulers = {
                "euler": EulerDiscreteScheduler,
                "euler_a": EulerAncestralDiscreteScheduler,
                "dpm++": DPMSolverMultistepScheduler,
                "ddim": DDIMScheduler,
                "pndm": PNDMScheduler,
            }
            sched_cls = schedulers.get(scheduler_name.lower())
            if sched_cls:
                self._pipe.scheduler = sched_cls.from_config(
                    self._pipe.scheduler.config
                )
        except Exception as e:
            logger.warning(f"Failed to set scheduler {scheduler_name}: {e}")

    def unload(self):
        """Free GPU memory (and the shared model manager's resident group)."""
        try:
            from backend.model_manager import get_model_manager

            get_model_manager().release_all()
        except Exception:  # noqa: BLE001
            pass
        self._flux_embeds = None
        if self._pipe is not None:
            self._unload_adapters()
            del self._pipe
            self._pipe = None
            self._current_model_path = None
            self._modular = False
            self._is_flux = False
            self.placement = None
            import gc

            gc.collect()
            try:
                import torch
                torch.cuda.empty_cache()
            except Exception:
                pass


def _release_pipeline(pipe) -> None:
    """Drop every torch module of a pipeline from the GPU and RAM (ModelManager release callback)."""
    try:
        import torch

        from backend.engines.h3_runtime import release_pinned

        comps = getattr(pipe, "components", {}) or {}
        for module in list(comps.values()):
            if isinstance(module, torch.nn.Module):
                release_pinned(module)
                for t in list(module.parameters()) + list(module.buffers()):
                    t.data = torch.empty(0, dtype=t.dtype, device="cpu")
    except Exception:  # noqa: BLE001
        pass


# Singleton
_image_pipeline = ImagePipeline()


def get_image_pipeline() -> ImagePipeline:
    return _image_pipeline


def inpaint_size(size: tuple[int, int], multiple: int = 16) -> tuple[int, int]:
    """The render size for an inpaint: the still's own size, floored to the latent multiple."""
    w, h = size
    return max(multiple, w // multiple * multiple), max(multiple, h // multiple * multiple)


OUTPAINT_DIRECTIONS = ("left", "right", "up", "down", "all")
OUTPAINT_SEAM_PX = 24  # the new margin overlaps the shrunk still by this much, so the seam is repainted
OUTPAINT_MIN_SCALE = 0.5


def outpaint_layout(size: tuple[int, int], direction: str, amount: int) -> dict:
    """Where the shrunk still goes inside its own frame. amount is the new margin in pixels on the named side; the
    still is scaled to leave it and centred along the other axis ("all": a margin of amount on every side)."""
    w, h = size
    if direction not in OUTPAINT_DIRECTIONS:
        raise ValueError(f"expand_direction must be one of {list(OUTPAINT_DIRECTIONS)}.")
    amount = int(amount)
    if direction in ("up", "down"):
        scale = (h - amount) / h
    elif direction in ("left", "right"):
        scale = (w - amount) / w
    else:
        scale = min((h - 2 * amount) / h, (w - 2 * amount) / w)
    if amount < 16 or scale < OUTPAINT_MIN_SCALE:
        raise ValueError(f"expand_amount {amount} px is outside 16 px to half the still.")
    sw, sh = int(round(w * scale)), int(round(h * scale))
    x = {"left": w - sw, "right": 0}.get(direction, (w - sw) // 2)
    y = {"up": h - sh, "down": 0}.get(direction, (h - sh) // 2)
    return {"scale": scale, "x": x, "y": y, "width": sw, "height": sh}


def outpaint_canvas(source, direction: str, amount: int):
    """The canvas (the shrunk still over a blurred stretch of itself, so the margin starts in the scene's colours)
    and the mask (255 = paint), which reaches OUTPAINT_SEAM_PX into the still wherever it meets new picture."""
    from PIL import Image, ImageDraw, ImageFilter

    resample = getattr(Image, "Resampling", Image).LANCZOS
    w, h = source.size
    lay = outpaint_layout(source.size, direction, amount)
    canvas = source.filter(ImageFilter.GaussianBlur(40))
    canvas.paste(source.resize((lay["width"], lay["height"]), resample), (lay["x"], lay["y"]))
    seam = OUTPAINT_SEAM_PX
    x0, y0 = lay["x"] + (seam if lay["x"] > 0 else 0), lay["y"] + (seam if lay["y"] > 0 else 0)
    x1 = lay["x"] + lay["width"] - (seam if lay["x"] + lay["width"] < w else 0)
    y1 = lay["y"] + lay["height"] - (seam if lay["y"] + lay["height"] < h else 0)
    mask = Image.new("L", (w, h), 255)
    ImageDraw.Draw(mask).rectangle((x0, y0, x1 - 1, y1 - 1), fill=0)
    return canvas, mask


def keep_unmasked(source, mask, edited, feather: int = 6):
    """An inpaint changes only the masked region: back at the still's size, pixels outside the (feathered) mask
    come from the source, so the VAE round trip does not shift faces or colour elsewhere in the still."""
    from PIL import Image, ImageFilter

    resample = getattr(Image, "Resampling", Image).LANCZOS
    edited = edited.convert("RGB")
    if edited.size != source.size:
        edited = edited.resize(source.size, resample)
    m = mask.convert("L").resize(source.size)
    if feather:
        m = m.filter(ImageFilter.GaussianBlur(feather))
    return Image.composite(edited, source.convert("RGB"), m)
