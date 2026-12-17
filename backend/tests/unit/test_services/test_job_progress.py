"""Live render progress: step counter, stage labels, ETA from step timing, heartbeat and the stalled flag."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from backend.services import job_progress as jp


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t

    def advance(self, s):
        self.t += s


@pytest.fixture
def sink():
    writes, published = [], []
    return writes, published


def make(sink, clock=None):
    writes, published = sink
    return jp.JobProgressReporter("job-1", heartbeat_s=0, db_writer=writes.append, publisher=published.append,
                                  clock=clock or Clock())


def test_steps_map_onto_percent_and_eta(sink):
    clock = Clock()
    rep = make(sink, clock)
    rep.phase("denoising", base=10, span=80, units=4)
    for k in range(1, 5):
        clock.advance(60)  # one minute per step
        rep.step(k, 4)
    writes, published = sink
    last = writes[-1]
    assert last["current_step"] == 4 and last["total_steps"] == 4
    assert last["progress_pct"] == 90
    assert last["eta_seconds"] == 0
    assert last["progress_stage"] == "denoising"
    assert published[-1]["current_step"] == 4
    # after step 2 of 4 the ETA was 2 steps x 60 s
    step2 = [w for w in writes if w.get("current_step") == 2][-1]
    assert step2["eta_seconds"] == 120
    assert step2["progress_pct"] == 50


def test_stage_labels_keep_percent_monotonic(sink):
    rep = make(sink)
    rep.stage_update("loading H3 fl2va", pct=3)
    rep.phase("denoising", base=10, span=80, units=4)
    rep.step(3, 4)
    before = rep.pct
    rep.stage_update("decoding")
    assert rep.pct == before
    rep.stage_update("saving", pct=1)  # a lower note does not move the bar back
    assert rep.pct == before
    rep.finish("done")
    assert sink[0][-1]["progress_pct"] == 100 and sink[0][-1]["progress_stage"] == "done"


def test_seed_hunter_takes_share_one_counter(sink):
    rep = make(sink)
    rep.phase("take 2 of 3: preparing", base=10 + 80 / 3, span=80 / 3, units=4, unit_offset=4, total_units=12)
    rep.step(1, 4, stage="take 2 of 3: denoising")
    assert rep.current_step == 5 and rep.total_steps == 12
    assert 42 <= rep.pct <= 44  # start of take 2 (36.7) plus one of its 4 steps


def test_heartbeat_touches_only_timestamp(sink):
    rep = make(sink)
    rep.heartbeat()
    assert list(sink[0][-1].keys()) == ["last_progress_at"]


def _job(status="running", age_s=0, **kw):
    now = datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)
    return SimpleNamespace(status=status, last_progress_at=(now - timedelta(seconds=age_s)).replace(tzinfo=None),
                           started_at=None, queued_at=None, **kw), now


def test_stale_only_for_running_jobs_past_threshold():
    job, now = _job(age_s=30)
    assert not jp.is_progress_stale(job, now, threshold_s=120)
    job, now = _job(age_s=180)
    assert jp.is_progress_stale(job, now, threshold_s=120)
    assert jp.seconds_since_progress(job, now) == 180
    for status in ("queued", "done", "failed", "cancelled"):
        job, now = _job(status=status, age_s=3600)
        assert not jp.is_progress_stale(job, now, threshold_s=120)


def test_stale_falls_back_to_started_at():
    now = datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)
    job = SimpleNamespace(status="running", last_progress_at=None, started_at=now - timedelta(minutes=10),
                          queued_at=None)
    fields = jp.progress_fields(job, now)
    assert fields["progress_stale"] is True and fields["seconds_since_progress"] == 600


class _Loop(object):
    pass


def _loop_base():
    class LoopSequentialPipelineBlocks:
        def progress_bar(self, iterable=None, total=None):
            from tqdm.auto import tqdm

            return tqdm(total=total, disable=True)

    return LoopSequentialPipelineBlocks


def test_modular_step_hook_counts_loop_updates():
    base = _loop_base()

    class FakeDenoiseLoop(base):
        pass

    loop = FakeDenoiseLoop()
    other = SimpleNamespace(sub_blocks={})
    root = SimpleNamespace(sub_blocks={"denoise": loop, "decode": other})
    pipe = SimpleNamespace(_blocks=root)
    events = []
    n = jp.hook_modular_steps(pipe, on_start=lambda t: events.append(("start", t)),
                              on_update=lambda k, t: events.append(("step", k, t)),
                              on_end=lambda: events.append(("end",)))
    assert n == 1
    with loop.progress_bar(total=4) as bar:
        for _ in range(4):
            bar.update()
    assert events == [("start", 4), ("step", 1, 4), ("step", 2, 4), ("step", 3, 4), ("step", 4, 4), ("end",)]
    # hooking again does not double-wrap
    assert jp.hook_modular_steps(pipe, on_start=lambda t: None, on_update=lambda k, t: None, on_end=lambda: None) == 0


def test_context_reporter_is_visible_to_deep_calls(sink):
    seen = []
    with jp.job_progress("job-2", heartbeat=False, db_writer=sink[0].append, publisher=sink[1].append) as rep:
        jp.report_stage("encoding prompt", pct=6)
        jp.report_step(1, 4)
        seen.append(jp.current_reporter() is rep)
    assert seen == [True]
    assert jp.current_reporter() is None
    assert sink[0][-1]["progress_stage"] == "encoding prompt"


def test_migration_adds_progress_columns(tmp_path):
    import os
    import sqlite3
    import subprocess
    import sys
    from pathlib import Path

    repo_root = Path(__file__).resolve().parents[4]
    db_path = tmp_path / "progress.db"
    env = os.environ.copy()
    env.update({"DATABASE_URL": f"sqlite+aiosqlite:///{db_path.as_posix()}", "SECRET_KEY": "test-secret",
                "ENVIRONMENT": "test"})
    # Upgrade to this migration's own revision, not "head": later migrations must not break this test.
    up = subprocess.run([sys.executable, "-m", "alembic", "upgrade", "a7c3e9d1b4f2"], cwd=repo_root, env=env,
                        capture_output=True, text=True, timeout=60)
    assert up.returncode == 0, up.stderr
    with sqlite3.connect(db_path) as conn:
        cols = {row[1] for row in conn.execute("PRAGMA table_info(jobs)")}
        heads = [r[0] for r in conn.execute("SELECT version_num FROM alembic_version")]
    assert {"progress_stage", "last_progress_at"} <= cols
    assert heads == ["a7c3e9d1b4f2"]
    down = subprocess.run([sys.executable, "-m", "alembic", "downgrade", "f6c2a8d4e1b7"], cwd=repo_root, env=env,
                          capture_output=True, text=True, timeout=60)
    assert down.returncode == 0, down.stderr
    with sqlite3.connect(db_path) as conn:
        cols = {row[1] for row in conn.execute("PRAGMA table_info(jobs)")}
    assert not ({"progress_stage", "last_progress_at"} & cols)


def _cancellable(sink, flag, clock=None):
    writes, published = sink
    return jp.JobProgressReporter("job-1", heartbeat_s=0, db_writer=writes.append, publisher=published.append,
                                  clock=clock or Clock(), is_cancelled=lambda: flag["cancelled"])


def test_a_cancelled_job_stops_at_its_next_stage_or_step(sink):
    """December 17, 2026: cancel only stopped queued jobs; a running render went on to the end."""
    clock, flag = Clock(), {"cancelled": False}
    rep = _cancellable(sink, flag, clock)
    rep.phase("denoising", base=10, span=80, units=6)
    rep.step(1)
    flag["cancelled"] = True
    clock.advance(jp.CANCEL_CHECK_S)
    with pytest.raises(jp.JobCancelled):
        rep.step(2)
    clock.advance(jp.CANCEL_CHECK_S)
    with pytest.raises(jp.JobCancelled):
        rep.stage_update("decoding")
    rep.finish("cancelled")  # finishing never checks
    assert rep.history[-1]["status"] == "cancelled"


def test_the_status_is_read_at_most_once_a_second():
    clock, reads = Clock(), []
    rep = jp.JobProgressReporter("job-1", heartbeat_s=0, db_writer=lambda v: None, publisher=lambda p: None,
                                 clock=clock, is_cancelled=lambda: reads.append(1) or False)
    for k in range(1, 7):
        rep.step(k, 6)
    assert len(reads) == 1
    clock.advance(jp.CANCEL_CHECK_S)
    rep.step(6, 6)
    assert len(reads) == 2


def test_a_failed_status_read_is_not_a_cancel(sink):
    def broken():
        raise RuntimeError("database is locked")

    writes, published = sink
    rep = jp.JobProgressReporter("job-1", heartbeat_s=0, db_writer=writes.append, publisher=published.append,
                                 clock=Clock(), is_cancelled=broken)
    rep.stage_update("encoding prompt", pct=6)
    assert rep.stage == "encoding prompt"


def test_a_cancel_is_not_swallowed_by_a_broad_except():
    """The render path has `except Exception` fallbacks (expander, LoRA cleanup); a cancel must pass through them."""
    def render():
        try:
            raise jp.JobCancelled("job-1")
        except Exception:  # noqa: BLE001
            return "fell back"

    with pytest.raises(jp.JobCancelled):
        render()
