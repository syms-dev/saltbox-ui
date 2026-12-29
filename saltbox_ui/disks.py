"""The server's drives, and putting a new one to use.

``survey`` says what each drive is for. ``prepare`` takes one that is not in use, gives it a
single ext4 partition, mounts it by label from ``/etc/fstab`` and, when asked, adds it to the
mergerfs pool without unmounting the pool.

Erasing the wrong drive can't be undone, so ``prepare`` trusts nothing it was told: it reads the
drives again, refuses one that differs in any way from what the person was shown, refuses any that
is mounted, named in ``fstab`` or part of a RAID, LVM or ZFS set, and asks the kernel for sole use
of the drive before writing to it.
"""

from __future__ import annotations

import argparse
import errno
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from fnmatch import fnmatch
from pathlib import Path
from typing import Any

from .doctor.checks import POOL_TYPES, MountLine, fstab_entries
from .doctor.fixes import DEVICE_TIMEOUT, FixError, write_fstab
from .doctor.probe import Runner, _default_run

COLUMNS = (
    "NAME,PATH,TYPE,SIZE,MODEL,SERIAL,WWN,FSTYPE,LABEL,UUID,PARTUUID,PARTLABEL,"
    "MOUNTPOINTS,ROTA,TRAN,RO"
)
# A partition table and a filesystem fit in far less; this leaves out card readers and the like.
SMALLEST = 8 * 1000**3
# Filesystem "types" that mark a drive as one piece of something larger.
MEMBERS = {
    "LVM2_member": "LVM",
    "linux_raid_member": "RAID",
    "isw_raid_member": "RAID",
    "ddf_raid_member": "RAID",
    "zfs_member": "ZFS",
    "crypto_LUKS": "encryption (LUKS)",
    "bcache": "bcache",
    "drbd": "DRBD",
    "ceph_bluestore": "Ceph",
}
SYSTEM_TARGETS = {
    "/",
    "/boot",
    "/boot/efi",
    "/efi",
    "/usr",
    "/var",
    "/home",
    "/opt",
    "/srv",
    "[SWAP]",
}
MANAGED_BY_SALTBOX = "/mnt/unionfs"
FAST_NAME = "fast"
SAFE_TARGET = re.compile(r"/mnt/[A-Za-z0-9][A-Za-z0-9._-]{0,15}(/[A-Za-z0-9][A-Za-z0-9._-]{0,15})?")
CONTROL = ".mergerfs"


class DiskError(Exception):
    """The drive was not prepared; the message says why."""


@dataclass
class Disk:
    path: str
    name: str
    model: str
    serial: str
    size: int
    kind: str  # "HDD", "SSD" or "NVMe"
    usb: bool
    state: str  # "system", "pool", "used", "data" or "blank"
    # Where it is mounted, or why it can't be used here.
    note: str
    # What is on it now, in words: 'ext4 "media" (4.0 TB)'.
    contents: list[str]
    # What to type to agree to erasing it: the end of its serial number, or its name.
    code: str
    # Changes when anything about the drive does; the job refuses a drive that changed.
    fingerprint: str
    mounts: list[str] = field(default_factory=list)
    labels: list[str] = field(default_factory=list)

    @property
    def free_to_use(self) -> bool:
        return self.state in ("data", "blank")

    def as_dict(self) -> dict[str, Any]:
        return {k: v for k, v in self.__dict__.items()} | {"free_to_use": self.free_to_use}


@dataclass
class Pool:
    target: str
    branches: list[str]  # without their modes; a branch can be a pattern (/mnt/disk*)
    line: MountLine

    def holds(self, mount: str) -> bool:
        return any(fnmatch(mount, branch) for branch in self.branches)


def walk(node: dict[str, Any]) -> list[dict[str, Any]]:
    return [node, *(n for child in node.get("children") or [] for n in walk(child))]


def size_text(size: float) -> str:
    """As drives are sold: 4 TB is 4e12 bytes."""
    for unit, step in (("TB", 1e12), ("GB", 1e9), ("MB", 1e6)):
        if size >= step:
            return f"{size / step:.1f} {unit}"
    return f"{int(size)} bytes"


def find_pool(fstab: str) -> Pool | None:
    """The mergerfs pool of drives in ``fstab``; Saltbox's own union is made by a service."""
    for line in fstab_entries(fstab):
        if line.fstype in POOL_TYPES and line.target != MANAGED_BY_SALTBOX:
            branches = [b.split("=", 1)[0] for b in line.spec.split(":")]
            branches = [b for b in branches if b.startswith("/")]
            if branches:
                return Pool(line.target, branches, line)
    return None


