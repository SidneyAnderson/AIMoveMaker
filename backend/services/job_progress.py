"""Live job progress: stage label, step counter, percent, ETA from step timing, and a heartbeat.

Every worker (H3 video, image stills, inpaint, face pass, Klein item edit, audio, export) reports through
`JobProgressReporter`. Each report writes the Job row (progress_pct, current_step, total_steps, eta_seconds,
progress_stage, last_progress_at) and publishes the same payload on Redis channel job:{job_id} for /ws/jobs/{job_id}.
The UI polls GET /jobs/{id}, so the DB row is the source of truth.

While a reporter is active a daemon thread touches `last_progress_at` every HEARTBEAT_S seconds, so a long model
load or a slow step still shows as alive. When the heartbeat stops (worker crashed or hung) the API marks the job
`progress_stale` once `last_progress_at` is older than JOB_PROGRESS_STALE_S.

Modular Diffusers pipelines (MiniMax H3 video, FLUX 3 Klein) have no callback_on_step_end. Their denoise loop is a
LoopSequentialPipelineBlocks whose `progress_bar()` returns a tqdm; `hook_modular_steps` swaps that method on the
loop block instances for a counting wrapper that reports every step.
"""
from __future__ import annotations

import contextvars
import json
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Callable, Iterator

from loguru import logger

HEARTBEAT_S = 15.0
DEFAULT_STALE_S = 120
CANCEL_CHECK_S = 1.0   # a running job reads its own status at most this often, at its progress reports


class JobCancelled(BaseException):
    """The user cancelled this job while it ran (DELETE /api/jobs/{id} set its row to `cancelled`). Raised at the
    job's next progress report (a stage change or a denoise step), so the render stops there instead of running to
    the end. A BaseException, like asyncio.CancelledError, so the broad `except Exception` fallbacks on the render
    path do not swallow it; each task catches it, leaves the row `cancelled` and does not retry."""

    def __init__(self, job_id: str):
        super().__init__(f"job {job_id} was cancelled")
        self.job_id = job_id

_current: contextvars.ContextVar["JobProgressReporter | None"] = contextvars.ContextVar("mm_job_progress", default=None)
_engine_lock = threading.Lock()
_engine = None


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _sync_engine():
    global _engine
    with _engine_lock:
        if _engine is None:
            from sqlalchemy import create_engine

            from backend.config import get_settings

            url = get_settings().DATABASE_URL.replace("+aiosqlite", "").replace("+asyncpg", "+psycopg2")
            kwargs: dict[str, Any] = {}
            if url.startswith("sqlite"):
                kwargs["connect_args"] = {"timeout": 30}
            _engine = create_engine(url, **kwargs)
        return _engine


def _aware(ts: datetime | None) -> datetime | None:
    if ts is None:
        return None
    return ts if ts.tzinfo is not None else ts.replace(tzinfo=timezone.utc)


def stale_after_s() -> int:
    try:
        from backend.config import get_settings

        return int(getattr(get_settings(), "JOB_PROGRESS_STALE_S", DEFAULT_STALE_S) or DEFAULT_STALE_S)
    except Exception:  # noqa: BLE001
        return DEFAULT_STALE_S


def seconds_since_progress(job, now: datetime | None = None) -> int | None:
    """Seconds since the job's last progress report or heartbeat (falls back to started_at, then queued_at)."""
    ts = _aware(getattr(job, "last_progress_at", None)) or _aware(getattr(job, "started_at", None)) \
        or _aware(getattr(job, "queued_at", None))
    if ts is None:
        return None
    return max(0, int(((now or _now()) - ts).total_seconds()))


def is_progress_stale(job, now: datetime | None = None, threshold_s: int | None = None) -> bool:
    """A running job with no heartbeat for threshold_s may be stalled. Queued and finished jobs are never stale."""
    if getattr(job, "status", None) != "running":
        return False
    age = seconds_since_progress(job, now)
    return age is not None and age >= (threshold_s if threshold_s is not None else stale_after_s())


def progress_fields(job, now: datetime | None = None) -> dict:
    """Derived fields added to the job payload for the progress bar."""
    return {
        "seconds_since_progress": seconds_since_progress(job, now),
        "progress_stale": is_progress_stale(job, now),
        "progress_stale_after_s": stale_after_s(),
        "server_time": (now or _now()).isoformat(),
    }


