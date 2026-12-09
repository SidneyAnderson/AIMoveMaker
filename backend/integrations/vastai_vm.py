"""Vast.ai VM-mode worker (v1 PRD Sections 6.4 and 9.5; v1.4 R9: replaces the empty stub in Phase 5).

REST API at https://console.vast.ai/api/v0 with `Authorization: Bearer <VASTAI_API_KEY>` (docs.vast.ai, read
December 2, 2026):
- POST /bundles/          search offers: gpu_ram (MB), cuda_max_good, rentable, order [["dph_total", "asc"]]
- PUT  /asks/{offer_id}/  rent an offer (one docs page says POST; PUT is tried first, POST on 405); returns
                          `new_contract` (the instance id)
- GET  /instances/{id}/   {"instances": {...}} with actual_status, ssh_host, ssh_port, dph_total
- POST /instances/{id}/ssh attach a public key; DELETE /instances/{id}/ destroys the instance
- GET  /api/v1/instances/ every instance on the account, 25 a page; pass `next_token` back as `after_token`.
                          Vast retired GET /api/v0/instances/ (HTTP 410, seen December 9, 2026); the per-instance
                          v0 routes above still answer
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
LIST_PAGE_SIZE = 25      # the v1 list's documented maximum
LIST_MAX_PAGES = 40      # 1,000 instances: far past any real account, and a loop guard against a cursor that repeats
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
    inet_up_cost_per_gb: float = 0.0     # what the host charges per GB the instance sends
    inet_down_cost_per_gb: float = 0.0   # per GB the instance receives (our uploads, its own downloads)
    disk_gb: float = 0.0
    location: str = ""
    storage_cost_per_gb_month: float = 0.0   # the host's disk price; the rented disk is billed on top of dph_total
    inet_down_mbps: float = 0.0   # the host's measured download speed (it fetches packages and part of the model)
    inet_up_mbps: float = 0.0

    def hourly_with_disk(self, disk_gb: float) -> float:
        """What the instance actually bills per hour: the offer's rate plus storage for the disk we ask for. The
        first live run (December 2, 2026) billed $0.724/h on an offer listed at $0.621/h with a 120 GB disk."""
        return self.price_per_hr_usd + self.storage_cost_per_gb_month * disk_gb / 730.0

    def as_dict(self) -> dict:
        return {"instance_id": self.offer_id, "gpu_name": self.gpu_name, "gpu_ram_mb": self.gpu_ram_mb,
                "num_gpus": self.num_gpus, "cuda_version": self.cuda_version,
                "price_per_hr_usd": self.price_per_hr_usd, "reliability": self.reliability,
                "location": self.location, "inet_down_mbps": round(self.inet_down_mbps)}

    def estimate_usd(self, minutes: float, gb_in: float = 0.0, gb_out: float = 0.0, disk_gb: float = 0.0) -> float:
        """Hourly rate (with disk storage) times the estimated duration, plus the host's bandwidth charges."""
        return round(self.hourly_with_disk(disk_gb) * minutes / 60 + gb_in * self.inet_down_cost_per_gb
                     + gb_out * self.inet_up_cost_per_gb, 4)


