"""One answer for everyone who asks at the same time.

The web app's pages ask for the same things together and again every few seconds. A slow
reading (a container list from a busy Docker, a login to an app that hangs) used to be
made once per request, each holding one of the server's limited workers, until none was
left even to serve the page. With this, one request makes the reading, the others get the
answer from just before or wait a moment for the new one, and nobody waits for ever.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Hashable
from typing import Any


class Busy(RuntimeError):
    """The reading has been under way for too long to wait for."""


class _Reading:
    def __init__(self, key: Hashable, started: float):
        self.key = key
        self.started = started
        self.done = threading.Event()
        self.value: Any = None
        self.error: BaseException | None = None


class Shared:
    """Keeps the last answer for ``ttl`` seconds and lets one caller at a time renew it."""

    def __init__(
        self,
        ttl: float,
        *,
        wait: float = 20.0,
        what: str = "this",
        clock: Callable[[], float] = time.monotonic,
    ):
        self.ttl = ttl
        self.wait = wait
        self.what = what
        self.clock = clock
        self._lock = threading.Lock()
        self._kept: tuple[float, Hashable, Any] | None = None
        self._reading: _Reading | None = None

    def drop(self) -> None:
        """Forget the answer. A reading under way began before the change, so it no longer
        counts either: whoever is waiting for it gets it, nobody after them does."""
        with self._lock:
            self._kept = None
            self._reading = None

    def get(self, read: Callable[[], Any], *, fresh: bool = False, key: Hashable = None) -> Any:
        """The answer, from ``read`` when none is kept for ``key`` (what it depends on)."""
        if fresh:
            self.drop()
        with self._lock:
            now = self.clock()
            kept = self._kept if self._kept is not None and self._kept[1] == key else None
            if kept is not None and now - kept[0] < self.ttl:
                return kept[2]
            reading = self._reading
            leading = reading is None or reading.key != key
            if reading is None or leading:
                reading = self._reading = _Reading(key, now)
        if leading:
            return self._lead(reading, read)
        waited = now - reading.started
        if kept is not None and waited < self.wait and now - kept[0] < self.ttl + self.wait:
            return kept[2]  # a moment old, and being renewed
        if not reading.done.wait(max(0.0, self.wait - waited)):
            raise Busy(f"the server is still waiting for {self.what}; try again in a moment")
        if reading.error is not None:
            raise reading.error
        return reading.value

    def _lead(self, reading: _Reading, read: Callable[[], Any]) -> Any:
        try:
            reading.value = read()
        except BaseException as error:
            reading.error = error
            raise
        finally:
            with self._lock:
                if self._reading is reading:
                    self._reading = None
                    if reading.error is None:
                        self._kept = (self.clock(), reading.key, reading.value)
            reading.done.set()
        return reading.value