class JobProgressReporter:
    """Reports progress for one job. Thread-safe: step callbacks and the heartbeat thread share it."""

    def __init__(self, job_id: str, *, heartbeat_s: float = HEARTBEAT_S, db_writer: Callable[[dict], None] | None = None,
                 publisher: Callable[[dict], None] | None = None, clock: Callable[[], float] = time.monotonic,
                 is_cancelled: Callable[[], bool] | None = None):
        self.job_id = job_id
        self._is_cancelled = is_cancelled or self._read_cancelled
        self._last_cancel_check: float | None = None
        self.heartbeat_s = heartbeat_s
        self._db_writer = db_writer or self._write_db
        self._publisher = publisher or self._publish_redis
        self._clock = clock
        self._lock = threading.RLock()
        self.stage: str | None = None
        self.pct: int = 0
        self.current_step: int | None = None
        self.total_steps: int | None = None
        self.eta_seconds: int | None = None
        # Overall weighting: the current phase spans [base, base + span] percent and has `units` steps.
        self._base, self._span, self._units = 0.0, 100.0, None
        self._unit_index_offset = 0
        self._phase_started: float | None = None
        self._unit_times: list[tuple[int, float]] = []
        self._display_total: int | None = None
        self._planned = False
        self._hb_stop = threading.Event()
        self._hb_thread: threading.Thread | None = None
        self.history: list[dict] = []  # in-memory log of reports (tests)

    # --- lifecycle ----------------------------------------------------------------------------------------------
    def start_heartbeat(self) -> None:
        if self._hb_thread is not None or self.heartbeat_s <= 0:
            return
        self._hb_thread = threading.Thread(target=self._heartbeat_loop, name=f"job-progress-{self.job_id[:8]}",
                                           daemon=True)
        self._hb_thread.start()

    def stop_heartbeat(self) -> None:
        self._hb_stop.set()
        t = self._hb_thread
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=2)
        self._hb_thread = None

    def _heartbeat_loop(self) -> None:
        while not self._hb_stop.wait(self.heartbeat_s):
            try:
                self.heartbeat()
            except Exception as exc:  # noqa: BLE001
                logger.debug(f"progress heartbeat for job {self.job_id} failed: {exc}")

    def heartbeat(self) -> None:
        """Touch last_progress_at without changing the numbers."""
        self._db_writer({"last_progress_at": _now()})

    # --- cancellation -------------------------------------------------------------------------------------------
    def check_cancelled(self, *, force: bool = False) -> None:
        """Raise JobCancelled when the job's row says `cancelled`. Reads the row at most every CANCEL_CHECK_S unless
        `force`. A failed read is not a cancellation."""
        now = self._clock()
        if not force and self._last_cancel_check is not None and now - self._last_cancel_check < CANCEL_CHECK_S:
            return
        self._last_cancel_check = now
        try:
            cancelled = bool(self._is_cancelled())
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"could not read the status of job {self.job_id}: {exc}")
            return
        if cancelled:
            raise JobCancelled(self.job_id)

    def _read_cancelled(self) -> bool:
        from sqlalchemy import select
        from sqlalchemy.orm import Session

        from backend.models.job import Job

        with Session(_sync_engine()) as session:
            return session.execute(select(Job.status).where(Job.id == self.job_id)).scalar() == "cancelled"

    # --- reporting ----------------------------------------------------------------------------------------------
    def stage_update(self, stage: str, *, pct: int | None = None, reset_steps: bool = False) -> None:
        """Enter a stage (e.g. 'loading H3', 'encoding prompt', 'saving'). The percent never goes backwards.

        A planned step phase (percent range and take offsets) stays in place unless reset_steps is True. Raises
        JobCancelled first if the job was cancelled."""
        self.check_cancelled()
        with self._lock:
            prefix = self.stage.split(": ")[0] + ": " if self._planned and self.stage and ": " in self.stage else ""
            self.stage = f"{prefix}{stage}" if not stage.startswith(prefix) else stage
            if pct is not None:
                self.pct = 100 if pct >= 100 else max(self.pct, int(pct))
            if reset_steps:
                self.current_step, self.total_steps, self.eta_seconds = None, None, None
                self._units = None
                self._phase_started = None
                self._planned = False
            self._commit(status="running")

    def phase(self, stage: str, *, base: float, span: float, units: int | None = None, unit_offset: int = 0,
              total_units: int | None = None) -> None:
        """Start a stepped phase that maps step k of `units` onto [base, base + span] percent.

        `unit_offset` / `total_units` let several renders (Seed Hunter takes) share one step counter: the display
        shows unit_offset + k of total_units. Raises JobCancelled first if the job was cancelled."""
        self.check_cancelled()
        with self._lock:
            self.stage = stage
            self._base, self._span, self._units = float(base), float(span), units
            self._unit_index_offset = unit_offset
            self._display_total = total_units
            self._planned = True
            self._phase_started = self._clock()
            self._unit_times = [(0, self._phase_started)]
            self.pct = max(self.pct, int(base))
            if units:
                self.current_step = unit_offset
                self.total_steps = total_units or units
            self.eta_seconds = None
            self._commit(status="running")

    def step(self, k: int, total: int | None = None, *, stage: str | None = None) -> None:
        """One step of the current phase finished (k is 1-based within the phase). Raises JobCancelled first if the
        job was cancelled."""
        self.check_cancelled()
        with self._lock:
            if stage:
                # Keep a planned phase's prefix ("take 2/3: ", "Safety gate: ") as stage_update does.
                prefix = self.stage.split(": ")[0] + ": " if self._planned and self.stage and ": " in self.stage else ""
                self.stage = stage if stage.startswith(prefix) else f"{prefix}{stage}"
            units = total or self._units
            self._units = units
            now = self._clock()
            if self._phase_started is None:
                self._phase_started = now
                self._unit_times = [(0, now)]
            self._unit_times.append((k, now))
            if units:
                frac = min(1.0, max(0.0, k / units))
                pct = int(round(self._base + self._span * frac))
                # keep the bar monotonic: a retried denoise (OOM retry) restarts the count but not the bar
                self.pct = min(99, max(self.pct, pct))
                offset = self._unit_index_offset
                self.current_step = offset + k
                self.total_steps = getattr(self, "_display_total", None) or units
                self.eta_seconds = self._eta(k, units)
            self._commit(status="running")

    def _eta(self, k: int, units: int) -> int | None:
        times = self._unit_times
        if len(times) < 2 or k <= 0:
            return None
        # Use the most recent window so a slow first step (compile, cache warm-up) does not dominate.
        window = times[-6:]
        (k0, t0), (k1, t1) = window[0], window[-1]
        if k1 <= k0 or t1 <= t0:
            return None
        per_step = (t1 - t0) / (k1 - k0)
        remaining_units = max(0, units - k)
        # other takes after this one, when takes share the counter
        display_total = getattr(self, "_display_total", None)
        if display_total and self.current_step is not None:
            remaining_units = max(remaining_units, display_total - self.current_step)
        return int(round(per_step * remaining_units))

    def finish(self, status: str = "done", stage: str | None = None) -> None:
        with self._lock:
            if status == "done":
                self.pct = 100
                self.stage = stage or "done"
                if self.total_steps:
                    self.current_step = self.total_steps
            else:
                self.stage = stage or status
            self.eta_seconds = 0 if status == "done" else None
            self._commit(status=status)

    # --- persistence --------------------------------------------------------------------------------------------
    def snapshot(self, status: str = "running") -> dict:
        return {
            "job_id": self.job_id,
            "progress_pct": int(self.pct),
            "current_step": self.current_step,
            "total_steps": self.total_steps,
            "eta_seconds": self.eta_seconds,
            "progress_stage": self.stage,
            "status": status,
            "last_progress_at": _now(),
        }

    def _commit(self, status: str) -> None:
        snap = self.snapshot(status)
        self.history.append({k: v for k, v in snap.items() if k != "last_progress_at"})
        try:
            self._db_writer({k: v for k, v in snap.items() if k not in ("job_id", "status")})
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"Could not store progress for job {self.job_id}: {exc}")
        try:
            payload = dict(snap)
            payload["timestamp"] = payload.pop("last_progress_at").isoformat()
            self._publisher(payload)
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"Could not publish progress for job {self.job_id}: {exc}")

    def _write_db(self, values: dict) -> None:
        from sqlalchemy import update
        from sqlalchemy.orm import Session

        from backend.models.job import Job

        with Session(_sync_engine()) as session:
            session.execute(update(Job).where(Job.id == self.job_id).values(**values))
            session.commit()

    def _publish_redis(self, payload: dict) -> None:
        import redis

        from backend.config import get_settings

        r = redis.Redis.from_url(get_settings().REDIS_URL, socket_connect_timeout=2, socket_timeout=2)
        r.publish(f"job:{self.job_id}", json.dumps(payload, default=str))


