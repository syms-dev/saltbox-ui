"""Host facts: disks, mounts, systemd units, reboot flag."""

from __future__ import annotations

import os
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

from .. import proc

SALTBOX_MOUNT_TYPES = {"fuse.rclone", "fuse.mergerfs", "nfs", "nfs4", "cifs"}
DEFAULT_PATHS = ("/", "/opt", "/mnt/local", "/srv")


# How long to wait for a drive to say how full it is. One that answers does so in well
# under a millisecond; a remote or a failing disk can leave the question open for ever.
ANSWER_SECONDS = 2.0


class _Drives:
    """Asks each path how full its filesystem is, without ever waiting on a stuck one.

    A question to a drive that stopped answering cannot be cancelled, so it is asked on a
    thread of its own, one per path at a time. While it hangs, the last figures are given,
    marked as such; when the drive comes back the thread ends and the next answer is new.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._asking: dict[str, tuple[threading.Thread, float]] = {}
        self._last: dict[str, tuple[int, int, int, int] | None] = {}

    def _ask(self, path: str) -> None:
        try:
            device = os.stat(path).st_dev
            usage = shutil.disk_usage(path)
            answer = (device, usage.total, usage.used, usage.free)
        except OSError:
            answer = None  # not there, or not mounted
        with self._lock:
            self._last[path] = answer
            self._asking.pop(path, None)

    def usage(
        self, paths: list[str], wait: float
    ) -> dict[str, tuple[tuple[int, int, int, int] | None, bool]]:
        """For each path: (device, total, used, free) or None, and whether it is stuck."""
        now = time.monotonic()
        with self._lock:
            for path in paths:
                if path not in self._asking:
                    thread = threading.Thread(target=self._ask, args=(path,), daemon=True)
                    self._asking[path] = (thread, now)
                    thread.start()
            asked = {path: self._asking[path] for path in paths}
        for thread, since in asked.values():
            # Measured from when it was first asked: a drive known to hang costs no wait.
            thread.join(max(0.0, since + wait - time.monotonic()))
        with self._lock:
            return {path: (self._last.get(path), asked[path][0].is_alive()) for path in paths}


_DRIVES = _Drives()


def _mounted_under(root: str, proc_mounts: Path = Path("/proc/mounts")) -> list[str]:
    """Mount points directly under ``root``, from the kernel's list: looking at the folders
    themselves would wait on a drive that hangs."""
    try:
        lines = proc_mounts.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    targets = {line.split()[1].replace("\\040", " ") for line in lines if line.count(" ") >= 2}
    return sorted(target for target in targets if os.path.dirname(target) == root)


def disk_usage(
    paths: tuple[str, ...] = DEFAULT_PATHS,
    *,
    mount_root: str | None = "/mnt",
    wait: float = ANSWER_SECONDS,
) -> list[dict[str, Any]]:
    """Usage per filesystem for Saltbox's paths and every mountpoint directly under /mnt.

    Paths on the same filesystem (``/``, ``/opt`` and ``/srv`` usually are) are reported
    once, with all their paths, so a pool of drives shows each drive and the pool. A drive
    that does not answer is ``stalled``, with the last figures known (zeros when none are).
    """
    candidates = list(paths)
    if mount_root is not None:
        candidates += [path for path in _mounted_under(mount_root) if path not in candidates]
    answers = _DRIVES.usage(candidates, wait)
    result: list[dict[str, Any]] = []
    by_device: dict[int, dict[str, Any]] = {}
    for path in candidates:
        answer, stalled = answers[path]
        if answer is None and not stalled:
            continue
        device, total, used, free = answer or (None, 0, 0, 0)
        if device is not None and device in by_device and not stalled:
            by_device[device]["paths"].append(path)
            continue
        entry = {
            "path": path,
            "paths": [path],
            "total": total,
            "used": used,
            "free": free,
            # As ``df`` counts it: of what can be used, without the part kept for root, so
            # that it agrees with the free space given beside it.
            "percent": round(used / (used + free) * 100, 1) if used + free else 0.0,
            "stalled": stalled,
        }
        if device is not None and not stalled:
            by_device[device] = entry
        result.append(entry)
    return result


def mounts(proc_mounts: str | None = None) -> list[dict[str, str]]:
    """Saltbox-relevant mounts from ``/proc/mounts`` (or the given text)."""
    text = proc_mounts
    if text is None:
        try:
            text = Path("/proc/mounts").read_text(encoding="utf-8")
        except OSError:
            return []
    result = []
    for line in text.splitlines():
        parts = line.split()
        if len(parts) < 3:
            continue
        source, target, fstype = parts[0], parts[1], parts[2]
        if fstype in SALTBOX_MOUNT_TYPES or target.startswith(("/mnt/remote", "/mnt/unionfs")):
            result.append(
                {"source": source, "target": target.replace("\\040", " "), "type": fstype}
            )
    return result


def systemd_units(pattern: str = "saltbox_managed_*") -> list[dict[str, str]]:
    """``systemctl list-units`` for Saltbox-managed services."""
    if shutil.which("systemctl") is None:
        return []
    try:
        result = proc.run(
            [
                "systemctl",
                "list-units",
                "--all",
                "--no-legend",
                "--no-pager",
                "--plain",
                "--output=json",
                pattern,
            ],
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    if result.returncode != 0 or not result.stdout.strip():
        return []
    import json

    try:
        units = json.loads(result.stdout)
    except ValueError:
        return []
    return [
        {
            "unit": u.get("unit", ""),
            "active": u.get("active", ""),
            "sub": u.get("sub", ""),
            "description": u.get("description", ""),
        }
        for u in units
    ]


REBOOT_FLAG = Path("/var/run/reboot-required")


def reboot_required(flag: Path = REBOOT_FLAG) -> bool:
    """Ubuntu leaves this file when an installed update only takes effect after a restart."""
    return flag.exists()


def reboot_packages(flag: Path = REBOOT_FLAG) -> list[str]:
    """The packages whose update asked for the restart, which Ubuntu lists beside the flag."""
    try:
        names = flag.with_name(flag.name + ".pkgs").read_text(encoding="utf-8").split()
    except OSError:
        return []
    return sorted(set(names))


def reboot(delay: float = 3.0) -> None:
    """Restart the server in a moment, so the request that asked can still be answered."""
    timer = threading.Timer(
        delay, lambda: subprocess.run(["systemctl", "reboot"], check=False, timeout=60)
    )
    timer.daemon = True
    timer.start()
