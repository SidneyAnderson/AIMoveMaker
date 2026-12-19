"""MiniMax H3 runtime (PRD addendum v1.5 Section B5; measured in Phase 0 by phase0/vram_fit.py).

Diffusers ModularPipeline (workflows t2va, fl2va, ref2va) with NVIDIA ModelOpt NVFP4 weights-only checkpoints for
the text encoder and the transformer partition. What Phase 0 showed is required to fit 32 GB:
- Two-stage render: the encode blocks run first, the text encoder's weights are then released, and the rest of
  the pipeline denoises and decodes (B5-05).
- The diffusion transformer waits in system RAM during encoding and returns to the GPU for denoising (B5-05).
- Run-time LoRAs are added in place (B6-02, lora_inplace.py); at most 3 user LoRAs (B6-03).
- Placement: transformer on GPU; text encoder and video VAE stream from RAM layer by layer; audio VAE on GPU
  (its weight-normalised convolutions do not stream).

Used by the Import Model safety gate (Phase 2, a short render) and the H3 adapter (Phase 3). Runs only in the GPU
worker venv (.venvs/h3); torch, diffusers and modelopt are imported lazily.
"""
import gc
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

WORKFLOW_FOR_PARTITION = {"fl2va": "t2va", "ref2va": "ref2va"}


class RenderNotFinite(RuntimeError):
    """The model returned NaN or inf. Saving would write a black video (NaN casts to 0) and report it as done, which
    is what a quality-base render did on December 17, 2026. The job fails instead, at the first bad step."""
    error_code = "render_invalid"


def _first_tensor(value):
    if hasattr(value, "sample"):
        value = value.sample
    if isinstance(value, (tuple, list)) and value:
        value = value[0]
    return value


def check_finite(value, where: str) -> None:
    """Raise RenderNotFinite when `value` (a tensor, a tuple of them, or a decoder output) holds NaN or inf."""
    import torch

    items = value if isinstance(value, (tuple, list)) else (value,)
    for i, t in enumerate(items):
        t = _first_tensor(t) if not torch.is_tensor(t) else t
        if torch.is_tensor(t) and t.is_floating_point() and not bool(torch.isfinite(t).all()):
            bad = int((~torch.isfinite(t)).sum())
            raise RenderNotFinite(f"render_invalid: {where}{f' (output {i})' if len(items) > 1 else ''} holds "
                                  f"{bad:,} NaN or inf values of {t.numel():,}; nothing was saved")


def check_not_flat(image, where: str) -> None:
    """Raise RenderNotFinite when a still (PIL image) is one flat colour. December 19, 2026: an H3-Image still came
    back pure black with finite values and was saved as done; it ran right after a pinned buffer was freed while
    still registered, so its weights were most likely copied from stale memory. No real still is a single colour."""
    try:
        extrema = image.getextrema()
    except Exception:  # noqa: BLE001
        return
    bands = extrema if isinstance(extrema[0], tuple) else (extrema,)
    if all(lo == hi for lo, hi in bands):
        raise RenderNotFinite(f"render_invalid: {where} is one flat colour {tuple(lo for lo, _ in bands)}; "
                              "nothing was saved")


def guard_denoise_steps(transformer):
    """Check the transformer's video and audio predictions after every denoise step. Returns the hook handle."""
    step = {"n": 0}

    def hook(module, args, out):
        step["n"] += 1
        check_finite(out[:2] if isinstance(out, (tuple, list)) else out,
                     f"the H3 transformer prediction at denoise step {step['n']}")
    return transformer.register_forward_hook(hook)

# v1.6 C16-07: denoise activation headroom, from the December 6-7, 2026 MesaAI measurements at 1344x768x124 turbo4,
# scaled by pixels x frames. Each 2048-pixel Ref2VA reference adds about 14k tokens to the packed sequence (4 references:
# 95,249 tokens). With row chunking (C16-09) a 4-reference forward peaked 8.8 GiB over the placed weights (stock blocks:
# 15.7 GiB, about 9 + 2.5 GiB per reference); the figures below keep about 3 GiB for allocator fragmentation.
DENOISE_HEADROOM_GB = {"fl2va": 8.5, "ref2va": 6.0}
DENOISE_HEADROOM_PER_REF_GB = 1.6
STOCK_DENOISE_HEADROOM_GB = {"fl2va": 8.5, "ref2va": 9.5}  # MM_H3_ROW_CHUNK=0
STOCK_DENOISE_HEADROOM_PER_REF_GB = 2.6
DENOISE_OOM_RETRIES = 2
DENOISE_RETRY_STREAM_GB = 6.0
# The video VAE (5.57 GB in bf16) on the card for its decode: 7.14 GB peak for a 121-frame shot at 1344x768
# (December 16, 2026), 1.57 GB above the weights. Planned at about twice that; longer shots need more.
VIDEO_VAE_CALL_HEADROOM_GB = 3.0
# Placement aims under the C6-07 pass line (VRAM_PASS_LINE_GB of torch-reserved memory), minus a small margin for
# allocator fragmentation, not merely under the free memory of the card.
LINE_MARGIN_GIB = 0.2
# Streamed transformer blocks live in one pinned RAM buffer (exact size, cudaHostRegister) and are copied onto the
# compute stream just before each block runs: about native denoise speed, VRAM stays bounded (no side-stream pool).
# Without room in the RAM budget for that copy they stream from their mmap'd checkpoint pages instead (slower).
TRANSFORMER_PINNED = os.environ.get("MM_H3_STREAM_PINNED", "1").lower() not in ("0", "false", "no")
PINNED_RAM_FACTOR = 1.05
# RAM the denoise and decode stage adds on top of the placed transformer (decoded frames, VAE streaming), measured on
# MesaAI at 1344x768x124 (4.1 to 4.8 GB); scaled by pixels x frames. Kept free when sizing the pinned buffer, with
# about 1.5 GB of margin (a 4-reference run with a 5 GB reserve ended 0.02 GB under the budget).
DENOISE_RAM_RESERVE_GB = 6.0


def usable_vram_gb() -> float:
    """VRAM a stage may plan for: the card's free memory, capped so torch's reserved peak stays under the pass line."""
    from backend.core_video import VRAM_PASS_LINE_GB
    from backend.model_manager import GIB, free_vram_bytes

    free_gb = free_vram_bytes() / GIB
    try:
        import torch

        reserved = torch.cuda.memory_reserved() / GIB if torch.cuda.is_available() else 0.0
    except Exception:  # noqa: BLE001
        reserved = 0.0
    return max(0.0, min(free_gb, VRAM_PASS_LINE_GB * 1e9 / GIB - LINE_MARGIN_GIB - reserved))
TRANSFORMER_FOR_PARTITION = {"fl2va": "transformer", "ref2va": "transformer_ref"}
ENCODE_BLOCKS = {"before_encode", "text_encoder"}


@dataclass
class H3Checkpoints:
    model_dir: str                 # official MiniMaxAI/MiniMax-H3 layout (VAEs, configs, tokenizer)
    text_encoder_ckpt: str         # ModelOpt NVFP4 text encoder (modelopt_nvfp4.pth)
    transformer_ckpt: str          # ModelOpt NVFP4 transformer for the partition
    partition: str = "fl2va"       # fl2va (transformer/) or ref2va (transformer_ref/)


@dataclass
class RenderOutput:
    frames: Any                    # list of HxWx3 float arrays in [0, 1]
    audio: Any | None              # (channels, samples) tensor or None
    sample_rate: int | None
    seconds: float
    peak_reserved_gb: float
    peak_allocated_gb: float
    stage_notes: list = field(default_factory=list)


def load_modelopt_component(model_dir: str, subfolder: str, cls_name: str, ckpt: str):
    """Restore a modelopt_convert.py checkpoint without materialising bf16 weights (mmap, assign=True)."""
    import diffusers
    import modelopt.torch.opt as mto
    import torch
    import transformers
    from accelerate import init_empty_weights

    if hasattr(diffusers, cls_name):
        cls = getattr(diffusers, cls_name)
        with init_empty_weights():
            model = cls.from_config(cls.load_config(model_dir, subfolder=subfolder))
    else:
        cls = getattr(transformers, cls_name)
        config = transformers.AutoConfig.from_pretrained(model_dir, subfolder=subfolder)
        with init_empty_weights():
            model = cls._from_config(config, torch_dtype=torch.bfloat16)
    state = torch.load(ckpt, map_location="cpu", weights_only=False, mmap=True)
    model = mto.restore_from_modelopt_state(model, state["modelopt_state"])
    model.load_state_dict(state["model_state_dict"], assign=True, strict=False)
    return model


