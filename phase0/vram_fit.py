#!/usr/bin/env python3
"""
Phase 0 VRAM Fit Tests
Loads each model, runs a short test render, records peak VRAM and performance.

Each test picks an offload plan from the bf16 size of the model's components
(read from the safetensors headers, so nothing is loaded to decide it) and
records the plan in the result. A pass means the measured device peak stayed
under 32 GB * 0.9 with that plan. The plan matters: a model that only fits with
offloading is recorded as such, with its speed.
"""
import argparse
import gc
import json
import os
import platform
import re
import struct
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, Optional

import torch

RESULTS_DIR = Path(__file__).parent / "results"
SAMPLES_DIR = RESULTS_DIR / "samples"

# 10% safety margin for 32 GB GPU
VRAM_LIMIT_GB = 32.0
SAFETY_MARGIN = 0.9
VRAM_THRESHOLD_GB = VRAM_LIMIT_GB * SAFETY_MARGIN

STRATEGIES = ("gpu", "model_cpu_offload", "group_offload_cpu", "group_offload_disk")
PRECISIONS = ("bf16", "fp8", "nvfp4")
# Run-wide settings, filled from the command line in main().
RUN = {"precision": "bf16", "vram_budget": "spec", "te_precision": "bf16"}
# Weight bytes relative to bf16. NVFP4 is 4 bits plus one fp8 scale per 16 values.
WEIGHT_FACTOR = {"bf16": 1.0, "fp8": 0.5, "nvfp4": 0.28}
# Components that get quantized when --precision is fp8 or nvfp4: the diffusion transformers only.
QUANTIZABLE = ("transformer", "transformer_2", "transformer_ref", "transformer_diffusers")
OFFLOAD_DIR = Path(os.environ.get("PHASE0_OFFLOAD_DIR", "~/.cache/aimm-phase0-offload")).expanduser()
PROMPT_IMAGE = "A cinematic forest clearing at sunrise, light rays through the trees, photoreal, 35mm film"
PROMPT_VIDEO = (
    "A slow dolly shot through a misty forest clearing at sunrise, light rays through the trees, "
    "birds taking off from a branch, photoreal, 35mm film"
)

_SECRET_RE = re.compile(
    r"hf_[A-Za-z0-9]{8,}|api_token=[^&\s]+|Bearer\s+\S+|token=hf_\S+",
    re.IGNORECASE,
)
_REPO_RE = re.compile(r"([A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9][A-Za-z0-9_.-]*)")


def redact(text: str) -> str:
    """Remove Hugging Face tokens from text that may be stored or printed."""
    return _SECRET_RE.sub("[redacted]", text)


def _walk_exceptions(exc: BaseException):
    seen = set()
    stack = [exc]
    while stack:
        current = stack.pop()
        if current is None or id(current) in seen:
            continue
        seen.add(id(current))
        yield current
        stack.append(getattr(current, "__cause__", None))
        stack.append(getattr(current, "__context__", None))


def _status_code(exc: BaseException) -> Optional[int]:
    response = getattr(exc, "response", None)
    if response is not None:
        code = getattr(response, "status_code", None)
        if code is None:
            code = getattr(response, "status", None)
        if isinstance(code, int):
            return code
    code = getattr(exc, "status_code", None)
    return code if isinstance(code, int) else None


def exception_is_gated(exc: BaseException) -> bool:
    """True for huggingface_hub GatedRepoError or an HTTP 401/403 in the chain."""
    for current in _walk_exceptions(exc):
        if type(current).__name__ == "GatedRepoError":
            return True
        if _status_code(current) in (401, 403):
            return True
        text = str(current).lower()
        if "gatedrepoerror" in text:
            return True
        if "access to model" in text and "restricted" in text:
            return True
    return False


def repo_id_from_exception(exc: BaseException) -> Optional[str]:
    for current in _walk_exceptions(exc):
        explicit = getattr(current, "repo_id", None)
        if isinstance(explicit, str) and "/" in explicit:
            return explicit
        match = _REPO_RE.search(redact(str(current)))
        if match:
            return match.group(1)
    return None


def gated_no_access_result(
    model_key: str,
    repo_id: Optional[str],
    exc: Optional[BaseException] = None,
) -> Dict[str, Any]:
    """Result for a license gate. Omits vram_fit so it cannot be stored as a measurement."""
    shown = repo_id or "the gated Hugging Face repo"
    kind = type(exc).__name__ if exc is not None else "HTTP 401/403"
    page = f"https://huggingface.co/{repo_id}" if repo_id else "https://huggingface.co"
    return {
        "model_key": model_key,
        "status": "gated_no_access",
        "repo_id": repo_id or "",
        "errors": [
            f"{kind} for {shown}. The owner must accept the license on {page} "
            "with their own Hugging Face account. This is not a model failure "
            "and is not a VRAM measurement."
        ],
        "notes": (
            "Pending Phase 0. Do not set fits_target_vram from this file. "
            "Do not use an alternate mirror, a re-upload, or a shared token. "
            "Hint: run `hf auth login` or `huggingface-cli login`, accept the "
            f"license at {page}, then retry the same test."
        ),
    }


def as_gated_or_none(
    model_key: str,
    exc: BaseException,
    default_repo: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    if not exception_is_gated(exc):
        return None
    repo_id = repo_id_from_exception(exc) or default_repo
    print(f"⚠️  gated_no_access: {repo_id or model_key} (license not accepted; not a VRAM result)")
    return gated_no_access_result(model_key, repo_id, exc)


# ---------------------------------------------------------------------------
# Environment
# ---------------------------------------------------------------------------

def _pkg_version(name: str) -> Optional[str]:
    try:
        import importlib.metadata as md
        return md.version(name)
    except Exception:
        return None


def get_runtime_info() -> Dict[str, Any]:
    """Where the test ran. Results are only comparable within one runtime (and allocator setting)."""
    system = platform.system().lower()
    release = platform.release()
    if system == "linux" and "microsoft" in release.lower():
        os_name = "wsl2"
    elif system == "windows":
        os_name = "windows"
    else:
        os_name = system
    distro = None
    if os_name in ("wsl2", "linux"):
        try:
            for line in Path("/etc/os-release").read_text().splitlines():
                if line.startswith("PRETTY_NAME="):
                    distro = line.split("=", 1)[1].strip('"')
        except OSError:
            pass
    driver = None
    try:
        driver = subprocess.run(
            ["nvidia-smi", "--query-gpu=driver_version", "--format=csv,noheader"],
            capture_output=True, text=True, timeout=20,
        ).stdout.strip() or None
    except Exception:
        pass
    ram_gb = None
    try:
        import psutil
        ram_gb = round(psutil.virtual_memory().total / 1e9, 1)
    except Exception:
        pass
    return {
        "os": os_name,
        "os_release": release,
        "distro": distro,
        "python": platform.python_version(),
        "driver_version": driver,
        "system_ram_gb": ram_gb,
        "diffusers_version": _pkg_version("diffusers"),
        "transformers_version": _pkg_version("transformers"),
        "torchao_version": _pkg_version("torchao"),
        "pytorch_cuda_alloc_conf": os.environ.get("PYTORCH_CUDA_ALLOC_CONF"),
    }


def get_hardware_info() -> Dict[str, Any]:
    """Collect hardware metadata."""
    if not torch.cuda.is_available():
        return {"error": "No CUDA GPU"}

    props = torch.cuda.get_device_properties(0)
    return {
        "gpu": props.name,
        "vram_total_gb": round(props.total_memory / 1e9, 1),
        "cuda_version": torch.version.cuda,
        "compute_capability": f"sm_{props.major}{props.minor}",
        "pytorch_version": torch.__version__,
    }


# ---------------------------------------------------------------------------
# Measurement
# ---------------------------------------------------------------------------

class VramProbe:
    """Peak VRAM for one test.

    The measurement is PyTorch's peak reserved memory: what this process held
    on the card. A sampling thread also watches the card's free memory, but
    only to detect overflow. When the card runs out, the Windows driver can
    move memory into system RAM instead of failing (CUDA sysmem fallback), so
    a run that touched zero free memory is flagged rather than counted as a
    clean pass or a clean fail. The device reading includes other processes,
    which is why it is not used as the peak.
    """

    OVERFLOW_MARGIN = 256 * 1024 * 1024  # bytes of free memory treated as "card full"

    def __init__(self, interval: float = 0.2):
        self.interval = interval
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self.free_at_start = 0
        self.total = 0
        self.min_free = None
        self.max_others = None

    # Growth in memory held by other processes during a run that voids the measurement. On 2026-11-29 an
    # Ollama llama-server loaded 16.4 GB onto the card in the middle of a Ref2VA render.
    SHARED_MARGIN = 2 * 1024 ** 3

    # Consecutive samples the outside-memory reading must stay high before it counts. A single sample can
    # read free memory and the allocator's reserved memory on either side of a large free (on 2026-11-30 moving
    # the 19 GB transformer off the card read as 19 GB held by "others" for one sample; the Windows per-process
    # counters showed no other app).
    SUSTAIN_SAMPLES = 5

    def _run(self):
        high = 0
        while not self._stop.is_set():
            try:
                r1 = torch.cuda.memory_reserved()
                free, total = torch.cuda.mem_get_info()
                r2 = torch.cuda.memory_reserved()
                self.min_free = free if self.min_free is None else min(self.min_free, free)
                # Everything on the card that this process's allocator does not hold (includes this
                # process's own CUDA context, which stays roughly constant). Reserved is read on both sides
                # of the free-memory reading and the larger value used, so a free or grow in between does
                # not show up as memory held by someone else.
                others = total - free - max(r1, r2)
                start = self.total - self.free_at_start
                high = high + 1 if others - start > self.SHARED_MARGIN else 0
                # Record the reading only once it has held, so a one-off race cannot void a run.
                if high == 0 or high >= self.SUSTAIN_SAMPLES:
                    self.max_others = others if self.max_others is None else max(self.max_others, others)
            except Exception:
                pass
            self._stop.wait(self.interval)

    def __enter__(self):
        gc.collect()
        torch.cuda.empty_cache()
        torch.cuda.reset_peak_memory_stats()
        STAGE_PEAKS.update(allocated=0, reserved=0)
        self.free_at_start, self.total = torch.cuda.mem_get_info()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *exc):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2)
        return False

    def report(self) -> Dict[str, Any]:
        # --stage-log resets PyTorch's peak counters at each stage, so fold in the peaks it recorded.
        allocated = max(torch.cuda.max_memory_allocated(), STAGE_PEAKS["allocated"]) / 1e9
        reserved = max(torch.cuda.max_memory_reserved(), STAGE_PEAKS["reserved"]) / 1e9
        min_free = self.min_free if self.min_free is not None else self.free_at_start
        others_start = self.total - self.free_at_start
        others_max = self.max_others if self.max_others is not None else others_start
        return {
            "max_used_by_others_gb": round(others_max / 1e9, 2),
            "card_shared_during_run": bool(others_max - others_start > self.SHARED_MARGIN),
            "peak_vram_gb": round(reserved, 2),
            "peak_allocated_gb": round(allocated, 2),
            "peak_reserved_gb": round(reserved, 2),
            "free_at_start_gb": round(self.free_at_start / 1e9, 2),
            "used_by_others_at_start_gb": round((self.total - self.free_at_start) / 1e9, 2),
            "min_free_gb": round(min_free / 1e9, 2),
            "card_overflowed": bool(min_free <= self.OVERFLOW_MARGIN),
        }


