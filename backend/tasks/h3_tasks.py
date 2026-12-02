"""H3 core-operation task on the `gpu_h3` queue (v1.4 GEN-01, QUEUE-03; v1.5 B7-01).

Phase 1: the task exists so H3 jobs are routed and accounted for end to end. It takes the GPU mutex (released in
`finally`), asks the adapter to run, and records the outcome. MiniMaxH3Adapter.run() raises EngineNotReady until the
Phase 3 worker (Diffusers ModularPipeline + ModelOpt NVFP4, v1.5 B5) replaces it, so the job fails with
`engine_not_ready` instead of silently running a v1 LTX/WAN pipeline (v1.5 B1-06).
"""
from loguru import logger

from backend.celery_app import celery_app
from backend.config import get_settings
from backend.gpu_mutex import GpuMutexTimeout, gpu_mutex
from backend.pipelines.adapters import RoutingError, ShotRequest, get_adapter, parse_core_operation
from backend.tasks.generation_tasks import _publish_progress, _update_job_status


def _redis():
    import redis

    return redis.Redis.from_url(get_settings().REDIS_URL)


@celery_app.task(name="h3.run_core_operation", queue="gpu_h3", bind=True, max_retries=0)
def run_core_operation(self, job_id: str, family: str, operation: str, request: dict) -> dict:
    settings = get_settings()
    try:
        with gpu_mutex(_redis(), holder=f"job-{job_id}", ttl_s=settings.GPU_MUTEX_TTL_S,
                       heartbeat_s=settings.GPU_MUTEX_HEARTBEAT_S, wait_s=settings.GPU_MUTEX_WAIT_S):
            _update_job_status(job_id, "running")
            _publish_progress(job_id, 0, 0, 1)
            result = get_adapter(family).run(parse_core_operation(operation), ShotRequest(**request))
            _update_job_status(job_id, "done", progress_pct=100, route_trace=result.trace.to_dict())
            _publish_progress(job_id, 100, 1, 1)
            return {"status": "done", "outputs": result.output_asset_ids}
    except GpuMutexTimeout as exc:
        _update_job_status(job_id, "failed", error_code=exc.error_code, error_msg=str(exc)[:1000])
    except RoutingError as exc:
        _update_job_status(job_id, "failed", error_code=exc.error_code, error_msg=exc.message[:1000])
    except Exception as exc:  # noqa: BLE001
        logger.exception(f"H3 job {job_id} failed")
        _update_job_status(job_id, "failed", error_code="runtime_load_failed", error_msg=str(exc)[:1000])
    return {"status": "failed"}
