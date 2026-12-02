"""GPU mutex (v1.4 QUEUE-03): exclusive, owner-only release, TTL recovery, heartbeat, release on error."""
import threading
import time

import pytest

from backend.gpu_mutex import GpuMutex, GpuMutexTimeout, gpu_mutex


class FakeRedis:
    """Enough of redis-py for the mutex: SET NX PX, GET, and the two compare-and-act scripts."""

    def __init__(self):
        self.data: dict[str, tuple[str, float]] = {}
        self.lock = threading.Lock()

    def _live(self, key):
        item = self.data.get(key)
        if item and item[1] <= time.monotonic():
            del self.data[key]
            return None
        return item

    def set(self, key, value, nx=False, px=None):
        with self.lock:
            if nx and self._live(key):
                return None
            self.data[key] = (value, time.monotonic() + px / 1000)
            return True

    def get(self, key):
        with self.lock:
            item = self._live(key)
            return item[0].encode() if item else None

    def eval(self, script, numkeys, key, token, *args):
        with self.lock:
            item = self._live(key)
            if not item or item[0] != token:
                return 0
            if "pexpire" in script:
                self.data[key] = (token, time.monotonic() + int(args[0]) / 1000)
            else:
                del self.data[key]
            return 1


def test_exclusive_and_owner_only_release():
    r = FakeRedis()
    a, b = GpuMutex(r, "job-a", ttl_s=5, heartbeat_s=1), GpuMutex(r, "job-b", ttl_s=5, heartbeat_s=1)
    assert a.try_acquire() and not b.try_acquire()
    assert a.holder() == "job-a"
    assert b.release() is False  # b cannot release a's lock
    assert a.holder() == "job-a"
    assert a.release() is True and b.try_acquire()
    b.release()


def test_second_job_waits_then_times_out():
    r = FakeRedis()
    first = GpuMutex(r, "job-a", ttl_s=5, heartbeat_s=1)
    first.try_acquire()
    with pytest.raises(GpuMutexTimeout) as exc:
        with gpu_mutex(r, "job-b", ttl_s=5, heartbeat_s=1, wait_s=0.3, poll_s=0.05):
            pass
    assert exc.value.error_code == "gpu_mutex_timeout" and "job-a" in str(exc.value)
    first.release()


def test_dead_worker_lock_expires():
    r = FakeRedis()
    crashed = GpuMutex(r, "job-dead", ttl_s=0.2, heartbeat_s=0.1)
    assert crashed.try_acquire()  # never releases, no heartbeat
    with gpu_mutex(r, "job-next", ttl_s=5, heartbeat_s=1, wait_s=2, poll_s=0.05) as m:
        assert m.holder() == "job-next"


def test_heartbeat_keeps_lock_past_ttl_and_releases_on_error():
    r = FakeRedis()
    with pytest.raises(RuntimeError):
        with gpu_mutex(r, "job-long", ttl_s=0.3, heartbeat_s=0.1, wait_s=1) as m:
            time.sleep(0.8)  # longer than the TTL; the heartbeat extends it
            assert m.holder() == "job-long"
            raise RuntimeError("generation failed")
    assert r.get("aimm:gpu_mutex:local") is None  # released in finally
