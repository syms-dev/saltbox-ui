"""Fixes the Doctor makes to the server's own files, each one checked before it is kept."""

from __future__ import annotations

import re
import tempfile
from pathlib import Path

from .. import safefs
from .probe import Runner

DEVICE_TIMEOUT = "x-systemd.device-timeout=10s"
BACKUP_NAME = "fstab.saltbox-ui.bak"
# Lines that name a drive; only they wait for one (a mergerfs pool names folders).
DEVICE_SPECS = ("UUID=", "LABEL=", "PARTUUID=", "PARTLABEL=", "/dev/")


class FixError(Exception):
    """The fix was not made; the message says why, and nothing was changed."""


def add_nofail(text: str, targets: list[str]) -> str:
    """``text`` with ``nofail`` on the lines mounting ``targets``, and a short wait for
    the drive on those that name one.

    Everything else, spacing and comments included, is left as it was.
    """
    wanted = set(targets)
    lines = []
    for line in text.splitlines(keepends=True):
        body = line.split("#", 1)[0]
        parts = re.split(r"(\s+)", body.strip())
        fields = parts[::2]
        if len(fields) >= 4 and fields[1] in wanted:
            options = fields[3].split(",")
            if "nofail" not in options:
                options.append("nofail")
            names_device = fields[0].startswith(DEVICE_SPECS)
            if names_device and not any(o.startswith("x-systemd.device-timeout=") for o in options):
                options.append(DEVICE_TIMEOUT)
            parts[6] = ",".join(options)
            start = body[: len(body) - len(body.lstrip())]
            rest = line[len(body.rstrip()) :]
            line = start + "".join(parts) + rest
        lines.append(line)
    return "".join(lines)


def make_mounts_optional(targets: list[str], run: Runner, etc: Path = Path("/etc")) -> list[str]:
    """Add ``nofail`` to the fstab lines for ``targets``; returns the targets changed.

    The new file must pass ``findmnt --verify`` at least as well as the current one,
    a copy of the current file is kept next to it, and the new one replaces it in a
    single step, so a failure part way leaves the old file in place.
    """
    path = etc / "fstab"
    try:
        old = path.read_text(encoding="utf-8")
    except OSError as error:
        raise FixError(f"cannot read {path}: {error}") from error
    new = add_nofail(old, targets)
    if new == old:
        return []
    lacking = {
        fields[1]
        for fields in (line.split() for line in _mount_lines(old))
        if "nofail" not in fields[3].split(",")
    }
    changed = [t for t in targets if t in lacking]
    write_fstab(old, new, run, etc)
    return changed


def write_fstab(old: str, new: str, run: Runner, etc: Path = Path("/etc")) -> None:
    """Replace ``fstab`` (now ``old``) with ``new``, if it is no worse by ``findmnt --verify``."""
    path = etc / "fstab"
    with tempfile.TemporaryDirectory(prefix="saltbox-ui-fstab-") as scratch:
        candidate = Path(scratch) / "fstab"
        candidate.write_text(new, encoding="utf-8")
        before = verify(path, run)
        after = verify(candidate, run)
    if before is None or after is None:
        raise FixError("could not check the changed fstab with findmnt --verify")
    # A missing drive is an error to findmnt in both files; only new errors count.
    if after[0] > before[0] or after[1] > before[1]:
        raise FixError(
            f"the changed fstab has more problems by findmnt --verify ({after[0]} parse "
            f"errors and {after[1]} errors, against {before[0]} and {before[1]})"
        )
    with safefs.open_dir(etc) as folder:
        safefs.replace_file(folder, BACKUP_NAME, old.encode("utf-8"), mode=0o644)
        safefs.replace_file(folder, "fstab", new.encode("utf-8"), mode=0o644)
    run(["systemctl", "daemon-reload"])


VERIFY_SUMMARY = re.compile(r"(\d+) parse errors?, (\d+) errors?")


def verify(path: Path, run: Runner) -> tuple[int, int] | None:
    """``findmnt --verify``'s count of parse errors and errors for a file; None if unread.

    findmnt exits 1 for any error, including a drive that is missing right now, and
    prints its summary on stderr; both streams are read, and the counts compared.
    """
    # Exit 0 whatever findmnt says: a runner may keep only stderr from a failed command.
    script = 'findmnt --verify --tab-file "$1" 2>&1 || true'
    _, out = run(["sh", "-c", script, "sh", str(path)])
    if "Success, no errors or warnings detected" in out:
        return 0, 0
    match = VERIFY_SUMMARY.search(out)
    return (int(match[1]), int(match[2])) if match else None


def _mount_lines(text: str) -> list[str]:
    return [
        line
        for line in (raw.split("#", 1)[0].strip() for raw in text.splitlines())
        if len(line.split()) >= 4
    ]