STAGE_PEAKS = {"allocated": 0, "reserved": 0}


class _StageLog:
    """Per-stage VRAM log for a modular pipeline (--stage-log). Diagnostic only.

    For each pipeline block it prints the time taken, PyTorch's peak allocated and reserved memory
    during the block, the lowest free memory on the card, and the most memory held outside this
    process's PyTorch allocator (other processes plus this process's own CUDA context, cuBLAS/cuDNN
    workspaces and any library that allocates with cudaMalloc directly).
    """

    def __init__(self, interval: float = 0.05):
        self.interval = interval
        self.min_free = None
        self.max_outside = None
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self):
        while not self._stop.is_set():
            try:
                free, total = torch.cuda.mem_get_info()
                outside = total - free - torch.cuda.memory_reserved()
                self.min_free = free if self.min_free is None else min(self.min_free, free)
                self.max_outside = outside if self.max_outside is None else max(self.max_outside, outside)
            except Exception:
                pass
            self._stop.wait(self.interval)

    def wrap(self, name: str, block) -> None:
        log, cls = self, type(block)

        def __call__(blk, *a, **kw):
            STAGE_PEAKS["allocated"] = max(STAGE_PEAKS["allocated"], torch.cuda.max_memory_allocated())
            STAGE_PEAKS["reserved"] = max(STAGE_PEAKS["reserved"], torch.cuda.max_memory_reserved())
            torch.cuda.synchronize()
            torch.cuda.reset_peak_memory_stats()
            log.min_free = log.max_outside = None
            t0 = time.time()
            try:
                return cls.__call__(blk, *a, **kw)
            finally:
                torch.cuda.synchronize()
                time.sleep(2 * log.interval)
                free, _ = torch.cuda.mem_get_info()
                pa, pr = torch.cuda.max_memory_allocated(), torch.cuda.max_memory_reserved()
                STAGE_PEAKS["allocated"] = max(STAGE_PEAKS["allocated"], pa)
                STAGE_PEAKS["reserved"] = max(STAGE_PEAKS["reserved"], pr)
                g = lambda b: f"{(b or 0) / 1e9:.2f}"  # noqa: E731
                print(f"[stage] {name}: {time.time() - t0:.1f} s | peak alloc {g(pa)} GB, peak reserved {g(pr)} GB"
                      f" | end alloc {g(torch.cuda.memory_allocated())}, end reserved {g(torch.cuda.memory_reserved())}"
                      f" | min card free {g(log.min_free)} GB, max outside allocator {g(log.max_outside)} GB"
                      f" | card free now {g(free)} GB", flush=True)

        block.__class__ = type(cls.__name__, (cls,), {"__call__": __call__})


def wait_for_clear_card(max_others_gb: float = 3.5, timeout_s: int = 1800, poll_s: int = 30) -> Optional[str]:
    """Wait until other processes hold at most `max_others_gb` of the card; return an error if they never do.

    The desktop, a browser and similar apps normally hold 1.7 to 2 GB. Anything above the limit (for
    example a local LLM server with a model loaded) would shrink the card under test.
    """
    if not torch.cuda.is_available():
        return None
    gc.collect()
    torch.cuda.empty_cache()
    deadline = time.time() + timeout_s
    while True:
        free, total = torch.cuda.mem_get_info()
        others = (total - free - torch.cuda.memory_reserved()) / 1e9
        if others <= max_others_gb:
            return None
        if time.time() >= deadline:
            return (f"Card busy: other processes held {others:.1f} GB (limit {max_others_gb} GB) for "
                    f"{timeout_s // 60} min before the test. Close GPU apps such as a local LLM server and re-run.")
        print(f"⏳ other processes hold {others:.1f} GB of VRAM (limit {max_others_gb} GB); waiting", flush=True)
        time.sleep(poll_s)


def vram_threshold(free_at_start_gb: float) -> float:
    """Pass line: the spec's 32 GB * 0.9, or 90% of what was free when the test started."""
    if RUN["vram_budget"] == "available":
        return round(min(VRAM_THRESHOLD_GB, free_at_start_gb * SAFETY_MARGIN), 2)
    return VRAM_THRESHOLD_GB


def measure_vram(fn, *args, **kwargs):
    """Run function and measure peak VRAM (kept for callers outside this file)."""
    with VramProbe() as probe:
        result = fn(*args, **kwargs)
    return result, probe.report()["peak_vram_gb"]


# ---------------------------------------------------------------------------
# Quantization
# ---------------------------------------------------------------------------

def _torchao_config():
    from diffusers import TorchAoConfig
    if RUN["precision"] == "fp8":
        from torchao.quantization import Float8WeightOnlyConfig
        return TorchAoConfig(Float8WeightOnlyConfig())
    if RUN["precision"] == "nvfp4":
        from torchao.prototype.mx_formats import NVFP4WeightOnlyConfig
        return TorchAoConfig(NVFP4WeightOnlyConfig())
    return None


def _text_encoder_config():
    """transformers-side torchao config for the text encoder (--te-precision)."""
    import transformers
    if RUN["te_precision"] == "fp8":
        from torchao.quantization import Float8WeightOnlyConfig
        return transformers.TorchAoConfig(quant_type=Float8WeightOnlyConfig())
    if RUN["te_precision"] == "nvfp4":
        from torchao.prototype.mx_formats import NVFP4WeightOnlyConfig
        return transformers.TorchAoConfig(quant_type=NVFP4WeightOnlyConfig())
    return None


def quant_kwargs_pipeline(components: Iterable[str]) -> Dict[str, Any]:
    """from_pretrained kwargs that quantize the transformers (and, with --te-precision, the text encoder)."""
    mapping = {}
    if RUN["precision"] != "bf16":
        mapping.update({c: _torchao_config() for c in components if c in QUANTIZABLE})
    if RUN["te_precision"] != "bf16":
        mapping["text_encoder"] = _text_encoder_config()
    if not mapping:
        return {}
    from diffusers import PipelineQuantizationConfig
    return {"quantization_config": PipelineQuantizationConfig(quant_mapping=mapping)}


def quant_kwargs_modular(components: Iterable[str]) -> Dict[str, Any]:
    """load_components kwargs that quantize the transformers of a modular pipeline."""
    if RUN["precision"] == "bf16":
        return {}
    return {"quantization_config": {c: _torchao_config() for c in components if c in QUANTIZABLE}}


