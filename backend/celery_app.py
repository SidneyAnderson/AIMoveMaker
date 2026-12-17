"""Celery application configuration."""
import os

# v1.6 C16: must be set before the worker's first CUDA allocation (see backend/model_manager.py).
os.environ.setdefault("PYTORCH_CUDA_ALLOC_CONF", "expandable_segments:True")

from celery import Celery  # noqa: E402

from backend.config import get_settings

settings = get_settings()

celery_app = Celery(
    "aimoviemaker",
    broker=settings.REDIS_URL,
    backend=settings.REDIS_URL,
)

celery_app.conf.update(
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    timezone="UTC",
    enable_utc=True,
    task_track_started=True,
    task_acks_late=True,
    worker_prefetch_multiplier=1,
    # Priority queuing
    task_default_queue="default",
    task_queues={
        "high": {"exchange": "high", "routing_key": "high"},
        "medium": {"exchange": "medium", "routing_key": "medium"},
        "default": {"exchange": "default", "routing_key": "default"},
        "low": {"exchange": "low", "routing_key": "low"},
        # Engine queues (v1.4 QUEUE-01 as amended by v1.5 B7-01: gpu_ltx and gpu_wan removed).
        # GPU queues are consumed by workers in .venvs/<engine> and take the GPU mutex (QUEUE-03).
        "gpu_h3": {"exchange": "gpu_h3", "routing_key": "gpu_h3"},
        "gpu_audio": {"exchange": "gpu_audio", "routing_key": "gpu_audio"},
        "import_cpu": {"exchange": "import_cpu", "routing_key": "import_cpu"},
    },
    task_routes={
        "h3.*": {"queue": "gpu_h3"},
        "import.*": {"queue": "import_cpu"},
    },
    task_default_priority=5,
    task_queue_max_priority=10,
)

# Auto-discover task modules
celery_app.autodiscover_tasks(["backend.tasks"])
celery_app.conf.imports = ("backend.tasks.generation_tasks", "backend.tasks.h3_tasks", "backend.tasks.import_tasks",
                          "backend.tasks.audio_tasks", "backend.tasks.finishing_tasks",
                          "backend.tasks.vastai_tasks", "backend.tasks.rerender_tasks")

# Live progress: a heartbeat thread per running task that carries a job id, so the progress bar can tell a slow
# render from a stalled one (last_progress_at on the Job row).
try:
    from backend.services.job_progress import install_celery_heartbeats

    install_celery_heartbeats(celery_app)
except Exception as exc:  # noqa: BLE001 - progress reporting must never stop the worker from starting
    from loguru import logger as _logger

    _logger.warning(f"Could not install job progress heartbeats: {exc}")

# Free the GPU after GPU_IDLE_RELEASE_S with no task in this worker (an idle app must not hold the card).
try:
    from backend.config import get_settings as _get_settings
    from backend.gpu_idle import install_idle_release

    install_idle_release(celery_app, _get_settings().GPU_IDLE_RELEASE_S)
except Exception as exc:  # noqa: BLE001 - must never stop the worker from starting
    from loguru import logger as _logger

    _logger.warning(f"Could not install the idle GPU release: {exc}")