def current_reporter() -> JobProgressReporter | None:
    return _current.get()


@contextmanager
def job_progress(job_id: str, *, heartbeat: bool = True, **kwargs) -> Iterator[JobProgressReporter]:
    """Make a reporter current for this task (and code it calls) for the duration of the block."""
    rep = JobProgressReporter(job_id, **kwargs)
    token = _current.set(rep)
    if heartbeat:
        rep.start_heartbeat()
    try:
        yield rep
    finally:
        rep.stop_heartbeat()
        _current.reset(token)


def report_stage(stage: str, *, pct: int | None = None) -> None:
    rep = _current.get()
    if rep is not None:
        rep.stage_update(stage, pct=pct)


def report_phase(stage: str, *, base: float, span: float, units: int | None = None, unit_offset: int = 0,
                 total_units: int | None = None) -> None:
    rep = _current.get()
    if rep is not None:
        rep.phase(stage, base=base, span=span, units=units, unit_offset=unit_offset, total_units=total_units)


def report_step(k: int, total: int | None = None, *, stage: str | None = None) -> None:
    rep = _current.get()
    if rep is not None:
        rep.step(k, total, stage=stage)


# --- modular Diffusers step hook ----------------------------------------------------------------------------------
def _is_loop_block(block) -> bool:
    return any(c.__name__ == "LoopSequentialPipelineBlocks" for c in type(block).__mro__)


