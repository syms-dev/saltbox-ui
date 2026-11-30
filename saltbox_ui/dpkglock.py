"""Whether another package installation (apt, unattended upgrades) is running.

Right after boot, unattended upgrades often hold dpkg's lock for minutes. An
``sb install`` started then fails part way, sometimes after it has stopped Docker.
Jobs therefore wait while the lock is held.

The lock is only *asked about* (``F_GETLK``), never taken: taking it, even for an
instant, could make a real apt run fail.
"""

from __future__ import annotations

import fcntl
import os
import struct
from pathlib import Path

# apt takes the frontend lock first, dpkg then the lock itself.
LOCK_FILES = (Path("/var/lib/dpkg/lock-frontend"), Path("/var/lib/dpkg/lock"))
_FLOCK = struct.Struct("hhqqi")  # struct flock: type, whence, start, len, pid


def holder() -> int | None:
    """The process holding dpkg's lock, or None when it is free (or cannot be read)."""
    for path in LOCK_FILES:
        try:
            fd = os.open(path, os.O_RDONLY)
        except OSError:
            continue
        try:
            query = _FLOCK.pack(fcntl.F_WRLCK, os.SEEK_SET, 0, 0, 0) + bytes(8)
            answer = fcntl.fcntl(fd, fcntl.F_GETLK, query)
        except OSError:
            continue
        finally:
            os.close(fd)
        kind, _, _, _, pid = _FLOCK.unpack_from(answer)
        if kind != fcntl.F_UNLCK:
            return pid
    return None


def describe(pid: int) -> str:
    """``apt-get (process 1234)``: the holder by name, where it can be read."""
    try:
        name = Path(f"/proc/{pid}/comm").read_text(encoding="utf-8").strip()
    except OSError:
        name = ""
    return f"{name} (process {pid})" if name else f"process {pid}"