def free_gpu():
    gc.collect()
    if torch.cuda.is_available():
        torch.cuda.empty_cache()
        # Keep the peak so far before resetting. Until 2026-11-30 the reset after the H3 text-encoder stage
        # erased that stage's peak (31.65 GB on Ref2VA), so results showed only the later denoise peak.
        STAGE_PEAKS["allocated"] = max(STAGE_PEAKS["allocated"], torch.cuda.max_memory_allocated())
        STAGE_PEAKS["reserved"] = max(STAGE_PEAKS["reserved"], torch.cuda.max_memory_reserved())
        torch.cuda.reset_peak_memory_stats()


# ---------------------------------------------------------------------------
# Sizing and offload plans
# ---------------------------------------------------------------------------

_DTYPE_BYTES = {"F64": 8, "F32": 4, "F16": 2, "BF16": 2, "I64": 8, "I32": 4, "I16": 2, "I8": 1,
                "U8": 1, "BOOL": 1, "F8_E4M3": 1, "F8_E5M2": 1}


def _safetensors_params(path: Path) -> int:
    with open(path, "rb") as fh:
        (header_len,) = struct.unpack("<Q", fh.read(8))
        header = json.loads(fh.read(header_len))
    count = 0
    for name, meta in header.items():
        if name == "__metadata__":
            continue
        numel = 1
        for dim in meta.get("shape", []):
            numel *= dim
        count += numel
    return count


def component_bf16_gb(model_dir: Path, components: Iterable[str]) -> Dict[str, float]:
    """bf16 size of each component, from tensor shapes in the safetensors headers."""
    sizes = {}
    for comp in components:
        folder = model_dir / comp
        files = []
        if folder.is_dir():
            # Some repos ship the same weights twice (single file plus shards, or two shardings).
            # The index file names the set the loader actually reads.
            indexes = sorted(folder.glob("*.safetensors.index.json"))
            if indexes:
                weight_map = json.loads(indexes[0].read_text()).get("weight_map", {})
                files = sorted({folder / name for name in weight_map.values()})
            else:
                files = sorted(folder.glob("*.safetensors"))
        sizes[comp] = round(sum(_safetensors_params(f) for f in files) * 2 / 1e9, 2)
    return sizes


def planned_sizes(sizes: Dict[str, float]) -> Dict[str, float]:
    """Expected weight size of each component at the run's precision (estimate, for planning only)."""
    factor = WEIGHT_FACTOR[RUN["precision"]]
    return {c: round(gb * factor, 2) if c in QUANTIZABLE else gb for c, gb in sizes.items()}


def choose_strategy(sizes: Dict[str, float], ram_gb: float, activation_gb: float,
                    swap_gb: float = 0.0) -> str:
    """Smallest offload that should fit. Thresholds are planning rules, not measurements.

    Layer-by-layer offload from system memory may lean on swap for up to half its size;
    disk-streamed offload is the last resort because it writes a full scratch copy first.
    """
    total = sum(sizes.values())
    largest = max(sizes.values()) if sizes else 0.0
    if total + activation_gb < VRAM_THRESHOLD_GB * 0.9:
        return "gpu"
    if largest + activation_gb < VRAM_THRESHOLD_GB * 0.9 and total < ram_gb * 0.8:
        return "model_cpu_offload"
    if total < ram_gb * 0.7 + swap_gb * 0.5:
        return "group_offload_cpu"
    return "group_offload_disk"


def _system_ram_gb() -> float:
    try:
        import psutil
        return psutil.virtual_memory().total / 1e9
    except Exception:
        return 32.0


def _swap_gb() -> float:
    try:
        import psutil
        return psutil.swap_memory().total / 1e9
    except Exception:
        return 0.0


def place_pipeline(pipe, strategy: str, model_key: str):
    """Apply a placement to a standard DiffusionPipeline."""
    if strategy == "gpu":
        return pipe.to("cuda")
    if strategy == "model_cpu_offload":
        pipe.enable_model_cpu_offload()
        return pipe
    kwargs = dict(onload_device=torch.device("cuda"), offload_device=torch.device("cpu"),
                  offload_type="leaf_level", use_stream=True, low_cpu_mem_usage=True)
    if strategy == "group_offload_disk":
        path = OFFLOAD_DIR / model_key
        path.mkdir(parents=True, exist_ok=True)
        kwargs["offload_to_disk_path"] = str(path)
    pipe.enable_group_offload(**kwargs)
    return pipe


def place_modules(modules: Dict[str, Any], strategy: str, model_key: str):
    """Apply a placement to the torch modules of a ModularPipeline."""
    from diffusers.hooks import apply_group_offloading

    for name, module in modules.items():
        if module is None or not isinstance(module, torch.nn.Module):
            continue
        if strategy == "gpu":
            module.to("cuda")
            continue
        kwargs = dict(onload_device=torch.device("cuda"), offload_device=torch.device("cpu"),
                      offload_type="leaf_level", use_stream=True, low_cpu_mem_usage=True)
        if strategy == "group_offload_disk":
            path = OFFLOAD_DIR / model_key / name
            path.mkdir(parents=True, exist_ok=True)
            kwargs["offload_to_disk_path"] = str(path)
        apply_group_offloading(module, **kwargs)


# ---------------------------------------------------------------------------
# Samples
# ---------------------------------------------------------------------------

def save_image(output, path: Path) -> Optional[str]:
    images = getattr(output, "images", None)
    if images is None and isinstance(output, (list, tuple)):
        images = output
    if images:
        images[0].save(path)
        return str(path)
    return None


def save_video(frames, path: Path, fps: int) -> Optional[str]:
    from diffusers.utils import export_to_video
    if frames is None:
        return None
    if hasattr(frames, "frames"):
        frames = frames.frames
    if isinstance(frames, (list, tuple)) and frames and isinstance(frames[0], (list, tuple)):
        frames = frames[0]
    if hasattr(frames, "ndim") and frames.ndim == 5:
        frames = frames[0]
    if hasattr(frames, "cpu"):
        frames = frames.float().cpu().numpy()
    if hasattr(frames, "ndim") and frames.ndim == 4 and frames.shape[1] in (1, 3) and frames.shape[-1] not in (1, 3):
        frames = frames.transpose(0, 2, 3, 1)
    export_to_video(list(frames), str(path), fps=fps)
    return str(path)


def keyframe_image(width: int, height: int):
    """A keyframe for image-conditioned tests: the Z-Image sample if present, else a gradient."""
    from PIL import Image
    sample = SAMPLES_DIR / "z_image_turbo_sample.png"
    if sample.exists():
        return Image.open(sample).convert("RGB").resize((width, height))
    img = Image.new("RGB", (width, height))
    px = img.load()
    for y in range(height):
        for x in range(width):
            px[x, y] = (int(255 * x / width), int(160 * y / height), 90)
    return img


# ---------------------------------------------------------------------------
# Generic runner
# ---------------------------------------------------------------------------

EXTRA_ROOTS: list = []  # filled from --extra-root; searched after --model-root


def find_model_dir(model_root: Path, names: Iterable[str]) -> Optional[Path]:
    names = list(names)
    for root in [model_root, *EXTRA_ROOTS]:
        for name in names:
            candidate = root / name
            if candidate.exists():
                return candidate
    return None


