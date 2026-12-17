"""MiniMax-H3-Image runtime (v1.4 IMG-05; v1.6 C15-02: the default for stills with no named Character, once its gates
pass).

MiniMax-H3-Image runs the H3 transformer architecture without audio on one packed sequence of text rows, reference
rows and the rows of a single generated latent frame. Its Diffusers modular pipeline (`MiniMaxH3ImageModularPipeline`,
blocks `before_encode`, `text_encoder`, `vae_encoder`, `denoise`, `decode`) is distilled to six fixed steps with one
output head per step: no guidance, no negative prompt, no `num_inference_steps`.

Phase 0 (December 2026, torchao NVFP4 on the fly, the 67 GB bf16 text encoder streamed from disk) recorded fail_vram
at 1920x1088 (30.71 GB peak) and an 18 minute load. This runtime uses what made H3 video fit instead:
- the transformer as a ModelOpt W4A16 NVFP4 checkpoint (`image_transformer-modelopt-nvfp4`, made by the installer's
  convert step with phase0/modelopt_convert.py, the same recipe as the H3 video transformer, AdaLN included);
- the text encoder is H3's own (`text_encoder-modelopt-nvfp4`; H3-Image ships none and reads H3's);
- two stages: encode, release the text encoder, then load the transformer from its mmap'd checkpoint and denoise and
  decode (v1.6 C16); VRAM first, with only the excess layer-streamed from RAM inside the C16 RAM budget;
- the lean prompt encode (C16-08), row chunking (C16-09) and the fast NVFP4 dequantize of the video runtime; the
  image transformer's attention processor is a copy of the video one.

Sizes: the vendor's working range is about 4 to 20 MP. A request below `min_generation_area` (vendor default
2048x2048) is generated on a larger canvas of the same aspect ratio and resized back with LANCZOS, so a 1344x768
still comes back at exactly 1344x768. At 32 pixels per token a 4 MP canvas is about 4,000 image tokens.

Runs only in the GPU worker venv (.venvs/h3); torch, diffusers and modelopt are imported lazily.
"""
import gc
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from backend.engines.h3_runtime import (
    _place_split,
    component_bf16_gb,
    load_bf16_component,
    _release_module,
    install_fast_nvfp4_dequant,
    install_lean_prompt_embeds,
    install_row_chunking,
    load_modelopt_component,
    text_encoder_layers_needed,
    usable_vram_gb,
)

TRANSFORMER_SUBFOLDER = "transformer_diffusers"
TRANSFORMER_CLASS = "MiniMaxH3ImageTransformer2DModel"
TEXT_ENCODER_CLASS = "Qwen3VLForConditionalGeneration"
IMAGE_TRANSFORMER_CKPT = "image_transformer-modelopt-nvfp4"
TEXT_ENCODER_CKPT = "text_encoder-modelopt-nvfp4"
ENCODE_BLOCKS = {"before_encode", "text_encoder"}   # stage 1; the rest (VAE encode, denoise, decode) is stage 2
STEPS = 6                              # fixed by the checkpoint (one PDD output head per step)
VENDOR_MIN_GENERATION_AREA = 2048 * 2048
# VRAM left free for activations. Text encode: as for an H3 FL2VA prompt (4 GB) plus 2 GB per reference, like the
# H3 Ref2VA lean encode (measured December 11, 2026: 17.4 GiB peak text-only, 17.8 GiB with one reference, over the
# placed encoder). Denoise and decode, measured the same day on the 5090 with row chunking: about 1 GiB above the
# resident transformer on a 4 MP canvas, and under 3 GiB above resident weights at 16 MP (the VAE streams leaf by
# leaf). Planned at 2 GB per 4 MP of canvas, at least twice what was measured.
TEXT_ENCODE_HEADROOM_GB = 4.0
TEXT_ENCODE_HEADROOM_PER_REF_GB = 2.0
DENOISE_HEADROOM_GB_AT_4MP = 2.0