class VastClient:
    def __init__(self, api_key: str, client: httpx.Client | None = None, base_url: str = BASE_URL):
        if not api_key:
            raise VastError("vastai_not_configured", "No Vast.ai API key is set (Admin secret VASTAI_API_KEY).")
        self._key = api_key
        self.base = base_url.rstrip("/")
        # The instance list lives under /api/v1 since Vast retired the v0 list; every other call stays on v0.
        self.base_v1 = self.base[:-3] + "/v1" if self.base.endswith("/v0") else self.base
        self.http = client or httpx.Client(timeout=60)

    def _call(self, method: str, path: str, base: str | None = None, **kw) -> dict:
        try:
            r = self.http.request(method, f"{base or self.base}{path}",
                                  headers={"Authorization": f"Bearer {self._key}"}, **kw)
        except httpx.HTTPError as exc:
            raise VastError("vastai_unavailable", f"Vast.ai did not answer ({type(exc).__name__}).") from exc
        if r.status_code in (401, 403):
            raise VastError("vastai_invalid_key", "Vast.ai rejected the API key.")
        if r.status_code == 405 and method == "PUT":
            return self._call("POST", path, base=base, **kw)
        if r.status_code >= 400:
            raise VastError("vastai_unavailable", f"Vast.ai answered HTTP {r.status_code} for {path.split('/')[1]}.")
        return r.json() if r.content else {}

    def search_offers(self, min_vram_mb: int, min_cuda: float = 12.8, limit: int = 3,
                      gpu_names: list[str] | None = None, min_reliability: float = 0.0, min_disk_gb: float = 0.0,
                      verified_only: bool = False, min_inet_down_mbps: float = 0.0) -> list[VastOffer]:
        """v1 9.5: gpu_ram >= min_vram, cuda >= min_cuda, rentable, cheapest first. The optional filters narrow the
        search to hosts worth renting for H3 (the measured GPU, reliable, verified, enough disk)."""
        body = {"gpu_ram": {"gte": int(min_vram_mb)}, "cuda_max_good": {"gte": min_cuda},
                "rentable": {"eq": True}, "type": "ondemand", "order": [["dph_total", "asc"]], "limit": limit}
        if gpu_names:
            body.update(gpu_name={"in": list(gpu_names)}, num_gpus={"eq": 1})
        if min_reliability:
            body["reliability"] = {"gte": min_reliability}
        if min_disk_gb:
            body["disk_space"] = {"gte": min_disk_gb}
        if verified_only:
            body["verified"] = {"eq": True}
        if min_inet_down_mbps:
            # A host with a slow or broken network never finishes its own setup (fifth live run: DNS failures, SSH
            # never opened) and makes a 50 GB job slow and costly.
            body["inet_down"] = {"gte": float(min_inet_down_mbps)}
        offers = self._call("POST", "/bundles/", json=body).get("offers") or []
        return [VastOffer(offer_id=str(o["id"]), gpu_name=str(o.get("gpu_name", "")),
                          gpu_ram_mb=int(o.get("gpu_ram") or 0), num_gpus=int(o.get("num_gpus") or 1),
                          cuda_version=str(o.get("cuda_max_good", "")), price_per_hr_usd=float(o.get("dph_total") or 0),
                          reliability=float(o.get("reliability2", o.get("reliability", 0)) or 0),
                          inet_up_cost_per_gb=float(o.get("inet_up_cost") or 0),
                          inet_down_cost_per_gb=float(o.get("inet_down_cost") or 0),
                          disk_gb=float(o.get("disk_space") or 0), location=str(o.get("geolocation") or ""),
                          storage_cost_per_gb_month=float(o.get("storage_cost") or 0),
                          inet_down_mbps=float(o.get("inet_down") or 0), inet_up_mbps=float(o.get("inet_up") or 0))
                for o in offers[:limit]]

    def create_instance(self, offer_id: str, image: str, disk_gb: int, onstart: str = "", label: str = "") -> str:
        body = {"image": image, "disk": disk_gb, "runtype": "ssh_direct", "onstart": onstart, "label": label}
        out = self._call("PUT", f"/asks/{offer_id}/", json=body)
        if not out.get("success", True) or not out.get("new_contract"):
            raise VastError("vastai_unavailable", "Vast.ai did not rent the offer (it may have been taken).")
        return str(out["new_contract"])

    def show_instance(self, instance_id: str) -> dict:
        return self._call("GET", f"/instances/{instance_id}/").get("instances") or {}

    def list_instances(self) -> list[dict]:
        """Every instance on the account, in any state. Anything listed here is costing money (storage at least).

        Reads every page of GET /api/v1/instances/. A list that cannot be read whole raises VastError, so the reap,
        the banner and the destroy check never treat a partial list as an empty account."""
        instances: list[dict] = []
        token = None
        for _ in range(LIST_MAX_PAGES):
            params = {"limit": LIST_PAGE_SIZE}
            if token:
                params["after_token"] = token
            out = self._call("GET", "/instances/", base=self.base_v1, params=params)
            page = out.get("instances") or []
            instances.extend(page if isinstance(page, list) else [page])
            token = out.get("next_token")
            if not token:
                return instances
        raise VastError("vastai_unavailable", "Vast.ai's instance list did not end; the account was not read whole.")

    def register_account_key(self, public_key: str) -> bool:
        """Add the public key to the account if it is not there yet (Vast's docs: keys must be registered before an
        instance is created). Returns True when it was added now. Listing is best effort: its shape is undocumented
        on the pages read, so a failed or unreadable list falls through to the add call."""
        body = public_key.split()[1] if len(public_key.split()) > 1 else public_key
        try:
            listed = self._call("GET", "/ssh/")
            if body in json.dumps(listed):
                return False
        except VastError:
            pass
        self._call("POST", "/ssh/", json={"ssh_key": public_key})
        return True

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


