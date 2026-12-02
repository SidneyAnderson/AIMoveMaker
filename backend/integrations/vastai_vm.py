"""Vast.ai VM-mode worker (v1 PRD Sections 6.4 and 9.5; v1.4 R9: replaces the empty stub in Phase 5).

REST API at https://console.vast.ai/api/v0 with `Authorization: Bearer <VASTAI_API_KEY>` (docs.vast.ai, read
December 2, 2026):
- POST /bundles/          search offers: gpu_ram (MB), cuda_max_good, rentable, order [["dph_total", "asc"]]
- PUT  /asks/{offer_id}/  rent an offer (one docs page says POST; PUT is tried first, POST on 405); returns
                          `new_contract` (the instance id)
- GET  /instances/{id}/   {"instances": {...}} with actual_status, ssh_host, ssh_port, dph_total
- POST /instances/{id}/ssh attach a public key; DELETE /instances/{id}/ destroys the instance
The v1 spec names the vastai Python SDK; the SDK wraps this same API, and plain HTTP keeps it mockable (respx).

Remote execution (9.5): rsync the app code, the job's model files and inputs to the instance, run
`python -m backend.remote_run payload.json` over SSH with the same pipeline code, stream progress lines back, rsync
the outputs home, destroy the instance in every case, record the actual cost. The SSH key pair is the Admin's
(VASTAI_SSH_KEY_PATH); the app never creates keys. The API key is never logged or returned.
"""
import json
import shlex
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import httpx

BASE_URL = "https://console.vast.ai/api/v0"
COST_DISCLAIMER = ("The cost estimate is the instance's hourly rate multiplied by the estimated job duration. "
                   "Actual cost may vary.")


class VastError(RuntimeError):
    def __init__(self, error_code: str, message: str):
        super().__init__(message)
        self.error_code = error_code
        self.message = message


@dataclass
class VastOffer:
    offer_id: str
    gpu_name: str
    gpu_ram_mb: int
    num_gpus: int
    cuda_version: str
    price_per_hr_usd: float
    reliability: float

    def as_dict(self) -> dict:
        return {"instance_id": self.offer_id, "gpu_name": self.gpu_name, "gpu_ram_mb": self.gpu_ram_mb,
                "num_gpus": self.num_gpus, "cuda_version": self.cuda_version,
                "price_per_hr_usd": self.price_per_hr_usd, "reliability": self.reliability}


class VastClient:
    def __init__(self, api_key: str, client: httpx.Client | None = None, base_url: str = BASE_URL):
        if not api_key:
            raise VastError("vastai_not_configured", "No Vast.ai API key is set (Admin secret VASTAI_API_KEY).")
        self._key = api_key
        self.base = base_url.rstrip("/")
        self.http = client or httpx.Client(timeout=60)

    def _call(self, method: str, path: str, **kw) -> dict:
        try:
            r = self.http.request(method, f"{self.base}{path}", headers={"Authorization": f"Bearer {self._key}"},
                                  **kw)
        except httpx.HTTPError as exc:
            raise VastError("vastai_unavailable", f"Vast.ai did not answer ({type(exc).__name__}).") from exc
        if r.status_code in (401, 403):
            raise VastError("vastai_invalid_key", "Vast.ai rejected the API key.")
        if r.status_code == 405 and method == "PUT":
            return self._call("POST", path, **kw)
        if r.status_code >= 400:
            raise VastError("vastai_unavailable", f"Vast.ai answered HTTP {r.status_code} for {path.split('/')[1]}.")
        return r.json() if r.content else {}

    def search_offers(self, min_vram_mb: int, min_cuda: float = 12.8, limit: int = 3) -> list[VastOffer]:
        body = {"gpu_ram": {"gte": int(min_vram_mb)}, "cuda_max_good": {"gte": min_cuda},
                "rentable": {"eq": True}, "type": "ondemand", "order": [["dph_total", "asc"]], "limit": limit}
        offers = self._call("POST", "/bundles/", json=body).get("offers") or []
        return [VastOffer(offer_id=str(o["id"]), gpu_name=str(o.get("gpu_name", "")),
                          gpu_ram_mb=int(o.get("gpu_ram") or 0), num_gpus=int(o.get("num_gpus") or 1),
                          cuda_version=str(o.get("cuda_max_good", "")), price_per_hr_usd=float(o.get("dph_total") or 0),
                          reliability=float(o.get("reliability", o.get("reliability2", 0)) or 0))
                for o in offers[:limit]]

    def create_instance(self, offer_id: str, image: str, disk_gb: int, onstart: str = "", label: str = "") -> str:
        body = {"image": image, "disk": disk_gb, "runtype": "ssh_direct", "onstart": onstart, "label": label}
        out = self._call("PUT", f"/asks/{offer_id}/", json=body)
        if not out.get("success", True) or not out.get("new_contract"):
            raise VastError("vastai_unavailable", "Vast.ai did not rent the offer (it may have been taken).")
        return str(out["new_contract"])

    def show_instance(self, instance_id: str) -> dict:
        return self._call("GET", f"/instances/{instance_id}/").get("instances") or {}

    def attach_ssh_key(self, instance_id: str, public_key: str) -> None:
        self._call("POST", f"/instances/{instance_id}/ssh", json={"ssh_key": public_key})

    def destroy(self, instance_id: str) -> None:
        self._call("DELETE", f"/instances/{instance_id}/")

    def wait_running(self, instance_id: str, timeout_s: float = 900, poll_s: float = 10,
                     sleep: Callable[[float], None] = time.sleep) -> dict:
        deadline = time.monotonic() + timeout_s
        while True:
            inst = self.show_instance(instance_id)
            status = inst.get("actual_status")
            if status == "running" and inst.get("ssh_host"):
                return inst
            if status in ("exited", "offline", "unknown"):
                raise VastError("vastai_instance_failed", f"The instance stopped while starting ({status}).")
            if time.monotonic() > deadline:
                raise VastError("vastai_instance_failed", "The instance did not start in time.")
            sleep(poll_s)


