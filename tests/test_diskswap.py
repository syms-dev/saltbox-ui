"""Replacing a drive: what is refused, what is recorded, and what the web app may ask for.

``scripts/swap_test.py`` does the copying and changing over for real, on throwaway disk images.
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from saltbox_ui import diskswap
from saltbox_ui.daemon import Services, create_app
from saltbox_ui.daemon import drives as service
from saltbox_ui.daemon.install import disable_web
from saltbox_ui.disks import DiskError, Preparation, survey
from saltbox_ui.diskswap import Apps, Swap, differences, replaceable, swap_line
from saltbox_ui.layout import Layout
from tests.test_disks import FSTAB, POOLED, SYSTEM, TB, Host, drive, part

OLD = drive("/dev/sdb", part("/dev/sdb1", "ext4", ["/mnt/disk2"], label="disk2"))
NEW = drive("/dev/sdx", part("/dev/sdx1", "ntfs"), serial="12CD")


def test_which_drives_can_be_replaced() -> None:
    fstab = FSTAB + "LABEL=b /mnt/b btrfs defaults 0 0\nLABEL=two /mnt/two ext4 defaults 0 2\n"
    host = Host(
        SYSTEM,
        POOLED,
        OLD,
        NEW,
        drive("/dev/sdc", part("/dev/sdc1", "ext4", ["/mnt/no-line"])),
        drive("/dev/sdd", part("/dev/sdd1", "btrfs", ["/mnt/b"])),  # may have subvolumes
        drive("/dev/sde", part("/dev/sde1", "ext4", ["/mnt/two"]), part("/dev/sde2", "ext4")),
    )
    found = {d.path: replaceable(d, fstab) for d in survey(host, fstab)}
    assert {path: mount for path, mount in found.items() if mount} == {
        "/dev/sda": "/mnt/disk1",
        "/dev/sdb": "/mnt/disk2",
    }


def test_only_the_drives_own_line_changes() -> None:
    after = swap_line(FSTAB, "/mnt/disk2", "disk2b")
    assert [line for line in after.splitlines() if line not in FSTAB.splitlines()] == [
        "LABEL=disk2b /mnt/disk2 ext4 defaults,nofail,x-systemd.device-timeout=10s 0 2"
    ]
    assert len(after.splitlines()) == len(FSTAB.splitlines())
    xfs = "UUID=x /mnt/disk2 xfs noatime,logbsize=256k 0 2\n"
    assert swap_line(xfs, "/mnt/disk2", "disk2b").split()[2:4] == [
        "ext4",
        "defaults,nofail,x-systemd.device-timeout=10s",
    ]
    with pytest.raises(DiskError, match="no line of its own"):
        swap_line(FSTAB, "/mnt/disk9", "disk9b")


def test_what_counts_as_a_difference() -> None:
    output = (
        ">f+++++++++ Media/new film.mkv\n>f.st...... Media/changed.mkv\ncd+++++++++ Media/dir/\n"
        ".d..t...... Media/\n*deleting   Media/gone.mkv\n"
    )
    assert differences(output) == [
        "Media/new film.mkv",
        "Media/changed.mkv",
        "Media/dir/",
        "Media/gone.mkv",
    ]


def fake_rsync(folder: Path, body: str, monkeypatch: pytest.MonkeyPatch) -> None:
    folder.mkdir()
    (folder / "rsync").write_text(f"#!/bin/sh\n{body}\n")
    (folder / "rsync").chmod(0o755)
    monkeypatch.setenv("PATH", f"{folder}:{os.environ['PATH']}")


def test_a_folder_that_cannot_be_read_is_not_a_match(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A dry run says nothing of it on either side but in its complaints."""
    line = 'rsync: [sender] opendir "/mnt/disk2/Media" failed: Input/output error (5)'
    fake_rsync(tmp_path / "bin", f"echo '{line}' >&2; exit 23", monkeypatch)
    swap = Swap(tmp_path / "state", Preparation(Host()))
    assert swap._differences("/mnt/disk2") == [line]


