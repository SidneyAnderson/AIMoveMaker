"""Staged model execution and memory budgets for the GPU worker (PRD addendum v1.6 Section C16).

Owner requirement (December 6, 2026): "We can't take all the system RAM because a VRAM model won't fit onto the
5090. Much like how ComfyUI does it, it needs to stage accordingly. Some system RAM, 50% of what is available, can
be used."

Rules implemented here:
- One resident model group per worker process (`ModelManager.acquire`). Loading a new group releases the previous
  one first (del, gc.collect, torch.cuda.empty_cache). A job loads only what its current stage needs.
- RAM budget: CPU-side staging and offload may use at most MM_SYSTEM_RAM_BUDGET_FRACTION (default 0.5, capped at
  0.5 unless MM_SYSTEM_RAM_BUDGET_ADMIN_RAISED is set) of the RAM *available* at job start. Under WSL 2 this reads
  the VM's own /proc/meminfo (psutil does the same), which is what the VM actually has.
- VRAM first: a stage goes fully on the GPU when it fits; only the excess is offloaded, and only within the RAM
  budget. A stage that fits neither fails early with `insufficient_memory` instead of swapping.
- Preflight before each stage (free VRAM, foreign GPU processes, RAM budget) and per-stage peak RAM / VRAM logged
  into the job's RouteTrace (`stages`).
"""
from __future__ import annotations

import gc
import os
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field

# A staged release only returns VRAM to the driver with expandable segments: otherwise a small live allocation (the
# cuBLAS workspace) inside a large block keeps the whole block reserved (measured: 8.9 GiB of T5 after release).
os.environ.setdefault("PYTORCH_CUDA_ALLOC_CONF", "expandable_segments:True")

GIB = 1024**3
MAX_DEFAULT_FRACTION = 0.5
VRAM_HEADROOM_GB = 2.0   # activations and the CUDA context beyond the weights (planning number)


class InsufficientMemory(Exception):
    error_code = "insufficient_memory"

    def __init__(self, stage: str, need_gb: float, vram_free_gb: float, ram_budget_gb: float):
        self.stage, self.need_gb, self.vram_free_gb, self.ram_budget_gb = stage, need_gb, vram_free_gb, ram_budget_gb
        super().__init__(
            f"insufficient_memory: stage {stage} needs about {need_gb:.1f} GB; free VRAM {vram_free_gb:.1f} GB plus "
            f"the system-RAM budget {ram_budget_gb:.1f} GB is not enough. Close other GPU programs or raise the budget.")


# --- measurements (patched in tests) ------------------------------------------------------------------------------

def _meminfo_available() -> int:
    try:
        import psutil

        return int(psutil.virtual_memory().available)
    except ImportError:
        with open("/proc/meminfo") as f:
            for line in f:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) * 1024
    return 0


def available_ram_bytes() -> int:
    return _meminfo_available()


def card_free_bytes() -> int | None:
    """Free memory on GPU 0 as the driver sees it for the whole card (NVML, or nvidia-smi). None when unavailable.

    Under WSL 2, torch.cuda.mem_get_info does not count what Windows programs hold. On December 17, 2026 it reported
    28.9 GB free while JARVIS (4.3 GB) and the desktop compositor (3.2 GB) held about 8 GB, so a quality-base render
    planned for more VRAM than there was; Windows then paged part of it to system memory and each denoise step took
    about 330 s instead of 39 s. NVML reports the card total from inside WSL too."""
    try:
        import pynvml

        pynvml.nvmlInit()
        try:
            info = pynvml.nvmlDeviceGetMemoryInfo(pynvml.nvmlDeviceGetHandleByIndex(0))
            return int(info.free)
        finally:
            pynvml.nvmlShutdown()
    except Exception:  # noqa: BLE001
        pass
    try:
        import subprocess

        out = subprocess.run(["nvidia-smi", "--query-gpu=memory.free", "--format=csv,noheader,nounits"],
                             capture_output=True, text=True, timeout=10, check=False).stdout
        return int(float(out.strip().splitlines()[0])) * 1024**2
    except Exception:  # noqa: BLE001
        return None