# --- remote side (SSH / rsync) -------------------------------------------------------------------------------------
Runner = Callable[[list[str]], "subprocess.CompletedProcess"]


def _default_runner(args: list[str]):
    return subprocess.run(args, capture_output=True, text=True, timeout=6 * 3600)


@dataclass
class SshTarget:
    host: str
    port: int
    key_path: str
    user: str = "root"

    def ssh_base(self) -> list[str]:
        return ["ssh", "-i", self.key_path, "-p", str(self.port), "-o", "StrictHostKeyChecking=accept-new",
                "-o", "BatchMode=yes", f"{self.user}@{self.host}"]

    def rsync_shell(self) -> str:
        return f"ssh -i {shlex.quote(self.key_path)} -p {self.port} -o StrictHostKeyChecking=accept-new -o BatchMode=yes"


@dataclass
class Transfer:
    paths: list[str]
    bytes: int = 0
    seconds: float = 0.0
    notes: list = field(default_factory=list)


def tree_size(paths: list[str]) -> int:
    total = 0
    for p in paths:
        q = Path(p)
        if q.is_file():
            total += q.stat().st_size
        elif q.is_dir():
            total += sum(f.stat().st_size for f in q.rglob("*") if f.is_file())
    return total


def push(target: SshTarget, local_paths: list[str], remote_dir: str, run: Runner = _default_runner) -> Transfer:
    """rsync to the instance; size and duration are logged (6.4 step 5)."""
    t0 = time.time()
    run([*target.ssh_base(), f"mkdir -p {shlex.quote(remote_dir)}"])
    for p in local_paths:
        r = run(["rsync", "-a", "--partial", "-e", target.rsync_shell(), p,
                 f"{target.user}@{target.host}:{remote_dir}/"])
        if r.returncode != 0:
            raise VastError("vastai_transfer_failed", f"rsync to the instance failed for {Path(p).name}.")
    return Transfer(paths=local_paths, bytes=tree_size(local_paths), seconds=round(time.time() - t0, 1))


def pull(target: SshTarget, remote_path: str, local_dir: str, run: Runner = _default_runner) -> Transfer:
    t0 = time.time()
    Path(local_dir).mkdir(parents=True, exist_ok=True)
    r = run(["rsync", "-a", "-e", target.rsync_shell(), f"{target.user}@{target.host}:{remote_path}", local_dir])
    if r.returncode != 0:
        raise VastError("vastai_transfer_failed", "rsync from the instance failed.")
    return Transfer(paths=[local_dir], bytes=tree_size([local_dir]), seconds=round(time.time() - t0, 1))


def remote_command(target: SshTarget, command: str, run: Runner = _default_runner) -> list[dict]:
    """Run on the instance; stdout lines that are JSON objects are progress or result events."""
    r = run([*target.ssh_base(), command])
    events = []
    for line in (r.stdout or "").splitlines():
        line = line.strip()
        if line.startswith("{"):
            try:
                events.append(json.loads(line))
            except ValueError:
                pass
    if r.returncode != 0:
        tail = (r.stderr or "").strip().splitlines()[-2:]
        raise VastError("vastai_remote_failed", "The remote job failed: " + " | ".join(tail)[:400])
    return events