def mmap_safetensors(path: str) -> dict:
    """The tensors of one .safetensors file as views of a private mmap of it: nothing is read into RAM until used,
    so a 62 GB bf16 transformer can be placed and streamed on a 50 GB WSL box (quality first, December 13, 2026)."""
    import json
    import struct

    import torch

    dtypes = {"BF16": torch.bfloat16, "F16": torch.float16, "F32": torch.float32, "F8_E4M3": torch.float8_e4m3fn,
              "I64": torch.int64, "I32": torch.int32, "U8": torch.uint8, "BOOL": torch.bool}
    with open(path, "rb") as fh:
        (header_len,) = struct.unpack("<Q", fh.read(8))
        header = json.loads(fh.read(header_len))
    size = os.path.getsize(path)
    storage = torch.UntypedStorage.from_file(path, shared=False, nbytes=size)
    base = 8 + header_len
    out = {}
    for name, meta in header.items():
        if name == "__metadata__":
            continue
        start, end = meta["data_offsets"]
        dtype = dtypes[meta["dtype"]]
        t = torch.empty(0, dtype=dtype)
        t.set_(storage, (base + start) // t.element_size(), tuple(meta["shape"]))
        if (base + start) % t.element_size():
            raise ValueError(f"{path}: tensor {name} is not aligned for {meta['dtype']}")
        out[name] = t
        if end > start:
            MMAP_FILE_INDEX[t.data_ptr()] = (path, base + start, end - start, storage.data_ptr(), size)
    return out


# Where each mmap'd tensor lives on disk: data_ptr -> (path, file offset, bytes, mapping base, mapping size). The
# mapping fields guard against a stale entry whose address was reused after its model was released. BlockStreamer reads streamed layers
# with large file reads instead of mmap page faults: cold, page faults gave about 0.18 GB/s on the owner's PC against
# 4.2 GB/s for sequential reads of the same shards (December 14, 2026), so a bf16 H3-Image still after the prompt
# expander (which pushes the shards out of the page cache) took 1,628 s instead of about 300 s.
MMAP_FILE_INDEX: dict[int, tuple[str, int, int]] = {}


def plan_file_reads(tensors, index: dict | None = None):
    """The disk reads that fill one streamed layer's staging buffer, or None when any tensor is not mmap'd from a
    safetensors shard. Tensors of one file are read as one span when they lie close together (a block's weights are
    contiguous in its shard). Each span starts in the buffer at the same offset modulo 512 as in the file, so every
    tensor view keeps the alignment the file gives it. Returns (reads, views, nbytes): reads are (path, file_offset,
    buf_offset, length); views are (tensor, buf_offset, nbytes)."""
    index = MMAP_FILE_INDEX if index is None else index
    by_file: dict[str, list] = {}
    for t in tensors:
        entry = index.get(t.data_ptr())
        if entry is None:
            return None
        path, off, nbytes, map_base, map_size = entry
        st = t.untyped_storage()
        if st.data_ptr() != map_base or st.nbytes() != map_size or t.numel() * t.element_size() != nbytes:
            index.pop(t.data_ptr(), None)
            return None
        by_file.setdefault(path, []).append((off, nbytes, t))
    reads, views, cursor = [], [], 0
    for path, items in by_file.items():
        items.sort(key=lambda x: x[0])
        spans, cur = [], [items[0]]
        for item in items[1:]:
            last_off, last_n, _ = cur[-1]
            if item[0] - (last_off + last_n) <= 1 << 20:  # small gaps (other tensors) are cheaper to read than to skip
                cur.append(item)
            else:
                spans.append(cur)
                cur = [item]
        spans.append(cur)
        for span in spans:
            first = span[0][0]
            end = max(o + n for o, n, _ in span)
            start = (cursor + 511) // 512 * 512 + first % 512
            reads.append((path, first, start, end - first))
            for off, nbytes, t in span:
                views.append((t, start + off - first, nbytes))
            cursor = start + end - first
    return reads, views, cursor


READ_CHUNK = 64 << 20
READ_THREADS = 8   # December 15, 2026, cold shard on the owner's PC: one buffered stream 0.93 GB/s, eight 3.97 GB/s
# Streamed layers stay buffered. December 17, 2026, the cold 16 MP harbour still: buffered, the 519.5 GB of
# denoise-step reads ran at 10.99 GB/s (render 163 s); with O_DIRECT at 3.88 GB/s (render 207 s), identical pixels.
# Both figures count every streamed layer twice (see _tail_layers): 259 GB of the 519.5 are second reads of the layer
# that has just run, page-cache hits when buffered and disk reads under O_DIRECT. The distinct data runs at about
# 5 to 8 GB/s. See phase0/results/precision/stream_direct_ab.json and stream_order_pin_ab.json.


# Both H3 VAEs decode in 256-pixel tiles (the video VAE also in time chunks) and wait between calls behind leaf-level
# offload hooks, which is also how the modular pipeline finds its execution device (without them it would take the
# first component's device, the CPU). Streamed with low_cpu_mem_usage=True they re-pinned and copied all their weights
# for every tile (December 16, 2026: a 16 MP still spent about 250 s decoding on the CPU). Now:
# - the weights are pinned once, in a background thread started at load (pinning the 5.57 GB video VAE took about
#   13 s on the owner's PC), and swapped in on the first VAE call, which waits for the thread if it is still running;
# - each decode or encode call runs with the VAE on the card when the free VRAM covers it plus its headroom, copied
#   from the pinned weights and pointed back at them afterwards, so nothing is pinned again; else it streams from
#   pinned RAM.
# Keep the vendor's 256-pixel tiles. December 16, 2026: larger tiles (384 px up to whole frames) decoded 3 to 30 times
# faster from pinned RAM but printed a grid pattern over the whole picture with both VAEs
# (phase0/h3_vae_tile_bench.py).
def vae_card_need_gb(vae, headroom_gb: float) -> float:
    return sum(p.numel() * p.element_size() for p in vae.parameters()) / 1024**3 + headroom_gb


def install_resident_vae_calls(vae, *, free_gb, remove_offload, apply_offload, to_card, record=None,
                               headroom_gb: float = 1.5, ready=None) -> None:
    """Wrap vae.decode and vae.encode. `ready()` runs first (the pinned weights go in place). When free_gb() covers the
    VAE plus its activations: drop the offload hooks, `to_card(vae)` (returns the function that points the weights
    back at RAM), run the call, restore, put the hooks back, also when the call fails. Otherwise run it streamed."""
    need = vae_card_need_gb(vae, headroom_gb)

    def wrap(name):
        streamed = getattr(vae, name)

        def run(*args, **kwargs):
            if ready is not None:
                ready()
            if free_gb() < need:
                if record is not None:
                    record(name, "streamed")
                return streamed(*args, **kwargs)
            remove_offload(vae)
            restore = None
            try:
                restore = to_card(vae)
                if record is not None:
                    record(name, "resident")
                return streamed(*args, **kwargs)
            finally:
                if restore is not None:
                    restore()
                apply_offload(vae)

        def call(*args, **kwargs):
            out = run(*args, **kwargs)
            if name == "decode":
                check_finite(out, "the video VAE decode")
            return out

        setattr(vae, name, call)

    for name in ("decode", "encode"):
        if callable(getattr(vae, name, None)):
            wrap(name)


def pin_in_background(work):
    """Run `work()` (it returns the pinned copies) on a daemon thread. Returns (wait, state): wait() joins the thread
    and returns the copies (None on failure, and on any later call); state has seconds and error."""
    import threading

    state: dict = {"pinned": None, "error": None, "seconds": None}

    def run():
        t0 = time.time()
        try:
            state["pinned"] = work()
        except Exception as exc:  # noqa: BLE001  (no pinnable memory: the VAE keeps streaming unpinned)
            state["error"] = str(exc)[:200]
        state["seconds"] = round(time.time() - t0, 1)

    thread = threading.Thread(target=run, name="vae-pin", daemon=True)
    thread.start()

    def wait():
        thread.join()
        pinned, state["pinned"] = state["pinned"], None
        return pinned

    return wait, state


def pinned_copies(tensors, owner=None) -> list:
    """Copies of `tensors` in one RAM buffer pinned in place with a single cudaHostRegister, as BlockStreamer does.
    December 16, 2026: pinning the video VAE tensor by tensor (one cudaHostAlloc each, rounded up to a power of two)
    beside a loading pipeline took 31 s and held the load up from 4 s to 43 s. `owner`: the module the copies belong
    to; the buffer is kept on it so release_pinned() can unregister it before the RAM is freed."""
    import torch

    plan, total = [], 0
    for t in tensors:
        off = (total + 511) // 512 * 512
        plan.append((t, off))
        total = off + t.numel() * t.element_size()
    buf = torch.empty(max(total, 1), dtype=torch.uint8)
    views = []
    for t, off in plan:
        v = buf[off:off + t.numel() * t.element_size()].view(t.dtype).view(t.shape)
        v.copy_(t)
        views.append(v)
    if not _host_register(buf):
        raise RuntimeError("cudaHostRegister failed")
    if owner is not None:
        owner.__dict__.setdefault("_aimm_pinned_bufs", []).append(buf)
    return views


def release_pinned(module) -> None:
    """Unregister the pinned RAM a module's weights sit in, before that RAM is freed. A buffer freed while still
    registered leaves its address range registered with the driver; a later buffer at the same address then fails
    cudaHostRegister with cudaErrorHostMemoryAlreadyRegistered (December 19, 2026: after two H3-Image stills, seven in
    a row failed with "part or all of the requested memory range is already mapped"). Covers the VAE's background pin
    (waited for first, so a pin still running cannot register after the release) and a FLUX transformer's streamer."""
    import torch

    if module is None:
        return
    wait = module.__dict__.pop("_aimm_pin_wait", None)
    if wait is not None:
        try:
            wait()
        except Exception:  # noqa: BLE001
            pass
    streamer = module.__dict__.pop("_aimm_streamer", None)
    if streamer is not None:
        streamer.release()
    bufs = module.__dict__.pop("_aimm_pinned_bufs", None) or []
    if not bufs:
        return
    try:
        torch.cuda.synchronize()
    except Exception:  # noqa: BLE001
        pass
    for buf in bufs:
        try:
            torch.cuda.cudart().cudaHostUnregister(buf.data_ptr())
        except Exception:  # noqa: BLE001
            pass


def place_vae_per_call(vae, *, headroom_gb: float, record=None) -> None:
    """Leaf offload between calls (pinned in the background), the VAE on the card for each decode or encode call when
    it fits. `record(name, how)`: how is "resident" or "streamed" per call, or a note on the pinning ("pinning")."""
    import torch
    from diffusers.hooks import HookRegistry, apply_group_offloading

    def offload(m):
        # low_cpu_mem_usage=True keeps the CPU tensors the weights already hold; once they are the pinned copies,
        # the hooks find nothing to pin per call.
        apply_group_offloading(m, onload_device=torch.device("cuda"), offload_device=torch.device("cpu"),
                               offload_type="leaf_level", use_stream=True, low_cpu_mem_usage=True)

    def remove_offload(m):
        registry = HookRegistry.check_if_exists_or_initialize(m)
        for hook in ("group_offloading", "layer_execution_tracker", "lazy_prefetch_group_offloading"):
            registry.remove_hook(hook, recurse=True)

    tensors = list(vae.parameters()) + list(vae.buffers())
    offload(vae)
    t_load = time.time()
    wait, pin_state = pin_in_background(lambda: pinned_copies([t.data for t in tensors], owner=vae))
    vae._aimm_pin_wait = wait
    swapped = [False]

    def ready():
        if swapped[0]:
            return
        swapped[0] = True
        t0 = time.time()
        pinned = wait()
        waited = round(time.time() - t0, 1)
        if pinned is not None:
            remove_offload(vae)
            for t, p in zip(tensors, pinned):
                t.data = p
            offload(vae)
        if record is not None:
            note = (f"failed ({pin_state['error']}); streaming unpinned" if pinned is None else
                    f"{pin_state['seconds']} s in the background, first call waited {waited} s "
                    f"({round(t0 - t_load, 1)} s after load)")
            record("pinning", note)

    def to_card(m):
        copies = [t.data.to("cuda", non_blocking=True) for t in tensors]   # all copies first: an OOM moves nothing
        ram = [t.data for t in tensors]
        for t, c in zip(tensors, copies):
            t.data = c

        def restore():
            for t, r in zip(tensors, ram):
                t.data = r
        return restore

    from backend.model_manager import free_vram_bytes

    install_resident_vae_calls(vae, free_gb=lambda: free_vram_bytes() / 1024**3,
                               remove_offload=remove_offload, apply_offload=offload, to_card=to_card,
                               record=record, headroom_gb=headroom_gb, ready=ready)



def _fd(path: str, fds: dict) -> int:
    fd = fds.get(path)
    if fd is None:
        fd = fds[path] = os.open(path, os.O_RDONLY)
    return fd


def _pread_into(fd: int, view, file_off: int, path: str) -> None:
    done, length = 0, len(view)
    while done < length:
        n = os.preadv(fd, [view[done:]], file_off + done)
        if n <= 0:
            raise OSError(f"short read from {path} at {file_off + done}")
        done += n


def read_spans(reads, buf_np, fds: dict, pool=None) -> None:
    """Fill `buf_np` (a uint8 numpy view of the staging buffer) with `reads` using positioned reads. With a thread
    pool the spans are cut into 64 MB chunks read in parallel: buffered reads stay in the page cache (so later denoise
    steps can hit it) and reach the disk's speed only with several in flight."""
    jobs = []
    for path, file_off, buf_off, length in reads:
        fd = _fd(path, fds)
        mv = memoryview(buf_np[buf_off:buf_off + length])
        for start in range(0, length, READ_CHUNK if pool is not None else max(length, 1)):
            jobs.append((fd, mv[start:start + (READ_CHUNK if pool is not None else length)], file_off + start, path))
    if pool is None:
        for job in jobs:
            _pread_into(*job)
        return
    for future in [pool.submit(_pread_into, *job) for job in jobs]:
        future.result()


def stream_read_note(streamer) -> str | None:
    """'<GB> GB read in <s> s, <GB/s>' for a streamer whose layers came from their shards; None otherwise. The bytes
    count every streamed layer twice (see _tail_layers), and the second read is a page-cache hit. Cold 16 MP stills
    on December 17, 2026 reported the transformer at 11 to 16 GB/s (519.5 GB) and the text encoder at 2.3 to
    5.4 GB/s (54.5 GB); a transformer rate far below 11 GB/s means host memory pressure squeezed the page cache.
    Call it before streamer.release()."""
    files = getattr(streamer, "files", None)
    if files is None or not files.read_bytes:
        return None
    gb = files.read_bytes / 1024**3
    rate = f", {gb / files.read_s:.2f} GB/s" if files.read_s else ""
    return f"{gb:.1f} GB read in {files.read_s:.1f} s{rate}"


def component_bf16_gb(model_dir: str, subfolder: str) -> float:
    """On-disk size of a component's safetensors shards, in GiB."""
    folder = Path(model_dir) / subfolder
    return sum(p.stat().st_size for p in folder.glob("*.safetensors")) / 1024**3


def load_bf16_component(model_dir: str, subfolder: str, cls_name: str):
    """Build a component from its original bf16 safetensors shards without reading them into RAM (mmap, assign=True).
    Every parameter the model declares must come from the shards: a missing key raises instead of loading silently
    with empty weights."""
    import diffusers
    import torch
    import transformers
    from accelerate import init_empty_weights

    folder = Path(model_dir) / subfolder
    if hasattr(diffusers, cls_name):
        cls = getattr(diffusers, cls_name)
        with init_empty_weights():
            model = cls.from_config(cls.load_config(model_dir, subfolder=subfolder))
    else:
        cls = getattr(transformers, cls_name)
        config = transformers.AutoConfig.from_pretrained(model_dir, subfolder=subfolder)
        with init_empty_weights():
            model = cls._from_config(config, torch_dtype=torch.bfloat16)
    shards = sorted(folder.glob("*.safetensors"))
    if not shards:
        raise FileNotFoundError(f"no safetensors shards in {folder}")
    state: dict = {}
    for shard in shards:
        state.update(mmap_safetensors(str(shard)))
    expected = set(model.state_dict().keys())
    if not expected & set(state):
        # transformers checkpoints may carry a different top-level prefix than the module tree; map by suffix
        state = _match_prefixes(state, expected)
    result = model.load_state_dict(state, assign=True, strict=False)
    missing = [k for k in result.missing_keys if k in expected]
    if missing:
        raise RuntimeError(f"{cls_name}: {len(missing)} weights missing from {folder} (first: {missing[:3]})")
    return model


def _match_prefixes(state: dict, expected: set) -> dict:
    out = {}
    for key, value in state.items():
        for prefix in ("model.", "language_model.", ""):
            cand = key[len(prefix):] if prefix and key.startswith(prefix) else key
            if cand in expected:
                out[cand] = value
                break
        else:
            out[key] = value
    return out


def denoise_headroom_gb(partition: str, width: int, height: int, frames: int, n_refs: int = 0) -> float:
    """VRAM to leave free for the denoise activations when the transformer is placed (C16-07)."""
    scale = max(0.25, (width * height * frames) / (1344 * 768 * 124))
    chunked = ROW_CHUNK > 0
    base = (DENOISE_HEADROOM_GB if chunked else STOCK_DENOISE_HEADROOM_GB).get(partition, 9.5)
    per_ref_gb = DENOISE_HEADROOM_PER_REF_GB if chunked else STOCK_DENOISE_HEADROOM_PER_REF_GB
    per_ref = per_ref_gb * n_refs if partition == "ref2va" else 0.0
    return round(base * scale + per_ref, 2)


class _StopAfterLayer(Exception):
    pass


def lean_qwen3vl_prompt_embeds(text_encoder, processor, token_ids, vision_inputs=None, text_encoder_layer: int = 50,
                               device=None, dtype=None):
    """Drop-in for diffusers' `get_qwen3vl_prompt_embeds` (v1.6 C16-08). MiniMax-H3 conditions on
    `hidden_states[text_encoder_layer]`, the output of decoder layer `text_encoder_layer - 1`. The stock helper runs
    every decoder layer with `output_hidden_states=True`, so it keeps all 65 hidden states (about 5 GiB per image
    reference at the 2048-pixel reference size) and runs 14 layers whose output is thrown away. This captures that
    one layer's output and stops the forward there. The result is the same tensor (checked on MesaAI, 2026-12-07)."""
    import torch

    num_layers = text_encoder.config.text_config.num_hidden_layers
    if num_layers <= text_encoder_layer:
        raise ValueError(f"text encoder has {num_layers} layers; MiniMax-H3 needs more than {text_encoder_layer}")
    input_ids = torch.tensor([token_ids], dtype=torch.long, device=device)
    mm_token_type_ids = torch.tensor(processor.create_mm_token_type_ids([token_ids]), dtype=torch.long, device=device)
    vision_kwargs = {}
    for name, value in (vision_inputs or {}).items():
        vision_kwargs[name] = value.to(device, text_encoder.dtype) if name.startswith("pixel_") else value.to(device)
    hook = getattr(text_encoder, "_hf_hook", None)
    if hook is not None and hasattr(hook, "pre_forward"):
        hook.pre_forward(text_encoder)
    layer = text_encoder.model.language_model.layers[text_encoder_layer - 1]
    captured = {}

    def grab(module, args, output):
        captured["h"] = output[0] if isinstance(output, (tuple, list)) else output
        raise _StopAfterLayer

    handle = layer.register_forward_hook(grab)
    try:
        text_encoder.model(input_ids=input_ids, attention_mask=torch.ones_like(input_ids),
                           mm_token_type_ids=mm_token_type_ids, use_cache=False, output_hidden_states=False,
                           **vision_kwargs)
    except _StopAfterLayer:
        pass
    finally:
        handle.remove()
    if "h" not in captured:
        raise RuntimeError(f"decoder layer {text_encoder_layer - 1} of the text encoder did not run")
    return captured["h"].to(device=device, dtype=dtype)


def install_lean_prompt_embeds() -> bool:
    """Route the H3 encode blocks through lean_qwen3vl_prompt_embeds (MM_H3_LEAN_ENCODE=0 turns it off)."""
    if os.environ.get("MM_H3_LEAN_ENCODE", "1").lower() in ("0", "false", "no"):
        return False
    import importlib

    # MiniMax-H3-Image keeps its own copy of the helper (same signature, same conditioning layer).
    for package in ("minimax_h3", "minimax_h3_image"):
        try:
            encoders = importlib.import_module(f"diffusers.modular_pipelines.{package}.encoders")
        except ImportError:
            continue
        if getattr(encoders, "_aimm_lean", False):
            continue
        encoders._aimm_stock_prompt_embeds = encoders.get_qwen3vl_prompt_embeds
        encoders.get_qwen3vl_prompt_embeds = lean_qwen3vl_prompt_embeds
        encoders._aimm_lean = True
    return True


FAST_DEQUANT = os.environ.get("MM_H3_FAST_DEQUANT", "1").lower() not in ("0", "false", "no")


def install_fast_nvfp4_dequant() -> bool:
    """Dequantize ModelOpt NVFP4 weights with ModelOpt's own Triton kernel (`fast=True`) instead of its default
    PyTorch path. W4A16 NVFP4 has no native 4-bit GEMM here, so every linear call dequantizes its whole weight to bf16
    first. The default path does that with a chain of PyTorch ops and an int64 lookup index, 16 times slower and with
    about 7 times the transient VRAM (December 9, 2026 on MesaAI, an H3 Ref2VA block: 21.3 ms and up to 3.77 GB per
    block against 1.3 ms and 0.52 GB). Row chunking (C16-09) calls each linear once per 8,192-row slice, so it paid
    that cost 8 to 12 times per block. Checked on all 1,176 NVFP4 linears of the FL2VA and Ref2VA transformers and the
    text encoder: 1,159 are bit-identical; in the other 17, 0.7 to 5% of the weights differ by one bf16 rounding step
    (values whose exact product sits on a rounding midpoint; the two paths multiply the scales in a different order).
    No NaN or inf on either path. Anything that is not an NVFP4 weight on the GPU with FP8 block scales takes
    ModelOpt's stock path. `MM_H3_FAST_DEQUANT=0` turns it off. Returns True when installed."""
    if not FAST_DEQUANT:
        return False
    try:
        import torch
        from modelopt.torch.kernels.quantization.gemm.fp4_kernel import fp4_dequantize  # noqa: F401 (needs triton)
        from modelopt.torch.quantization.nn.modules.tensor_quantizer import TensorQuantizer
        from modelopt.torch.quantization.qtensor.nvfp4_tensor import NVFP4QTensor
    except Exception:  # noqa: BLE001
        return False
    if getattr(TensorQuantizer, "_aimm_fast_dequant", False):
        return True
    stock = TensorQuantizer.dequantize

    def dequantize(self, inputs):
        qt = inputs.get_qtensor() if hasattr(inputs, "get_qtensor") else inputs
        scale = getattr(self, "_scale", None)
        double = getattr(self, "_double_scale", None)
        if (isinstance(qt, NVFP4QTensor) and getattr(qt._quantized_data, "is_cuda", False) and double is not None
                and scale is not None and scale.dtype == torch.float8_e4m3fn and self.block_sizes):
            return qt.dequantize(scale=scale, block_sizes=self.block_sizes, double_scale=double,
                                 scale_zeros=getattr(self, "_scale_zeros", None), fast=True)
        return stock(self, inputs)

    TensorQuantizer._aimm_stock_dequantize = stock
    TensorQuantizer.dequantize = dequantize
    TensorQuantizer._aimm_fast_dequant = True
    return True


def text_encoder_layers_needed(model, text_encoder_layer: int = 50) -> list:
    """The decoder layers past `text_encoder_layer - 1` never run under the lean encode; they need no VRAM."""
    return list(model.model.language_model.layers[text_encoder_layer:])


def text_encode_headroom_gb(partition: str, n_refs: int, lean: bool = True) -> float:
    """VRAM left free for the text-encode activations. Each image reference is about 7,180 tokens (2048-pixel short
    edge). Lean encode, measured on MesaAI 2026-12-07 (allocated over the placed encoder): 3.2 GiB for one reference,
    4.6 for two, 8.3 for four, 12.4 for six; plus about 3 GiB of allocator slack. The stock helper kept every hidden
    state, about 5.4 GiB per reference (10.9 GiB for one, 16.3 for two; four did not fit even fully streamed)."""
    if partition != "ref2va":
        return 4.0
    if lean:
        return round(5.0 + 2.0 * n_refs, 2)
    return 10.0 + 4.0 * n_refs


def _release_module(module) -> None:
    import torch

    if module is None:
        return
    release_pinned(module)
    for t in list(module.parameters()) + list(module.buffers()):
        t.data = torch.empty(0, dtype=t.dtype, device="cpu")


def _module_gb(module) -> float:
    """Weights a module moves with it: parameters and buffers (NVFP4 scales are buffers), like the checkpoint size."""
    return (sum(p.numel() * p.element_size() for p in module.parameters())
            + sum(b.numel() * b.element_size() for b in module.buffers())) / 1024**3


def _tail_layers(model, excess_gb: float) -> list:
    """The last layers of the model's largest ModuleList that together hold about `excess_gb`, listed last-first.

    FileStager reads ahead the next layer of this list, which in this order is the layer that has just run, so every
    read-ahead misses and each streamed layer is read twice (a 16 MP H3-Image still reads 519.5 GB for 6 denoise steps
    over a 43.2 GB tail, and 54.5 GB for one text-encoder pass over 27.2 GB). The order is kept on purpose. Listing the
    layers in running order (December 17, 2026, cold 16 MP harbour still, four runs against two) halved the reads with
    identical pixels but made the still no faster: 128 to 144 s against 118 to 140 s, the denoise 65 to 80 s against
    57 to 70 s. The second read of each layer is a page-cache hit, and touching each page twice seems to keep more of
    the tail in a page cache that has about 45 GB for it under WSL's 52 GB (not proven). Pinning 19.2 GB of the tail
    in RAM within the C16-02 budget cut the denoise to 53 to 62 s, but filling the pinned buffer added 19 to 48 s to
    the load (140 and 185 s in all). Measure before changing this: phase0/results/precision/stream_order_pin_ab.json.
    """
    import torch

    lists = [m for m in model.modules() if isinstance(m, torch.nn.ModuleList) and len(m) > 4]
    layers = max(lists, key=_module_gb)
    chosen, total = [], 0.0
    for layer in reversed(layers):
        if total >= excess_gb:
            break
        chosen.append(layer)
        total += _module_gb(layer)
    return chosen


def _host_register(buf) -> bool:
    import torch

    try:
        err = torch.cuda.cudart().cudaHostRegister(buf.data_ptr(), buf.numel() * buf.element_size(), 0)
        ok = int(getattr(err, "value", err)) == 0
    except Exception:  # noqa: BLE001
        ok = False
    if not ok:
        _clear_cuda_error()
    return ok


def _clear_cuda_error() -> None:
    """A failed cudaHostRegister stays this thread's last CUDA error, and the next kernel launch check raises it, so
    a pin that should only fall back to pageable RAM failed the whole job (December 19, 2026). One small kernel
    launch reads and clears it."""
    import torch

    for _ in range(2):
        try:
            torch.empty(1, device="cuda").zero_()
            return
        except Exception:  # noqa: BLE001
            continue


class BlockStreamer:
    """v1.6 C16-07. Whole layers stream from one RAM buffer: each layer's weights are copied to the GPU on the
    compute stream right before it runs and dropped right after, so at most one streamed layer is on the card.
    The buffer is pinned in place with cudaHostRegister (exact size; the caching host allocator would round each
    pin up to a power of two)."""

    def __init__(self, layers, copy=None):
        """`copy`: the layers whose weights go into the pinned buffer (default all). The other layers stream straight
        from their own CPU tensors (the mmap'd checkpoint pages), costing no extra RAM but copying more slowly."""
        import torch

        copy_ids = None if copy is None else {id(m) for m in copy}
        seen, plan, total = set(), [], 0
        for layer in layers:
            entries, own = [], copy_ids is not None and id(layer) not in copy_ids
            for mod in layer.modules():
                for t in list(mod._parameters.values()) + list(mod._buffers.values()):
                    if t is None or id(t) in seen:
                        continue
                    seen.add(id(t))
                    if own:
                        entries.append((t, None, 0))
                        continue
                    off = (total + 511) // 512 * 512
                    nbytes = t.numel() * t.element_size()
                    entries.append((t, off, nbytes))
                    total = off + nbytes
            plan.append((layer, entries))
        self.nbytes = total
        self.buf = torch.empty(max(total, 1), dtype=torch.uint8)
        self.pinned = _host_register(self.buf) if total else False
        self.hooks = []
        file_layers = []
        for layer, entries in plan:
            if entries and all(off is None for _, off, _ in entries):
                # Not in the pinned buffer: read it from its shard in large chunks when every tensor is mmap'd.
                fplan = plan_file_reads([t for t, _, _ in entries])
                if fplan is not None:
                    file_layers.append((layer, [(t, t.data) for t, _, _ in entries], fplan))
                    continue
            views = []
            for t, off, nbytes in entries:
                if off is None:
                    views.append((t, t.data))
                    continue
                v = self.buf[off:off + nbytes].view(t.dtype).view(t.shape)
                v.copy_(t.data)
                t.data = v
                views.append((t, v))
            self.hooks.append(layer.register_forward_pre_hook(self._onload(views)))
            self.hooks.append(layer.register_forward_hook(self._offload(views)))
        self.files = FileStager(file_layers) if file_layers else None
        self.file_layers = len(file_layers)

    def _onload(self, views):
        pinned = self.pinned

        def hook(module, args):
            for t, v in views:
                t.data = v.to("cuda", non_blocking=pinned)
        return hook

    @staticmethod
    def _offload(views):
        def hook(module, args, output):
            for t, v in views:
                t.data = v
        return hook

    def release(self) -> None:
        import torch

        for h in self.hooks:
            h.remove()
        self.hooks = []
        if getattr(self, "files", None) is not None:
            self.files.release()
            self.files = None
        if self.buf is not None and self.pinned:
            try:
                torch.cuda.synchronize()
                torch.cuda.cudart().cudaHostUnregister(self.buf.data_ptr())
            except Exception:  # noqa: BLE001
                pass
        self.buf, self.pinned = None, False


class FileStager:
    """Streamed layers read straight from their safetensors shards (December 14, 2026). Two pinned staging buffers,
    each the size of the largest layer: while one layer computes, a reader thread fills the other buffer with the next
    layer of its list (positioned reads of whole spans), then its weights are copied to the GPU. A wrong guess is
    waited out and discarded. The layers come from _tail_layers last-first, so in practice every guess is wrong and each
    layer is read twice, the second time from the page cache; that order is kept on purpose (see _tail_layers). A
    reader waits on the CUDA event of the previous copy out of its buffer before overwriting it."""

    def __init__(self, layers):
        import torch
        from concurrent.futures import ThreadPoolExecutor

        self.layers = layers  # (layer, cpu views to restore, (reads, views, nbytes))
        size = max(max(p[2] for _, _, p in layers), 1)
        self.bufs = [torch.empty(size, dtype=torch.uint8) for _ in range(2)]
        self.pinned = [_host_register(b) for b in self.bufs]
        self.arrays = [b.numpy() for b in self.bufs]
        self.events: list = [None, None]
        self.fds: dict = {}
        self.pool = ThreadPoolExecutor(1, thread_name_prefix="h3-file-stream")
        self.chunks = ThreadPoolExecutor(READ_THREADS, thread_name_prefix="h3-file-read")
        self.pending = None   # (layer position, future, slot): at most one read in flight
        self.next_slot = 0
        self.read_s = 0.0
        self.read_bytes = 0
        self.hooks = []
        for pos, (layer, cpu_views, _plan) in enumerate(layers):
            self.hooks.append(layer.register_forward_pre_hook(self._onload(pos)))
            self.hooks.append(layer.register_forward_hook(BlockStreamer._offload(cpu_views)))

    def _read(self, pos: int, slot: int) -> None:
        event = self.events[slot]
        if event is not None:
            event.synchronize()
        reads = self.layers[pos][2][0]
        t0 = time.perf_counter()
        read_spans(reads, self.arrays[slot], self.fds, self.chunks)
        self.read_s += time.perf_counter() - t0
        self.read_bytes += sum(r[3] for r in reads)

    def _submit(self, pos: int) -> None:
        slot = self.next_slot
        self.next_slot ^= 1
        self.pending = (pos, self.pool.submit(self._read, pos, slot), slot)

    def _take(self, pos: int) -> int:
        """The slot holding layer `pos`, read now if the prefetch guessed another layer (a pass that skipped or
        reordered streamed layers); a wrong guess is waited out and discarded, never used."""
        if self.pending is not None and self.pending[0] != pos:
            self.pending[1].result()
            self.pending = None
        if self.pending is None:
            self._submit(pos)
        _, future, slot = self.pending
        self.pending = None
        future.result()
        return slot

    def _onload(self, pos: int):
        def hook(module, args):
            import torch

            slot = self._take(pos)
            buf, pinned = self.bufs[slot], self.pinned[slot]
            for t, off, nbytes in self.layers[pos][2][1]:
                t.data = buf[off:off + nbytes].view(t.dtype).view(t.shape).to("cuda", non_blocking=pinned)
            event = torch.cuda.Event()
            event.record()
            self.events[slot] = event
            self._submit((pos + 1) % len(self.layers))
        return hook

    def release(self) -> None:
        import torch

        for h in self.hooks:
            h.remove()
        self.hooks = []
        self.pool.shutdown(wait=True, cancel_futures=True)
        self.chunks.shutdown(wait=True, cancel_futures=True)
        self.pending = None
        try:
            torch.cuda.synchronize()
        except Exception:  # noqa: BLE001
            pass
        for buf, pinned in zip(self.bufs, self.pinned):
            if pinned:
                try:
                    torch.cuda.cudart().cudaHostUnregister(buf.data_ptr())
                except Exception:  # noqa: BLE001
                    pass
        for fd in self.fds.values():
            try:
                os.close(fd)
            except OSError:
                pass
        self.fds, self.bufs, self.arrays = {}, [], []


def readahead(tensors, index: dict | None = None) -> int:
    """Read the shard ranges behind mmap'd tensors into the page cache with parallel 64 MB reads before they are
    copied to the GPU, so the copy's page faults hit memory instead of crawling through a cold disk (one buffered
    stream ran at 0.93 GB/s on the owner's PC, eight at 3.97 GB/s). Returns the bytes read."""
    from concurrent.futures import ThreadPoolExecutor
    import threading

    index = MMAP_FILE_INDEX if index is None else index
    spans: dict[str, list] = {}
    for t in tensors:
        entry = index.get(t.data_ptr())
        if entry is not None:
            spans.setdefault(entry[0], []).append((entry[1], entry[2]))
    chunks = []
    for path, items in spans.items():
        items.sort()
        merged = [list(items[0])]
        for off, n in items[1:]:
            last = merged[-1]
            if off - (last[0] + last[1]) <= 1 << 20:
                last[1] = max(last[1], off + n - last[0])
            else:
                merged.append([off, n])
        for off, n in merged:
            chunks.extend((path, o, min(READ_CHUNK, off + n - o)) for o in range(off, off + n, READ_CHUNK))
    if not chunks:
        return 0
    local = threading.local()
    fds: dict = {}
    lock = threading.Lock()

    def read(chunk) -> int:
        path, off, n = chunk
        scratch = getattr(local, "buf", None)
        if scratch is None:
            scratch = local.buf = bytearray(READ_CHUNK)
        with lock:
            fd = _fd(path, fds)
        try:
            _pread_into(fd, memoryview(scratch)[:n], off, path)
        except OSError:
            return 0
        return n

    try:
        with ThreadPoolExecutor(READ_THREADS, thread_name_prefix="h3-readahead") as pool:
            return sum(pool.map(read, chunks))
    finally:
        for fd in fds.values():
            os.close(fd)


def _place_split(model, excess_gb: float, pinned: bool | float = False):
    """Put `model` on the GPU except the last layers holding about `excess_gb`, which stream from RAM a whole layer at
    a time (BlockStreamer): from one pinned buffer (fast, costs RAM) or from their mmap'd pages (no extra RAM). `pinned` True pins every streamed layer; a number pins only layers up to that many GB and
    streams the rest from mmap, so the pinned copy stays inside the RAM budget. Returns (layers, streamer or None)."""
    if excess_gb <= 0:
        readahead(model.parameters())
        model.to("cuda")
        return 0, None
    chosen = _tail_layers(model, excess_gb)
    ids = {id(m) for m in chosen}
    streamed = {id(p) for m in chosen for p in m.parameters()}
    readahead(p for p in model.parameters() if id(p) not in streamed)
    pin_gb = excess_gb if pinned is True else float(pinned or 0)
    to_pin, total = [], 0.0
    for layer in chosen:
        size = _module_gb(layer)
        if total + size > pin_gb + 1e-6:
            break
        to_pin.append(layer)
        total += size
    # Every streamed layer is a whole block moved by one hook pair (so row chunking runs inside it); the pinned ones
    # come from the exact-size pinned buffer, the rest from their shards in large reads (FileStager), or from their
    # mmap'd pages when they are not mmap'd safetensors.
    streamer = BlockStreamer(chosen, copy=to_pin)
    for name, child in model.named_children():
        _to_cuda_except(child, ids)
    return len(chosen), streamer


def _to_cuda_except(module, skip_ids: set) -> None:
    import torch

    if id(module) in skip_ids:
        return
    if isinstance(module, torch.nn.ModuleList) and any(id(m) in skip_ids for m in module):
        for m in module:
            _to_cuda_except(m, skip_ids)
        return
    if any(id(m) in skip_ids for m in module.modules()):
        for child in module.children():
            _to_cuda_except(child, skip_ids)
        for p in module.parameters(recurse=False):
            p.data = p.data.to("cuda")
        for b_name, b in module.named_buffers(recurse=False):
            module._buffers[b_name] = b.to("cuda")
        return
    module.to("cuda")


# v1.6 C16-09: row-chunked H3 transformer blocks. Every op in an H3 block except the attention itself is row-wise, so
# the feed-forward and the q/k/v projections (with their norms and rotary embedding) can run over slices of the packed
# sequence and write into preallocated outputs. The peak per block falls from about 14 to about 7 hidden-size rows per
# token, which is what grows with each Ref2VA reference (about 29k tokens per 2048-pixel reference). The results match
# the stock block up to bf16 GEMM tiling differences.
ROW_CHUNK = int(os.environ.get("MM_H3_ROW_CHUNK", "8192") or 0)


def _chunked_ff_forward(ff, rows: int):
    def forward(hidden_states, *args, **kwargs):
        n = hidden_states.shape[1]
        if n <= rows:
            return ff._mm_stock_forward(hidden_states, *args, **kwargs)
        out = None
        for start in range(0, n, rows):
            part = ff._mm_stock_forward(hidden_states[:, start:start + rows], *args, **kwargs)
            if out is None:
                out = part.new_empty((hidden_states.shape[0], n, part.shape[-1]))
            out[:, start:start + rows] = part
            del part
        return out
    return forward


class ChunkedH3AttnProcessor:
    """MiniMaxH3AttnProcessor with the projections, q/k norms and rotary embedding run over row slices."""

    def __init__(self, stock, rows: int, attention_fn=None, rotary_fn=None):
        self.stock = stock
        self.rows = rows
        self.attention_fn = attention_fn
        self.rotary_fn = rotary_fn
        self._attention_backend = getattr(stock, "_attention_backend", None)
        self._parallel_config = getattr(stock, "_parallel_config", None)

    def __call__(self, attn, hidden_states, rotary_emb=None, attention_mask=None):
        n = hidden_states.shape[1]
        if attn.fused_projections or n <= self.rows:
            return self.stock(attn, hidden_states, rotary_emb, attention_mask)
        attention_fn, rotary_fn = self.attention_fn, self.rotary_fn
        if attention_fn is None:
            from diffusers.models.attention_dispatch import dispatch_attention_fn as attention_fn
        if rotary_fn is None:
            from diffusers.models.transformers.transformer_minimax_h3 import _apply_rotary_emb as rotary_fn

        q = k = v = None
        for start in range(0, n, self.rows):
            end = min(n, start + self.rows)
            x = hidden_states[:, start:end]
            rot = None if rotary_emb is None else tuple(t[start:end] for t in rotary_emb)
            parts = []
            for proj, norm in ((attn.to_q, attn.norm_q), (attn.to_k, attn.norm_k), (attn.to_v, None)):
                t = proj(x).unflatten(-1, (-1, attn.head_dim))
                if norm is not None:
                    t = norm(t)
                    if rot is not None:
                        t = rotary_fn(t, *rot)
                parts.append(t)
            if q is None:
                q, k, v = (t.new_empty((t.shape[0], n) + tuple(t.shape[2:])) for t in parts)
            q[:, start:end], k[:, start:end], v[:, start:end] = parts
            del parts, x
        out = attention_fn(q, k, v, attn_mask=attention_mask, dropout_p=0.0, is_causal=False,
                                    backend=self._attention_backend, parallel_config=self._parallel_config)
        del q, k, v
        out = out.flatten(2, 3).type_as(hidden_states)
        result = None
        for start in range(0, n, self.rows):
            part = attn.to_out[1](attn.to_out[0](out[:, start:start + self.rows]))
            if result is None:
                result = part.new_empty((part.shape[0], n, part.shape[-1]))
            result[:, start:start + self.rows] = part
            del part
        return result


def install_row_chunking(transformer, rows: int = ROW_CHUNK, rotary_fn=None) -> int:
    """Row-chunk the feed-forward and attention projections of every H3 block (streamed blocks are moved whole by
    BlockStreamer, so chunks do not re-copy weights; a block under leaf-level group offload is skipped). Returns the
    number of blocks chunked; 0 when disabled (`MM_H3_ROW_CHUNK=0`). `rotary_fn` is the model module's rotary helper
    (MiniMax-H3-Image keeps its own copy of the video one)."""
    if rows <= 0:
        return 0
    blocks = getattr(transformer, "transformer_blocks", None) or []
    done = 0
    for block in blocks:
        if getattr(block, "_mm_mmap_streamed", False) or not hasattr(block, "ff") or not hasattr(block, "attn"):
            continue
        ff = block.ff
        if not hasattr(ff, "_mm_stock_forward"):
            ff._mm_stock_forward = ff.forward
        ff.forward = _chunked_ff_forward(ff, rows)
        proc = block.attn.processor
        if not isinstance(proc, ChunkedH3AttnProcessor):
            block.attn.processor = ChunkedH3AttnProcessor(proc, rows, rotary_fn=rotary_fn)
        done += 1
    return done


class H3Runtime:
    def __init__(self, ckpts: H3Checkpoints):
        if ckpts.partition not in WORKFLOW_FOR_PARTITION:
            raise ValueError(f"unknown partition {ckpts.partition}")
        self.ckpts = ckpts
        self.pipe = None
        self.lora_names: list[str] = []
        self.loaded_text_encoder = False

    def _record_vae(self, name: str, how: str) -> None:
        self.vae_placement[name] = {"resident": "gpu", "streamed": "streamed from pinned RAM"}.get(how, how)

    # --- load -------------------------------------------------------------------------------------------------
    def load(self, workflow: str | None = None) -> float:
        import torch
        from diffusers import ModularPipeline

        t0 = time.time()
        c = self.ckpts
        tr_name = TRANSFORMER_FOR_PARTITION[c.partition]
        self.workflow = workflow or WORKFLOW_FOR_PARTITION[c.partition]
        pipe = ModularPipeline.from_pretrained(c.model_dir, workflow=self.workflow)
        self.lean_encode = install_lean_prompt_embeds()
        self.fast_dequant = install_fast_nvfp4_dequant()
        names = [n for n in pipe.pretrained_component_names if n not in ("text_encoder", tr_name)]
        pipe.load_components(names=names, dtype=torch.bfloat16)
        # v1.6 C16: neither the text encoder nor the transformer is loaded here. render() stages them: text encoder
        # (encode, free), then the transformer from its mmap'd checkpoint. They are never resident together.
        self.vae_placement: dict = {}
        for name in pipe.component_names:
            module = getattr(pipe, name, None)
            if not isinstance(module, torch.nn.Module):
                continue
            if name == "vae":
                place_vae_per_call(module, headroom_gb=VIDEO_VAE_CALL_HEADROOM_GB, record=self._record_vae)
            else:  # transformer partition, audio_vae
                module.to("cuda")
        self.pipe = pipe
        self.loaded_text_encoder = False
        self.transformer_resident = False
        self.lora_specs: list[tuple[str, float]] = []
        self.lora_layers: dict = {}
        self.tr_placement = None
        self.tr_streamed_gb = 0.0
        return time.time() - t0

    def _reload_transformer(self, headroom_gb: float = 0.0, extra_stream_gb: float = 0.0) -> None:
        """Load the NVFP4 transformer from its mmap'd checkpoint, re-attach the LoRAs, then place it.

        v1.6 C16-07 (owner decision 2026-12-07): VRAM first. The transformer goes on the card when it fits with
        `headroom_gb` left for the denoise activations. Otherwise only the tail of its transformer blocks (about the
        excess, plus `extra_stream_gb` after an out-of-memory retry) is layer-streamed from RAM, the same pattern as
        the text encoder, and only within the C16 RAM budget; anything larger fails early with insufficient_memory.
        LoRAs are attached before placement, so streamed blocks carry their adapters with them."""
        from backend.model_manager import GIB, InsufficientMemory, get_model_manager

        c = self.ckpts
        tr_name = TRANSFORMER_FOR_PARTITION[c.partition]
        tr_gb = os.path.getsize(c.transformer_ckpt) / GIB
        free_gb = usable_vram_gb()
        mm = get_model_manager()
        budget = mm.ram_budget_gb()
        excess = min(tr_gb, max(0.0, tr_gb - (free_gb - headroom_gb)) + max(0.0, extra_stream_gb))
        if excess > budget:
            raise InsufficientMemory("h3_transformer", tr_gb + headroom_gb, free_gb, budget)
        model = load_modelopt_component(c.model_dir, tr_name, "MiniMaxH3Transformer3DModel", c.transformer_ckpt)
        self.pipe.update_components(**{tr_name: model})
        self.transformer_resident = True
        specs, self.lora_names = list(getattr(self, "lora_specs", []) or []), []
        self.lora_layers = self.set_loras(specs) if specs else {}
        if specs:
            # Plan with the LoRA weights included: they sit on the card (or stream) with their blocks.
            try:
                placed_gb = _module_gb(model)
            except Exception:  # noqa: BLE001
                placed_gb = tr_gb
            if placed_gb > tr_gb:
                excess = min(placed_gb, excess + (placed_gb - tr_gb))
                if excess > budget:
                    raise InsufficientMemory("h3_transformer", placed_gb + headroom_gb, free_gb, budget)
        reserve = DENOISE_RAM_RESERVE_GB * getattr(self, "_size_scale", 1.0)
        pin_gb = 0.0
        if TRANSFORMER_PINNED and excess > 0:
            pin_gb = max(0.0, min(excess, (mm.ram_remaining_gb() - reserve) / PINNED_RAM_FACTOR))
        self._drop_tr_stream()
        offloaded, self._tr_stream = _place_split(model, excess, pinned=pin_gb)
        self.tr_chunked_blocks = install_row_chunking(model)
        pinned_gb = (self._tr_stream.nbytes / GIB) if self._tr_stream is not None else 0.0
        source = "pinned RAM" if self._tr_stream is not None and self._tr_stream.pinned else "RAM"
        self.tr_streamed_gb = round(excess, 2) if offloaded else 0.0
        self.tr_pinned_gb = round(pinned_gb, 2)
        if not offloaded:
            self.tr_placement = "gpu"
        else:
            parts = []
            if pinned_gb:
                parts.append(f"{pinned_gb:.1f} GB from {source}")
            if excess - pinned_gb > 0.05:
                parts.append(f"{max(0.0, excess - pinned_gb):.1f} GB from mmap")
            self.tr_placement = f"split ({offloaded} blocks streamed, {excess:.1f} GB: {', '.join(parts)})"

    def _drop_tr_stream(self) -> None:
        streamer, self._tr_stream = getattr(self, "_tr_stream", None), None
        if streamer is not None:
            streamer.release()

    @property
    def transformer(self):
        return getattr(self.pipe, TRANSFORMER_FOR_PARTITION[self.ckpts.partition])

    def use_workflow(self, workflow: str) -> None:
        """Switch block graph (t2va <-> fl2va on the FL2VA partition) and keep every loaded component."""
        from diffusers import ModularPipeline

        if workflow == self.workflow:
            return
        new = ModularPipeline.from_pretrained(self.ckpts.model_dir, workflow=workflow)
        new.update_components(**{n: getattr(self.pipe, n) for n in new.component_names
                                 if getattr(self.pipe, n, None) is not None})
        self.pipe, self.workflow = new, workflow

    def _ensure_text_encoder(self, headroom_gb: float = 4.0, stream_all: bool = False) -> None:
        """Each render releases the text encoder (B5-05); a warm worker reloads it (mmap) for the next shot.

        v1.6 C16: VRAM first. The encoder goes on the card when it fits with `headroom_gb` left for activations
        (NVFP4 dequantization and, for Ref2VA, the vision tokens of every reference). Otherwise only the tail of its
        decoder layers is layer-streamed from RAM, and only within the RAM budget."""
        if self.loaded_text_encoder:
            return
        from backend.model_manager import GIB, InsufficientMemory, get_model_manager

        te_gb = os.path.getsize(self.ckpts.text_encoder_ckpt) / GIB
        free_gb = usable_vram_gb()
        budget = get_model_manager().ram_budget_gb()
        te = load_modelopt_component(self.ckpts.model_dir, "text_encoder", "Qwen3VLForConditionalGeneration",
                                     self.ckpts.text_encoder_ckpt)
        # C16-08: under the lean encode the decoder layers past the conditioning layer never run. They are the tail
        # that _place_split streams first, so they stay in their mmap'd pages and cost neither VRAM nor RAM.
        unused_gb = 0.0
        if getattr(self, "lean_encode", False):
            unused_gb = sum(p.numel() * p.element_size() for layer in text_encoder_layers_needed(te)
                            for p in layer.parameters()) / GIB
        needed = te_gb - unused_gb if stream_all else max(0.0, te_gb - unused_gb - (free_gb - headroom_gb))
        if needed > budget:
            raise InsufficientMemory("h3_text_encoder", te_gb - unused_gb, free_gb, budget)
        excess = min(te_gb, needed + unused_gb)
        offloaded, _ = _place_split(te, excess)
        self.te_placement = "gpu" if not offloaded else (
            f"split ({offloaded} layers off the card, {excess:.1f} GB: {unused_gb:.1f} GB unused past the "
            f"conditioning layer, {needed:.1f} GB streamed)" if unused_gb else
            f"split ({offloaded} layers streamed, {excess:.1f} GB)")
        self.pipe.update_components(text_encoder=te)
        self.loaded_text_encoder = True

    # --- LoRAs ------------------------------------------------------------------------------------------------
    def set_loras(self, loras: list[tuple[str, float]]) -> dict:
        """Replace the run-time LoRA stack. Returns {adapter: layers attached}. Raises if one attaches to nothing."""
        import torch

        from backend.engines.lora_inplace import install_inplace_lora

        if self.lora_names:
            self.pipe.delete_adapters(self.lora_names)
            self.lora_names = []
        self.lora_specs = list(loras or [])
        if not loras or not getattr(self, "transformer_resident", True):
            return {}  # attached (and counted) when render() loads the transformer
        ref = self.ckpts.partition == "ref2va"
        layers = {}
        for i, (path, scale) in enumerate(loras):
            name = f"lora{i}_" + re.sub(r"[^a-z0-9]+", "_", Path(path).stem.lower())[:24]
            self.pipe.load_lora_weights(path, adapter_name=name, **({"load_into_transformer_ref": True} if ref else {}))
            count = sum(1 for m in self.transformer.modules()
                        if isinstance(getattr(m, "lora_A", None), torch.nn.ModuleDict) and name in m.lora_A)
            if count == 0:
                raise RuntimeError(f"LoRA {Path(path).name} attached to no layer of the H3 transformer")
            layers[name] = count
            self.lora_names.append(name)
        self.pipe.set_adapters(self.lora_names, adapter_weights=[s for _, s in loras])
        install_inplace_lora()
        return layers

    # --- render -----------------------------------------------------------------------------------------------
    def _sub_pipeline(self, keep):
        blocks = self.pipe.blocks
        for name in list(blocks.sub_blocks):
            if not keep(name):
                blocks.sub_blocks.pop(name)
        sub = blocks.init_pipeline(self.ckpts.model_dir)
        sub.update_components(**{n: getattr(self.pipe, n) for n in sub.component_names
                                 if getattr(self.pipe, n, None) is not None})
        return sub, blocks

    def render(self, prompt: str, *, frames: int, width: int, height: int, steps: int, seed: int = 42,
               first_frame=None, last_frame=None, references: list | None = None) -> RenderOutput:
        """One shot. `references` are diffusers MiniMaxH3*Reference objects (Ref2VA only)."""
        import torch

        if self.pipe is None:
            raise RuntimeError("load() first")
        from backend.model_manager import get_model_manager

        mm = get_model_manager()
        if self.ckpts.partition == "fl2va":
            self.use_workflow("fl2va" if (first_frame is not None or last_frame is not None) else "t2va")
        notes = []
        # v1.6 C16: free the transformer (not parked in RAM), then load the text encoder for its own stage.
        if getattr(self, "transformer_resident", False):
            _release_module(self.transformer)
            self._drop_tr_stream()
            self.transformer_resident = False
            gc.collect()
            torch.cuda.empty_cache()
        from backend.services.job_progress import hook_current_steps, report_stage

        report_stage("encoding prompt", pct=6)
        enc_stage = mm.stage("h3_text_encode", None)
        enc_row = enc_stage.__enter__()
        headroom = text_encode_headroom_gb(self.ckpts.partition, len(references or []), getattr(self, "lean_encode", False))
        self._ensure_text_encoder(headroom)
        enc_row["placement"] = getattr(self, "te_placement", None)
        enc_row["activation_headroom_gb"] = headroom
        t0 = time.time()
        torch.cuda.synchronize()
        torch.cuda.reset_peak_memory_stats()
        peak_res = peak_alloc = 0

        enc_kwargs: dict = {"prompt": prompt}
        size = {"height": height, "width": width, "num_frames": frames}
        if self.workflow == "ref2va":
            enc_kwargs.update(references=references or [], **size)
        elif self.workflow == "fl2va":
            enc_kwargs.update(image=first_frame, last_image=last_frame, height=height, width=width)

        stage1, blocks1 = self._sub_pipeline(lambda n: n in ENCODE_BLOCKS)
        carry = sorted({o.name for b in blocks1.sub_blocks.values() for o in getattr(b, "intermediate_outputs", [])
                        if getattr(o, "name", None)})
        try:
            call = {k: v for k, v in enc_kwargs.items() if v is not None}
            enc, oom = None, None
            try:
                enc = stage1(**call, output=carry)
            except RuntimeError as exc:  # torch.OutOfMemoryError, or "CUDA driver error: out of memory"
                if "out of memory" not in str(exc).lower():
                    raise
                oom = str(exc)[:200]
            if oom is not None:
                # Outside the except block, so the traceback no longer pins the failed activations. One retry with
                # every decoder layer streamed from RAM, which C16 allows only when the encoder fits the budget.
                del stage1
                _release_module(getattr(self.pipe, "text_encoder", None))
                self.loaded_text_encoder = False
                gc.collect()
                torch.cuda.empty_cache()
                self._ensure_text_encoder(headroom, stream_all=True)
                enc_row["first_attempt_oom"] = oom
                enc_row["placement"] = f"retry after OOM: {getattr(self, 'te_placement', None)}"
                stage1, blocks1 = self._sub_pipeline(lambda n: n in ENCODE_BLOCKS)
                enc = stage1(**call, output=carry)
            del stage1
            peak_res, peak_alloc = torch.cuda.max_memory_reserved(), torch.cuda.max_memory_allocated()
            _release_module(getattr(self.pipe, "text_encoder", None))
            self.loaded_text_encoder = False
        finally:
            enc_stage.__exit__(None, None, None)
        den_headroom = denoise_headroom_gb(self.ckpts.partition, width, height, frames, len(references or []))
        self._size_scale = max(0.25, (width * height * frames) / (1344 * 768 * 124))
        report_stage("loading H3 transformer", pct=8)
        with mm.stage("h3_load_transformer", None) as tr_row:
            self._reload_transformer(den_headroom)
            torch.cuda.synchronize()
            tr_row["placement"] = self.tr_placement
            tr_row["activation_headroom_gb"] = den_headroom
        notes.append(f"encode peak reserved {peak_res / 1e9:.2f} GB")
        den_stage = mm.stage("h3_denoise_decode", None, release_after=False)
        den_row = den_stage.__enter__()

        rest_kwargs = {k: enc[k] for k in carry if k in enc}
        for k, v in size.items():
            rest_kwargs.setdefault(k, v)
        try:
            extra, res = 0.0, None
            for attempt in range(DENOISE_OOM_RETRIES + 1):
                rest, _ = self._sub_pipeline(lambda n: n not in ENCODE_BLOCKS)
                hook_current_steps(rest)  # per-step progress bar: the H3 modular loop has no callback_on_step_end
                guard = guard_denoise_steps(self.transformer)
                oom = None
                try:
                    res = rest(**rest_kwargs, num_inference_steps=steps,
                               generator=torch.Generator("cpu").manual_seed(seed),
                               output=["videos", "audio", "sampling_rate"])
                    torch.cuda.synchronize()
                except RuntimeError as exc:  # torch.OutOfMemoryError, or "CUDA driver error: out of memory"
                    if isinstance(exc, RenderNotFinite) or "out of memory" not in str(exc).lower():
                        raise
                    oom = str(exc)[:200]
                finally:
                    guard.remove()
                del rest
                if oom is None:
                    break
                # C16-07: outside the except block, so the failed activations are no longer pinned. Stream more
                # blocks from RAM (inside the budget) and denoise again; past the retries or the budget, fail.
                den_row.setdefault("oom_retries", []).append({"placement": self.tr_placement, "error": oom})
                _release_module(self.transformer)
                self._drop_tr_stream()
                self.transformer_resident = False
                gc.collect()
                torch.cuda.empty_cache()
                if attempt == DENOISE_OOM_RETRIES:
                    raise RuntimeError(f"CUDA out of memory in the H3 denoise after {attempt} retries: {oom}")
                extra += DENOISE_RETRY_STREAM_GB
                self._reload_transformer(den_headroom, extra_stream_gb=extra)
            den_row["placement"] = self.tr_placement
            if "decode" in self.vae_placement:
                den_row["vae_decode"] = self.vae_placement["decode"]
                notes.append(f"VAE decode: {self.vae_placement['decode']}")
            if "pinning" in self.vae_placement:
                den_row["vae_pinning"] = self.vae_placement["pinning"]
                notes.append(f"VAE pinning: {self.vae_placement['pinning']}")
        finally:
            den_stage.__exit__(None, None, None)
        peak_res = max(peak_res, torch.cuda.max_memory_reserved())
        peak_alloc = max(peak_alloc, torch.cuda.max_memory_allocated())
        videos = res["videos"]
        video = videos[0] if isinstance(videos, (list, tuple)) and videos and isinstance(
            videos[0], (list, tuple)) else videos
        audio = res.get("audio")
        if audio is not None:
            check_finite(audio, "the audio decode")
        return RenderOutput(frames=video, audio=audio[0].float().cpu() if audio is not None else None,
                            sample_rate=int(res["sampling_rate"]) if res.get("sampling_rate") else None,
                            seconds=time.time() - t0, peak_reserved_gb=round(peak_res / 1e9, 2),
                            peak_allocated_gb=round(peak_alloc / 1e9, 2), stage_notes=notes)

    @staticmethod
    def save_mp4(out: RenderOutput, path: str, fps: int = 24) -> str:
        from diffusers.utils import encode_video

        Path(path).parent.mkdir(parents=True, exist_ok=True)
        encode_video(out.frames, fps, str(path), audio=out.audio,
                     audio_sample_rate=out.sample_rate if out.audio is not None else None)
        return str(path)

    def unload(self) -> float:
        """Free the card before another partition loads in the same process (B4-02). Dropping the pipeline is not
        enough: sub-pipelines, offload hooks and quantizer state can keep tensors alive, which made the Ref2VA load
        after an FL2VA render run out of memory (Phase 3 GPU QA, 2026-12-02). Every component's weights are
        released explicitly. Returns the GB still allocated by torch afterwards."""
        import torch

        pipe, self.pipe = self.pipe, None
        if pipe is not None:
            if self.lora_names:
                try:
                    pipe.delete_adapters(self.lora_names)
                except Exception:  # noqa: BLE001
                    pass
            for name in list(getattr(pipe, "component_names", [])):
                module = getattr(pipe, name, None)
                if isinstance(module, torch.nn.Module):
                    _release_module(module)
        self._drop_tr_stream()
        self.lora_names = []
        self.loaded_text_encoder = False
        self.transformer_resident = False
        del pipe
        gc.collect()
        torch.cuda.synchronize()
        torch.cuda.empty_cache()
        return round(torch.cuda.memory_allocated() / 1e9, 2)