def free_vram_bytes() -> int:
    """VRAM free for this process: the smaller of torch's view and the whole card's (see card_free_bytes)."""
    try:
        import torch

        if not torch.cuda.is_available():
            return 0
        free = int(torch.cuda.mem_get_info()[0])
    except Exception:  # noqa: BLE001
        return 0
    card = card_free_bytes()
    return min(free, card) if card is not None else free


def budget_fraction() -> float:
    """MM_SYSTEM_RAM_BUDGET_FRACTION, default 0.5. Above 0.5 only when an Admin set MM_SYSTEM_RAM_BUDGET_ADMIN_RAISED."""
    try:
        frac = float(os.environ.get("MM_SYSTEM_RAM_BUDGET_FRACTION", MAX_DEFAULT_FRACTION))
    except ValueError:
        frac = MAX_DEFAULT_FRACTION
    raised = os.environ.get("MM_SYSTEM_RAM_BUDGET_ADMIN_RAISED", "").lower() in ("1", "true", "yes")
    cap = 0.9 if raised else MAX_DEFAULT_FRACTION
    return max(0.0, min(frac, cap))


def ram_budget_bytes(available: int | None = None) -> int:
    return int((available_ram_bytes() if available is None else available) * budget_fraction())


# --- planning ------------------------------------------------------------------------------------------------------

def plan_stage(stage: str, sizes_gb: dict[str, float], *, vram_free_gb: float, ram_budget_gb: float,
               headroom_gb: float = VRAM_HEADROOM_GB) -> dict:
    """VRAM first. Returns {"placement": "gpu"|"offload", "gpu": [...], "cpu": [...], "need_gb": ...}.

    Components are placed on the GPU largest-first while they fit; the rest are offloaded (streamed per layer from
    RAM) only when their total fits the RAM budget. Otherwise InsufficientMemory.
    """
    total = sum(sizes_gb.values())
    usable = vram_free_gb - headroom_gb
    if total <= usable:
        return {"placement": "gpu", "gpu": sorted(sizes_gb), "cpu": [], "need_gb": round(total, 2)}
    gpu, cpu, used = [], [], 0.0
    for name, size in sorted(sizes_gb.items(), key=lambda kv: -kv[1]):
        if used + size <= usable:
            gpu.append(name); used += size
        else:
            cpu.append(name)
    excess = sum(sizes_gb[n] for n in cpu)
    if excess > ram_budget_gb:
        raise InsufficientMemory(stage, total, vram_free_gb, ram_budget_gb)
    return {"placement": "offload", "gpu": gpu, "cpu": cpu, "need_gb": round(total, 2),
            "ram_offload_gb": round(excess, 2)}


# --- stage recorder ------------------------------------------------------------------------------------------------

class _Peak:
    def __init__(self, ram_start: int):
        self.ram_start = ram_start
        self.ram_min_avail = ram_start
        self._stop = threading.Event()
        self._t = threading.Thread(target=self._run, daemon=True)

    def _run(self):
        while not self._stop.is_set():
            self.ram_min_avail = min(self.ram_min_avail, available_ram_bytes())
            self._stop.wait(0.25)

    def __enter__(self):
        self._t.start(); return self

    def __exit__(self, *exc):
        self._stop.set(); self._t.join(timeout=1)
        self.ram_min_avail = min(self.ram_min_avail, available_ram_bytes())


@dataclass
class StageLog:
    stages: list[dict] = field(default_factory=list)
    job_ram_available: int = 0
    job_ram_budget: int = 0


def release_cuda() -> None:
    gc.collect()
    try:
        import torch

        if torch.cuda.is_available():
            torch.cuda.synchronize()
            torch.cuda.empty_cache()
    except Exception:  # noqa: BLE001
        pass


