"""Vast.ai burst for H3 jobs (v1 PRD 6.4 routing flow and 9.5 lifecycle; Phase 5).

create instance -> wait until running -> attach the Admin's SSH key -> transfer code, model files and inputs ->
run `backend.remote_run` over SSH -> transfer outputs back -> apply the result -> destroy the instance. The instance is
destroyed on success and on failure; there is no automatic Vast.ai retry. Transfer sizes and durations, the
instance id, specs, the estimated and the actual cost are logged and stored on the Job.
"""
import json
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from loguru import logger
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.celery_app import celery_app
from backend.config import get_settings
from backend.integrations import vastai_vm as vm
from backend.remote_run import dict_to_row, row_to_dict

REPO_ROOT = Path(__file__).resolve().parents[2]
# The H3 text encoder and transformers run from the NVFP4 checkpoints, so their bf16 weights (187 GB) never travel.
H3_MODEL_EXCLUDES = ("transformer/*.safetensors", "transformer_ref/*.safetensors", "text_encoder/*.safetensors",
                     "assets/*", "docs/*")
# What the instance fetches from Hugging Face is an allow-list: the Diffusers layout at the top of the repository.
# The repository is about 500 GB and also holds FL2VA/ and Ref2VA/ folders in the native format (144 GB each), which a
# deny-list alone let through on the eighth live run. With these patterns the download is about 11 GB (the VAEs).
H3_MODEL_INCLUDES = ("model_index.json", "modular_model_index.json", "scheduler/*", "audio_scheduler/*",
                     "tokenizer/*", "processor/*", "vae/*", "audio_vae/*", "text_encoder/*", "transformer/*",
                     "transformer_ref/*")


def _now():
    return datetime.now(timezone.utc)


def h3_hf_download_command(repo: str, root: str) -> str:
    """The instance fetches the H3 files that are not uploaded (VAEs, tokenizer, configs) straight from Hugging Face.
    Each pattern needs its own flag: with one flag and several values the CLI reads the rest as file names to
    download, ignores the exclude, and fetches exactly the 125 GB that must be left out (third live run, December 2,
    2026)."""
    incl = " ".join(f"--include '{i}'" for i in H3_MODEL_INCLUDES)
    excl = " ".join(f"--exclude '{e}'" for e in H3_MODEL_EXCLUDES)
    return f"hf download {repo} --local-dir {root}/h3_model {incl} {excl} --quiet"


def build_payload(session: Session, job_id: str, family: str, operation: str, request: dict, remote_root: str
                  ) -> tuple[dict, list[tuple[str, str]]]:
    """Snapshot the rows the job needs, with every file path mapped to the instance. Returns (payload, files) where
    files are (local path, remote dir) pairs to transfer."""
    from backend.models.asset import Asset
    from backend.models.job import Job
    from backend.models.lora_registry import LoRARegistry
    from backend.models.model_registry import ModelRegistry
    from backend.models.project import Project
    from backend.models.timeline import Timeline
    from backend.models.track import Track
    from backend.models.video_clip import VideoClip
    from backend.models.workflow_profile import WorkflowProfile

    files: list[tuple[str, str]] = []

    def remap(local: str | None, n: int) -> str | None:
        if not local:
            return local
        remote_dir = f"{remote_root}/files/{n}"
        files.append((local, remote_dir))
        return f"{remote_dir}/{Path(local).name}"

    job = session.get(Job, job_id)
    project = session.get(Project, job.project_id)
    clip = session.get(VideoClip, request.get("clip_id")) if request.get("clip_id") else None
    rows: dict[str, list] = {"projects": [row_to_dict(project)], "jobs": [row_to_dict(job)]}
    if project.workflow_profile_id:
        rows["workflow_profiles"] = [row_to_dict(session.get(WorkflowProfile, project.workflow_profile_id))]
    if clip:
        track = session.get(Track, clip.track_id)
        rows["tracks"] = [row_to_dict(track)]
        rows["timelines"] = [row_to_dict(session.get(Timeline, track.timeline_id))]
        rows["video_clips"] = [row_to_dict(clip)]
    n = 0
    asset_ids = {request.get(k) for k in ("source_asset_id", "first_frame_asset_id", "last_frame_asset_id")}
    asset_ids |= set(request.get("reference_asset_ids") or [])
    asset_ids |= {request.get("options", {}).get(k) for k in ("voice_reference_asset_id", "force_audio_asset_id")}
    rows["assets"] = []
    for aid in sorted(a for a in asset_ids if a):
        a = session.get(Asset, aid)
        if a is not None:
            d = row_to_dict(a)
            n += 1
            d["storage_path"] = remap(a.storage_path, n)
            rows["assets"].append(d)
    rows["model_registry"] = []
    # Only the checkpoints this job's route loads: the text encoder and one generator (18 GB each). Sending every
    # variant and partition would upload about 93 GB for nothing.
    from backend.pipelines.adapters import ShotRequest, get_adapter, parse_core_operation

    trace = get_adapter(family).plan(parse_core_operation(operation), ShotRequest(**request))
    keys = {"minimax_h3_text_encoder", "minimax_h3_video_vae", "minimax_h3_audio_vae"}
    if trace.partition:
        keys.add(f"minimax_h3_{trace.base_variant}_{trace.partition}")
    for row in session.execute(select(ModelRegistry).where(ModelRegistry.machine_key.in_(keys))).scalars():
        d = row_to_dict(row)
        if row.is_active and row.role in ("generator", "text_encoder") and row.storage_path:
            n += 1
            d["storage_path"] = remap(row.storage_path, n)
        rows["model_registry"].append(d)
    rows["lora_registry"] = []
    for entry in request.get("lora_stack") or []:
        lora = session.get(LoRARegistry, entry.get("lora_id"))
        if lora is not None:
            d = row_to_dict(lora)
            n += 1
            d["storage_path"] = remap(lora.storage_path, n)
            rows["lora_registry"].append(d)
    payload = {"job_id": job_id, "family": family, "operation": operation, "request": request, "rows": rows,
               "remote_root": remote_root, "h3_model_dir": f"{remote_root}/h3_model"}
    return payload, files


