"""GPU-process preflight (v1.6 Section C8).

Before a GPU job takes the mutex, list compute processes on the card. A process that is not this
app's worker and holds more than GPU_FOREIGN_PROCESS_LIMIT_GB fails the job with gpu_busy_external.
A missing nvidia-smi (no GPU, or CI) does not fail the job.
"""
from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass


class GpuBusyExternal(Exception):
    error_code = "gpu_busy_external"

    def __init__(self, processes: list[dict]):
        self.processes = processes
        names = ", ".join(f"{p['process_name']} ({p['used_memory_mib']} MiB, pid {p['pid']})" for p in processes)
        super().__init__(f"gpu_busy_external: {names}")


@dataclass
class GpuApp:
    pid: int
    process_name: str
    used_memory_mib: int


def parse_compute_apps(text: str) -> list[GpuApp]:
    """Parse `nvidia-smi --query-compute-apps=pid,process_name,used_memory --format=csv,noheader,nounits`."""
    apps: list[GpuApp] = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("pid"):
            continue
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 3:
            continue
        try:
            pid, name = int(parts[0]), parts[1]
        except ValueError:
            continue
        try:
            mem = int(float(parts[2]))
        except ValueError:
            # WSL 2 (and Windows WDDM) report "[N/A]" for per-process memory. Keep the row as unknown (-1):
            # dropping it made the preflight blind to ComfyUI holding 25 GB on the owner's PC (Dec 6, 2026).
            mem = UNKNOWN_MIB
        apps.append(GpuApp(pid=pid, process_name=name, used_memory_mib=mem))
    return apps


UNKNOWN_MIB = -1


def query_card_used_mib(runner=None) -> int | None:
    """Total memory in use on GPU 0 (`nvidia-smi --query-gpu=memory.used`). None when unavailable."""
    if runner is None:
        def runner():
            try:
                out = subprocess.run(["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
                                     capture_output=True, text=True, timeout=10, check=False)
            except (OSError, subprocess.TimeoutExpired):
                return ""
            return out.stdout or ""
    text = (runner() or "").strip().splitlines()
    try:
        return int(float(text[0].strip()))
    except (IndexError, ValueError):
        return None


def own_reserved_mib() -> int:
    """Memory this process holds through torch (0 when torch or CUDA is not initialised)."""
    try:
        import sys

        torch = sys.modules.get("torch")
        if torch is None or not torch.cuda.is_initialized():
            return 0
        return int(torch.cuda.memory_reserved() / 1024**2)
    except Exception:  # noqa: BLE001
        return 0


def query_compute_apps(runner=None) -> list[GpuApp]:
    """runner() -> stdout text. Default runs nvidia-smi. Failure or a missing binary yields no rows."""
    if runner is None:
        def runner():
            try:
                out = subprocess.run(
                    ["nvidia-smi", "--query-compute-apps=pid,process_name,used_memory",
                     "--format=csv,noheader,nounits"],
                    capture_output=True, text=True, timeout=10, check=False,
                )
            except (OSError, subprocess.TimeoutExpired):
                return ""
            return out.stdout or ""
    return parse_compute_apps(runner() or "")


def app_pids(pids, proc_root: str = "/proc") -> set[int]:
    """The processes among `pids` that are this app (its API or a Celery worker started from the same folder).

    WSL 2 hides per-process GPU memory, so a sibling of this app with a CUDA context (the API, or another worker
    keeping a model warm) was counted as a foreign program (December 13, 2026). The app shares the card through
    the model manager; only other programs are refused here. Linux only: elsewhere nothing is added."""
    own: set[int] = set()
    try:
        here = os.path.realpath(os.getcwd())
    except OSError:
        return own
    for pid in pids:
        try:
            with open(f"{proc_root}/{pid}/cmdline", "rb") as fh:
                cmd = fh.read().replace(b"\0", b" ").decode("utf-8", "replace")
            cwd = os.path.realpath(os.readlink(f"{proc_root}/{pid}/cwd"))
        except OSError:
            continue
        if cwd == here and ("backend.main:app" in cmd or "backend.celery_app" in cmd):
            own.add(pid)
    return own


def foreign_processes(apps: list[GpuApp], *, limit_gb: float, own_pids: set[int] | None = None) -> list[dict]:
    """Processes that are not this app and hold more than limit_gb."""
    own = own_pids if own_pids is not None else {os.getpid()}
    limit_mib = limit_gb * 1024
    found = []
    for app in apps:
        if app.pid in own:
            continue
        if app.used_memory_mib == UNKNOWN_MIB:
            continue  # handled by the card-total estimate in check_gpu_preflight
        if app.used_memory_mib > limit_mib:
            found.append({"pid": app.pid, "process_name": app.process_name,
                          "used_memory_mib": app.used_memory_mib})
    return found


def check_gpu_preflight(runner=None, *, limit_gb: float | None = None, own_pids: set[int] | None = None,
                        card_used_mib: int | None = None) -> list[dict]:
    """Raise GpuBusyExternal when a foreign process is over the limit. Returns [] when the card is clear."""
    from backend.config import get_settings

    settings = get_settings()
    limit = settings.GPU_FOREIGN_PROCESS_LIMIT_GB if limit_gb is None else limit_gb
    apps = query_compute_apps(runner)
    if own_pids is None:
        own_pids = {os.getpid()} | app_pids([a.pid for a in apps])
    offenders = foreign_processes(apps, limit_gb=limit, own_pids=own_pids)
    own = own_pids
    unknown = [a for a in apps if a.used_memory_mib == UNKNOWN_MIB and a.pid not in own]
    if not offenders and unknown:
        offenders = unknown_memory_offenders(unknown, card_used_mib if card_used_mib is not None
                                             else query_card_used_mib(), own_mib=own_reserved_mib(),
                                             limit_gb=limit, host_reserved_gb=settings.GPU_HOST_RESERVED_GB)
    if offenders:
        raise GpuBusyExternal(offenders)
    return offenders


def unknown_memory_offenders(unknown: list[GpuApp], card_used_mib: int | None, *, own_mib: int, limit_gb: float,
                             host_reserved_gb: float) -> list[dict]:
    """Per-process memory is hidden (WSL 2): estimate what other processes hold from the card total.

    card used - this process - the desktop/compositor allowance (GPU_HOST_RESERVED_GB). When that is over the
    limit, every process with hidden memory is named, with the estimate shared between them.
    """
    if card_used_mib is None or not unknown:
        return []
    foreign = card_used_mib - own_mib - int(host_reserved_gb * 1024)
    if foreign <= limit_gb * 1024:
        return []
    return [{"pid": a.pid, "process_name": a.process_name or "unknown",
             "used_memory_mib": int(foreign / len(unknown)), "estimated": True} for a in unknown]


def slow_weight_warning(path: str | None) -> str | None:
    """C8-02: warn when weights resolve under a configured slow mount. Does not fail the job."""
    if not path:
        return None
    from backend.config import get_settings

    mounts = [m.strip() for m in (get_settings().GPU_SLOW_MOUNTS or "").split(",") if m.strip()]
    normalized = path.replace("\\", "/")
    for mount in mounts:
        if normalized.startswith(mount.replace("\\", "/")):
            return (f"profile_unverified: weights at {path} are on a configured slow mount ({mount}). "
                    "A rotational disk made a FLUX load fail on the owner's machine.")
    return None