class ModelManager:
    """Shared by every job in a worker process (like ComfyUI's model management): at most one resident group."""

    def __init__(self):
        self._lock = threading.RLock()
        self._resident: dict | None = None   # {"key", "obj", "release"}
        self.log = StageLog()

    # job scope ----------------------------------------------------------------------------------------------------
    def start_job(self) -> StageLog:
        avail = available_ram_bytes()
        self.log = StageLog(job_ram_available=avail, job_ram_budget=ram_budget_bytes(avail))
        return self.log

    def ram_budget_gb(self) -> float:
        if not self.log.job_ram_budget:
            self.start_job()
        return self.log.job_ram_budget / GIB

    def ram_remaining_gb(self) -> float:
        """The budget minus what this job already holds (the drop in available RAM since the job started)."""
        budget = self.ram_budget_gb()
        used = max(0, self.log.job_ram_available - available_ram_bytes()) / GIB
        return max(0.0, budget - used)

    # residency ----------------------------------------------------------------------------------------------------
    def resident_key(self):
        return self._resident["key"] if self._resident else None

    def get(self, key):
        with self._lock:
            return self._resident["obj"] if self._resident and self._resident["key"] == key else None

    def acquire(self, key, loader, release=None):
        """Return the resident object for `key`, loading it after releasing whatever else is resident."""
        with self._lock:
            if self._resident and self._resident["key"] == key:
                return self._resident["obj"]
            self.release_all()
            obj = loader()
            self._resident = {"key": key, "obj": obj, "release": release}
            return obj

    def release_all(self) -> None:
        with self._lock:
            res, self._resident = self._resident, None
            if res is not None:
                try:
                    if res.get("release"):
                        res["release"](res["obj"])
                finally:
                    del res
            release_cuda()

    # stages -------------------------------------------------------------------------------------------------------
    def preflight(self, stage: str, sizes_gb: dict[str, float] | None = None, *, check_gpu: bool = True) -> dict:
        if check_gpu:
            from backend.gpu_preflight import check_gpu_preflight

            check_gpu_preflight()
        free = free_vram_bytes() / GIB
        budget = self.ram_budget_gb()
        plan = plan_stage(stage, sizes_gb or {}, vram_free_gb=free, ram_budget_gb=budget) if sizes_gb else {}
        return {"vram_free_gb": round(free, 2), "ram_budget_gb": round(budget, 2), **plan}

    @contextmanager
    def stage(self, name: str, sizes_gb: dict[str, float] | None = None, *, check_gpu: bool = True,
              release_after: bool = True):
        """Preflight, run, record peaks, then free CUDA caches. Appends one row to `self.log.stages`."""
        pre = self.preflight(name, sizes_gb, check_gpu=check_gpu)
        try:
            import torch

            if torch.cuda.is_available():
                torch.cuda.reset_peak_memory_stats()
        except Exception:  # noqa: BLE001
            torch = None  # type: ignore[assignment]
        t0 = time.time()
        start_avail = available_ram_bytes()
        row = {"stage": name, **pre}
        try:
            with _Peak(start_avail) as peak:
                yield row
        finally:
            row["wall_s"] = round(time.time() - t0, 1)
            row["ram_peak_used_gb"] = round(max(0, self.log.job_ram_available - peak.ram_min_avail) / GIB, 2)
            row["ram_stage_delta_gb"] = round(max(0, start_avail - peak.ram_min_avail) / GIB, 2)
            try:
                if torch is not None and torch.cuda.is_available():
                    row["vram_peak_reserved_gb"] = round(torch.cuda.max_memory_reserved() / GIB, 2)
                    row["vram_peak_allocated_gb"] = round(torch.cuda.max_memory_allocated() / GIB, 2)
            except Exception:  # noqa: BLE001
                pass
            if self.log.job_ram_budget and row["ram_peak_used_gb"] * GIB > self.log.job_ram_budget:
                row["ram_budget_exceeded"] = True
            self.log.stages.append(row)
            if release_after:
                release_cuda()


_MANAGER = ModelManager()


def get_model_manager() -> ModelManager:
    return _MANAGER