def test_a_copy_that_fails_says_why(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_rsync(tmp_path / "bin", "echo 'No space left on device' >&2; exit 11", monkeypatch)
    swap = Swap(tmp_path / "state", Preparation(Host()))
    with pytest.raises(DiskError, match="No space left on device"):
        swap._rsync("/mnt/disk2")


def test_only_apps_that_use_the_files_stop_and_all_start_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(diskswap.time, "sleep", lambda _: None)
    mounts = {"plex": "/mnt", "sonarr": "/mnt/unionfs/Media", "netdata": "/", "traefik": "/opt/t"}
    mounts["odd"] = "/mnt2/x"
    tries: list[str] = []

    def docker(args: list[str], timeout: float = 0) -> str:
        if args[0] == "ps":
            return "1 2"
        if args[0] == "inspect":
            listed = [{"Name": f"/{n}", "Mounts": [{"Source": s}]} for n, s in mounts.items()]
            return json.dumps(listed)
        tries.append(args[1])
        if args[1] == "qbittorrent" and "gluetun" not in tries:
            raise DiskError("cannot join the network of a container that is not running")
        return ""

    apps = Apps(docker)
    assert apps.using() == ["netdata", "plex", "sonarr"]
    assert apps.start(["qbittorrent", "gluetun"]) == []
    assert tries == ["qbittorrent", "gluetun", "qbittorrent"]


# -- the web app ---------------------------------------------------------------------------------
@pytest.fixture
def box(scratch_layout: Layout, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    host = Host(SYSTEM, POOLED, OLD, NEW)
    (tmp_path / "fstab").write_text(FSTAB)
    spawned: list[list[str]] = []
    svc = Services(
        scratch_layout,
        disk_run=host,
        fstab=tmp_path / "fstab",
        swap_spawn=spawned.append,
        swap_command=[sys.executable, "-c", "import sys; print(sys.argv[1:])"],
    )
    monkeypatch.setattr(diskswap.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(diskswap, "_used", lambda path: TB)
    monkeypatch.setattr(Swap, "_uuid_at", lambda self, mount: "old-uuid")
    # /dev/sdx is made up, so it can't be opened; everything before that is the real check.
    real = Preparation.check

    def check(self: Preparation, path: str, fingerprint: str, erase: str) -> Any:
        try:
            return real(self, path, fingerprint, erase)
        except DiskError as error:
            if "No such file" not in str(error):
                raise
            return next(d for d in self._survey(self._fstab()) if d.path == path)

    monkeypatch.setattr(Preparation, "check", check)
    return svc, TestClient(create_app(services=svc)), spawned


def begin(client: TestClient, **more: Any) -> Any:
    disks = client.get("/api/disks").json()["disks"]
    new = next(d for d in disks if d["path"] == "/dev/sdx")
    body = {"mount": "/mnt/disk2", "path": "/dev/sdx", "fingerprint": new["fingerprint"]}
    return client.post("/api/disks/swap", json={**body, "erase": "12CD", **more})


def test_starting_a_copy(box: Any) -> None:
    svc, client, spawned = box
    assert client.get("/api/disks/swap").json() == {"swap": None}
    assert [r["mount"] for r in client.get("/api/disks").json()["replaceable"]] == [
        "/mnt/disk1",
        "/mnt/disk2",
    ]
    assert begin(client, erase="").status_code == 409  # not confirmed
    assert begin(client, mount="/mnt/disk7").status_code == 409
    assert begin(client, mount="/etc").status_code == 422
    assert spawned == [] and svc.swap.state() is None

    answer = begin(client)
    assert answer.status_code == 202
    swap = answer.json()["swap"]
    assert (swap["phase"], swap["mount"], swap["active"]) == ("copying", "/mnt/disk2", True)
    assert swap["old"]["model"] == "Example" and "uuid" not in swap["old"]
    assert "erase" not in swap["new"]
    assert svc.swap.state()["new"]["label"] == "disk2b"
    assert spawned[0][-2:] == ["copy", f"--state-dir={svc.layout.state_dir}"]
    assert begin(client).json()["detail"] == "a drive is already being replaced"


def test_a_new_drive_that_is_too_small(box: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    _, client, _ = box
    monkeypatch.setattr(diskswap, "_used", lambda path: 4 * TB)
    assert "too small" in begin(client).json()["detail"]


def test_a_copy_that_cannot_start_leaves_no_trace(box: Any) -> None:
    svc, client, _ = box

    def fail(command: list[str]) -> None:
        raise DiskError("the copy could not be started")

    svc.swap_spawn = fail
    assert begin(client).status_code == 409
    assert svc.swap.state() is None


def test_each_step_only_when_it_is_due(box: Any) -> None:
    svc, client, _ = box

    def step(name: str, **more: Any) -> Any:
        return client.post("/api/disks/swap/step", json={"step": name, **more})

    assert step("finish").status_code == 409
    begin(client)
    assert step("finish").status_code == 409
    assert step("clear").status_code == 409
    svc.swap._save({**svc.swap.state(), "phase": "copied"})
    # However soon after it started: the page would not let it be changed over.
    assert client.get("/api/disks/swap").json()["swap"]["active"] is False
    done = step("finish", accept_missing=True).json()
    assert done["job"]["kind"] == "diskswap"
    svc.jobs.wait(10)
    log = Path(svc.jobs.runner.job(done["job"]["id"]).log_path).read_text()
    assert "'finish'" in log and "'--accept-missing'" in log
    assert step("cancel").json()["swap"] is None
    begin(client)
    svc.swap._save({**svc.swap.state(), "phase": "done"})
    assert step("cancel").status_code == 409
    assert step("clear").json()["swap"] is None


def test_an_interrupted_copy_carries_on_by_itself(box: Any) -> None:
    svc, client, spawned = box
    begin(client)
    service.tick(svc)
    assert len(spawned) == 1  # only just started
    svc.swap._save({**svc.swap.state(), "spawned": time.time() - 600})
    assert "interrupted" in client.get("/api/disks/swap").json()["swap"]["error"]
    service.tick(svc)
    assert len(spawned) == 2
    svc.swap._save({**svc.swap.state(), "spawned": 0, "resumes": service.RESUMES})
    service.tick(svc)
    assert len(spawned) == 2  # something is wrong with it: not for ever
    # One that stopped with a reason waits for the person.
    svc.swap._save({**svc.swap.state(), "resumes": 0, "error": "no space left"})
    service.tick(svc)
    assert len(spawned) == 2
    client.post("/api/disks/swap/step", json={"step": "again"})
    assert len(spawned) == 3 and "error" not in svc.swap.state()


def test_it_says_once_when_it_needs_someone(box: Any) -> None:
    svc, client, _ = box
    told: list[tuple[str, ...]] = []
    svc.automation.alert = lambda *args: told.append(args)
    begin(client)
    svc.swap._save({**svc.swap.state(), "phase": "copied"})
    service.tick(svc)
    service.tick(svc)
    assert [t[1] for t in told] == ["The new drive is ready to change over"]
    svc.swap._save({**svc.swap.state(), "error": "2 files could not be copied"})
    service.tick(svc)
    service.tick(svc)
    assert len(told) == 2 and "2 files" in told[1][2]


def test_a_change_over_cut_off_is_put_right_and_its_apps_raise_no_alert(box: Any) -> None:
    svc, client, _ = box
    begin(client)
    calls: list[str] = []
    svc.swap._save({**svc.swap.state(), "phase": "finishing", "stopped": ["plex"]})
    svc.swap.repair = lambda: calls.append("repair") or True
    svc.automation.containers = lambda: [{"name": "plex", "managed": True, "status": "exited"}]
    svc.automation._baseline = False
    told: list[Any] = []
    svc.automation.alert = lambda *args, **_: told.append(args)
    svc.automation.tick()
    assert calls == ["repair"]
    assert not [t for t in told if t[0] == "unhealthy"]


def test_two_never_work_on_it_at_once(tmp_path: Path) -> None:
    first, second = (Swap(tmp_path / "state", Preparation(Host())) for _ in range(2))
    assert not first.running()
    with first._alone():
        assert second.running()
        with pytest.raises(DiskError, match="already being worked on"), second._alone():
            pass
    assert not second.running()


def test_uninstalling_never_deletes_what_is_on_the_new_drive(
    scratch_layout: Layout, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(Path, "is_mount", lambda self: self.name == "new-drive")
    scratch_layout.state_dir.mkdir(exist_ok=True)
    with pytest.raises(ValueError, match="would delete the files on it"):
        disable_web(scratch_layout, purge=True, run=lambda *args: (0, ""))
    assert scratch_layout.state_dir.exists()


def test_the_command_says_why_it_stopped(tmp_path: Path, capsys: Any) -> None:
    assert diskswap.main(["copy", f"--state-dir={tmp_path}"]) == 1
    assert capsys.readouterr().out == "Stopped: no drive is being replaced.\n"


def test_cancelling_is_undone_like_any_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    ignored: list[Any] = []
    fake = SimpleNamespace(
        SIGTERM=15, SIGINT=2, SIG_IGN="ignored", signal=lambda *args: ignored.append(args)
    )
    monkeypatch.setattr(diskswap, "signal", fake)
    with pytest.raises(DiskError, match="it was cancelled"):
        diskswap._cancelled()
    assert ignored == [(15, "ignored"), (2, "ignored")]
