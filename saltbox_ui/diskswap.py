"""Replacing a drive: copy it to a new one while the apps run, then change them over.

The old drive is only ever read. The new one gets a name of its own, and the change is one line
of ``/etc/fstab``, so until that line changes, and if it is ever changed back, the old drive is
the one in use.

``copy`` can take hours. It runs apart from the daemon (which may restart meanwhile), and carries
on where it was after an interruption. ``finish`` stops the apps that use the media folders,
copies what changed since, compares the two drives and changes them over. If it is cut off part
way, ``repair`` puts whichever drive ``/etc/fstab`` names in place and starts the apps again.
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

from . import safefs
from .disks import (
    CONTROL,
    Disk,
    DiskError,
    Preparation,
    _say,
    find_pool,
    size_text,
    walk,
)
from .doctor.checks import MountLine, fstab_entries
from .doctor.fixes import DEVICE_TIMEOUT, FixError, write_fstab

FILESYSTEMS = {"ext4", "xfs"}  # not btrfs: its subvolumes would be left out of the copy
SPARE_BYTES = 2 * 10**9  # room the new drive must have beyond what is on the old one
FORMATTED_SHARE = 0.975  # what ext4 leaves of a drive, at worst
STARTING_SECONDS = 30.0
SAVE_SECONDS = 5.0
KEPT_NAMES = 500
RSYNC = ["rsync", "-aHAXS", "--numeric-ids", "--one-file-system", "--delete"]
RSYNC += ["--exclude=/lost+found"]
# rsync's own words for these: some files vanished while copying (normal while apps run), and
# some files could not be read.
VANISHED, PARTIAL = 24, 23


def replaceable(disk: Disk, fstab: str) -> str | None:
    """The folder a drive is mounted at, when it is one that can be replaced from here."""
    if disk.state not in ("pool", "used") or len(disk.mounts) != 1 or len(disk.contents) > 1:
        return None  # with more than one partition, only one of them would be copied
    mount = disk.mounts[0]
    if not mount.startswith("/mnt/") or _line(fstab, mount) is None:
        return None
    return mount


def _line(fstab: str, target: str) -> MountLine | None:
    lines = [e for e in fstab_entries(fstab) if e.target == target and e.fstype in FILESYSTEMS]
    return lines[0] if len(lines) == 1 else None


def swap_line(fstab: str, target: str, label: str) -> str:
    """``fstab`` with the drive named ``label`` at ``target``; nothing else changes."""
    entry = _line(fstab, target)
    if entry is None:
        raise DiskError(f"{target} has no line of its own in /etc/fstab")
    # Another filesystem's options may mean nothing to ext4.
    options = list(entry.options) if entry.fstype == "ext4" else ["defaults"]
    if "nofail" not in options:
        options.append("nofail")
    if not any(o.startswith("x-systemd.device-timeout=") for o in options):
        options.append(DEVICE_TIMEOUT)
    new = f"LABEL={label} {target} ext4 {','.join(options)} 0 2\n"
    lines = []
    for raw in fstab.splitlines(keepends=True):
        fields = raw.split("#", 1)[0].split()
        ours = len(fields) >= 4 and fields[1] == target and fields[0] == entry.spec
        lines.append(new if ours else raw)
    return "".join(lines)


def differences(output: str) -> list[str]:
    """The files a dry run of rsync would still copy or delete.

    Lines starting with "." differ in nothing but dates or rights.
    """
    found = []
    for line in output.splitlines():
        if line.startswith("*deleting"):
            found.append(line[len("*deleting") :].strip())
        elif len(line) > 12 and line[0] in "<>ch":
            found.append(line[12:])
    return found


def _docker(args: list[str], timeout: float = 600) -> str:
    done = subprocess.run(
        ["docker", *args], capture_output=True, text=True, check=False, timeout=timeout
    )
    if done.returncode != 0:
        raise DiskError(f"docker {args[0]} failed: {done.stderr.strip()[-300:]}")
    return done.stdout


class Apps:
    """The running containers that can write to the media folders."""

    def __init__(self, docker: Callable[..., str] = _docker):
        self.docker = docker

    def using(self, folder: str = "/mnt") -> list[str]:
        ids = self.docker(["ps", "-q"]).split()
        if not ids:
            return []
        names = []
        for item in json.loads(self.docker(["inspect", *ids])):
            sources = [str(m.get("Source") or "") for m in item.get("Mounts") or []]
            if any(s == "/" or s == folder or s.startswith(f"{folder}/") for s in sources):
                names.append(str(item.get("Name", "")).lstrip("/"))
        return sorted(names)

    def stop(self, names: list[str]) -> None:
        if names:
            self.docker(["stop", *names])

    def start(self, names: list[str]) -> list[str]:
        """Start them; returns those that would not. One can need another to be up first."""
        left = list(names)
        for _ in range(3):
            waiting = []
            for name in left:
                try:
                    self.docker(["start", name])
                except (DiskError, OSError, subprocess.TimeoutExpired):
                    waiting.append(name)
            left = waiting
            if not left:
                break
            time.sleep(2)
        return left


class Swap:
    """One replacement at a time, kept in ``diskswap.json`` so any process can carry it on."""

    def __init__(
        self,
        state_dir: Path,
        prep: Preparation | None = None,
        *,
        apps: Apps | None = None,
        say: Callable[[str], None] = _say,
    ):
        self.path = state_dir / "diskswap.json"
        self.lock_path = state_dir / "diskswap.lock"
        self.temp = state_dir / "new-drive"
        self.prep = prep or Preparation(say=say)
        self.apps = apps or Apps()
        self.say = say

    # -- the record --------------------------------------------------------------------------
    def state(self) -> dict[str, Any] | None:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return data if isinstance(data, dict) and data.get("phase") else None

    def _save(self, state: dict[str, Any]) -> None:
        safefs.write_private(self.path, json.dumps(state))

    def _need(self, *phases: str) -> dict[str, Any]:
        state = self.state()
        if state is None:
            raise DiskError("no drive is being replaced")
        if state["phase"] not in phases:
            raise DiskError("that can't be done at this step")
        return state

    @contextlib.contextmanager
    def _alone(self) -> Iterator[None]:
        """Held for as long as a process works on it; the kernel lets go when it dies."""
        handle = self._lock_file()
        try:
            for left in range(20, -1, -1):  # ``running`` holds it for an instant
                try:
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError as error:
                    if not left:
                        raise DiskError("the drive is already being worked on") from error
                    time.sleep(0.05)
            yield
        finally:
            os.close(handle)

    def _lock_file(self) -> int:
        safefs.private_dir(self.path.parent)
        return os.open(self.lock_path, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)

    def running(self) -> bool:
        handle = self._lock_file()
        try:
            fcntl.flock(handle, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        finally:
            os.close(handle)
        return False

    def view(self) -> dict[str, Any] | None:
        """The record, with whether something is working on it now."""
        state = self.state()
        if state is None:
            return None
        active = self.running()
        fresh = time.time() - float(state.get("spawned") or 0) < STARTING_SECONDS
        starting = fresh and state["phase"] == "copying"
        if state["phase"] == "copying" and not active and not starting and not state.get("error"):
            state["error"] = (
                "The copy was interrupted. It carries on by itself, where it was, in a minute"
            )
        return {**state, "active": active or (starting and not state.get("error"))}

    # -- choosing ----------------------------------------------------------------------------
    def begin(self, mount: str, path: str, fingerprint: str, erase: str) -> dict[str, Any]:
        """Check the two drives and record what is to be done; writes to neither."""
        if self.state() is not None:
            raise DiskError("a drive is already being replaced")
        if shutil.which("rsync") is None:
            raise DiskError("rsync isn't installed (sudo apt install rsync)")
        fstab = self.prep._fstab()
        disks = self.prep._survey(fstab)
        old = next((d for d in disks if replaceable(d, fstab) == mount), None)
        if old is None:
            raise DiskError(f"the drive at {mount} can't be replaced from here")
        new = self.prep.check(path, fingerprint, erase)
        used = _used(mount)
        if new.size * FORMATTED_SHARE < used + SPARE_BYTES:
            raise DiskError(
                f"{new.model} is too small: {size_text(used)} is on the old drive, "
                f"and the new one holds {size_text(new.size)}"
            )
        labels = {label for disk in disks for label in disk.labels}
        labels |= {e.spec.removeprefix("LABEL=") for e in fstab_entries(fstab)}
        base = mount.rsplit("/", 1)[1][:14]
        label = next(name for name in (f"{base}{c}" for c in "bcdefghjkm") if name not in labels)
        state = {
            "phase": "copying",
            "mount": mount,
            "old": {**_about(old), "uuid": self._uuid_at(mount)},
            "new": {**_about(new), "fingerprint": fingerprint, "erase": erase, "label": label},
            "total": used,
            "copied": 0,
            "started": time.time(),
            "spawned": time.time(),
        }
        self._save(state)
        return state

    def _uuid_at(self, mount: str) -> str:
        code, out = self.prep.run(["findmnt", "-n", "-o", "SOURCE", "--mountpoint", mount])
        if code != 0 or not out.strip():
            raise DiskError(f"nothing is mounted at {mount}")
        return self._uuid_of(out.strip().split("[", 1)[0])

    def _uuid_of(self, device: str) -> str:
        code, out = self.prep.run(["blkid", "-p", "-s", "UUID", "-o", "value", device])
        if code != 0 or not out.strip():
            raise DiskError(f"could not read what {device} is")
        return out.strip()

    def _device(self, uuid: str) -> str:
        """The partition holding this filesystem, whatever it is called today."""
        for disk in self._devices():
            for node in walk(disk):
                code, out = self.prep.run(
                    ["blkid", "-p", "-s", "UUID", "-o", "value", str(node.get("path"))]
                )
                if code == 0 and out.strip() == uuid:
                    return str(node["path"])
        raise DiskError("the drive isn't connected")

    def _devices(self) -> list[dict[str, Any]]:
        from .disks import _devices

        return [d for d in _devices(self.prep.run) if d.get("type") in self.prep.types]

    # -- copying -----------------------------------------------------------------------------
    def copy(self) -> None:
        with self._alone():
            state = self._need("copying")
            state.pop("error", None)
            self._save(state)
            try:
                self._copy(state)
            except (DiskError, OSError) as error:
                self._save({**state, "error": str(error)})
                raise DiskError(str(error)) from error

    def _copy(self, state: dict[str, Any]) -> None:
        new = state["new"]
        if not new.get("uuid"):
            disk = self.prep.check(new["path"], new["fingerprint"], new["erase"])
            new["uuid"] = self._uuid_of(self.prep._format(disk, new["label"]))
            self._save(state)
        self._mount_new(new["uuid"])
        self._check_old(state)
        begun, at_first = time.time(), _used(str(self.temp))
        state["total"] = _used(state["mount"])

        def progress() -> None:
            copied = _used(str(self.temp))
            elapsed = max(1.0, time.time() - begun)
            state["copied"] = min(copied, state["total"])
            state["speed"] = max(0, int((copied - at_first) / elapsed))
            self._save(state)

        code, said = self._rsync(state["mount"], progress)
        progress()
        state["unreadable"] = said if code == PARTIAL else ""
        state |= {"phase": "copied", "copied_at": time.time()}
        self._save(state)

    def _mount_new(self, uuid: str) -> None:
        device = self._device(uuid)
        self.temp.mkdir(mode=0o700, exist_ok=True)
        if not os.path.ismount(self.temp):
            self.prep._do(["mount", device, str(self.temp)])
        if self._uuid_at(str(self.temp)) != uuid:
            raise DiskError(f"another drive is mounted at {self.temp}")

    def _check_old(self, state: dict[str, Any]) -> None:
        if self._uuid_at(state["mount"]) != state["old"]["uuid"]:
            raise DiskError(f"the drive at {state['mount']} is not the one being replaced")

    def _rsync(self, mount: str, progress: Callable[[], None] | None = None) -> tuple[int, str]:
        """Make the new drive the same as the old; returns rsync's verdict and its complaints."""
        # Behind anything that plays or downloads.
        polite = [["nice", "-n", "10"], ["ionice", "-c", "2", "-n", "7"]]
        prefix = [word for args in polite if shutil.which(args[0]) for word in args]
        with tempfile.TemporaryFile("w+", errors="replace") as errors:
            child = subprocess.Popen(
                [*prefix, *RSYNC, f"{mount}/", f"{self.temp}/"],
                stdout=subprocess.DEVNULL,
                stderr=errors,
            )
            try:
                while child.poll() is None:
                    with contextlib.suppress(subprocess.TimeoutExpired):
                        child.wait(SAVE_SECONDS)
                    if progress is not None:
                        progress()
            finally:
                if child.poll() is None:
                    child.terminate()
                    child.wait()
            size = errors.tell()
            errors.seek(max(0, size - 2000))
            said = errors.read().strip()
        if child.returncode not in (0, VANISHED, PARTIAL):
            raise DiskError(f"the copy stopped: {said[-400:] or f'rsync {child.returncode}'}")
        return child.returncode, said

    def _differences(self, mount: str) -> list[str]:
        args = [*RSYNC, "--dry-run", "--itemize-changes", f"{mount}/", f"{self.temp}/"]
        done = subprocess.run(args, capture_output=True, text=True, errors="replace", check=False)
        if done.returncode not in (0, VANISHED, PARTIAL):
            raise DiskError(f"the drives could not be compared: {done.stderr.strip()[-300:]}")
        # What can't even be listed is missing from both sides, so rsync's complaints count too.
        unread = [line for line in done.stderr.splitlines() if line.startswith("rsync: ")]
        if done.returncode == PARTIAL and not unread:
            raise DiskError(f"the drives could not be compared: {done.stderr.strip()[-300:]}")
        return [*differences(done.stdout), *(unread if done.returncode == PARTIAL else [])]

    # -- changing over -----------------------------------------------------------------------
    def finish(self, accept_missing: bool = False) -> None:
        with self._alone():
            state = self._need("copied")
            accepted = set(state.get("missing") or []) if accept_missing else set()
            state.pop("error", None)
            mount = state["mount"]
            self._mount_new(state["new"]["uuid"])
            self._check_old(state)
            state |= {"phase": "finishing", "stopped": self.apps.using()}
            self._save(state)
            try:
                self.say(f"Stopping {len(state['stopped'])} apps that use your files")
                self.apps.stop(state["stopped"])
                self._catch_up(state, accepted)
                self._change_over(state)
                state["phase"] = "done"
                state["finished"] = time.time()
            except (DiskError, OSError, subprocess.TimeoutExpired) as error:
                state |= {"phase": "copied", "error": str(error)}
                if not self._in_use(mount, state["old"]["uuid"]):
                    raise
                raise DiskError(f"{error}. The old drive is still the one in use") from error
            finally:
                # Killed here, the record still says "finishing", and ``repair`` does the rest.
                self._start_apps(state)
                self._save(state)
            self._leave_temp()
            free = os.statvfs(mount)
            self.say(f"Done: {mount} is the new drive, with {size_text(_free(free))} free")

    def _catch_up(self, state: dict[str, Any], accepted: set[str]) -> None:
        mount = state["mount"]
        self.say("Copying what changed since")
        for _ in range(2):  # something outside the apps can still write between the two
            self._rsync(mount)
            os.sync()
            self.say("Comparing the two drives")
            left = self._differences(mount)
            if not set(left) - accepted:
                break
        missing = [name for name in left if name not in accepted]
        if missing:
            state["missing"] = left[:KEPT_NAMES]
            state["missing_count"] = len(left)
            for name in left[:20]:
                self.say(f"  not copied: {name}")
            raise DiskError(f"{len(left)} files could not be copied")
        self.say(f"They match, except for {len(left)} files" if left else "They match")

    def _change_over(self, state: dict[str, Any]) -> None:
        mount, new = state["mount"], state["new"]
        before = self.prep._fstab()
        after = swap_line(before, mount, new["label"])
        entry = _line(after, mount)
        assert entry is not None
        old_device, new_device = self._device(state["old"]["uuid"]), self._device(new["uuid"])
        state["branches"] = self._branches(before)
        self._save(state)
        self.say(f"Putting the new drive at {mount}")
        try:
            self._without(state["branches"], before, mount)
            self._unmount(mount)
            self._unmount(str(self.temp))
            write_fstab(before, after, self.prep.run, self.prep.etc)
            self.prep._do(["mount", new_device, mount, "-o", ",".join(entry.options)])
            if self._uuid_at(mount) != new["uuid"]:
                raise DiskError(f"the new drive did not mount at {mount}")
            self._restore_branches(state, after)
        except (DiskError, FixError, OSError) as error:
            self.say(f"That failed, so the old drive goes back: {error}")
            try:
                if self.prep._fstab() == after:
                    write_fstab(after, before, self.prep.run, self.prep.etc)
                if os.path.ismount(mount) and self._uuid_at(mount) != state["old"]["uuid"]:
                    self._unmount(mount)
                if not os.path.ismount(mount):
                    self.prep._do(["mount", old_device, mount])
                self._restore_branches(state, before)
            except (DiskError, FixError, OSError) as second:
                raise DiskError(
                    f"{error}. The old drive could not be put back either ({second}). "
                    "Its files are safe; restart the server to get it back"
                ) from error
            raise DiskError(str(error)) from error

    def _in_use(self, mount: str, uuid: str) -> bool:
        try:
            return self._uuid_at(mount) == uuid
        except DiskError:
            return False

    def _unmount(self, target: str) -> None:
        said = ""
        for _ in range(5):  # an app that just stopped can hold it a moment longer
            if not os.path.ismount(target):
                return
            code, said = self.prep.run(["umount", target])
            if code == 0:
                return
            time.sleep(1)
        raise DiskError(f"{target} is still in use: {said.strip()[-200:].rstrip('.')}")

    # -- the running pool --------------------------------------------------------------------
    def _branches(self, fstab: str) -> str:
        pool = find_pool(fstab)
        return "" if pool is None else self.prep._setting(pool, "branches")

    def _without(self, branches: str, fstab: str, mount: str) -> None:
        """Take the drive out of the running pool, which would keep it from being unmounted."""
        pool = find_pool(fstab)
        rest = [b for b in branches.split(":") if b and b.split("=", 1)[0] != mount]
        if pool is not None and rest and len(rest) < len([b for b in branches.split(":") if b]):
            self._set_branches(pool.target, ":".join(rest))

    def _restore_branches(self, state: dict[str, Any], fstab: str) -> None:
        pool, branches = find_pool(fstab), str(state.get("branches") or "")
        if pool is not None and branches and self._branches(fstab) != branches:
            self._set_branches(pool.target, branches)

    @staticmethod
    def _set_branches(target: str, branches: str) -> None:
        os.setxattr(f"{target}/{CONTROL}", "user.mergerfs.branches", branches.encode())

    def _start_apps(self, state: dict[str, Any]) -> None:
        names = state.pop("stopped", None) or []
        if not names:
            return
        self.say("Starting the apps again")
        left = self.apps.start(names)
        if left:
            self.say(f"These did not start: {', '.join(left)}")
            state["not_started"] = left

    # -- when it was cut off, or is over -----------------------------------------------------
    def repair(self) -> bool:
        """Put things right after a change-over that was cut off (the server lost power, the
        daemon stopped). Does nothing at any other time; returns whether it did something."""
        state = self.state()
        if state is None or state["phase"] != "finishing" or self.running():
            return False
        with self._alone():
            state = self._need("finishing")
            fstab, mount = self.prep._fstab(), state["mount"]
            entry = _line(fstab, mount)
            changed = entry is not None and entry.spec == f"LABEL={state['new']['label']}"
            wanted = state["new" if changed else "old"]["uuid"]
            trouble = ""
            try:
                if os.path.ismount(mount) and self._uuid_at(mount) != wanted:
                    self._unmount(mount)
                if changed:
                    self._leave_temp()
                if not os.path.ismount(mount):
                    self.prep._do(["mount", self._device(wanted), mount])
                self._restore_branches(state, fstab)
            except (DiskError, OSError) as error:
                trouble = f" {mount} could not be put back by itself: {error}."
            self._start_apps(state)  # as after any start of the server with a drive missing
            if changed:
                state |= {"phase": "done", "finished": time.time()}
                if trouble:
                    state["error"] = trouble.strip()
            else:
                state |= {
                    "phase": "copied",
                    "error": "The change-over was interrupted, so the old drive is still in use."
                    + trouble,
                }
            self._save(state)
        return True

    def _leave_temp(self) -> None:
        try:
            self._unmount(str(self.temp))
            if self.temp.is_dir():
                self.temp.rmdir()
        except (DiskError, OSError) as error:
            self.say(f"{self.temp} was left in place: {error}")

    def cancel(self) -> None:
        """Stop copying and forget it. The old drive never stopped being the one in use."""
        state = self._need("copying", "copied")
        pid = int(state.get("pid") or 0)
        if self.running() and pid > 1:
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid, signal.SIGTERM)
            for _ in range(100):
                if not self.running():
                    break
                time.sleep(0.1)
        with self._alone():
            self._leave_temp()
            self.path.unlink(missing_ok=True)

    def clear(self) -> None:
        self._need("done")
        self.path.unlink(missing_ok=True)

    def announced(self, news: str) -> bool:
        """Whether this was told already; remembers it for the next time."""
        try:
            with self._alone():
                state = self.state()
                if state is None or state.get("announced") == news:
                    return True
                self._save({**state, "announced": news})
                return False
        except DiskError:
            return True  # being worked on: there will be other news

    def again(self, resumed: bool = False) -> None:
        """Have the copy carry on (the caller starts it)."""
        state = self._need("copying")
        if self.running():
            raise DiskError("it is still copying")
        state.pop("error", None)
        # Counted so a copy that keeps dying without a word is not started for ever.
        tries = int(state.get("resumes") or 0) + 1 if resumed else 0
        self._save({**state, "spawned": time.time(), "resumes": tries})

    def work(self) -> None:
        """``copy`` as a process of its own, one ``cancel`` can stop."""

        def stop(*_: Any) -> None:
            raise SystemExit(1)

        signal.signal(signal.SIGTERM, stop)
        state = self._need("copying")
        self._save({**state, "pid": os.getpid()})
        self.copy()