def _default_runner(args: list[str], timeout: float | None = None):
    return subprocess.run(args, capture_output=True, text=True, timeout=timeout or 6 * 3600)


def budget_runner(run: "Runner", started: float, dph: float, budget_usd: float) -> "Runner":
    """Wrap a runner so every command stops when the spend cap would be reached: the time left is
    (budget / hourly rate) minus the time already used. Raises vastai_budget_exceeded."""
    import inspect

    try:
        takes_timeout = "timeout" in inspect.signature(run).parameters
    except (TypeError, ValueError):
        takes_timeout = False

    def guarded(args: list[str]):
        left = budget_usd / max(dph, 1e-6) * 3600 - (time.time() - started)
        if left <= 0:
            raise VastError("vastai_budget_exceeded", f"The ${budget_usd:.2f} spend cap was reached.")
        try:
            return run(args, timeout=left) if takes_timeout else run(args)
        except subprocess.TimeoutExpired as exc:
            raise VastError("vastai_budget_exceeded", f"The ${budget_usd:.2f} spend cap was reached.") from exc
    return guarded


def ssh_target(inst: dict, key_path: str) -> "SshTarget":
    """Direct SSH (public IP and the mapped port 22) when the instance exposes it; otherwise Vast's SSH proxy. Direct
    matters for multi-gigabyte rsync: the proxy is slower."""
    try:
        port = int((inst.get("ports") or {})["22/tcp"][0]["HostPort"])
        if inst.get("public_ipaddr"):
            return SshTarget(host=str(inst["public_ipaddr"]).strip(), port=port, key_path=key_path)
    except (KeyError, IndexError, TypeError, ValueError):
        pass
    return SshTarget(host=inst["ssh_host"], port=int(inst["ssh_port"]), key_path=key_path)


def ssh_targets(inst: dict, key_path: str) -> list["SshTarget"]:
    """Every way in, best first: direct SSH, then Vast's proxy."""
    first = ssh_target(inst, key_path)
    out = [first]
    if inst.get("ssh_host") and inst.get("ssh_port") and first.host != inst["ssh_host"]:
        out.append(SshTarget(host=inst["ssh_host"], port=int(inst["ssh_port"]), key_path=key_path))
    return out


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


def push(target: SshTarget, local_paths: list[str], remote_dir: str, run: Runner = _default_runner,
         excludes: tuple[str, ...] = ()) -> Transfer:
    """rsync to the instance; size and duration are logged (6.4 step 5)."""
    t0 = time.time()
    run([*target.ssh_base(), f"mkdir -p {shlex.quote(remote_dir)}"])
    flags = [f"--exclude={e}" for e in excludes]
    for p in local_paths:
        r = run(["rsync", "-a", "--partial", *flags, "-e", target.rsync_shell(), p,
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


def wait_for_ssh(targets: "SshTarget | list[SshTarget]", run: Runner = _default_runner, timeout_s: float = 300,
                 poll_s: float = 10, sleep: Callable[[float], None] = time.sleep) -> "tuple[SshTarget, int]":
    """An instance can report `running` before its SSH server accepts connections: the host installs and starts SSH
    inside the container after it starts (fourth live run, December 2, 2026: "Connection refused" 40 seconds in), and
    a host with a broken network never gets there (fifth run). ssh exits 255 for its own connection and authentication
    errors, so each round tries every target (direct first, then the proxy) and retries on 255 until the window
    closes. Returns the target that answered and the number of rounds."""
    targets = targets if isinstance(targets, list) else [targets]
    deadline = time.monotonic() + timeout_s
    rounds = 0
    while True:
        rounds += 1
        for target in targets:
            base = target.ssh_base()
            r = run([*base[:-1], "-o", "ConnectTimeout=10", base[-1], "true"])
            if r.returncode != 255:
                return target, rounds
        if time.monotonic() > deadline:
            tail = (r.stderr or "").strip().splitlines()[-1:]
            raise VastError("vastai_instance_failed",
                            "The host never opened SSH (its own setup did not finish), so the instance was not "
                            "usable. Pick another offer. " + " ".join(tail)[:200])
        sleep(poll_s)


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
