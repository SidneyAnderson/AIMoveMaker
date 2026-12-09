"""Import Model and library tasks.

`import.*` tasks run on `import_cpu` and MUST NOT take the GPU mutex or use the GPU (QUEUE-04). The safety gate's
sample render is a separate `h3.import_safety_gate` task on `gpu_h3` that takes the mutex (IMPORT-10, QUEUE-03).
"""
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from backend.celery_app import celery_app
from backend.config import get_settings
from backend.services.library_service import run_scan_job
from backend.tasks.generation_tasks import _publish_progress


def _session() -> Session:
    url = get_settings().DATABASE_URL.replace("+aiosqlite", "").replace("+asyncpg", "+psycopg2")
    return Session(create_engine(url))


def _publish(job_id, pct, step, total):
    _publish_progress(job_id, pct, step, total)


@celery_app.task(name="import.scan_library", queue="import_cpu")
def scan_library(job_id: str) -> int:
    with _session() as session:
        return run_scan_job(session, job_id, publish=_publish)


@celery_app.task(name="import.run_import", queue="import_cpu")
def run_import(import_id: str) -> str:
    from backend.importer.pipeline import run_import as body

    def dispatch_gate(iid: str) -> None:
        celery_app.send_task("h3.import_safety_gate", args=[iid], queue="gpu_h3", priority=6)

    from backend.models.model_import import ModelImport
    from backend.services.job_progress import job_progress

    with _session() as session:
        job_id = session.get(ModelImport, import_id).job_id
        # Stage labels for the Hugging Face download (bytes so far of the total) show in the import list.
        with job_progress(job_id):
            return body(session, import_id, publish=_publish, dispatch=dispatch_gate)


@celery_app.task(name="h3.import_safety_gate", queue="gpu_h3")
def import_safety_gate(import_id: str) -> bool:
    import redis

    from backend.gpu_mutex import GpuMutexTimeout, gpu_mutex
    from backend.importer.pipeline import _fail, run_safety_gate
    from backend.models.job import Job
    from backend.models.model_import import ModelImport

    from backend.services.job_progress import job_progress

    s = get_settings()
    with _session() as session:
        job_id = session.get(ModelImport, import_id).job_id
        try:
            with gpu_mutex(redis.Redis.from_url(s.REDIS_URL), holder=f"import-{import_id}", ttl_s=s.GPU_MUTEX_TTL_S,
                           heartbeat_s=s.GPU_MUTEX_HEARTBEAT_S, wait_s=s.GPU_MUTEX_WAIT_S):
                # Stage label, step counter and heartbeat for the gate (the import list shows the job's progress).
                with job_progress(job_id):
                    return run_safety_gate(session, import_id, publish=_publish)
        except GpuMutexTimeout as exc:
            imp = session.get(ModelImport, import_id)
            _fail(session, imp, session.get(Job, imp.job_id), exc.error_code, str(exc), _publish)
            return False