def run_case(
    model_key: str,
    model_root: Path,
    folder_names: Iterable[str],
    components: Iterable[str],
    load: Callable[[Path], Any],
    render: Callable[[Any], Any],
    save: Callable[[Any, Path], Optional[str]],
    sample_name: str,
    steps: int,
    output_resolution: str,
    default_repo: str,
    activation_gb: float,
    strategy: Optional[str] = None,
    modular_modules: Optional[Callable[[Any], Dict[str, Any]]] = None,
    notes: str = "",
    placement: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """Run one model test.

    `placement` (modular pipelines only) sets a strategy per component, for example the
    transformer resident on the GPU and the text encoder streamed from disk once. Components
    it doesn't name use its "default" entry, or the size-based plan.
    """
    print("\n" + "=" * 60)
    print(f"Testing {model_key}")
    print("=" * 60)
    folder_names = list(folder_names)
    model_dir = find_model_dir(model_root, folder_names)
    base = {"model_key": model_key, "runtime": get_runtime_info(), "notes": notes}
    if model_dir is None:
        print(f"⚠️  Weights not found under {model_root} ({', '.join(folder_names)})")
        return {**base, "status": "missing_weights", "vram_fit": False,
                "errors": [f"Weights not found at {model_root}/{folder_names[0]}"]}

    sizes = component_bf16_gb(model_dir, components)
    planned = planned_sizes(sizes)
    chosen = strategy or choose_strategy(planned, _system_ram_gb(), activation_gb, _swap_gb())
    if placement:
        chosen = "per_component"
    precision = RUN["precision"]
    print(f"Weights: {model_dir}")
    print(f"Component bf16 GB: {sizes}; planned at {precision}: {planned} -> strategy {chosen}")
    base.update({"model_path": str(model_dir), "component_bf16_gb": sizes, "offload_strategy": chosen,
                 "precision": "bfloat16" if precision == "bf16" else precision,
                 "quantized_components": [c for c in sizes if c in QUANTIZABLE] if precision != "bf16" else [],
                 "vram_budget": RUN["vram_budget"],
                 "text_encoder_precision": RUN["te_precision"],
                 "modelopt_transformer": RUN.get("modelopt_transformer"),
                 "lora": [f"{Path(p).name} x{s:g}" for p, s in RUN["lora"]] if RUN.get("lora") else None,
                 "modelopt_text_encoder": RUN.get("modelopt_text_encoder"),
                 "component_placement": placement or None,
                 "output_resolution": output_resolution, "num_inference_steps": steps})

    busy = wait_for_clear_card()
    if busy:
        return {**base, "test_date": datetime.now(timezone.utc).isoformat(), "status": "error",
                "vram_fit": False, "errors": [busy]}

    pipe = None
    stage = "load"
    try:
        with VramProbe() as probe:
            t0 = time.time()
            pipe = load(model_dir)
            if modular_modules is not None and placement:
                for name, module in modular_modules(pipe).items():
                    place_modules({name: module}, placement.get(name, placement.get("default", "gpu")), model_key)
            elif modular_modules is not None:
                place_modules(modular_modules(pipe), chosen, model_key)
            else:
                pipe = place_pipeline(pipe, chosen, model_key)
            load_time = time.time() - t0
            print(f"Loaded and placed in {load_time:.1f} s")
            stage = "render"
            t1 = time.time()
            output = render(pipe)
            torch.cuda.synchronize()
            render_time = time.time() - t1
        peaks = probe.report()
        stem, suffix = sample_name.rsplit(".", 1)
        tag = "" if precision == "bf16" else f"__{precision}"
        try:
            sample_path = save(output, SAMPLES_DIR / f"{stem}{tag}.{suffix}")
        except Exception as exc:  # noqa: BLE001
            # A failed sample write must not discard the VRAM and timing measurement.
            print(f"⚠️  sample not saved: {type(exc).__name__}: {str(exc)[:200]}", flush=True)
            sample_path = None
        threshold = vram_threshold(peaks["free_at_start_gb"])
        vram_fit = peaks["peak_vram_gb"] < threshold
        errors = []
        if peaks.get("card_shared_during_run"):
            # Another process took card memory mid-run: timing and fit were measured on a smaller card.
            status, vram_fit = "error", False
            errors.append(
                f"Card shared during run: memory held outside this test rose from "
                f"{peaks['used_by_others_at_start_gb']} GB to {peaks['max_used_by_others_gb']} GB "
                "(for example a local LLM server loading a model). Not a measurement; re-run with the card clear.")
        elif peaks["card_overflowed"]:
            # Free memory reached zero: the driver may have spilled into system RAM, so neither the
            # fit nor the speed is clean. Not a measurement; re-run with the card clear.
            status, vram_fit = "error", False
            errors.append(
                f"Card overflowed: free VRAM reached {peaks['min_free_gb']} GB while "
                f"{peaks['used_by_others_at_start_gb']} GB was held by other processes at start. "
                "Timing and fit are not valid. Set NVIDIA 'CUDA - Sysmem Fallback Policy' to "
                "'Prefer No Sysmem Fallback' and re-run with GPU-heavy apps closed.")
        else:
            status = "pass" if vram_fit else "fail_vram"
        print(f"Peak VRAM {peaks['peak_vram_gb']} GB (threshold {threshold}), render {render_time:.1f} s, "
              f"overflowed={peaks['card_overflowed']} -> {status}")
        return {
            **base,
            "test_date": datetime.now(timezone.utc).isoformat(),
            "hardware": get_hardware_info(),
            "status": status,
            "vram_fit": vram_fit,
            "vram_threshold_gb": threshold,
            **peaks,
            "load_time_sec": round(load_time, 1),
            "inference_time_sec": round(render_time, 1),
            "it_per_sec": round(steps / render_time, 3) if render_time > 0 else 0,
            "sample_path": sample_path,
            "errors": errors,
        }
    except torch.cuda.OutOfMemoryError as exc:
        peaks = probe.report() if "probe" in locals() else {}
        print(f"❌ CUDA out of memory during {stage} with {chosen}")
        return {**base, "test_date": datetime.now(timezone.utc).isoformat(), "hardware": get_hardware_info(),
                "status": "fail_vram", "vram_fit": False, **peaks,
                "errors": [redact(f"OutOfMemoryError during {stage} with {chosen}: {str(exc).splitlines()[0]}")]}
    except Exception as exc:  # noqa: BLE001
        gated = as_gated_or_none(model_key, exc, default_repo)
        if gated:
            return {**base, **gated}
        if "out of memory" in str(exc).lower():
            # The CUDA driver can report OOM as a plain RuntimeError; it is still a VRAM result.
            peaks = probe.report() if "probe" in locals() else {}
            print(f"❌ CUDA out of memory (driver) during {stage} with {chosen}")
            return {**base, "test_date": datetime.now(timezone.utc).isoformat(), "hardware": get_hardware_info(),
                    "status": "fail_vram", "vram_fit": False, **peaks,
                    "errors": [redact(f"{type(exc).__name__} (out of memory) during {stage} with {chosen}: "
                                      f"{str(exc).splitlines()[0]}")]}
        print(f"❌ FAILED during {stage}: {redact(str(exc))[:400]}")
        # Keep whatever peak was reached: a failure late in a render (for example in the decode) still
        # tells us whether denoising fit.
        peaks = probe.report() if "probe" in locals() else {}
        return {**base, "test_date": datetime.now(timezone.utc).isoformat(), "status": "error",
                "vram_fit": False, **{f"partial_{k}": v for k, v in peaks.items()},
                "errors": [redact(f"{type(exc).__name__} during {stage}: {exc}")[:2000]]}
    finally:
        del pipe
        free_gpu()
        # Disk-offload scratch copies are as large as the model; remove them as soon as the run ends.
        import shutil
        shutil.rmtree(OFFLOAD_DIR / model_key, ignore_errors=True)


def _gen(seed: int = 42):
    return torch.Generator("cpu").manual_seed(seed)


# ---------------------------------------------------------------------------
# Image models
# ---------------------------------------------------------------------------

def test_image_model_zimage(model_root: Path, strategy: Optional[str] = None) -> Dict[str, Any]:
    from diffusers import ZImagePipeline
    steps = 8
    return run_case(
        "z_image_turbo", model_root, ["Z-Image-Turbo"], ["transformer", "text_encoder", "vae"],
        load=lambda d: ZImagePipeline.from_pretrained(str(d), torch_dtype=torch.bfloat16,
                                                    **quant_kwargs_pipeline(["transformer"])),
        render=lambda p: p(prompt=PROMPT_IMAGE, height=1024, width=1024, num_inference_steps=steps,
                           guidance_scale=0.0, generator=_gen()),
        save=save_image, sample_name="z_image_turbo_sample.png", steps=steps,
        output_resolution="1024x1024", default_repo="Tongyi-MAI/Z-Image-Turbo", activation_gb=4,
        strategy=strategy, notes="Vendor Diffusers example settings: 8 steps, guidance 0.",
    )


def test_image_model_krea2(model_root: Path, strategy: Optional[str] = None) -> Dict[str, Any]:
    try:
        from diffusers import Krea2Pipeline
    except ImportError:
        return {"model_key": "krea_2_turbo", "status": "pipeline_unavailable", "vram_fit": False,
                "runtime": get_runtime_info(), "errors": ["Krea2Pipeline requires diffusers>=0.43"]}
    steps = 8
    return run_case(
        "krea_2_turbo", model_root, ["Krea-2-Turbo"], ["transformer", "text_encoder", "vae"],
        load=lambda d: Krea2Pipeline.from_pretrained(str(d), torch_dtype=torch.bfloat16,
                                                   **quant_kwargs_pipeline(["transformer"])),
        render=lambda p: p(prompt=PROMPT_IMAGE, height=1024, width=1024, num_inference_steps=steps,
                           guidance_scale=0.0, generator=_gen()),
        save=save_image, sample_name="krea_2_turbo_sample.png", steps=steps,
        output_resolution="1024x1024", default_repo="krea/Krea-2-Turbo", activation_gb=4,
        strategy=strategy, notes="Distilled (Turbo) settings from the Diffusers example: 8 steps, guidance 0.",
    )


def _modular_from_dir(model_dir: Path, workflow: Optional[str] = None, names=None, drop_blocks=(),
                      **load_kwargs):
    from diffusers import ModularPipeline
    pipe = ModularPipeline.from_pretrained(str(model_dir), **({"workflow": workflow} if workflow else {}))
    if drop_blocks:
        # Remove whole steps (for example FLUX 3's prompt upsampler) and rebuild the pipeline without them.
        blocks = pipe.blocks
        for name in drop_blocks:
            blocks.sub_blocks.pop(name)
        pipe = blocks.init_pipeline(str(model_dir))
    if names:
        pipe.load_components(names=names, dtype=torch.bfloat16, **load_kwargs)
    else:
        # from_pretrained(workflow=...) already narrowed the blocks to that workflow, so load what it uses.
        pipe.load_components(dtype=torch.bfloat16, **load_kwargs)
    return pipe


def _torch_modules(pipe) -> Dict[str, Any]:
    return {n: getattr(pipe, n, None) for n in pipe.component_names
            if isinstance(getattr(pipe, n, None), torch.nn.Module)}


def test_image_model_flux3(model_root: Path, strategy: Optional[str] = None) -> Dict[str, Any]:
    steps = 16
    return run_case(
        "flux_3_image_klein", model_root, ["flux-3-image-klein"], ["transformer", "text_encoder", "vae"],
        # The 9B prompt upsampler is skipped on 32 GB (addendum R14); the prompt is a full scene caption.
        load=lambda d: _modular_from_dir(d, names=["transformer", "text_encoder", "tokenizer", "vae"],
                                         drop_blocks=["prompt_upsampler"],
                                         **quant_kwargs_modular(["transformer"])),
        render=lambda p: p(prompt=PROMPT_IMAGE, height=1024, width=1024, num_inference_steps=steps,
                           generator=_gen(), output="images"),
        save=save_image, sample_name="flux_3_image_klein_sample.png", steps=steps,
        output_resolution="1024x1024", default_repo="black-forest-labs/flux-3-image-klein", activation_gb=4,
        strategy=strategy, modular_modules=_torch_modules,
        notes="Distilled checkpoint, 16 steps, no CFG. Prompt upsampler skipped per addendum R14.",
    )


def test_image_model_h3image(model_root: Path, strategy: Optional[str] = None) -> Dict[str, Any]:
    h3_dir = find_model_dir(model_root, ["MiniMax-H3", "MiniMax-H3-Direct"])

    def load(d):
        if h3_dir is None:
            raise FileNotFoundError("MiniMax-H3 text_encoder not found; H3-Image shares it")
        # Text encoder is shared with MiniMax-H3 and loaded from that folder (addendum A18).
        return _modular_from_dir(d, names=["transformer", "vae", "text_encoder", "tokenizer", "processor",
                                           "scheduler"],
                                 pretrained_model_name_or_path={"text_encoder": str(h3_dir),
                                                                "default": str(d)},
                                 **quant_kwargs_modular(["transformer"]))

    return run_case(
        "minimax_h3_image", model_root, ["MiniMax-H3-Image"], ["transformer_diffusers", "vae_diffusers"],
        load=load,
        render=lambda p: p(prompt=PROMPT_IMAGE, height=1088, width=1920, generator=_gen(), output="images"),
        save=save_image, sample_name="minimax_h3_image_sample.png", steps=6,
        output_resolution="1920x1088", default_repo="MiniMaxAI/MiniMax-H3-Image", activation_gb=6,
        strategy=strategy, modular_modules=_torch_modules,
        placement=None if strategy else _h3_placement(),
        notes="Six fixed distilled steps. 1920x1088 instead of the vendor 5472x3072 (addendum IMG-12). "
              "Text encoder (67 GB bf16, shared with H3) streams from disk once per prompt.",
    )


def _h3_placement() -> Dict[str, str]:
    """Per-component plan for the H3 family on 32 GB.

    NVFP4: the transformer (about 19 GB) stays on the GPU. fp8 (about 33 GB): its layers stream
    from system RAM. bf16 (about 66 GB): its layers stream from disk. The 67 GB text encoder is
    used once per prompt, so it always streams from disk. The VAE stays on the GPU.
    """
    transformer = {"nvfp4": "gpu", "fp8": "group_offload_cpu", "bf16": "group_offload_disk"}[RUN["precision"]]
    # The VAEs are only needed for the final decode; keeping them on the card through denoising
    # (5.2 GB video + 0.3 GB audio) pushed 5 s H3 clips out of memory on 2026-11-29, so they stream
    # from RAM layer by layer when decoding.
    # A converted (NVFP4) text encoder is about 22 GB, small enough to stream from RAM; the 67 GB bf16
    # one has to stream from disk.
    text_encoder = "group_offload_cpu" if RUN.get("modelopt_text_encoder") else "group_offload_disk"
    # The audio VAE (0.3 GB) stays on the card: its convolutions use weight normalization, whose
    # computed weight layer-by-layer streaming does not move to the GPU (2026-11-29 decode.audio error).
    return {"transformer": transformer, "transformer_ref": transformer,
            "text_encoder": text_encoder, "vae": "group_offload_cpu",
            "audio_vae": "gpu", "default": "gpu"}


# ---------------------------------------------------------------------------
# Video models
# ---------------------------------------------------------------------------

def load_modelopt_component(model_dir: Path, subfolder: str, cls_name: str, ckpt: str):
    """Restore a component converted by modelopt_convert.py (NVFP4 weights-only) without loading bf16 weights."""
    import diffusers
    import modelopt.torch.opt as mto
    import transformers
    from accelerate import init_empty_weights
    if hasattr(diffusers, cls_name):
        cls = getattr(diffusers, cls_name)
        with init_empty_weights():
            model = cls.from_config(cls.load_config(str(model_dir), subfolder=subfolder))
    else:  # transformers component, for example a text encoder
        cls = getattr(transformers, cls_name)
        config = transformers.AutoConfig.from_pretrained(str(model_dir), subfolder=subfolder)
        with init_empty_weights():
            model = cls._from_config(config, torch_dtype=torch.bfloat16)
    # mmap: tensors are paged in from the file as load_state_dict assigns them instead of reading the
    # whole checkpoint into RAM first (the LTX IC-LoRA load hit ENOMEM in a 50 GB WSL on 2026-11-29).
    state = torch.load(ckpt, map_location="cpu", weights_only=False, mmap=True)
    model = mto.restore_from_modelopt_state(model, state["modelopt_state"])
    model.load_state_dict(state["model_state_dict"], assign=True, strict=False)
    return model


def _modelopt_variant() -> str:
    """Variant suffix of a converted transformer folder, e.g. "turbo4" from transformer-modelopt-nvfp4-turbo4.

    Keeps results and samples of different base variants (MiniMax turbo vs LightX2V turbo) from overwriting
    each other. Empty for the plain conversion.
    """
    ckpt = RUN.get("modelopt_transformer")
    if not ckpt:
        return ""
    folder = Path(ckpt).parent.name
    return folder.split("modelopt-nvfp4", 1)[-1].strip("-_") if "modelopt-nvfp4" in folder else ""


def _install_inplace_lora() -> None:
    """Add each LoRA's output to the base layer's output in place (--lora-inplace).

    PEFT 0.22 computes `result + lora_B(lora_A(x)) * scaling`, which makes three full-size temporaries per layer.
    On H3's feed-forward layers one such tensor is about 3 GB at 1024x576x124, so even a 3 MB LoRA added about
    1.9 GB of peak VRAM on 2026-12-01 and Ref2VA with LoRAs overflowed. Here the low-rank product is accumulated
    straight into the output with addmm_ (out += scale * h @ B^T): only the small rank-r tensor h is new. Variant
    adapters (DoRA and others), merged layers and mixed-batch calls fall back to PEFT's own forward.
    """
    from peft.tuners.lora import layer as lora_layer
    cls = lora_layer.Linear
    if getattr(cls, "_aimm_inplace", False):
        return
    original = cls.forward
    variant_keys = getattr(lora_layer, "VARIANT_KWARG_KEYS", ())

    def forward(self, x, *args, **kwargs):
        if (self.disable_adapters or self.merged or kwargs.get("adapter_names") is not None
                or any(a in self.lora_variant for a in self.active_adapters)):
            return original(self, x, *args, **kwargs)
        self._check_forward_args(x, *args, **kwargs)
        for k in variant_keys:
            kwargs.pop(k, None)
        result = self.base_layer(x, *args, **kwargs)
        if not result.is_contiguous():
            result = result.contiguous()
        out2d = result.view(-1, result.shape[-1])
        for name in self.active_adapters:
            if name not in self.lora_A:
                continue
            a, b = self.lora_A[name], self.lora_B[name]
            h = a(self.lora_dropout[name](self._cast_input_dtype(x, a.weight.dtype)))
            scale = self.scaling[name]
            out2d.addmm_(h.reshape(-1, h.shape[-1]).to(result.dtype), b.weight.to(result.dtype).t(), alpha=scale)
            if getattr(b, "bias", None) is not None:
                out2d.add_(b.bias.to(result.dtype), alpha=scale)
        return result

    cls.forward = forward
    cls._aimm_inplace = True


def _lora_tag() -> str:
    """Short file-name tag for the run-time LoRAs. One LoRA keeps the old form (its stem, 40 characters)."""
    specs = RUN.get("lora") or []
    if len(specs) == 1 and specs[0][1] == 1.0:
        return Path(specs[0][0]).stem[:40]
    return "+".join(Path(p).stem[:16] + ("" if s == 1.0 else f"x{s:g}") for p, s in specs)


def _parse_lora(spec: str):
    """`path` or `path:scale` (scale defaults to 1.0)."""
    head, _, tail = spec.rpartition(":")
    try:
        return (head, float(tail)) if head else (spec, 1.0)
    except ValueError:
        return (spec, 1.0)


def _release_module(module) -> None:
    """Drop a module's weights after its last use so neither the card nor its cache keeps them."""
    if module is None:
        return
    for t in list(module.parameters()) + list(module.buffers()):
        t.data = torch.empty(0, dtype=t.dtype, device="cpu")


def _ltx_load(d):
    from diffusers import LTX2Pipeline
    # The 10 GB Gemma 4 prompt enhancer is optional and only runs with enable_prompt_enhancement=True
    # (off by default); these tests pass full prompts, so don't hold it in RAM.
    skip = {"prompt_enhancer": None}
    if RUN.get("modelopt_transformer"):
        t = load_modelopt_component(d, "transformer", "LTX2VideoTransformer3DModel", RUN["modelopt_transformer"])
        pipe = LTX2Pipeline.from_pretrained(str(d), transformer=t, torch_dtype=torch.bfloat16, **skip,
                                            **quant_kwargs_pipeline([]))
    else:
        pipe = LTX2Pipeline.from_pretrained(str(d), torch_dtype=torch.bfloat16, **skip,
                                            **quant_kwargs_pipeline(["transformer"]))
    # Decode in tiles; the untiled decode of a long clip sets the peak.
    if hasattr(pipe, "vae") and hasattr(pipe.vae, "enable_tiling"):
        pipe.vae.enable_tiling()
    return pipe


def test_video_model_ltx(model_root: Path, strategy: Optional[str] = None) -> Dict[str, Any]:
    from diffusers import LTX2Pipeline
    steps, frames, fps = 20, 121, 24

    def render(p):
        video, audio = p(prompt=PROMPT_VIDEO, width=1024, height=576, num_frames=frames, frame_rate=float(fps),
                         num_inference_steps=steps, generator=_gen(), output_type="np", return_dict=False)
        return video

    return run_case(
        "ltx_2_5", model_root, ["LTX-2.5-Diffusers", "LTX-2.5"],
        ["transformer", "text_encoder", "connectors", "vae", "audio_vae", "vocoder", "prompt_enhancer"],
        load=_ltx_load,
        render=render, save=lambda v, path: save_video(v, path.with_suffix(".mp4"), fps),
        sample_name="ltx_2_5_sample.mp4", steps=steps, output_resolution=f"1024x576x{frames}",
        default_repo="Lightricks/LTX-2.5-Diffusers", activation_gb=8, strategy=strategy,
        notes=f"Text-to-video from Lightricks/LTX-2.5-Diffusers. {steps} steps for measurement; "
              "peak VRAM does not depend on step count. Audio track not muxed into the sample.",
    )


def test_video_model_wan(model_root: Path, strategy: Optional[str] = None) -> Dict[str, Any]:
    from diffusers import WanImageToVideoPipeline
    steps, frames, fps, w, h = 20, 81, 16, 1280, 720

    def render(p):
        return p(image=keyframe_image(w, h), prompt=PROMPT_VIDEO, width=w, height=h, num_frames=frames,
                 num_inference_steps=steps, generator=_gen(), output_type="np").frames[0]

    def load(d):
        # No VAE tiling: the fp8 run's peak was allocator fragmentation (23.8 GB allocated, 29.1 GB
        # reserved), and the tiled run stalled after denoising. Batches set expandable_segments instead.
        return WanImageToVideoPipeline.from_pretrained(
            str(d), torch_dtype=torch.bfloat16, **quant_kwargs_pipeline(["transformer", "transformer_2"]))

    return run_case(
        "wan_bernini", model_root, ["Wan2.2-I2V-A14B-Diffusers"],
        ["transformer", "transformer_2", "text_encoder", "vae"],
        load=load,
        render=render, save=lambda v, path: save_video(v, path, fps),
        sample_name="wan_bernini_sample.mp4", steps=steps, output_resolution=f"{w}x{h}x{frames}",
        default_repo="Wan-AI/Wan2.2-I2V-A14B-Diffusers", activation_gb=8, strategy=strategy,
        notes=f"Wan 2.2 I2V A14B (the wan_bernini generate route) at 720p, {steps} steps for measurement. "
              "Keyframe is the Z-Image sample when present. Bernini-R is measured separately (bernini_r).",
    )


def test_video_model_bernini_r(model_root: Path, strategy: Optional[str] = None) -> Dict[str, Any]:
    """Gate for Bernini-R, the internal Wan edit/consistency route.

    Skips when weights are absent. Does not claim a stock Diffusers load:
    the repo has no model_index.json. Upstream pins diffusers==0.35.2, so a
    pass is only meaningful inside .venvs/bernini.
    """
    model_key = "bernini_r"
    model_path = model_root / "Bernini-R-Diffusers"
    notes = (
        "Internal route for edit_shot and keep_consistent on wan_bernini. "
        "ByteDance inference code, not a stock Diffusers pipeline class. "
        "Run this entry in .venvs/bernini (diffusers==0.35.2). "
        "Do not downgrade the application environment. "
        "Bernini-R-S2V is out of scope."
    )
    base = {"model_key": model_key, "runtime": get_runtime_info(), "notes": notes}

    if not model_path.exists():
        print(f"⚠️  Weights not found: {model_path}")
        return {**base, "status": "missing_weights", "vram_fit": False,
                "errors": [f"Weights not found at {model_path}"]}

    diffusers_version = _pkg_version("diffusers") or "unknown"
    if diffusers_version != "0.35.2":
        print(f"⚠️  diffusers {diffusers_version} is not the Bernini pin 0.35.2")
        return {**base, "status": "pipeline_unavailable", "vram_fit": False,
                "errors": [f"This process has diffusers {diffusers_version}. "
                           "Bernini-R upstream pins diffusers==0.35.2. Re-run inside .venvs/bernini."]}

    print("⚠️  Pin matches, but this kit does not call ByteDance's inference script")
    return {**base, "status": "not_implemented", "vram_fit": False,
            "errors": ["diffusers==0.35.2 is active and weights are present, "
                       "but ByteDance's inference entrypoint is not bundled here. "
                       "Record a manual load with their inference script in this venv."]}


def _h3_case(model_root: Path, strategy: Optional[str], workflow: str) -> Dict[str, Any]:
    """MiniMax H3 render for one workflow: "t2va" (FL2VA partition) or "ref2va" (Ref2VA partition).

    Both use the converted text encoder and, when given, a converted transformer (a base variant with
    or without a merged turbo LoRA). Rendering runs in two stages: the prompt is encoded first and the
    text encoder released, then the rest of the pipeline denoises and decodes. On 2026-11-29 the
    one-call render ran out of VRAM in denoise (32.99 GB reserved); the two-stage render finished.
    """
    ref = workflow == "ref2va"
    transformer_name = "transformer_ref" if ref else "transformer"
    steps, frames, fps = RUN.get("steps") or 20, 124, 24
    out = {}
    lora = RUN.get("lora")

    def load(d):
        out["model_dir"] = str(d)
        te_ckpt = RUN.get("modelopt_text_encoder")
        tr_ckpt = RUN.get("modelopt_transformer")
        if te_ckpt or tr_ckpt:
            from diffusers import ModularPipeline
            pipe = ModularPipeline.from_pretrained(str(d), workflow=workflow)
            skip = {n for n, ckpt in (("text_encoder", te_ckpt), (transformer_name, tr_ckpt)) if ckpt}
            names = [n for n in pipe.pretrained_component_names if n not in skip]
            pipe.load_components(names=names, dtype=torch.bfloat16,
                                 **quant_kwargs_modular([] if tr_ckpt else [transformer_name]))
            if te_ckpt:
                pipe.update_components(text_encoder=load_modelopt_component(
                    d, "text_encoder", "Qwen3VLForConditionalGeneration", te_ckpt))
            if tr_ckpt:
                pipe.update_components(**{transformer_name: load_modelopt_component(
                    d, transformer_name, "MiniMaxH3Transformer3DModel", tr_ckpt)})
        else:
            pipe = _modular_from_dir(d, workflow=workflow, **quant_kwargs_modular([transformer_name]))
        if lora:
            # MiniMaxH3LoraLoaderMixin converts ComfyUI-format (diffusion_model.*) and kohya-format (lora_unet_*)
            # LoRAs on load. The two partitions share module names, so a Ref2VA LoRA has to be routed explicitly.
            # Several LoRAs stack as separate run-time adapters, each with its own strength (2026-12-01 test of
            # user LoRAs on a ModelOpt NVFP4 base).
            tr = getattr(pipe, transformer_name)
            names, weights, layers = [], [], {}
            for i, (path, scale) in enumerate(lora):
                name = f"lora{i}_" + re.sub(r"[^a-z0-9]+", "_", Path(path).stem.lower())[:24]
                pipe.load_lora_weights(path, adapter_name=name, **({"load_into_transformer_ref": True} if ref else {}))
                layers[name] = sum(1 for m in tr.modules()
                                   if isinstance(getattr(m, "lora_A", None), torch.nn.ModuleDict) and name in m.lora_A)
                if layers[name] == 0:
                    raise RuntimeError(f"LoRA {Path(path).name} attached to no layer of {transformer_name}")
                names.append(name)
                weights.append(scale)
            pipe.set_adapters(names, adapter_weights=weights)
            if RUN.get("lora_inplace"):
                _install_inplace_lora()
                print("LoRA outputs are added in place (--lora-inplace)", flush=True)
            lora_mb = sum(p.numel() * p.element_size() for n, p in tr.named_parameters() if "lora_" in n) / 2**20
            out["lora_layers"] = layers
            print(f"Run-time LoRAs on {transformer_name}: "
                  + ", ".join(f"{n} x{w:g} on {layers[n]} layers" for n, w in zip(names, weights))
                  + f"; adapter weights {lora_mb:.0f} MB", flush=True)
        return pipe

    def _sub_pipeline(p, keep):
        blocks = p.blocks  # a fresh copy on each access
        for name in list(blocks.sub_blocks):
            if not keep(name):
                blocks.sub_blocks.pop(name)
        if RUN.get("stage_log"):
            if "stage_log" not in out:
                out["stage_log"] = _StageLog()
            for name, b in blocks.sub_blocks.items():
                out["stage_log"].wrap(name, b)
        sub = blocks.init_pipeline(out["model_dir"])
        sub.update_components(**{n: getattr(p, n) for n in sub.component_names if getattr(p, n, None) is not None})
        return sub

    def render(p):
        if ref:
            from diffusers.modular_pipelines.minimax_h3 import MiniMaxH3ImageReference
            enc_blocks = {"before_encode", "text_encoder"}
            enc_kwargs = {"prompt": "<Picture 1> " + PROMPT_VIDEO,
                          "references": [MiniMaxH3ImageReference(image=keyframe_image(1024, 576))],
                          "height": 576, "width": 1024, "num_frames": frames}
            carry = ["prompt_embeds", "text_token_tags", "normalized_references", "height", "width", "num_frames"]
        else:
            enc_blocks = {"text_encoder"}
            enc_kwargs = {"prompt": PROMPT_VIDEO}
            carry = ["prompt_embeds", "text_token_tags"]
        # Park the diffusion transformer in system RAM while the prompt is encoded. With it on the card the
        # Ref2VA encode (prompt plus reference image) peaked at 31.65 GB reserved on 2026-11-30.
        tr = getattr(p, transformer_name, None)
        park = tr is not None and next(tr.parameters()).is_cuda
        if park:
            t_park = time.time()
            tr.to("cpu")
            free_gpu()
            print(f"Parked {transformer_name} in system RAM for prompt encoding ({time.time() - t_park:.1f} s)", flush=True)
        stage1 = _sub_pipeline(p, lambda n: n in enc_blocks)
        enc = stage1(**enc_kwargs, output=carry)
        del stage1
        _release_module(getattr(p, "text_encoder", None))
        free_gpu()
        if park:
            t_park = time.time()
            tr.to("cuda")
            torch.cuda.synchronize()
            out["unpark_s"] = round(time.time() - t_park, 1)
            print(f"Moved {transformer_name} back to the GPU ({out['unpark_s']} s)", flush=True)
        free_b, _ = torch.cuda.mem_get_info()
        print(f"After text encoder release: allocated {torch.cuda.memory_allocated() / 1e9:.2f} GB, "
              f"reserved {torch.cuda.memory_reserved() / 1e9:.2f} GB, card free {free_b / 1e9:.2f} GB", flush=True)
        rest = _sub_pipeline(p, lambda n: n not in enc_blocks)
        size = {} if ref else {"height": 576, "width": 1024, "num_frames": frames}
        res = rest(**{k: enc[k] for k in carry}, **size, num_inference_steps=steps, generator=_gen(),
                   output=["videos", "audio", "sampling_rate"])
        out.update(res if isinstance(res, dict) else {})
        return res["videos"] if isinstance(res, dict) else res

    def save_with_audio(v, path):
        """Write the clip with H3's generated soundtrack muxed in (the reason H3 is interesting)."""
        try:
            from diffusers.utils import encode_video
            video = v[0] if isinstance(v, (list, tuple)) and v and isinstance(v[0], (list, tuple)) else v
            audio, rate = out.get("audio"), out.get("sampling_rate")
            track = audio[0].float().cpu() if audio is not None else None
            encode_video(video, fps, str(path), audio=track, audio_sample_rate=int(rate) if rate else None)
            return str(path)
        except Exception as exc:  # noqa: BLE001
            print(f"audio mux failed ({type(exc).__name__}: {exc}); saving video only", flush=True)
            return save_video(v, path, fps)

    key = "h3_ref2va" if ref else "minimax_h3"
    if ref:
        notes = ("Internal route for continue_shot, edit_shot, and keep_consistent on minimax_h3. Diffusers "
                 "ModularPipeline ref2va workflow over transformer_ref, one reference image. Open release excludes "
                 "Context-IR and Regenerate-2K. Failure selects the Section A19 fallback; it does not remove the "
                 "core operation.")
    else:
        notes = "FL2VA t2va workflow."
    notes += (f" {steps} steps (default 50). 124 frames is the shortest legal clip (17n+5, at least 5 s at "
              "24 fps). Generated audio is muxed into the sample. Two-stage render: the text encoder runs alone "
              "and its tensors are released before denoising. The diffusion transformer waits in system RAM "
              "during that stage and moves back to the GPU for denoising. Peak includes the encode stage "
              "(results before 2026-11-30 lost it to a peak-counter reset).")
    if RUN.get("modelopt_transformer"):
        notes += f" Converted {transformer_name}: {RUN['modelopt_transformer']}."
    if lora:
        notes += " Run-time LoRA" + ("s" if len(lora) > 1 else "") + ": " + ", ".join(
            f"{Path(p).name} x{s:g}" for p, s in lora) + "."
        if RUN.get("lora_inplace"):
            notes += " LoRA outputs added in place (addmm_) instead of PEFT's out-of-place sum."

    return run_case(
        key, model_root, ["MiniMax-H3", "MiniMax-H3-Direct"],
        [transformer_name, "text_encoder", "vae", "audio_vae"],
        load=load, render=render, save=save_with_audio,
        sample_name=((("h3_ref2va_sample" if ref else "minimax_h3_sample"))
                     + ("_modelopt" if RUN.get("modelopt_transformer") else "")
                     + (f"_{_modelopt_variant()}" if _modelopt_variant() else "")
                     + (f"_{_lora_tag()}" if lora else "")
                     + ("_inplace" if lora and RUN.get("lora_inplace") else "")
                     + (f"_{steps}step" if RUN.get("steps") else "") + ".mp4"),
        steps=steps, output_resolution=f"1024x576x{frames}",
        default_repo="MiniMaxAI/MiniMax-H3", activation_gb=8, strategy=strategy, modular_modules=_torch_modules,
        placement=None if strategy else _h3_placement(),
        notes=notes,
    )


def test_video_model_h3(model_root: Path, strategy: Optional[str] = None) -> Dict[str, Any]:
    return _h3_case(model_root, strategy, "t2va")


def test_h3_ref2va(model_root: Path, strategy: Optional[str] = None) -> Dict[str, Any]:
    """Gate for MiniMax H3 Ref2VA (continue, edit, consistency). Not a UI mode.

    Ref2VA is the transformer_ref partition of MiniMax-H3, loaded through the `ref2va` workflow of
    MiniMaxH3ModularPipeline. A pass needs a measured reference-conditioned render inside the threshold.
    """
    return _h3_case(model_root, strategy, "ref2va")


def test_ltx_ic_lora(model_root: Path, strategy: Optional[str] = None) -> Dict[str, Any]:
    """Diffusers load check for two representative LTX-2.5 Creative Lab IC-LoRAs.

    Ingredients (keep_consistent) and Restore (restore_refine). Both adapters are
    attached to the base LTX-2.5 transformer through Diffusers and a short
    render runs with them active. This proves a Diffusers load path only; it is
    not a quality claim. A failed load selects the Section A19 fallback.
    """
    from diffusers import LTX2Pipeline
    representatives = ("LTX-2.5-22b-IC-LoRA-Ingredients", "LTX-2.5-22b-IC-LoRA-Restore")
    missing = [n for n in representatives if not (model_root / n).exists()]
    notes = (
        "Representative Diffusers load for the LTX-2.5 Creative Lab collection "
        "(https://huggingface.co/collections/Lightricks/ltx-25-creative-lab). Vendor path is ComfyUI; "
        "a pass here is a Diffusers load plus a short render with both adapters active, not a quality claim. "
        "The same pass/fail covers the rest of the collection until a per-adapter result exists."
    )
    if missing:
        return {"model_key": "ltx_ic_lora", "status": "missing_weights", "vram_fit": False,
                "runtime": get_runtime_info(), "errors": [f"Missing: {', '.join(missing)}"], "notes": notes}

    steps, frames, fps = 4, 49, 24

    # Adapter names may not contain "." (PEFT module-name rule), so derive safe names from the folders.
    adapter_names = [re.sub(r"[^A-Za-z0-9_]", "_", n) for n in representatives]

    def load(d):
        pipe = _ltx_load(d)  # same transformer, text encoder and VAE settings as the plain LTX test
        for name, adapter in zip(representatives, adapter_names):
            folder = find_model_dir(model_root, [name])
            weight = next(iter(sorted(folder.glob("*.safetensors"))), None)
            pipe.load_lora_weights(str(folder), weight_name=weight.name if weight else None, adapter_name=adapter)
        pipe.set_adapters(adapter_names, adapter_weights=[1.0, 1.0])
        return pipe

    def render(p):
        video, _audio = p(prompt=PROMPT_VIDEO, width=768, height=448, num_frames=frames, frame_rate=float(fps),
                          num_inference_steps=steps, generator=_gen(), output_type="np", return_dict=False)
        return video

    result = run_case(
        "ltx_ic_lora", model_root, ["LTX-2.5-Diffusers", "LTX-2.5"],
        ["transformer", "text_encoder", "connectors", "vae", "audio_vae", "vocoder", "prompt_enhancer"],
        load=load, render=render, save=lambda v, path: save_video(v, path, fps),
        sample_name="ltx_ic_lora_sample.mp4", steps=steps, output_resolution=f"768x448x{frames}",
        default_repo="Lightricks/LTX-2.5-22b-IC-LoRA-Ingredients", activation_gb=8, strategy=strategy,
        notes=notes,
    )
    if result.get("status") == "error":
        result["status"] = "pipeline_unavailable"
        result["notes"] = notes + " Use the Section A19 fallback. Do not route through ComfyUI."
    return result


MODEL_TESTS = {
    "z_image_turbo": test_image_model_zimage,
    "krea_2_turbo": test_image_model_krea2,
    "flux_3_image_klein": test_image_model_flux3,
    "ltx_2_5": test_video_model_ltx,
    "ltx_ic_lora": test_ltx_ic_lora,
    "wan_bernini": test_video_model_wan,
    "bernini_r": test_video_model_bernini_r,
    "minimax_h3": test_video_model_h3,
    "h3_ref2va": test_h3_ref2va,
    "minimax_h3_image": test_image_model_h3image,
}


def main():
    parser = argparse.ArgumentParser(description="Phase 0 VRAM Fit Tests")
    parser.add_argument("--model-root", required=True, help="Path to model storage")
    parser.add_argument("--models", nargs="+", choices=list(MODEL_TESTS.keys()) + ["all"],
                        default=["all"], help="Models to test")
    parser.add_argument("--extra-root", action="append", default=[],
                        help="Additional model folder to search after --model-root (repeatable)")
    parser.add_argument("--strategy", choices=STRATEGIES, default=None,
                        help="Force one placement instead of the size-based plan")
    parser.add_argument("--precision", default="bf16", choices=PRECISIONS,
                        help="Weight precision for the diffusion transformers (torchao for fp8 and nvfp4)")
    parser.add_argument("--modelopt-transformer", default=None,
                        help="Path to a modelopt_convert.py checkpoint to use as the transformer (LTX and H3)")
    parser.add_argument("--modelopt-text-encoder", default=None,
                        help="Path to a modelopt_convert.py checkpoint of the H3 text encoder")
    parser.add_argument("--lora", action="append", default=None, metavar="PATH[:SCALE]",
                        help="LoRA file to attach at run time (H3 test). Repeat to stack several; optional :scale")
    parser.add_argument("--steps", type=int, default=None, help="Override inference steps (H3 test)")
    parser.add_argument("--lora-inplace", action="store_true",
                        help="Add run-time LoRA outputs in place (cuts the per-layer full-size temporaries)")
    parser.add_argument("--stage-log", action="store_true",
                        help="Print VRAM per pipeline block (H3 test; diagnostic)")
    parser.add_argument("--te-precision", default="bf16", choices=PRECISIONS,
                        help="Text-encoder precision for standard pipelines (torchao via transformers)")
    parser.add_argument("--vram-budget", default="spec", choices=["spec", "available"],
                        help="spec: pass under 32 GB * 0.9. available: pass under 90%% of the VRAM free at test start")
    parser.add_argument("--download", action="store_true",
                        help="Unused; weights are downloaded separately")
    args = parser.parse_args()

    model_root = Path(args.model_root).expanduser()
    if not model_root.exists():
        print(f"❌ Model root does not exist: {model_root}")
        return 1

    EXTRA_ROOTS.extend(Path(p).expanduser() for p in args.extra_root)
    RUN["precision"] = args.precision
    RUN["vram_budget"] = args.vram_budget
    RUN["te_precision"] = args.te_precision
    RUN["lora"] = [_parse_lora(s) for s in args.lora] if args.lora else None
    RUN["modelopt_text_encoder"] = args.modelopt_text_encoder
    RUN["steps"] = args.steps
    RUN["stage_log"] = args.stage_log
    RUN["lora_inplace"] = args.lora_inplace
    RUN["modelopt_transformer"] = args.modelopt_transformer
    RESULTS_DIR.mkdir(exist_ok=True)
    SAMPLES_DIR.mkdir(exist_ok=True)
    models_to_test = list(MODEL_TESTS.keys()) if "all" in args.models else args.models

    print("Phase 0 VRAM Fit Tests — RTX 5090")
    print("=" * 60)
    print(f"Model root: {model_root}")
    print(f"Testing: {', '.join(models_to_test)}")
    print(f"VRAM threshold: {VRAM_THRESHOLD_GB:.1f} GB (32 GB * {SAFETY_MARGIN})")
    print(f"Runtime: {get_runtime_info()}")

    if not torch.cuda.is_available():
        print("❌ No CUDA GPU available")
        return 1

    hardware = get_hardware_info()
    print(f"GPU: {hardware['gpu']}  VRAM: {hardware['vram_total_gb']} GB  Compute: {hardware['compute_capability']}")

    results = []
    for model_key in models_to_test:
        result = MODEL_TESTS[model_key](model_root, args.strategy)
        results.append(result)
        tag = "" if args.precision == "bf16" else f"__{args.precision}"
        if args.te_precision != "bf16":
            tag += f"__te_{args.te_precision}"
        if args.modelopt_transformer:
            tag += "__modelopt_nvfp4" + (f"_{_modelopt_variant()}" if _modelopt_variant() else "")
        if args.modelopt_text_encoder:
            tag += "__te_modelopt_nvfp4"
        if args.lora:
            tag += "__lora_" + _lora_tag() + ("__inplace" if args.lora_inplace else "")
        if args.steps:
            tag += f"__{args.steps}step"
        if args.stage_log:
            tag += "__stagelog"  # diagnostic run: keep it from replacing the measured result
        result_path = RESULTS_DIR / f"{model_key}{tag}.json"
        with open(result_path, "w") as f:
            json.dump(result, f, indent=2, default=str)
        print(f"Result saved: {result_path}")

    print("\n" + "=" * 60)
    print("Summary")
    print("=" * 60)
    for r in results:
        if r["status"] == "gated_no_access":
            print(f"⏳ {r['model_key']}: gated_no_access (repo {r.get('repo_id') or 'unknown'}; not a VRAM result)")
            continue
        icon = "✅" if r["status"] == "pass" else "❌"
        print(f"{icon} {r['model_key']}: {r['status']} (VRAM fit: {r.get('vram_fit', False)}, "
              f"peak: {r.get('peak_vram_gb', 'N/A')} GB, plan: {r.get('offload_strategy', 'n/a')})")
    passed = sum(1 for r in results if r["status"] == "pass")
    print(f"\nPassed: {passed}/{len(results)}")
    print(f"Results written to: {RESULTS_DIR}/")
    return 0


if __name__ == "__main__":
    sys.exit(main())
