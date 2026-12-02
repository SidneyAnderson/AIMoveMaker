"""Send a job to Celery, refusing fast when Redis is down (PRD addendum v1.4 A4.6, A14.3).

Without this check `send_task` retries the broker connection for many seconds and the request hangs; the job row
was then committed with nothing to run it. Now the API answers 503 `redis_unavailable` and the request's
transaction rolls back, so no job row is left behind. `/api/health` reports the same check.
"""
from fastapi import status

from backend.api_errors import raise_api_error
from backend.config import get_settings


def redis_available(timeout_s: float = 0.5) -> bool:
    try:
        import redis

        client = redis.Redis.from_url(get_settings().REDIS_URL, socket_connect_timeout=timeout_s,
                                      socket_timeout=timeout_s)
        return bool(client.ping())
    except Exception:
        return False


def dispatch(task_name: str, args: list, queue: str, priority: int | None = None) -> None:
    if not redis_available():
        raise_api_error(status.HTTP_503_SERVICE_UNAVAILABLE, "redis_unavailable",
                        "The job queue (Redis) is not reachable. The job was not queued.")
    from backend.celery_app import celery_app

    kwargs = {"queue": queue, "retry": False}
    if priority is not None:
        kwargs["priority"] = priority
    celery_app.send_task(task_name, args=args, **kwargs)
