"""Free the GPU when a worker has been idle for a while (December 17, 2026).

A GPU worker keeps its last model loaded between jobs, so the next shot or still of the same kind starts warm: the H3
video runtime (`h3_worker._WARM`, B5-06) and the model manager's resident group behind the image pipeline (an H3-Image
still held 24.75 GB of VRAM). Nothing released them while the worker sat idle, so the card stayed taken until the app
restarted, which blocks other programs on the owner's PC (ComfyUI, a Phase 0 run).

`IdleRelease` counts the tasks running in this worker process. When the last one ends it starts a timer; if no task
has started when it fires (`GPU_IDLE_RELEASE_S`, default 300 s; 0 turns it off), it frees both caches. A task that
starts while a release is running waits for it (one lock), so a model is never freed under a job.
"""
from __future__ import annotations

import sys
import threading
import time
from typing import Callable

from loguru import logger


def release_loaded_models() -> list[str]:
    """Free what this worker process holds on the GPU. Only modules it already imported are touched, so a CPU worker
    loads nothing. Returns what was released."""
    released = []
    worker = sys.modules.get("backend.engines.h3_worker")
    if worker is not None and worker._WARM.get("rt") is not None:
        worker.unload_warm()
        released.append("H3 video runtime")
    images = sys.modules.get("backend.pipelines.image")
    manager = sys.modules.get("backend.model_manager")
    held = manager is not None and manager.get_model_manager().resident_key() is not None
    if images is not None and (held or getattr(images.get_image_pipeline(), "_pipe", None) is not None):
        images.get_image_pipeline().unload()
        released.append("image pipeline")
    elif held:
        manager.get_model_manager().release_all()
        released.append("resident models")
    return released


class IdleRelease:
    def __init__(self, idle_s: float, release: Callable[[], list[str]] = release_loaded_models,
                 clock: Callable[[], float] = time.monotonic, timer_factory=threading.Timer):
        self.idle_s = float(idle_s)
        self._release = release
        self._clock = clock
        self._timer_factory = timer_factory
        self._lock = threading.Lock()
        self._running = 0
        self._idle_since: float | None = None
        self._timer = None

    def task_started(self) -> None:
        with self._lock:  # waits out a release in progress
            self._running += 1
            self._idle_since = None
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None

    def task_ended(self) -> None:
        with self._lock:
            self._running = max(0, self._running - 1)
            if self._running or self.idle_s <= 0:
                return
            self._idle_since = self._clock()
            if self._timer is not None:
                self._timer.cancel()
            self._timer = self._timer_factory(self.idle_s, self.release_if_idle)
            self._timer.daemon = True
            self._timer.start()

    def release_if_idle(self) -> list[str]:
        with self._lock:
            self._timer = None
            if self._running or self._idle_since is None or self._clock() - self._idle_since < self.idle_s - 0.5:
                return []
            try:
                released = self._release()
            except Exception as exc:  # noqa: BLE001 - freeing memory must never take the worker down
                logger.warning(f"Could not free the GPU after {self.idle_s:.0f} s idle: {exc}")
                return []
            if released:
                logger.info(f"Idle {self.idle_s:.0f} s: freed the GPU ({', '.join(released)})")
            return released


def install_idle_release(app, idle_s: float) -> IdleRelease | None:
    """Count this worker's tasks with Celery's task_prerun / task_postrun signals."""
    if idle_s <= 0:
        return None
    from celery.signals import task_postrun, task_prerun

    idle = IdleRelease(idle_s)
    task_prerun.connect(lambda **_: idle.task_started(), weak=False, dispatch_uid="mm_gpu_idle_prerun")
    task_postrun.connect(lambda **_: idle.task_ended(), weak=False, dispatch_uid="mm_gpu_idle_postrun")
    return idle