def apply_result(session: Session, job_id: str, result: dict, remote_storage: str, local_dir: Path) -> list[str]:
    """Copy the remote run's outcome into the local database with local file paths."""
    from backend.models.asset import Asset
    from backend.models.job import Job
    from backend.models.video_clip import VideoClip

    ids = []
    for d in result["assets"]:
        rel = Path(d["storage_path"]).relative_to(remote_storage)
        d = {**d, "storage_path": str(local_dir / rel)}
        session.add(dict_to_row(Asset, d))
        ids.append(d["id"])
    session.flush()
    if result.get("clip"):
        clip = session.get(VideoClip, result["clip"]["id"])
        for k in ("output_asset_id", "preview_asset_ids", "preview_seed_base", "promoted_preview_index", "mode",
                  "overlap_frames", "params", "stage2_seed", "render_state", "stale"):
            setattr(clip, k, result["clip"].get(k))
    job = session.get(Job, job_id)
    remote_job = result["job"]
    job.route_trace = remote_job.get("route_trace")
    job.vram_actual_mb = remote_job.get("vram_actual_mb")
    job.status = remote_job.get("status")
    job.error_code, job.error_msg = remote_job.get("error_code"), remote_job.get("error_msg")
    job.progress_pct = remote_job.get("progress_pct") or job.progress_pct
    return ids


