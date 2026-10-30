"""Process-local request limits: abuse mitigation only.

Fixed one-minute windows, in memory, per process, forgotten on restart. Correctness never
depends on this: duplicates are stopped by the database, not here. With the recommended topology
every request comes from the company backend, so the per-address limit is deliberately high and
the per-visitor and per-conversation limits do the real work.
"""

import threading
import time
from collections import OrderedDict
from collections.abc import Callable

PER_ADDRESS_PER_MINUTE = 600
PER_VISITOR_PER_MINUTE = 60
PER_CONVERSATION_PER_MINUTE = 30
RETRY_AFTER_SECONDS = 60
_WINDOW_SECONDS = 60.0
_MAX_TRACKED_KEYS = 10_000


class WindowLimiter:
    """At most ``limit`` calls per key per window. Memory is bounded: the least recently seen
    key is dropped first, so a flood of new keys cannot grow the process."""

    def __init__(self, limit: int, *, now: Callable[[], float] = time.monotonic, max_keys: int = _MAX_TRACKED_KEYS) -> None:
        self._limit = limit
        self._now = now
        self._max_keys = max_keys
        self._lock = threading.Lock()
        self._counts: OrderedDict[str, tuple[float, int]] = OrderedDict()

    def allow(self, key: str) -> bool:
        current = self._now()
        with self._lock:
            start, count = self._counts.get(key, (current, 0))
            if current - start >= _WINDOW_SECONDS:
                start, count = current, 0
            if count >= self._limit:
                return False
            self._counts[key] = (start, count + 1)
            self._counts.move_to_end(key)
            while len(self._counts) > self._max_keys:
                self._counts.popitem(last=False)
            return True