class H3ImageUnavailable(RuntimeError):
    """The runtime cannot run on this install (a converted checkpoint or a folder is missing)."""

    error_code = "image_runtime_unavailable"


@dataclass
class H3ImageCheckpoints:
    image_dir: str                 # MiniMaxAI/MiniMax-H3-Image layout (VAE, scheduler, tokenizer, processor, configs)
    h3_dir: str                    # MiniMaxAI/MiniMax-H3 layout: the text encoder's config
    text_encoder_ckpt: str         # H3's ModelOpt NVFP4 text encoder (modelopt_nvfp4.pth)
    transformer_ckpt: str          # H3-Image's ModelOpt NVFP4 transformer (modelopt_nvfp4.pth)
    # "nvfp4" (the converted checkpoints above) or "bf16" (the vendor's own shards, mmap'd and placed with partial
    # residency: as many layers on the card as fit, the rest streamed from disk). December 13, 2026, quality first.
    transformer_precision: str = "nvfp4"
    text_encoder_precision: str = "nvfp4"


@dataclass
class ImageRenderOutput:
    image: Any                     # PIL image at the requested size
    seconds: float
    peak_reserved_gb: float
    peak_allocated_gb: float
    canvas: tuple[int, int]        # (width, height) the image was generated at before the resize
    placements: dict = field(default_factory=dict)
    stages: list = field(default_factory=list)   # model-manager stage rows (GiB) of this render


PRECISIONS = ("nvfp4", "bf16")


def with_precision(ck: H3ImageCheckpoints, transformer: str = "nvfp4", text_encoder: str = "nvfp4"):
    """The same install at another precision. bf16 reads the vendor shards: transformer_diffusers/ in the H3-Image
    folder and text_encoder/ in the H3 folder. Raises H3ImageUnavailable naming what is not on disk."""
    import dataclasses

    for value in (transformer, text_encoder):
        if value not in PRECISIONS:
            raise ValueError(f"precision must be one of {PRECISIONS}, not {value!r}")
    ck = dataclasses.replace(ck, transformer_precision=transformer, text_encoder_precision=text_encoder)
    missing = missing_components(ck)
    if missing:
        raise H3ImageUnavailable("image_runtime_unavailable: MiniMax-H3-Image needs " + "; ".join(missing))
    return ck


def missing_components(ck: H3ImageCheckpoints) -> list[str]:
    """What this install lacks to run `ck` at its precisions (empty when it can run)."""
    missing = []
    if not (Path(ck.image_dir) / "modular_model_index.json").is_file():
        missing.append(f"the MiniMax-H3-Image folder ({ck.image_dir})")
    if not (Path(ck.h3_dir) / "text_encoder" / "config.json").is_file():
        missing.append(f"the MiniMax-H3 text encoder config ({ck.h3_dir}/text_encoder)")
    if ck.text_encoder_precision == "bf16":
        if not list((Path(ck.h3_dir) / "text_encoder").glob("*.safetensors")):
            missing.append(f"H3's bf16 text encoder shards ({Path(ck.h3_dir) / 'text_encoder'})")
    elif not Path(ck.text_encoder_ckpt).is_file():
        missing.append(f"H3's NVFP4 text encoder ({ck.text_encoder_ckpt})")
    if ck.transformer_precision == "bf16":
        if not list((Path(ck.image_dir) / TRANSFORMER_SUBFOLDER).glob("*.safetensors")):
            missing.append(f"the bf16 H3-Image transformer shards ({Path(ck.image_dir) / TRANSFORMER_SUBFOLDER})")
    elif not Path(ck.transformer_ckpt).is_file():
        missing.append(f"the NVFP4 H3-Image transformer ({ck.transformer_ckpt}; the installer's convert step makes it: "
                       "scripts/download_models.py --models h3-image)")
    return missing


