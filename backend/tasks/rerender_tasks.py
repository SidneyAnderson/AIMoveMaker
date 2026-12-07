"""Incremental re-render: wait for the shot jobs, then queue the export re-assembly (CPU, default queue)."""
from loguru import logger

from backend.celery_app import celery_app
from backend.services import incremental_render as inc

POLL_S = 15
MAX_POLLS = 12 * 60 * 4  # twelve hours of shot renders


@celery_app.task(name="rerender.finalize", queue="default", bind=True, max_retries=MAX_POLLS)
def finalize_rerender_task(self, project_id: str) -> dict:
    from backend.tasks.h3_tasks import _session

    with _session() as session:
        plan = inc.finalize_plan(session, project_id)
        session.commit()
    if plan.get("status") == "rendering_shots":
        raise self.retry(countdown=POLL_S)
    logger.info(f"Re-render plan for project {project_id}: {plan.get('status')}")
    return {"status": plan.get("status"), "render_job_id": plan.get("render_job_id")}