BY_NAME = {"UUID": "uuid", "LABEL": "label", "PARTUUID": "partuuid", "PARTLABEL": "partlabel"}


def _named_in_fstab(node: dict[str, Any], entries: list[MountLine]) -> str | None:
    """Where ``fstab`` mounts this partition, if it does."""
    for entry in entries:
        kind, _, value = entry.spec.partition("=")
        value = value.strip('"').lower()
        if kind in BY_NAME and value and str(node.get(BY_NAME[kind]) or "").lower() == value:
            return entry.target
        path = str(node.get("path") or "")
        device = entry.spec if entry.spec.startswith("/dev/") else ""
        if device and path and os.path.realpath(device) == os.path.realpath(path):
            return entry.target
    return None


def _contents(disk: dict[str, Any]) -> list[str]:
    found = []
    for node in walk(disk):
        if node is disk and not node.get("fstype") and not node.get("signature"):
            continue
        what = str(node.get("fstype") or node.get("signature") or "an unformatted partition")
        label = f' "{node["label"]}"' if node.get("label") else ""
        found.append(f"{what}{label} ({size_text(float(node.get('size') or 0))})")
    return found


def _state(
    disk: dict[str, Any], every: list[dict[str, Any]], entries: list[MountLine], pool: Pool | None
) -> tuple[str, str]:
    nodes = walk(disk)
    mounts = [m for n in nodes for m in n.get("mountpoints") or [] if m]
    if any(m in SYSTEM_TARGETS for m in mounts):
        return "system", "The server runs from it"
    if pool is not None and any(pool.holds(m) for m in mounts):
        return "pool", f"In the pool at {pool.target}, as {', '.join(mounts)}"
    if mounts:
        return "used", f"In use at {', '.join(mounts)}"
    for node in nodes:
        if node.get("fstype") in MEMBERS:
            return "used", f"Part of {MEMBERS[node['fstype']]}"
        if node.get("fstype") == "swap":
            return "used", "Holds swap space"
        if node is not disk and node.get("type") != "part":
            return "used", f"In use by {node.get('type')}"
        target = _named_in_fstab(node, entries)
        if target is not None:
            return "used", f"/etc/fstab mounts it at {target}, but it isn't mounted now"
        # Btrfs can span drives, and shows as mounted on one of them only.
        if node.get("fstype") == "btrfs" and any(
            other.get("uuid") == node.get("uuid") and other.get("path") != node.get("path")
            for device in every
            for other in walk(device)
        ):
            return "used", "Part of a btrfs filesystem on more than one drive"
    if disk.get("ro") in (True, 1, "1"):
        return "used", "It is read-only"
    if any(node.get("unread") for node in nodes):
        return "used", "It could not be read"
    if len(nodes) > 1 or disk.get("fstype") or disk.get("signature"):
        return "data", ""
    return "blank", ""


def _fingerprint(disk: dict[str, Any]) -> str:
    fields = ("path", "size", "serial", "wwn", "fstype", "label", "uuid", "partuuid", "signature")
    known = [[str(node.get(f) or "") for f in fields] for node in walk(disk)]
    return hashlib.sha256(json.dumps(known).encode()).hexdigest()[:32]


def _code(disk: dict[str, Any]) -> str:
    serial = re.sub(r"[^A-Za-z0-9]", "", str(disk.get("serial") or ""))
    return serial[-4:].upper() if len(serial) >= 4 else str(disk.get("name") or "").upper()


def _devices(run: Runner) -> list[dict[str, Any]]:
    code, out = run(["lsblk", "-J", "-b", "-o", COLUMNS])
    if code != 0:
        raise DiskError(f"could not list the drives: {out.strip()[:200]}")
    try:
        return list((json.loads(out) or {}).get("blockdevices") or [])
    except (ValueError, AttributeError) as error:
        raise DiskError("could not read the list of drives") from error


def _read_directly(run: Runner, disk: dict[str, Any]) -> None:
    """Fill in what is on an unmounted drive from the drive itself.

    ``lsblk`` repeats what udev noted earlier, which can be out of date or missing: a drive
    with films on it could look empty. ``unread`` marks one that can't be read at all.
    """
    for node in walk(disk):
        path = str(node.get("path") or "")
        code, out = run(["blkid", "-p", "-o", "export", path])
        known = dict(line.split("=", 1) for line in out.splitlines() if "=" in line)
        if code == 0:
            for key, name in (("TYPE", "fstype"), ("LABEL", "label"), ("UUID", "uuid")):
                if known.get(key):
                    node[name] = known[key].replace("\\ ", " ")
        if not node.get("fstype") and not node.get("children"):
            # No filesystem by blkid: only a drive with no signature of any kind is empty.
            code, out = run(["wipefs", "--noheadings", "--output", "TYPE", path])
            if code != 0:
                node["unread"] = True
            elif out.split():
                node["signature"] = ", ".join(dict.fromkeys(out.split()))


