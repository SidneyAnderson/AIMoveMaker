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
            pid, name, mem = int(parts[0]), parts[1], int(float(parts[2]))
        except ValueError:
            continue
        apps.append(GpuApp(pid=pid, process_name=name, used_memory_mib=mem))
    return apps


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


def foreign_processes(apps: list[GpuApp], *, limit_gb: float, own_pids: set[int] | None = None) -> list[dict]:
    """Processes that are not this app and hold more than limit_gb."""
    own = own_pids if own_pids is not None else {os.getpid()}
    limit_mib = limit_gb * 1024
    found = []
    for app in apps:
        if app.pid in own:
            continue
        if app.used_memory_mib > limit_mib:
            found.append({"pid": app.pid, "process_name": app.process_name,
                          "used_memory_mib": app.used_memory_mib})
    return found


def check_gpu_preflight(runner=None, *, limit_gb: float | None = None, own_pids: set[int] | None = None) -> list[dict]:
    """Raise GpuBusyExternal when a foreign process is over the limit. Returns [] when the card is clear."""
    from backend.config import get_settings

    limit = get_settings().GPU_FOREIGN_PROCESS_LIMIT_GB if limit_gb is None else limit_gb
    offenders = foreign_processes(query_compute_apps(runner), limit_gb=limit, own_pids=own_pids)
    if offenders:
        raise GpuBusyExternal(offenders)
    return offenders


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