def execute_vast_job(session: Session, job_id: str, family: str, operation: str, request: dict, offer_id: str,
                     client: vm.VastClient | None = None, run: vm.Runner | None = None,
                     sleep: Callable[[float], None] = time.sleep, publish: Callable | None = None,
                     budget_usd: float | None = None) -> dict:
    from backend import secrets_store
    from backend.models.job import Job

    s = get_settings()
    budget = float(budget_usd if budget_usd is not None else s.VASTAI_MAX_USD_PER_JOB)
    job = session.get(Job, job_id)
    run = run or vm._default_runner
    if client is None:
        key, _ = secrets_store.resolve("VASTAI_API_KEY", None)
        client = vm.VastClient(key or "")
    key_path = s.VASTAI_SSH_KEY_PATH
    job.status, job.started_at = "running", _now()
    session.commit()
    instance_id, started, dph, log = None, None, 0.0, {"offer_id": offer_id}
    try:
        if not key_path or not Path(key_path).exists() or not Path(key_path + ".pub").exists():
            raise vm.VastError("vastai_not_configured", "The Vast.ai SSH key (VASTAI_SSH_KEY_PATH) is not set up.")
        public_key = Path(key_path + ".pub").read_text().strip()
        try:
            log["account_key_added"] = client.register_account_key(public_key)
        except vm.VastError as exc:   # the per-instance attach below may still be enough
            log["account_key_added"] = f"failed: {exc.error_code}"
        instance_id = client.create_instance(offer_id, s.VASTAI_IMAGE, s.VASTAI_DISK_GB, s.VASTAI_ONSTART,
                                             label=f"aimm-{job_id[:8]}")
        started = time.time()  # billing starts when the instance is created, not when it is ready
        job.vastai_instance_id = instance_id
        session.commit()
        inst = client.wait_running(instance_id, timeout_s=s.VASTAI_START_TIMEOUT_S, sleep=sleep)
        dph = float(inst.get("dph_total") or 0)
        log.update(instance_id=instance_id, gpu_name=inst.get("gpu_name"), num_gpus=inst.get("num_gpus"),
                   dph_total=dph, budget_usd=budget)
        run = vm.budget_runner(run, started, dph, budget)  # every remote step stops at the spend cap
        # The key registered on the account is installed by the host when the instance is created, so the
        # per-instance attach is only a fallback: when the account key could not be registered, or as a second
        # chance after the first wait fails. (On the sixth and seventh live runs the SSH server refused the key with
        # "bad ownership or modes for file /root/.ssh/authorized_keys" with and without the attach; the start
        # script's repair of that file is what fixed it.)
        account_key_ok = log.get("account_key_added") in (True, False)
        if not account_key_ok:
            client.attach_ssh_key(instance_id, public_key)
            log["instance_key_attach"] = "used (account key not registered)"
        root = s.VASTAI_REMOTE_ROOT
        # Non-interactive SSH does not load the image's conda PATH, so every command sets it.
        path = f"export PATH={s.VASTAI_REMOTE_PATH}:$PATH && " if s.VASTAI_REMOTE_PATH else ""
        targets = vm.ssh_targets(inst, key_path)
        try:
            target, log["ssh_tries"] = vm.wait_for_ssh(targets, run, timeout_s=s.VASTAI_SSH_WAIT_S, sleep=sleep)
        except vm.VastError:
            if not account_key_ok:
                raise
            try:
                client.attach_ssh_key(instance_id, public_key)
            except vm.VastError as exc:
                log["instance_key_attach"] = f"failed: {exc.error_code}"
                raise
            log["instance_key_attach"] = "used (second chance)"
            target, log["ssh_tries"] = vm.wait_for_ssh(targets, run, timeout_s=min(120, s.VASTAI_SSH_WAIT_S),
                                                       sleep=sleep)
        log["ssh"] = "direct" if target.host != inst.get("ssh_host") else "proxy"
        # Wait for the onstart script (ffmpeg, rsync) to finish.
        vm.remote_command(target, "for i in $(seq 1 180); do test -f /root/.aimm_ready && exit 0; sleep 5; done; "
                                  "exit 1", run)
        payload, files = build_payload(session, job_id, family, operation, request, root)
        with tempfile.TemporaryDirectory() as tmp:
            pfile = Path(tmp) / "payload.json"
            pfile.write_text(json.dumps(payload, default=str))
            code = vm.push(target, [str(REPO_ROOT / "backend"), str(REPO_ROOT / "requirements")], root, run,
                           excludes=("__pycache__", "tests", "*.pyc"))
            t_env = time.time()
            # The instance is disposable and its image marks the system Python as externally managed (PEP 668), so
            # the install is allowed explicitly (first live run, December 2, 2026).
            vm.remote_command(target, f"{path}cd {root} && PIP_BREAK_SYSTEM_PACKAGES=1 PIP_ROOT_USER_ACTION=ignore "
                                      f"{s.VASTAI_REMOTE_PYTHON} -m pip install -q "
                                      f"--extra-index-url https://download.pytorch.org/whl/cu128 "
                                      f"-r requirements/h3.txt", run)
            # Fail fast and cheaply: prove the environment imports the whole job path before any large transfer.
            vm.remote_command(target, f"{path}cd {root} && {s.VASTAI_REMOTE_PYTHON} -c \"import backend.remote_run, "
                                      f"diffusers, transformers, av, modelopt.torch.opt, torch; "
                                      f"from diffusers.modular_pipelines.minimax_h3 import MiniMaxH3ImageReference; "
                                      f"assert torch.cuda.is_available()\"", run)
            log["env_setup_s"] = round(time.time() - t_env, 1)
            if s.VASTAI_H3_MODEL_SOURCE == "hf":
                t_hf = time.time()
                vm.remote_command(target, f"{path}{h3_hf_download_command(s.VASTAI_H3_HF_REPO, root)}", run)
                model = vm.Transfer(paths=[])   # nothing uploaded for this part; its time is logged on its own
                log["h3_model_from_hf_s"] = round(time.time() - t_hf, 1)
            else:
                model = vm.push(target, [s.H3_MODEL_DIR.rstrip("/") + "/"], f"{root}/h3_model", run,
                                excludes=H3_MODEL_EXCLUDES)
            data = vm.Transfer(paths=[])
            for local, remote_dir in files:
                t = vm.push(target, [local], remote_dir, run)
                data.bytes += t.bytes
                data.seconds += t.seconds
            vm.push(target, [str(pfile)], root, run)
            log["transfer_up_mb"] = round((code.bytes + model.bytes + data.bytes) / 1e6, 1)
            log["transfer_up_s"] = round(code.seconds + model.seconds + data.seconds, 1)
            logger.info("Vast.ai upload done", extra=log)
            events = vm.remote_command(target, f"{path}cd {root} && PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True "
                                               f"{s.VASTAI_REMOTE_PYTHON} -m backend.remote_run "
                                               f"{root}/payload.json", run)
            for e in events:
                if e.get("event") == "progress" and publish:
                    publish(job_id, e.get("pct", 0), e.get("pct", 0), 100)
            result = next((e for e in events if e.get("event") == "result"), None)
            if result is None:
                raise vm.VastError("vastai_remote_failed", "The remote job printed no result.")
            local_dir = Path(s.STORAGE_BASE_PATH) / "vastai" / job_id
            down = vm.pull(target, result["storage_root"].rstrip("/") + "/", str(local_dir), run)
            log.update(transfer_down_mb=round(down.bytes / 1e6, 1), transfer_down_s=down.seconds)
            apply_result(session, job_id, result, result["storage_root"], local_dir)
        outcome = {"status": job.status, "instance_id": instance_id}
    except vm.VastError as exc:
        job.status, job.error_code, job.error_msg = "failed", exc.error_code, exc.message[:1000]
        outcome = {"status": "failed", "error_code": exc.error_code}
    except Exception as exc:  # noqa: BLE001
        logger.exception(f"Vast.ai job {job_id} failed")
        job.status, job.error_code, job.error_msg = "failed", "vastai_remote_failed", f"{type(exc).__name__}"[:1000]
        outcome = {"status": "failed", "error_code": "vastai_remote_failed"}
    finally:
        storage_dph = 0.0
        if instance_id:
            if not dph:
                # The instance never reached "running" (ninth live run: 40 minutes pulling the image). GPU time is
                # not billed while it loads, but its disk is, so record that instead of zero.
                try:
                    storage_dph = float(client.show_instance(instance_id).get("storage_total_cost") or 0)
                except (vm.VastError, TypeError, ValueError):
                    storage_dph = 0.0
            # An instance left on the account keeps billing storage even when stopped, so it is destroyed (never
            # stopped) and then checked against the account's instance list.
            from backend.services.paid_services import destroy_and_verify

            log["destroyed"] = destroy_and_verify(client, instance_id, sleep=sleep)
        hours = (time.time() - started) / 3600 if started else 0.0
        job.cost_actual_usd = round((dph or storage_dph) * hours, 4)
        if not dph and storage_dph:
            log["billed"] = "storage only (the instance never started)"
        log["actual_cost_usd"] = float(job.cost_actual_usd)
        job.completed_at = _now()
        job.route_trace = {**(job.route_trace or {}), "vastai": log}
        session.commit()
        logger.info("Vast.ai job finished", extra=log)
    return outcome


@celery_app.task(name="vastai.run_core_operation", queue="default")
def run_core_operation_on_vast(job_id: str, family: str, operation: str, request: dict, offer_id: str) -> dict:
    from backend.tasks.generation_tasks import _publish_progress
    from backend.tasks.h3_tasks import _session

    with _session() as session:
        return execute_vast_job(session, job_id, family, operation, request, offer_id, publish=_publish_progress)
