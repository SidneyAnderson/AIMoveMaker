"""Paid online connections: see them, terminate them, never leave one running (owner rule, December 2, 2026).

Vast.ai is the only paid service the app connects to. How it bills (docs.vast.ai, read December 2, 2026):
- GPU rental: per second while the instance is running. Not charged while it shows "loading".
- Storage: per second for as long as the instance exists, in every state except offline. A stopped instance still
  pays storage. Only destroying the instance ends it.
- Bandwidth: per byte sent or received, in any state, at the host's price.
- Credit is prepaid; spent credit is not refunded.
So the app never stops an instance: it destroys it, verifies it is gone, and reaps anything it created that no
running job owns. The UI shows a banner while any paid connection exists and offers Terminate.
"""
import time
from datetime import datetime, timezone

from loguru import logger
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.integrations import vastai_vm as vm
from backend.models.job import Job

LABEL_PREFIX = "aimm-"   # every instance the app creates carries this label (vastai_tasks)
BILLING_NOTE = ("Vast.ai bills GPU time per second while the instance is running, storage for every second the "
                "instance exists (even when stopped) and bandwidth per byte. Only destroying the instance stops the "
                "charges. This app destroys its instances when a job ends; Terminate destroys one now.")


def _client() -> vm.VastClient | None:
    from backend import secrets_store

    key, _ = secrets_store.resolve("VASTAI_API_KEY", None)
    return vm.VastClient(key) if key else None


def describe(inst: dict, job: Job | None = None, now: float | None = None) -> dict:
    """One paid connection as the UI shows it. Cost so far is an estimate: hourly rate x time since it started."""
    now = now or time.time()
    started = inst.get("start_date") or (job.started_at.timestamp() if job and job.started_at else None)
    minutes = max(0.0, (now - float(started)) / 60) if started else None
    dph = float(inst.get("dph_total") or 0)
    label = str(inst.get("label") or "")
    return {
        "service": "vastai", "instance_id": str(inst.get("id")), "label": label,
        "managed_by_app": label.startswith(LABEL_PREFIX), "status": inst.get("actual_status") or "loading",
        "gpu_name": inst.get("gpu_name"), "num_gpus": inst.get("num_gpus"), "location": inst.get("geolocation"),
        "price_per_hr_usd": round(dph, 4), "minutes": round(minutes, 1) if minutes is not None else None,
        "estimated_cost_usd": round(dph * minutes / 60, 4) if minutes is not None else None,
        "job_id": job.id if job else None, "job_status": job.status if job else None,
        # GPU time is not billed while loading; storage and bandwidth are.
        "billing_gpu": (inst.get("actual_status") == "running"),
    }


async def list_connections(db: AsyncSession) -> dict:
    client = _client()
    if client is None:
        return {"configured": False, "connections": [], "billing_note": BILLING_NOTE}
    import asyncio

    instances = await asyncio.to_thread(client.list_instances)
    ids = [str(i.get("id")) for i in instances]
    jobs = {j.vastai_instance_id: j for j in (await db.execute(
        select(Job).where(Job.vastai_instance_id.in_(ids)))).scalars().all()} if ids else {}
    return {"configured": True, "billing_note": BILLING_NOTE,
            "connections": [describe(i, jobs.get(str(i.get("id")))) for i in instances]}


def destroy_and_verify(client: vm.VastClient, instance_id: str, attempts: int = 4, sleep=time.sleep) -> bool:
    """Destroy, then confirm the instance is no longer on the account. True only when it is verifiably gone."""
    for attempt in range(attempts):
        try:
            client.destroy(instance_id)
        except vm.VastError as exc:
            logger.error(f"Destroying Vast.ai instance {instance_id} failed ({exc.error_code}), attempt {attempt + 1}.")
        try:
            if not any(str(i.get("id")) == str(instance_id) for i in client.list_instances()):
                return True
        except vm.VastError:
            pass
        sleep(3 * (attempt + 1))
    logger.error(f"Vast.ai instance {instance_id} is STILL on the account. Destroy it in the Vast.ai console.")
    return False


async def terminate(db: AsyncSession, instance_id: str) -> dict:
    """Destroy one instance now and fail the job that was using it."""
    client = _client()
    if client is None:
        raise vm.VastError("vastai_not_configured", "No Vast.ai API key is set.")
    import asyncio

    gone = await asyncio.to_thread(destroy_and_verify, client, instance_id)
    job = (await db.execute(select(Job).where(Job.vastai_instance_id == str(instance_id)))).scalars().first()
    if job is not None and job.status in ("queued", "running"):
        job.status, job.error_code = "cancelled", "vastai_terminated"
        job.error_msg = "The Vast.ai instance was terminated from the app."
        job.completed_at = datetime.now(timezone.utc)
        await db.flush()
    return {"instance_id": str(instance_id), "destroyed": gone, "job_id": job.id if job else None}


async def reap_orphans(db: AsyncSession) -> dict:
    """Destroy instances this app created (label aimm-*) that no queued or running job owns."""
    client = _client()
    if client is None:
        return {"configured": False, "destroyed": [], "kept": []}
    import asyncio

    instances = await asyncio.to_thread(client.list_instances)
    destroyed, kept = [], []
    for inst in instances:
        iid, label = str(inst.get("id")), str(inst.get("label") or "")
        if not label.startswith(LABEL_PREFIX):
            kept.append({"instance_id": iid, "reason": "not created by this app"})
            continue
        job = (await db.execute(select(Job).where(Job.vastai_instance_id == iid))).scalars().first()
        if job is not None and job.status in ("queued", "running"):
            kept.append({"instance_id": iid, "reason": f"job {job.id} is {job.status}"})
            continue
        gone = await asyncio.to_thread(destroy_and_verify, client, iid)
        destroyed.append({"instance_id": iid, "verified_gone": gone})
        logger.warning(f"Reaped orphaned Vast.ai instance {iid} (label {label}); verified gone: {gone}")
    return {"configured": True, "destroyed": destroyed, "kept": kept}
