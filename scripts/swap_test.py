"""Replace real (throwaway) drives in a real mergerfs pool.

    sudo .venv/bin/python scripts/swap_test.py

As ``disk_test.py``: disk images attached as loop devices, the only drives the code under test is
shown, in a private mount namespace. Docker is a stand-in that records what it was asked.
"""

from __future__ import annotations

import contextlib
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from disk_test import MB, expect, sh

from saltbox_ui import disks
from saltbox_ui.diskswap import Apps, Swap
from saltbox_ui.doctor.probe import _default_run

FSTAB = """LABEL=disk1 /mnt/disk1 ext4 defaults,nofail 0 2
LABEL=disk2 /mnt/disk2 ext4 defaults,noatime,nofail 0 2
/mnt/disk* /mnt/local fuse.mergerfs allow_other,category.create=mfs,nofail 0 0
"""


class Docker:
    """Two apps that use the media folders, and Traefik, which doesn't."""

    def __init__(self) -> None:
        self.calls: list[list[str]] = []
        self.on_stop = lambda: None

    def __call__(self, args: list[str], timeout: float = 0) -> str:
        self.calls.append(args)
        if args[0] == "ps":
            return "1 2 3"
        if args[0] == "inspect":
            mounts = {"plex": "/mnt", "sonarr": "/mnt/unionfs", "traefik": "/opt/traefik"}
            return json.dumps(
                [{"Name": f"/{n}", "Mounts": [{"Source": s}]} for n, s in mounts.items()]
            )
        if args[0] == "stop":
            self.on_stop()
        return ""


def tree(root: str) -> dict[str, Any]:
    found = {}
    for path in sorted(Path(root).rglob("*")):
        if "lost+found" not in path.parts and path.is_file():
            info = path.stat()
            found[str(path.relative_to(root))] = (path.read_bytes(), info.st_uid, info.st_nlink)
    return found


