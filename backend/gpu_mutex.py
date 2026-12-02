"""Redis-backed GPU mutex for the local RTX 5090 (PRD addendum v1.4 QUEUE-03, QUEUE-04, A14.3).

At most one mutex-holding task allocates VRAM at a time. The lock is a Redis key holding the holder's token, set with
NX and a TTL. A heartbeat thread extends the TTL while the task runs, so a crashed worker's lock expires instead of
blocking the GPU forever. Release and extend are compare-and-act Lua scripts, so a task never releases a lock that
expired and was taken by someone else. `import_cpu` tasks never acquire it.
"""
import threading
import time
import uuid
from contextlib import contextmanager
from typing import Iterator

from loguru import logger

GPU_MUTEX_KEY = "aimm:gpu_mutex:local"

_RELEASE = """
if redis.call('get', KEYS[1]) == ARGV[1] then return redis.call('del', KEYS[1]) else return 0 end
"""
_EXTEND = """
if redis.call('get', KEYS[1]) == ARGV[1] then return redis.call('pexpire', KEYS[1], ARGV[2]) else return 0 end
"""


class GpuMutexTimeout(Exception):
    error_code = "gpu_mutex_timeout"


class GpuMutex:
    def __init__(self, client, holder: str, ttl_s: int = 120, heartbeat_s: int = 30, key: str = GPU_MUTEX_KEY):
        if heartbeat_s >= ttl_s:
            raise ValueError("heartbeat_s must be shorter than ttl_s")
        self.client = client
        self.key = key
        self.ttl_ms = int(ttl_s * 1000)
        self.heartbeat_s = heartbeat_s
        # Token = holder label + random part, so the holder is readable in Redis but never ambiguous.
        self.token = f"{holder}:{uuid.uuid4().hex}"
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.held = False

    def try_acquire(self) -> bool:
        self.held = bool(self.client.set(self.key, self.token, nx=True, px=self.ttl_ms))
        return self.held

    def acquire(self, wait_s: float, poll_s: float = 1.0) -> None:
        deadline = time.monotonic() + wait_s
        while not self.try_acquire():
            if time.monotonic() >= deadline:
                raise GpuMutexTimeout(f"GPU mutex not acquired within {wait_s:.0f} s (held by {self.holder()})")
            time.sleep(poll_s)
        self._start_heartbeat()
        logger.info("GPU mutex acquired", extra={"holder": self.token.split(":")[0]})

    def extend(self) -> bool:
        return bool(self.client.eval(_EXTEND, 1, self.key, self.token, self.ttl_ms))

    def release(self) -> bool:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=self.heartbeat_s + 1)
        released = bool(self.client.eval(_RELEASE, 1, self.key, self.token))
        self.held = False
        if released:
            logger.info("GPU mutex released", extra={"holder": self.token.split(":")[0]})
        return released

    def holder(self) -> str | None:
        value = self.client.get(self.key)
        if isinstance(value, bytes):
            value = value.decode()
        return value.split(":")[0] if value else None

    def _start_heartbeat(self) -> None:
        def beat():
            while not self._stop.wait(self.heartbeat_s):
                if not self.extend():
                    logger.error("GPU mutex lost before release (TTL expired); stopping heartbeat")
                    return

        self._stop.clear()
        self._thread = threading.Thread(target=beat, daemon=True, name="gpu-mutex-heartbeat")
        self._thread.start()


@contextmanager
def gpu_mutex(client, holder: str, ttl_s: int, heartbeat_s: int, wait_s: float, poll_s: float = 1.0
              ) -> Iterator[GpuMutex]:
    """Acquire before allocating VRAM; always released in `finally`, including on cancellation (QUEUE-03)."""
    mutex = GpuMutex(client, holder, ttl_s=ttl_s, heartbeat_s=heartbeat_s)
    mutex.acquire(wait_s, poll_s=poll_s)
    try:
        yield mutex
    finally:
        mutex.release()
