"""Prepare real (throwaway) drives and add them to a real mergerfs pool.

    sudo .venv/bin/python scripts/disk_test.py

Makes disk images in a temporary folder, attaches them as loop devices and works on those alone:
only loop devices this script attached are ever offered to the code under test. Everything is
mounted in a private mount namespace, so nothing shows outside it. Needs root, mergerfs, sfdisk,
mkfs.ext4 and wipefs. The unit tests cover what is refused; this covers what is done.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from saltbox_ui import disks  # noqa: E402
from saltbox_ui.doctor.probe import _default_run  # noqa: E402

MB = 1024 * 1024


def sh(*args: str, stdin: str | None = None) -> str:
    done = subprocess.run(args, input=stdin, capture_output=True, text=True, check=False)
    if done.returncode != 0:
        raise SystemExit(f"{' '.join(args)}: {done.stderr or done.stdout}")
    return done.stdout.strip()


def expect(what: str, ok: bool) -> None:
    print(("ok    " if ok else "FAIL  ") + what)
    if not ok:
        raise SystemExit(1)


def inside(tmp: Path) -> None:
    sh("mount", "-t", "tmpfs", "tmpfs", "/mnt")  # this namespace's own /mnt
    etc = tmp / "etc"
    etc.mkdir()
    loops: list[str] = []

    def attach(name: str, size: int = 200) -> str:
        image = tmp / f"{name}.img"
        with image.open("wb") as file:
            file.truncate(size * MB)
        loops.append(sh("losetup", "--find", "--show", "--partscan", str(image)))
        return loops[-1]

    def run(args: list[str]) -> tuple[int, str]:
        # Only the drives made here exist as far as the code under test can tell.
        return _default_run([*args, *loops] if args[0] == "lsblk" else args)

    said: list[str] = []
    job = disks.Preparation(run, etc=etc, types=("loop",), smallest=0, say=said.append)

    def survey() -> dict[str, disks.Disk]:
        found = disks.survey(run, (etc / "fstab").read_text(), types=("loop",), smallest=0)
        return {d.path: d for d in found}

    def refused(path: str, why: str, **changes: str) -> None:
        disk = survey()[path]
        given = {"fingerprint": disk.fingerprint, "erase": "", **changes}
        use = "pool"
        fstab = (etc / "fstab").read_text()
        target = disks.next_target(use, fstab, list(survey().values()))
        try:
            job.prepare(path, given["fingerprint"], use, target, given["erase"])
        except disks.DiskError as error:
            expect(f"refused: {error}", why in str(error))
            expect("  and /etc/fstab is untouched", (etc / "fstab").read_text() == fstab)
            return
        expect(f"refuses a drive when {why}", False)

    try:
        first = attach("first")
        sh("mkfs.ext4", "-q", "-L", "disk1", first)
        os.makedirs("/mnt/disk1")
        os.makedirs("/mnt/local")
        sh("mount", first, "/mnt/disk1")
        os.makedirs("/mnt/disk1/Media/Movies")
        os.chown("/mnt/disk1", 1000, 1000)
        os.chown("/mnt/disk1/Media/Movies", 1000, 1000)
        (etc / "fstab").write_text(
            "LABEL=disk1 /mnt/disk1 ext4 defaults,nofail 0 2\n"
            "/mnt/disk* /mnt/local fuse.mergerfs allow_other,category.create=epmfs,nofail 0 0\n"
        )
        sh(
            "mergerfs",
            "-o",
            "allow_other,category.create=epmfs,minfreespace=1M",
            "/mnt/disk*",
            "/mnt/local",
        )
        before = os.statvfs("/mnt/local").f_blocks

        blank, full, member = attach("blank"), attach("full", 300), attach("member")
        sh("sfdisk", "-q", full, stdin="label: gpt\n,100M,L\n,,L\n")
        sh("partx", "--update", full)
        sh("mkfs.ext4", "-q", "-L", "holiday", f"{full}p2")
        sh("mkfs.ext4", "-q", "-L", "old", member)
        states = {path: disk.state for path, disk in survey().items()}
        expect(
            f"each drive is told apart: {states}",
            [states[p] for p in (first, blank, full, member)] == ["pool", "blank", "data", "data"],
        )

        refused(first, "In the pool")
        refused(full, "erasing it was not confirmed")
        refused(blank, "not the same as when it was chosen", fingerprint="0" * 32)
        os.makedirs("/mnt/elsewhere")
        sh("mount", member, "/mnt/elsewhere")
        refused(member, "In use at /mnt/elsewhere")
        sh("umount", "/mnt/elsewhere")

        # The kernel's word is final, even if the list of drives had missed a use.
        disk = survey()[blank]
        held = os.open(blank, os.O_RDWR | os.O_EXCL)
        refused(blank, "something is using it")
        os.close(held)

        job.prepare(blank, disk.fingerprint, "pool", "/mnt/disk2")
        print("\n".join(f"      {line}" for line in said))
        fstab = (etc / "fstab").read_text()
        expect("the drive is mounted", os.path.ismount("/mnt/disk2"))
        expect("fstab mounts it by label", "LABEL=disk2 /mnt/disk2 ext4 defaults,nofail" in fstab)
        expect("the pool grew while mounted", os.statvfs("/mnt/local").f_blocks > before * 1.5)
        made = os.stat("/mnt/disk2/Media/Movies")
        expect("it has the pool's folders and owner", (made.st_uid, made.st_gid) == (1000, 1000))
        Path("/mnt/local/Media/Movies/film.mkv").write_bytes(b"x" * MB)
        expect("a new film lands on it", Path("/mnt/disk2/Media/Movies/film.mkv").exists())
        expect("it is listed in the pool now", survey()[blank].state == "pool")

        disk = survey()[full]
        job.prepare(full, disk.fingerprint, "fast", "/mnt/fast", erase=disk.code.lower())
        expect("a drive with data is erased once agreed", os.path.ismount("/mnt/fast"))
        expect("a fast drive stays out of the pool", survey()[full].state == "used")
        sh("umount", "/mnt/fast")
        flags = sh("lsattr", "-d", "/mnt/fast").split()[0]
        expect(f"its folder can't be written to while it is missing ({flags})", "i" in flags)
        expect("a drive fstab names is left alone", "fstab" in survey()[full].note)
        refused(full, "/etc/fstab mounts it at /mnt/fast")

        # A pool that names each drive gets the new one added to its line.
        sh("chattr", "-i", "/mnt/fast")
        text = (etc / "fstab").read_text().replace("/mnt/disk* ", "/mnt/disk1:/mnt/disk2 ")
        (etc / "fstab").write_text(text)
        disk = survey()[member]
        job.prepare(member, disk.fingerprint, "pool", "/mnt/disk3", erase=disk.code)
        expect(
            "a pool that lists its drives lists the new one",
            "/mnt/disk1:/mnt/disk2:/mnt/disk3 /mnt/local" in (etc / "fstab").read_text(),
        )

        # When something fails after formatting, everything but the drive is put back.
        spare = attach("spare")
        fstab, disk = (etc / "fstab").read_text(), survey()[spare]
        job._hand_over = lambda *_: (_ for _ in ()).throw(OSError("made to fail"))
        try:
            job.prepare(spare, disk.fingerprint, "pool", "/mnt/disk4")
            expect("a failure is reported", False)
        except disks.DiskError as error:
            expect(f"undone: {error}", "made to fail" in str(error))
        expect("/etc/fstab is put back", (etc / "fstab").read_text() == fstab)
        expect("the folder is gone", not os.path.lexists("/mnt/disk4"))
    finally:
        for target in ("local", "disk1", "disk2", "disk3", "disk4", "fast", "elsewhere"):
            subprocess.run(["umount", "-l", f"/mnt/{target}"], capture_output=True, check=False)
        for loop in loops:
            subprocess.run(["losetup", "--detach", loop], check=False)
    print("All good.")


def main() -> int:
    if os.geteuid() != 0:
        raise SystemExit("needs root")
    if "--inside" not in sys.argv:
        command = ["unshare", "--mount", "--propagation", "private", sys.executable, __file__]
        return subprocess.call([*command, "--inside"])
    with tempfile.TemporaryDirectory(prefix="saltbox-ui-disks-") as tmp:
        inside(Path(tmp))
    return 0


if __name__ == "__main__":
    sys.exit(main())