def inside(tmp: Path) -> None:
    sh("mount", "-t", "tmpfs", "tmpfs", "/mnt")
    etc, state_dir = tmp / "etc", tmp / "state"
    etc.mkdir()
    loops: list[str] = []

    def attach(name: str, size: int) -> str:
        image = tmp / f"{name}.img"
        with image.open("wb") as file:
            file.truncate(size * MB)
        loops.append(sh("losetup", "--find", "--show", str(image)))
        return loops[-1]

    def run(args: list[str]) -> tuple[int, str]:
        return _default_run([*args, *loops] if args[0] == "lsblk" else args)

    docker, said = Docker(), []
    prep = disks.Preparation(run, etc=etc, types=("loop",), smallest=0, say=said.append)

    def make() -> Swap:
        return Swap(state_dir, prep, apps=Apps(docker), say=said.append)

    def begin(swap: Swap, path: str) -> None:
        disk = next(d for d in prep._survey((etc / "fstab").read_text()) if d.path == path)
        swap.begin("/mnt/disk2", path, disk.fingerprint, disk.code)

    def branches() -> str:
        return os.getxattr("/mnt/local/.mergerfs", "user.mergerfs.branches").decode()

    try:
        first, old = attach("first", 200), attach("old", 200)
        for number, path in ((1, first), (2, old)):
            sh("mkfs.ext4", "-q", "-L", f"disk{number}", path)
            os.makedirs(f"/mnt/disk{number}")
            sh("mount", path, f"/mnt/disk{number}")
        os.makedirs("/mnt/local")
        (etc / "fstab").write_text(FSTAB)
        sh(
            "mergerfs",
            "-o",
            "allow_other,category.create=mfs,minfreespace=1M",
            "/mnt/disk*",
            "/mnt/local",
        )
        os.makedirs("/mnt/disk2/Media/Movies/Ä film (1999)")
        film = Path("/mnt/disk2/Media/Movies/Ä film (1999)/film.mkv")
        film.write_bytes(os.urandom(40 * MB))
        os.chown(film, 1000, 1000)
        os.makedirs("/mnt/disk2/downloads")
        os.link(film, "/mnt/disk2/downloads/seeding.mkv")
        (Path("/mnt/disk2/downloads") / "going.nfo").write_text("going")

        import saltbox_ui.diskswap as module

        module.SPARE_BYTES = 10 * MB
        small, new = attach("small", 40), attach("new", 300)
        swap = make()
        try:
            begin(swap, small)
            expect("refuses a drive that is too small", False)
        except disks.DiskError as error:
            expect(f"refused: {error}", "too small" in str(error))

        # -- copying, interrupted once ------------------------------------------------------
        begin(swap, new)
        swap._rsync = lambda *_: (_ for _ in ()).throw(disks.DiskError("made to fail"))
        with contextlib.suppress(disks.DiskError):
            swap.copy()
        view = make().view()
        expect(f"a copy that stops says why: {view['error']}", view["phase"] == "copying")
        uuid = view["new"]["uuid"]
        sh("umount", str(swap.temp))  # as after a restart of the server
        swap = make()
        swap.again()
        swap.copy()
        view = swap.view()
        expect("it carries on without formatting again", view["new"]["uuid"] == uuid)
        expect("and gets to the end", view["phase"] == "copied" and "error" not in view)
        expect("the old drive is still the one in use", swap._uuid_at("/mnt/disk2") != uuid)
        expect("no app was stopped for it", docker.calls == [])

        # -- a change-over that fails --------------------------------------------------------
        (Path("/mnt/disk2/downloads") / "going.nfo").unlink()
        Path("/mnt/disk2/Media/Movies/later.mkv").write_bytes(os.urandom(MB))
        was, pool_was = tree("/mnt/disk2"), branches()
        held = os.open("/mnt/disk2/Media/Movies/later.mkv", os.O_RDONLY)
        try:
            swap.finish()
            expect("a drive in use is not changed over", False)
        except disks.DiskError as error:
            expect(f"undone: {error}", "still in use" in str(error))
        os.close(held)
        expect("fstab is as it was", (etc / "fstab").read_text() == FSTAB)
        expect("the pool is as it was", branches() == pool_was)
        stopped = [c[1:] for c in docker.calls if c[0] == "stop"]
        started = [c[1] for c in docker.calls if c[0] == "start"]
        expect(f"only the apps using files stopped: {stopped}", stopped == [["plex", "sonarr"]])
        expect("and they were started again", started == ["plex", "sonarr"])

        # -- files that can't be copied ------------------------------------------------------
        swap._differences = lambda mount: ["Media/broken.mkv"]
        try:
            swap.finish()
            expect("a file that can't be copied stops it", False)
        except disks.DiskError as error:
            expect(f"stopped: {error}", swap.state()["missing"] == ["Media/broken.mkv"])
        del swap._differences

        # -- cut off at the worst moment, twice ------------------------------------------------
        for when, phase in (("before", "copied"), ("after", "done")):
            child = os.fork()
            if child == 0:
                swap = make()
                real_write = module.write_fstab

                def cut(*args: Any, when: str = when, write: Any = real_write) -> None:
                    if when == "after":
                        write(*args)
                    os._exit(9)  # no clean-up runs: as when the power goes

                module.write_fstab = cut
                swap.finish()
                os._exit(0)
            os.waitpid(child, 0)
            swap = make()
            expect(f"cut off {when} fstab changed", swap.state()["phase"] == "finishing")
            expect("  nothing is mounted there", not os.path.ismount("/mnt/disk2"))
            docker.calls.clear()
            expect("  it repairs itself", swap.repair() and not swap.repair())
            state = swap.state()
            expect(f"  and is at: {state['phase']}", state["phase"] == phase)
            expect("  with every file", tree("/mnt/disk2") == was)
            expect("  the pool as it was", branches() == pool_was)
            expect("  the apps started", [c[1] for c in docker.calls] == ["plex", "sonarr"])
            expect("  the right drive", (swap._uuid_at("/mnt/disk2") == uuid) == (phase == "done"))
        expect(
            "fstab names the new drive",
            "LABEL=disk2b /mnt/disk2 ext4 defaults,noatime,nofail" in (etc / "fstab").read_text(),
        )
        expect("the film shows in the pool", Path("/mnt/local/Media/Movies/later.mkv").exists())
        sh("mkdir", "-p", str(tmp / "look"))
        sh("mount", "-o", "ro", old, str(tmp / "look"))
        expect("the old drive still has everything", tree(str(tmp / "look")) == was)
        sh("umount", str(tmp / "look"))
        swap.clear()

        # -- straight through, and back to the old one -------------------------------------------
        said.clear()
        docker.on_stop = lambda: Path("/mnt/disk2/Media/last.mkv").write_bytes(b"last")
        swap = make()
        begin(swap, old)
        swap.copy()
        swap.finish()
        print("\n".join(f"      {line}" for line in said))
        expect("a change made as the apps stop is kept", "Media/last.mkv" in tree("/mnt/disk2"))
        expect("nothing is left behind", not swap.temp.exists() and swap.view()["phase"] == "done")
        swap.clear()

        # -- giving up ---------------------------------------------------------------------------
        begin(swap, new)
        slow = os.fork()
        if slow == 0:
            swap = make()
            swap._rsync = lambda *_: time.sleep(60)
            try:
                swap.work()
            finally:
                os._exit(0)  # not this test's own clean-up
        for _ in range(100):
            if (make().state() or {}).get("pid") and swap.running() and swap.temp.is_mount():
                break
            time.sleep(0.05)
        expect("a copy at work shows as active", make().view()["active"])
        swap.cancel()
        os.waitpid(slow, 0)
        expect("cancelling stops it and cleans up", swap.view() is None and not swap.temp.exists())
        expect("the drive in use never changed", os.path.ismount("/mnt/disk2"))
    finally:
        for target in (str(state_dir / "new-drive"), "/mnt/local", "/mnt/disk1", "/mnt/disk2"):
            subprocess.run(["umount", "-l", target], capture_output=True, check=False)
        for loop in loops:
            subprocess.run(["losetup", "--detach", loop], check=False)
    print("All good.")


def main() -> int:
    if os.geteuid() != 0:
        raise SystemExit("needs root")
    if "--inside" not in sys.argv:
        command = ["unshare", "--mount", "--propagation", "private", sys.executable, __file__]
        return subprocess.call([*command, "--inside"])
    with tempfile.TemporaryDirectory(prefix="saltbox-ui-swap-") as tmp:
        inside(Path(tmp))
    return 0


if __name__ == "__main__":
    sys.exit(main())