def survey(
    run: Runner, fstab: str, *, types: tuple[str, ...] = ("disk",), smallest: int = SMALLEST
) -> list[Disk]:
    """Every drive, with what it is used for."""
    devices = _devices(run)
    entries, pool = fstab_entries(fstab), find_pool(fstab)
    found = []
    for disk in devices:
        size = int(disk.get("size") or 0)
        name = str(disk.get("name") or "")
        if disk.get("type") not in types or size < smallest or name.startswith(("zram", "nbd")):
            continue
        if not any(m for n in walk(disk) for m in n.get("mountpoints") or []):
            _read_directly(run, disk)
        state, note = _state(disk, devices, entries, pool)
        tran = str(disk.get("tran") or "")
        spins = str(disk.get("rota")).lower() in {"true", "1"}
        found.append(
            Disk(
                path=str(disk.get("path") or f"/dev/{name}"),
                name=name,
                model=str(disk.get("model") or "").strip() or "Unknown model",
                serial=str(disk.get("serial") or "").strip(),
                size=size,
                kind="NVMe" if tran == "nvme" else "HDD" if spins else "SSD",
                usb=tran == "usb",
                state=state,
                note=note,
                contents=_contents(disk),
                code=_code(disk),
                fingerprint=_fingerprint(disk),
                mounts=[m for n in walk(disk) for m in n.get("mountpoints") or [] if m],
                labels=[str(n["label"]) for n in walk(disk) if n.get("label")],
            )
        )
    return found


def next_target(
    use: str, fstab: str, disks: list[Disk], exists: Callable[[str], bool] = os.path.lexists
) -> str:
    """Where the next drive is mounted: the pool's next number, or /mnt/fast."""
    taken = {entry.target for entry in fstab_entries(fstab)}
    labels = {label for disk in disks for label in disk.labels}
    pool = find_pool(fstab)

    def free(target: str) -> bool:
        return (
            target not in taken
            and target.rsplit("/", 1)[1] not in labels
            and not exists(target)
            and SAFE_TARGET.fullmatch(target) is not None
        )

    if use == "fast":
        names = [FAST_NAME, *(f"{FAST_NAME}{n}" for n in range(2, 10))]
        for target in (f"/mnt/{name}" for name in names):
            if free(target) and not (pool is not None and pool.holds(target)):
                return target
        raise DiskError("no free name is left for the drive")
    if pool is None:
        raise DiskError("there is no mergerfs pool in /etc/fstab to add a drive to")
    patterns = [b for b in pool.branches if "*" in b or "?" in b or "[" in b]
    prefix = "/mnt/disk"
    if patterns:
        prefix = patterns[0][:-1]
        if not patterns[0].endswith("*") or re.search(r"[*?\[]", prefix):
            raise DiskError(f"can't tell what to call the next drive in {patterns[0]}")
        if prefix.endswith("/"):
            prefix += "disk"
    else:
        numbered = [m[1] for b in pool.branches if (m := re.fullmatch(r"(.*?)\d+", b))]
        prefix = numbered[0] if numbered else prefix
    for number in range(1, 100):
        if free(f"{prefix}{number}"):
            return f"{prefix}{number}"
    raise DiskError("no free name is left for the drive")


def add_lines(fstab: str, target: str, pool: Pool | None) -> str:
    """``fstab`` with the new drive's line, and the drive in the pool's list of branches when
    the pool names each one. A drive that is missing at boot never stops the server starting."""
    text = fstab if fstab.endswith("\n") or not fstab else fstab + "\n"
    label = target.rsplit("/", 1)[1]
    line = f"LABEL={label} {target} ext4 defaults,nofail,{DEVICE_TIMEOUT} 0 2\n"
    if pool is None:
        return text + line
    lines, placed = [], False
    for raw in text.splitlines(keepends=True):
        fields = raw.split("#", 1)[0].split()
        if len(fields) >= 4 and fields[1] == pool.target and fields[0] == pool.line.spec:
            lines.append(line)  # before the pool, as the other drives are
            placed = True
            if not pool.holds(target):
                branches = pool.line.spec.split(":")
                mode = "=RW" if all("=" in b for b in branches if b) else ""
                raw = raw.replace(pool.line.spec, f"{pool.line.spec.rstrip(':')}:{target}{mode}", 1)
        lines.append(raw)
    if not placed:
        raise DiskError("the pool's line in /etc/fstab could not be found")
    return "".join(lines)