def _about(disk: Disk) -> dict[str, Any]:
    return {
        "path": disk.path,
        "model": disk.model,
        "serial": disk.serial,
        "code": disk.code,
        "size": disk.size,
        "kind": disk.kind,
        "usb": disk.usb,
    }


def _used(path: str) -> int:
    info = os.statvfs(path)
    return (info.f_blocks - info.f_bfree) * info.f_frsize


def _free(info: os.statvfs_result) -> int:
    return info.f_bavail * info.f_frsize


def _cancelled(*_: Any) -> None:
    """Undone like any other failure; asking twice must not interrupt the undoing."""
    for number in (signal.SIGTERM, signal.SIGINT):
        signal.signal(number, signal.SIG_IGN)
    raise DiskError("it was cancelled")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="saltbox_ui.diskswap", description="Replace a drive")
    parser.add_argument("step", choices=("copy", "finish"))
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--accept-missing", action="store_true")
    args = parser.parse_args(argv)
    swap = Swap(args.state_dir)
    try:
        if args.step == "copy":
            swap.work()
        else:
            for number in (signal.SIGTERM, signal.SIGINT):
                signal.signal(number, _cancelled)
            swap.finish(args.accept_missing)
    except (DiskError, OSError) as error:
        _say(f"Stopped: {error}.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
