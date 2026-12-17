"""An idle GPU worker frees its loaded models (December 17, 2026: the H3-Image model held 24.75 GB until a restart)."""
import sys
from types import SimpleNamespace

from backend.gpu_idle import IdleRelease, release_loaded_models


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


class Timers:
    """Stands in for threading.Timer: records each timer; the test fires it."""

    def __init__(self):
        self.made = []

    def __call__(self, interval, fn):
        timer = SimpleNamespace(interval=interval, fn=fn, cancelled=False, started=False, daemon=False)
        timer.cancel = lambda: setattr(timer, "cancelled", True)
        timer.start = lambda: setattr(timer, "started", True)
        self.made.append(timer)
        return timer


def _idle(idle_s=300):
    clock, timers, released = Clock(), Timers(), []
    idle = IdleRelease(idle_s, release=lambda: released.append(1) or ["H3 video runtime"], clock=clock,
                       timer_factory=timers)
    return idle, clock, timers, released


def test_the_models_are_freed_after_the_idle_time():
    idle, clock, timers, released = _idle()
    idle.task_started()
    idle.task_ended()
    assert timers.made[-1].started and timers.made[-1].interval == 300
    clock.t += 300
    assert timers.made[-1].fn() == ["H3 video runtime"] and released == [1]


def test_a_new_job_cancels_the_release():
    idle, clock, timers, released = _idle()
    idle.task_started()
    idle.task_ended()
    first = timers.made[-1]
    idle.task_started()
    assert first.cancelled
    clock.t += 600
    assert idle.release_if_idle() == [] and released == []  # a job is running: never free its model


def test_a_timer_that_fires_early_frees_nothing():
    idle, clock, timers, released = _idle()
    idle.task_started()
    idle.task_ended()
    clock.t += 100
    assert idle.release_if_idle() == [] and released == []


def test_zero_keeps_the_models_loaded():
    idle, clock, timers, released = _idle(idle_s=0)
    idle.task_started()
    idle.task_ended()
    assert timers.made == []


def test_a_failed_release_does_not_stop_the_worker():
    clock, timers = Clock(), Timers()

    def broken():
        raise RuntimeError("CUDA error")

    idle = IdleRelease(300, release=broken, clock=clock, timer_factory=timers)
    idle.task_started()
    idle.task_ended()
    clock.t += 300
    assert idle.release_if_idle() == []


def test_release_frees_the_warm_video_runtime_and_the_image_models(monkeypatch):
    calls = []
    worker = SimpleNamespace(_WARM={"rt": object()}, unload_warm=lambda: calls.append("video"))
    pipeline = SimpleNamespace(_pipe=None, unload=lambda: calls.append("image"))
    images = SimpleNamespace(get_image_pipeline=lambda: pipeline)
    manager = SimpleNamespace(get_model_manager=lambda: SimpleNamespace(resident_key=lambda: ("h3_image", "bf16"),
                                                                         release_all=lambda: calls.append("mm")))
    monkeypatch.setitem(sys.modules, "backend.engines.h3_worker", worker)
    monkeypatch.setitem(sys.modules, "backend.pipelines.image", images)
    monkeypatch.setitem(sys.modules, "backend.model_manager", manager)
    assert release_loaded_models() == ["H3 video runtime", "image pipeline"]
    assert calls == ["video", "image"]


def test_a_worker_that_loaded_nothing_imports_nothing(monkeypatch):
    for name in ("backend.engines.h3_worker", "backend.pipelines.image", "backend.model_manager"):
        monkeypatch.delitem(sys.modules, name, raising=False)
    assert release_loaded_models() == []
    assert "backend.engines.h3_worker" not in sys.modules and "backend.pipelines.image" not in sys.modules