def checkpoints_from_settings(image_dir: str, settings=None) -> H3ImageCheckpoints:
    """The checkpoints this install uses for `image_dir`, at H3_IMAGE_TRANSFORMER_PRECISION and
    H3_IMAGE_TEXT_ENCODER_PRECISION (bf16 by default since December 15, 2026: the owner judged the 4-bit stills washed
    out, and full bf16 matched the vendor's own reference render). Raises H3ImageUnavailable naming what is missing."""
    if settings is None:
        from backend.config import get_settings

        settings = get_settings()
    conv = Path(settings.H3_CONVERTED_DIR or "")
    ck = H3ImageCheckpoints(
        image_dir=str(image_dir), h3_dir=str(settings.H3_MODEL_DIR or ""),
        text_encoder_ckpt=str(conv / TEXT_ENCODER_CKPT / "modelopt_nvfp4.pth"),
        transformer_ckpt=str(conv / IMAGE_TRANSFORMER_CKPT / "modelopt_nvfp4.pth"),
        transformer_precision=getattr(settings, "H3_IMAGE_TRANSFORMER_PRECISION", "nvfp4"),
        text_encoder_precision=getattr(settings, "H3_IMAGE_TEXT_ENCODER_PRECISION", "nvfp4"))
    for value in (ck.transformer_precision, ck.text_encoder_precision):
        if value not in PRECISIONS:
            raise H3ImageUnavailable(f"image_runtime_unavailable: H3-Image precision must be one of {PRECISIONS}, "
                                     f"not {value!r}")
    missing = missing_components(ck)
    if missing:
        raise H3ImageUnavailable("image_runtime_unavailable: MiniMax-H3-Image needs " + "; ".join(missing))
    return ck


def canvas_size(width: int, height: int, min_generation_area: int = VENDOR_MIN_GENERATION_AREA,
                multiple: int = 32) -> tuple[int, int]:
    """(width, height) of the canvas the pipeline generates on (diffusers `get_image_canvas_size`)."""
    import math

    scale = max(1.0, math.sqrt(min_generation_area / (width * height)))
    return (max(multiple, round(width * scale / multiple) * multiple),
            max(multiple, round(height * scale / multiple) * multiple))


def denoise_headroom_gb(width: int, height: int, n_refs: int = 0,
                        min_generation_area: int = VENDOR_MIN_GENERATION_AREA) -> float:
    cw, ch = canvas_size(width, height, min_generation_area)
    area = cw * ch + n_refs * VENDOR_MIN_GENERATION_AREA
    return round(max(2.0, DENOISE_HEADROOM_GB_AT_4MP * area / VENDOR_MIN_GENERATION_AREA), 2)


def text_encode_headroom_gb(n_refs: int = 0) -> float:
    return TEXT_ENCODE_HEADROOM_GB + TEXT_ENCODE_HEADROOM_PER_REF_GB * n_refs


# The VAE decodes (and encodes) in 256-pixel tiles, about 460 of them at 16 MP. Streamed leaf by leaf it copied all of
# its weights to the card again for every tile, and with low_cpu_mem_usage=True it re-pinned them in RAM each time:
# the CPU did the work with the GPU at 2 to 6 percent. Measured December 16, 2026 on the 5090, VAE alone, 5472x3072:
# resident on the card 7.3 s (1.95 GB peak, the 1.53 GB VAE included), streamed from pinned RAM 34.0 s, streamed as
# before about 250 s (63.5 s at a quarter of the area; py-spy: 65 percent of it pinning host memory).
# So the VAE moves onto the card for each decode or encode call when there is room, and back to RAM afterwards;
# between calls it keeps its offload hooks, which is also how the pipeline finds its execution device.
VAE_CALL_HEADROOM_GB = 1.5   # activations above the weights; 0.42 GB measured at 16 MP


def vae_card_need_gb(vae) -> float:
    return sum(p.numel() * p.element_size() for p in vae.parameters()) / 1024**3 + VAE_CALL_HEADROOM_GB