# -- doing it ------------------------------------------------------------------------------------
def _say(text: str) -> None:
    print(text, flush=True)


class Preparation:
    """One drive, from what it was to mounted (and in the pool)."""

    def __init__(
        self,
        run: Runner = _default_run,
        *,
        etc: Path = Path("/etc"),
        types: tuple[str, ...] = ("disk",),
        smallest: int = SMALLEST,
        say: Callable[[str], None] = _say,
    ):
        self.run, self.etc, self.types, self.smallest, self.say = run, etc, types, smallest, say

    def _do(self, args: list[str], stdin: str | None = None) -> str:
        done = subprocess.run(args, input=stdin, capture_output=True, text=True, check=False)
        if done.returncode != 0:
            why = (done.stderr or done.stdout).strip()[-400:]
            raise DiskError(f"{args[0]} failed: {why or done.returncode}")
        return done.stdout

    def _fstab(self) -> str:
        try:
            return (self.etc / "fstab").read_text(encoding="utf-8")
        except OSError as error:
            raise DiskError(f"cannot read {self.etc / 'fstab'}: {error}") from error

    def _survey(self, fstab: str) -> list[Disk]:
        return survey(self.run, fstab, types=self.types, smallest=self.smallest)

    def check(self, path: str, fingerprint: str, erase: str) -> Disk:
        """The drive, if it is still the one the person was shown and nothing uses it."""
        disk = next((d for d in self._survey(self._fstab()) if d.path == path), None)
        if disk is None:
            raise DiskError(f"{path} is no longer there")
        if not disk.free_to_use:
            raise DiskError(f"{path} can't be used: {disk.note}")
        if disk.fingerprint != fingerprint:
            raise DiskError(f"{path} is not the same as when it was chosen. Choose it again")
        if disk.state == "data" and erase.strip().upper() != disk.code:
            raise DiskError(f"{path} has something on it, and erasing it was not confirmed")
        # A drive with anything mounted or stacked on it can't be opened for sole use.
        try:
            handle = os.open(path, os.O_RDWR | os.O_EXCL | os.O_CLOEXEC)
        except OSError as error:
            why = "something is using it" if error.errno == errno.EBUSY else str(error)
            raise DiskError(f"{path} can't be used: {why}") from error
        try:
            if not stat.S_ISBLK(os.fstat(handle).st_mode):
                raise DiskError(f"{path} is not a drive")
        finally:
            os.close(handle)
        return disk

    def _format(self, disk: Disk, label: str) -> str:
        """Erase the drive and give it one ext4 partition; returns the partition's path."""
        node = self._node(disk.path)
        for part in [n for n in walk(node) if n is not node]:
            self._do(["wipefs", "--all", str(part["path"])])
        self._do(["wipefs", "--all", disk.path])
        self._do(["sfdisk", "--quiet", "--wipe", "always", disk.path], stdin="label: gpt\n,,L\n")
        self.run(["partx", "--update", disk.path])  # the kernel usually noticed by itself
        self.run(["udevadm", "settle", "--timeout=30"])
        parts = [n for n in walk(self._node(disk.path)) if n.get("type") == "part"]
        if len(parts) != 1:
            raise DiskError(f"expected one partition on {disk.path}, found {len(parts)}")
        part = str(parts[0]["path"])
        self.say(f"Formatting {part} as ext4, named {label}")
        # -m 0: nothing kept back for root, which a drive of films has no use for.
        self._do(["mkfs.ext4", "-q", "-m", "0", "-L", label, part])
        self.run(["udevadm", "settle", "--timeout=30"])
        return part

    def _node(self, path: str) -> dict[str, Any]:
        node = next((d for d in _devices(self.run) if d.get("path") == path), None)
        if node is None:
            raise DiskError(f"{path} is no longer there")
        return node

    def prepare(self, path: str, fingerprint: str, use: str, target: str, erase: str = "") -> None:
        old = self._fstab()
        pool = find_pool(old) if use == "pool" else None
        expected = next_target(use, old, self._survey(old))
        if target != expected:
            raise DiskError(f"{target} is not free any more; the next one is {expected}")
        new = add_lines(old, target, pool)
        if pool is not None and not os.path.ismount(pool.target):
            raise DiskError(f"the pool at {pool.target} isn't mounted")
        disk = self.check(path, fingerprint, erase)
        label = target.rsplit("/", 1)[1]
        self.say(f"{disk.path}: {disk.model}, {size_text(disk.size)}, serial {disk.serial or '-'}")
        self.say("Erasing it" if disk.state == "data" else "It is empty")
        part = self._format(disk, label)

        self.say(f"Mounting it at {target}")
        os.makedirs(target, mode=0o755)
        try:
            # Nothing can be written to the folder itself while the drive is missing.
            self._do(["chattr", "+i", target])
            try:
                write_fstab(old, new, self.run, self.etc)
            except FixError as error:
                raise DiskError(str(error)) from error
            self._do(["mount", part, target, "-o", "defaults"])
            code, source = self.run(["findmnt", "-n", "-o", "SOURCE", "--mountpoint", target])
            if code != 0 or source.strip() != part:
                raise DiskError(f"{part} did not mount at {target}")
            self._hand_over(target, pool)
        except (DiskError, OSError) as error:
            self._undo(target, old, new)
            raise DiskError(
                f"{error}. The drive was formatted but is not in use; /etc/fstab is as it was"
            ) from error
        if pool is None:
            self.say(f"Done: {size_text(disk.size)} ready at {target}")
            return
        self._join(pool, target)

    def _undo(self, target: str, old: str, new: str) -> None:
        self.run(["umount", target])
        self.run(["chattr", "-i", target])
        try:
            os.rmdir(target)  # refuses a folder with anything in it
        except OSError as error:
            self.say(f"{target} was left in place: {error}")
        if self._fstab() == new:
            try:
                write_fstab(new, old, self.run, self.etc)
            except (FixError, OSError) as error:
                self.say(f"/etc/fstab still has the new line: {error}")

    def _hand_over(self, target: str, pool: Pool | None) -> None:
        """Give the drive the owner and rights the others have, so the apps can write to it."""
        model = pool.target if pool is not None else "/mnt/local"
        try:
            like = os.stat(model)
        except OSError:
            return
        os.chown(target, like.st_uid, like.st_gid)
        os.chmod(target, stat.S_IMODE(like.st_mode))
        if pool is None or not self._keeps_paths(pool):
            return
        # The pool puts a file only on drives that already have its folder.
        for top in _folders(pool.target):
            inner = _folders(f"{pool.target}/{top}")
            for folder in (top, *(f"{top}/{name}" for name in inner)):
                was = os.stat(f"{pool.target}/{folder}")
                made = f"{target}/{folder}"
                os.makedirs(made, exist_ok=True)
                os.chown(made, was.st_uid, was.st_gid)
                os.chmod(made, stat.S_IMODE(was.st_mode))

    @staticmethod
    def _setting(pool: Pool, name: str) -> str:
        try:
            value = os.getxattr(f"{pool.target}/{CONTROL}", f"user.mergerfs.{name}")
        except OSError:
            return ""
        return value.decode("utf-8", "replace").strip("\x00")

    def _keeps_paths(self, pool: Pool) -> bool:
        return self._setting(pool, "category.create").startswith(("ep", "msp"))

    def _join(self, pool: Pool, target: str) -> None:
        """Add the drive to the running pool; ``fstab`` adds it from the next start on."""
        self.say(f"Adding it to the pool at {pool.target}")

        def there() -> bool:
            branches = self._setting(pool, "branches").split(":")
            return target in {b.split("=", 1)[0] for b in branches}

        try:
            if not there():
                control = f"{pool.target}/{CONTROL}"
                os.setxattr(control, "user.mergerfs.branches", f"+>{target}".encode())
            joined = there()
        except OSError as error:
            self.say(f"The running pool did not take it: {error}")
            joined = False
        if joined:
            free = os.statvfs(pool.target)
            self.say(f"Done: the pool has {size_text(free.f_bavail * free.f_frsize)} free")
        else:
            self.say("Done, but the pool uses the drive only after the server restarts.")


def _folders(path: str) -> list[str]:
    with os.scandir(path) as entries:
        return sorted(
            e.name for e in entries if e.is_dir(follow_symlinks=False) and e.name != "lost+found"
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="saltbox_ui.disks", description="Prepare a drive")
    parser.add_argument("--disk", required=True)
    parser.add_argument("--fingerprint", required=True)
    parser.add_argument("--use", choices=("pool", "fast"), required=True)
    parser.add_argument("--target", required=True)
    parser.add_argument("--erase", default="")
    args = parser.parse_args(argv)
    try:
        Preparation().prepare(args.disk, args.fingerprint, args.use, args.target, args.erase)
    except (DiskError, OSError) as error:
        _say(f"Stopped: {error}.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