def iter_blocks(root) -> Iterator[Any]:
    seen: set[int] = set()
    stack = [root]
    while stack:
        b = stack.pop()
        if b is None or id(b) in seen:
            continue
        seen.add(id(b))
        yield b
        subs = getattr(b, "sub_blocks", None)
        if subs:
            try:
                stack.extend(list(subs.values()))
            except Exception:  # noqa: BLE001
                pass


class _CountingBar:
    """Wraps the tqdm returned by a loop block's progress_bar and reports each update."""

    def __init__(self, inner, total: int | None, on_start: Callable[[int | None], None],
                 on_update: Callable[[int, int | None], None], on_end: Callable[[], None]):
        self._inner = inner
        self._total = total
        self._n = 0
        self._on_start, self._on_update, self._on_end = on_start, on_update, on_end

    def __enter__(self):
        if hasattr(self._inner, "__enter__"):
            self._inner.__enter__()
        try:
            self._on_start(self._total)
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"step progress start failed: {exc}")
        return self

    def __exit__(self, exc_type, exc, tb):
        try:
            if exc_type is None:
                self._on_end()
        except Exception as e:  # noqa: BLE001
            logger.debug(f"step progress end failed: {e}")
        if hasattr(self._inner, "__exit__"):
            return self._inner.__exit__(exc_type, exc, tb)
        return False

    def update(self, n: int = 1):
        result = self._inner.update(n) if hasattr(self._inner, "update") else None
        self._n += n
        try:
            self._on_update(self._n, self._total)
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"step progress update failed: {exc}")
        return result

    def __iter__(self):
        for item in self._inner:
            yield item
            self._n += 1
            try:
                self._on_update(self._n, self._total)
            except Exception:  # noqa: BLE001
                pass

    def __getattr__(self, name):
        return getattr(self._inner, name)


def hook_modular_steps(pipe, *, on_start: Callable[[int | None], None], on_update: Callable[[int, int | None], None],
                       on_end: Callable[[], None]) -> int:
    """Route every denoise-loop progress bar of a modular pipeline (or of one of its blocks) through the callbacks.

    Returns the number of loop blocks hooked. Safe to call again (already hooked blocks are skipped)."""
    root = getattr(pipe, "_blocks", None)
    if root is None:
        root = pipe
    hooked = 0
    for block in iter_blocks(root):
        if not _is_loop_block(block) or getattr(block, "_mm_step_hooked", False):
            continue
        original = block.progress_bar

        def progress_bar(iterable=None, total=None, _orig=original):
            inner = _orig(iterable, total) if (iterable is not None or total is not None) else _orig()
            n = total
            if n is None and iterable is not None:
                try:
                    n = len(iterable)
                except TypeError:
                    n = None
            return _CountingBar(inner, n, on_start, on_update, on_end)

        try:
            block.progress_bar = progress_bar
            block._mm_step_hooked = True
            hooked += 1
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"could not hook progress bar on {type(block).__name__}: {exc}")
    return hooked