def install_resident_vae_calls(vae, *, device, free_gb, remove_offload, apply_offload, record=None) -> None:
    """Wrap vae.decode and vae.encode: when free_gb() covers the VAE plus its activations, drop the offload hooks, run
    the call with the VAE on `device`, then move it back to RAM and restore the hooks. Otherwise run it streamed."""
    need = vae_card_need_gb(vae)

    def wrap(name):
        streamed = getattr(vae, name)

        def call(*args, **kwargs):
            if free_gb() < need:
                if record is not None:
                    record(name, "streamed")
                return streamed(*args, **kwargs)
            remove_offload(vae)
            try:
                vae.to(device)
                if record is not None:
                    record(name, "resident")
                return streamed(*args, **kwargs)
            finally:
                vae.to("cpu")
                apply_offload(vae)

        setattr(vae, name, call)

    for name in ("decode", "encode"):
        if callable(getattr(vae, name, None)):
            wrap(name)


class H3ImageRuntime:
    def __init__(self, ckpts: H3ImageCheckpoints):
        self.ckpts = ckpts
        self.pipe = None
        self.loaded_text_encoder = False
        self.transformer_resident = False
        self.placements: dict = {}

    def load(self) -> float:
        import torch
        from diffusers import ModularPipeline
        from diffusers.hooks import apply_group_offloading

        t0 = time.time()
        pipe = ModularPipeline.from_pretrained(self.ckpts.image_dir)
        self.lean_encode = install_lean_prompt_embeds()
        self.fast_dequant = install_fast_nvfp4_dequant()
        names = [n for n in pipe.pretrained_component_names if n not in ("text_encoder", "transformer")]
        pipe.load_components(names=names, dtype=torch.bfloat16)
        # The VAE (1.53 GB in bf16) is only needed to decode (and, for edits, encode references). Between those calls
        # it waits in pinned RAM with leaf-level offload hooks, so it takes no VRAM during the denoise; for each call
        # it moves onto the card when there is room (see install_resident_vae_calls), else it streams from pinned RAM.
        vae = getattr(pipe, "vae", None)
        if isinstance(vae, torch.nn.Module):
            from diffusers.hooks import HookRegistry

            def offload(m):
                apply_group_offloading(m, onload_device=torch.device("cuda"), offload_device=torch.device("cpu"),
                                       offload_type="leaf_level", use_stream=True, low_cpu_mem_usage=False)

            def remove_offload(m):
                registry = HookRegistry.check_if_exists_or_initialize(m)
                for hook in ("group_offloading", "layer_execution_tracker", "lazy_prefetch_group_offloading"):
                    registry.remove_hook(hook, recurse=True)

            offload(vae)
            def record(name, how):
                self.placements[f"vae_{name}"] = "gpu" if how == "resident" else "streamed from pinned RAM"

            install_resident_vae_calls(
                vae, device=torch.device("cuda"), free_gb=lambda: torch.cuda.mem_get_info()[0] / 1024**3,
                remove_offload=remove_offload, apply_offload=offload, record=record)
        self.pipe = pipe
        self.loaded_text_encoder = False
        self.transformer_resident = False
        return time.time() - t0

    # --- staged components ------------------------------------------------------------------------------------
    def _ensure_text_encoder(self, headroom_gb: float) -> None:
        if self.loaded_text_encoder:
            return
        from backend.model_manager import GIB, InsufficientMemory, get_model_manager

        bf16 = self.ckpts.text_encoder_precision == "bf16"
        te_gb = (component_bf16_gb(self.ckpts.h3_dir, "text_encoder") if bf16
                 else os.path.getsize(self.ckpts.text_encoder_ckpt) / GIB)
        free_gb = usable_vram_gb()
        # bf16 layers off the card are read from their shards a layer at a time into two small pinned buffers
        # (FileStager), so they do not draw on the pinned-RAM budget and do not depend on the page cache.
        budget = float("inf") if bf16 else get_model_manager().ram_budget_gb()
        te = (load_bf16_component(self.ckpts.h3_dir, "text_encoder", TEXT_ENCODER_CLASS) if bf16 else
              load_modelopt_component(self.ckpts.h3_dir, "text_encoder", TEXT_ENCODER_CLASS,
                                      self.ckpts.text_encoder_ckpt))
        unused_gb = 0.0
        if getattr(self, "lean_encode", False):
            unused_gb = sum(p.numel() * p.element_size() for layer in text_encoder_layers_needed(te)
                            for p in layer.parameters()) / GIB
        needed = max(0.0, te_gb - unused_gb - (free_gb - headroom_gb))
        if needed > budget:
            raise InsufficientMemory("h3_image_text_encoder", te_gb - unused_gb, free_gb, budget)
        offloaded, self._te_stream = _place_split(te, min(te_gb, needed + unused_gb))
        self.placements["text_encoder"] = "gpu" if not offloaded else (
            f"split ({offloaded} layers off the card: {unused_gb:.1f} GB unused past the conditioning layer, "
            f"{needed:.1f} GB streamed)")
        self.pipe.update_components(text_encoder=te)
        self.loaded_text_encoder = True

    def _load_transformer(self, headroom_gb: float) -> None:
        from backend.model_manager import GIB, InsufficientMemory, get_model_manager

        bf16 = self.ckpts.transformer_precision == "bf16"
        tr_gb = (component_bf16_gb(self.ckpts.image_dir, TRANSFORMER_SUBFOLDER) if bf16
                 else os.path.getsize(self.ckpts.transformer_ckpt) / GIB)
        free_gb = usable_vram_gb()
        budget = float("inf") if bf16 else get_model_manager().ram_budget_gb()  # see _ensure_text_encoder
        excess = min(tr_gb, max(0.0, tr_gb - (free_gb - headroom_gb)))
        if excess > budget:
            raise InsufficientMemory("h3_image_transformer", tr_gb + headroom_gb, free_gb, budget)
        model = (load_bf16_component(self.ckpts.image_dir, TRANSFORMER_SUBFOLDER, TRANSFORMER_CLASS) if bf16 else
                 load_modelopt_component(self.ckpts.image_dir, TRANSFORMER_SUBFOLDER, TRANSFORMER_CLASS,
                                         self.ckpts.transformer_ckpt))
        offloaded, self._tr_stream = _place_split(model, excess)
        from diffusers.models.transformers.transformer_minimax_h3_image import _apply_rotary_emb

        self.tr_chunked_blocks = install_row_chunking(model, rotary_fn=_apply_rotary_emb)
        self.placements["transformer"] = "gpu" if not offloaded else (
            f"split ({offloaded} blocks streamed, {excess:.1f} GB)")
        self.pipe.update_components(transformer=model)
        self.transformer_resident = True

    def _release_transformer(self) -> None:
        import torch

        if not self.transformer_resident:
            return
        _release_module(getattr(self.pipe, "transformer", None))
        streamer, self._tr_stream = getattr(self, "_tr_stream", None), None
        if streamer is not None:
            streamer.release()
        self.transformer_resident = False
        gc.collect()
        torch.cuda.empty_cache()

    def _release_te_stream(self) -> None:
        """The text encoder's streamed layers: its pinned buffers, reader thread and shard handles."""
        streamer, self._te_stream = getattr(self, "_te_stream", None), None
        if streamer is not None:
            streamer.release()

    def _sub_pipeline(self, keep, workflow: str):
        """The blocks of one workflow (`text2image` or `image_conditioned`), flattened, keeping the names `keep`
        accepts. The workflow is chosen up front because its auto blocks pick their branch from the `image` input,
        which only the encode stage receives."""
        blocks = self.pipe.blocks.get_workflow(workflow)
        for name in list(blocks.sub_blocks):
            if not keep(name):
                blocks.sub_blocks.pop(name)
        sub = blocks.init_pipeline(self.ckpts.image_dir)
        sub.update_components(**{n: getattr(self.pipe, n) for n in sub.component_names
                                 if getattr(self.pipe, n, None) is not None})
        return sub, blocks

    # --- render -----------------------------------------------------------------------------------------------
    def render(self, prompt: str, *, width: int, height: int, seed: int = 42, references: list | None = None,
               min_generation_area: int | None = None) -> ImageRenderOutput:
        """One still. `references` are PIL images (`<Picture 1>`, `<Picture 2>`, ... in the prompt)."""
        import torch

        if self.pipe is None:
            raise RuntimeError("load() first")
        from backend.model_manager import get_model_manager
        from backend.services.job_progress import hook_current_steps, report_stage

        mm = get_model_manager()
        area = int(min_generation_area or VENDOR_MIN_GENERATION_AREA)
        refs = list(references or [])
        self._release_transformer()  # C16: the text encoder and the transformer are never resident together
        report_stage("encoding prompt", pct=6)
        torch.cuda.synchronize()
        first_stage = len(mm.log.stages)  # each mm.stage resets torch's peak counters and records its own peak
        t0 = time.time()
        workflow = "image_conditioned" if refs else "text2image"
        inputs: dict = {"prompt": prompt, "height": height, "width": width, "min_generation_area": area}
        if refs:
            inputs["image"] = refs if len(refs) > 1 else refs[0]
        with mm.stage("h3_image_text_encode", None) as enc_row:
            self._ensure_text_encoder(text_encode_headroom_gb(len(refs)))
            enc_row["placement"] = self.placements.get("text_encoder")
            stage1, blocks1 = self._sub_pipeline(lambda n: n in ENCODE_BLOCKS, workflow)
            carry = sorted({o.name for b in blocks1.sub_blocks.values()
                            for o in getattr(b, "intermediate_outputs", []) if getattr(o, "name", None)})
            try:
                enc = stage1(**inputs, output=carry)
            finally:
                del stage1
                _release_module(getattr(self.pipe, "text_encoder", None))
                self._release_te_stream()
                self.loaded_text_encoder = False
                gc.collect()
                torch.cuda.empty_cache()
        report_stage("loading H3-Image transformer", pct=8)
        headroom = denoise_headroom_gb(width, height, len(refs), area)
        with mm.stage("h3_image_load_transformer", None) as tr_row:
            self._load_transformer(headroom)
            tr_row["placement"] = self.placements.get("transformer")
            tr_row["activation_headroom_gb"] = headroom
        rest_kwargs = {k: enc[k] for k in carry if k in enc}
        for k in ("height", "width", "min_generation_area"):
            rest_kwargs.setdefault(k, inputs[k])
        with mm.stage("h3_image_denoise_decode", None, release_after=False):
            rest, _ = self._sub_pipeline(lambda n: n not in ENCODE_BLOCKS, workflow)
            hook_current_steps(rest)
            images = rest(**rest_kwargs, generator=torch.Generator("cpu").manual_seed(int(seed)), output="images")
            torch.cuda.synchronize()
            del rest
        rows = mm.log.stages[first_stage:]
        gib = 1024**3 / 1e9  # stage rows are in GiB; Phase 0 reports GB
        peak_res = max((r.get("vram_peak_reserved_gb") or 0 for r in rows), default=0.0) * gib
        peak_alloc = max((r.get("vram_peak_allocated_gb") or 0 for r in rows), default=0.0) * gib
        image = images[0] if isinstance(images, (list, tuple)) else images
        return ImageRenderOutput(image=image, seconds=round(time.time() - t0, 1),
                                 peak_reserved_gb=round(peak_res, 2), peak_allocated_gb=round(peak_alloc, 2),
                                 canvas=canvas_size(width, height, area), placements=dict(self.placements),
                                 stages=[{k: r.get(k) for k in ("stage", "wall_s", "vram_peak_reserved_gb",
                                                                "vram_peak_allocated_gb", "ram_peak_used_gb")}
                                         for r in rows])

    def unload(self) -> None:
        import torch

        self._release_transformer()
        self._release_te_stream()
        pipe, self.pipe = self.pipe, None
        if pipe is not None:
            for name in getattr(pipe, "component_names", []):
                module = getattr(pipe, name, None)
                if isinstance(module, torch.nn.Module):
                    _release_module(module)
        self.loaded_text_encoder = False
        gc.collect()
        if torch.cuda.is_available():
            torch.cuda.empty_cache()
