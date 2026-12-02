"""Tasks on the `import_cpu` queue (v1.4 QUEUE-01, QUEUE-04). They MUST NOT take the GPU mutex or use the GPU."""
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from backend.celery_app import celery_app
from backend.config import get_settings
from backend.services.library_service import run_scan_job
from backend.tasks.generation_tasks import _publish_progress


@celery_app.task(name="import.scan_library", queue="import_cpu")
def scan_library(job_id: str) -> int:
    url = get_settings().DATABASE_URL.replace("+aiosqlite", "").replace("+asyncpg", "+psycopg2")
    with Session(create_engine(url)) as session:
        return run_scan_job(session, job_id, publish=lambda j, pct, step, total: _publish_progress(j, pct, step,
                                                                                                    total))