def hook_current_steps(pipe, *, denoise_label: str = "denoising", decode_label: str = "decoding") -> int:
    """Hook a modular pipeline so its denoise steps report to the current job reporter.

    The phase (percent range) is set by the caller with report_phase before the pipeline runs; if none was set the
    denoise spans 10 to 90 percent."""
    def on_start(total):
        rep = _current.get()
        if rep is None:
            return
        with rep._lock:
            if not rep._planned:
                # No caller planned this phase: the denoise spans 10 to 90 percent.
                rep.phase(denoise_label, base=10, span=80, units=total)
                return
            # A caller (e.g. Seed Hunter takes) planned the percent range; keep it and only relabel.
            prefix = rep.stage.split(": ")[0] + ": " if rep.stage and ": " in rep.stage else ""
            rep.stage = f"{prefix}{denoise_label}"
            if total:
                rep._units = total
                if not rep._display_total:
                    rep.current_step, rep.total_steps = rep._unit_index_offset, total
            rep._phase_started = rep._clock()
            rep._unit_times = [(0, rep._phase_started)]
            rep._commit(status="running")

    def on_update(k, total):
        rep = _current.get()
        if rep is not None:
            rep.step(k, total, stage=denoise_label)

    def on_end():
        rep = _current.get()
        if rep is not None:
            rep.stage_update(decode_label, reset_steps=False)

    return hook_modular_steps(pipe, on_start=on_start, on_update=on_update, on_end=on_end)


# --- heartbeat for every Celery task that carries a job id ---------------------------------------------------------
_TASK_HEARTBEATS: dict[str, tuple[threading.Event, threading.Thread]] = {}
_TASK_HB_LOCK = threading.Lock()
_TERMINAL = ("done", "failed", "cancelled")


def _touch_running_job(job_id: str) -> None:
    """Heartbeat for a running job: only last_progress_at changes, and only while the job is running."""
    from sqlalchemy import update
    from sqlalchemy.orm import Session

    from backend.models.job import Job

    with Session(_sync_engine()) as session:
        session.execute(update(Job).where(Job.id == job_id, Job.status == "running").values(last_progress_at=_now()))
        session.commit()


def start_task_heartbeat(task_id: str, job_id: str, interval_s: float = HEARTBEAT_S) -> None:
    stop = threading.Event()

    def loop():
        while not stop.wait(interval_s):
            try:
                _touch_running_job(job_id)
            except Exception as exc:  # noqa: BLE001
                logger.debug(f"task heartbeat for job {job_id} failed: {exc}")

    t = threading.Thread(target=loop, name=f"task-heartbeat-{str(job_id)[:8]}", daemon=True)
    with _TASK_HB_LOCK:
        old = _TASK_HEARTBEATS.pop(task_id, None)
        if old:
            old[0].set()
        _TASK_HEARTBEATS[task_id] = (stop, t)
    t.start()


def stop_task_heartbeat(task_id: str) -> None:
    with _TASK_HB_LOCK:
        entry = _TASK_HEARTBEATS.pop(task_id, None)
    if entry:
        entry[0].set()


def job_id_from_task_args(args, kwargs) -> str | None:
    if kwargs and isinstance(kwargs.get("job_id"), str):
        return kwargs["job_id"]
    if args and isinstance(args[0], str) and len(args[0]) == 36:
        return args[0]
    return None


def install_celery_heartbeats(app) -> None:
    """Every task whose first argument is a job id gets a heartbeat thread while it runs (progress bar liveness)."""
    from celery.signals import task_postrun, task_prerun

    def _prerun(task_id=None, task=None, args=None, kwargs=None, **_):
        job_id = job_id_from_task_args(args, kwargs)
        if task_id and job_id:
            start_task_heartbeat(task_id, job_id)

    def _postrun(task_id=None, **_):
        if task_id:
            stop_task_heartbeat(task_id)

    task_prerun.connect(_prerun, weak=False, dispatch_uid="mm_progress_prerun")
    task_postrun.connect(_postrun, weak=False, dispatch_uid="mm_progress_postrun")
