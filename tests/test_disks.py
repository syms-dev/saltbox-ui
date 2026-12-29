"""What each drive is taken for, and every reason to leave one alone.

``scripts/disk_test.py`` does the erasing and mounting for real, on throwaway disk images.
"""

from __future__ import annotations

import copy
import json
import os
import sys
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from saltbox_ui import disks
from saltbox_ui.appsetup import AppSetup
from saltbox_ui.daemon import Services, create_app
from saltbox_ui.daemon import drives as service
from saltbox_ui.disks import DiskError, Preparation, add_lines, find_pool, next_target, survey
from saltbox_ui.layout import Layout
from tests.fake_apps import FakeNetwork, FakeSab

TB = 10**12
FSTAB = """UUID=root-1 / ext4 defaults 0 1
LABEL=disk1 /mnt/disk1 ext4 defaults,nofail 0 2
LABEL=disk2 /mnt/disk2 ext4 defaults,nofail 0 2
/mnt/disk* /mnt/local fuse.mergerfs allow_other,category.create=mfs 0 0
"""


def part(path: str, fstype: str | None = None, mounts: list[str] | None = None, **more: Any):
    node = {"name": path[5:], "path": path, "type": "part", "size": TB, "fstype": fstype}
    return {**node, "mountpoints": mounts or [None], **more}


def drive(path: str, *children: Any, serial: str = "", **more: Any) -> dict[str, Any]:
    node = {"name": path[5:], "path": path, "type": "disk", "size": 4 * TB, "model": "Example"}
    node |= {"serial": serial or f"SER-{path[5:]}00", "rota": True, "tran": "sata", "ro": False}
    return {**node, "mountpoints": [None], "children": list(children), **more}


class Host:
    """``lsblk``, ``blkid -p`` and ``wipefs`` for made-up drives."""

    def __init__(self, *devices: dict[str, Any]):
        self.devices = list(devices)
        self.direct: dict[str, dict[str, str]] = {}  # what blkid finds that lsblk missed
        self.signatures: dict[str, str] = {}
        self.unreadable: set[str] = set()
        self.commands: list[list[str]] = []

    def __call__(self, args: list[str]) -> tuple[int, str]:
        self.commands.append(args)
        if args[0] == "lsblk":
            return 0, json.dumps({"blockdevices": copy.deepcopy(self.devices)})
        if args[0] == "blkid":
            found = self.direct.get(args[-1])
            return (0, "".join(f"{k}={v}\n" for k, v in found.items())) if found else (2, "")
        if args[0] == "wipefs":
            if args[-1] in self.unreadable:
                return 1, "wipefs: error: Input/output error"
            return 0, self.signatures.get(args[-1], "")
        raise AssertionError(f"unexpected command: {args}")


SYSTEM = drive("/dev/nvme0n1", part("/dev/nvme0n1p1", "ext4", ["/"]), tran="nvme", rota=False)
POOLED = drive("/dev/sda", part("/dev/sda1", "ext4", ["/mnt/disk1"], label="disk1"))


def states(host: Host, fstab: str = FSTAB) -> dict[str, tuple[str, str]]:
    return {d.path: (d.state, d.note) for d in survey(host, fstab)}


# -- telling drives apart ------------------------------------------------------------------------
def test_each_drive_is_what_it_is_used_for() -> None:
    host = Host(
        SYSTEM,
        POOLED,
        drive("/dev/sdb", part("/dev/sdb1", "ntfs", label="Backup")),
        drive("/dev/sdc"),
        drive("/dev/sdd", part("/dev/sdd1", "ext4", ["/mnt/other"])),
        {**drive("/dev/sde"), "size": 4 * 10**9},  # a card reader's worth
        {**drive("/dev/loop0"), "type": "loop"},
    )
    found = states(host)
    assert {path: state for path, (state, _) in found.items()} == {
        "/dev/nvme0n1": "system",
        "/dev/sda": "pool",
        "/dev/sdb": "data",
        "/dev/sdc": "blank",
        "/dev/sdd": "used",
    }
    backup = next(d for d in survey(host, FSTAB) if d.path == "/dev/sdb")
    assert backup.contents == ['ntfs "Backup" (1.0 TB)']
    assert backup.code == "DB00"  # the end of its serial number


@pytest.mark.parametrize(
    ("device", "why"),
    [
        (drive("/dev/sdx", part("/dev/sdx1", "LVM2_member")), "Part of LVM"),
        (drive("/dev/sdx", part("/dev/sdx1", "linux_raid_member")), "Part of RAID"),
        (drive("/dev/sdx", part("/dev/sdx1", "zfs_member")), "Part of ZFS"),
        (drive("/dev/sdx", part("/dev/sdx1", "crypto_LUKS")), "Part of encryption"),
        (drive("/dev/sdx", part("/dev/sdx1", "swap")), "Holds swap"),
        (drive("/dev/sdx", part("/dev/sdx1", "ext4", label="disk2")), "/etc/fstab mounts it"),
        (drive("/dev/sdx", part("/dev/sdx1", "ext4", uuid="ROOT-1")), "/etc/fstab mounts it"),
        (drive("/dev/sdx", {**part("/dev/dm-0"), "type": "crypt"}), "In use by crypt"),
        (drive("/dev/sdx", part("/dev/sdx1", "swap", ["[SWAP]"])), "The server runs from it"),
        (drive("/dev/sdx", ro=True), "It is read-only"),
    ],
)
def test_a_drive_something_needs_is_never_free(device: dict[str, Any], why: str) -> None:
    (disk,) = survey(Host(device), FSTAB)
    assert not disk.free_to_use
    assert disk.note.startswith(why)


def test_btrfs_over_two_drives_is_in_use_on_both() -> None:
    """Only one of them shows the mount."""
    first = drive("/dev/sdx", part("/dev/sdx1", "btrfs", ["/mnt/data"], uuid="b-1"))
    second = drive("/dev/sdy", part("/dev/sdy1", "btrfs", uuid="b-1"))
    assert states(Host(first, second))["/dev/sdy"][0] == "used"


def test_the_drive_itself_is_read_not_only_the_list() -> None:
    """lsblk repeats what udev noted, which can miss what is on a drive."""
    host = Host(drive("/dev/sdx"), drive("/dev/sdy"), drive("/dev/sdz"), drive("/dev/sdw"))
    host.direct["/dev/sdx"] = {"TYPE": "ext4", "LABEL": "films"}
    host.direct["/dev/sdy"] = {"TYPE": "zfs_member"}
    host.signatures["/dev/sdz"] = "gpt\nPMBR\n"
    host.unreadable.add("/dev/sdw")
    found = states(host)
    assert found["/dev/sdx"][0] == "data"
    assert found["/dev/sdy"] == ("used", "Part of ZFS")
    assert found["/dev/sdz"][0] == "data"
    assert found["/dev/sdw"] == ("used", "It could not be read")


def test_a_mounted_drive_is_not_read_again() -> None:
    host = Host(POOLED)
    survey(host, FSTAB)
    assert [c[0] for c in host.commands] == ["lsblk"]


# -- where it goes -------------------------------------------------------------------------------
def nothing(_: str) -> bool:
    return False


def test_the_next_place_in_the_pool() -> None:
    found = survey(Host(POOLED), FSTAB)
    assert next_target("pool", FSTAB, found, nothing) == "/mnt/disk3"
    assert next_target("pool", FSTAB, found, lambda p: p == "/mnt/disk3") == "/mnt/disk4"
    # A drive lying around with that label would be mounted instead of the new one.
    spare = drive("/dev/sdx", part("/dev/sdx1", "ext4", label="disk3"))
    assert next_target("pool", FSTAB, survey(Host(spare), FSTAB), nothing) == "/mnt/disk4"
    named = FSTAB.replace("/mnt/disk* ", "/mnt/hdd1=RW:/mnt/hdd2=RW ")
    assert next_target("pool", named, [], nothing) == "/mnt/hdd1"
    with pytest.raises(DiskError, match="no mergerfs pool"):
        next_target("pool", "UUID=root-1 / ext4 defaults 0 1\n", [], nothing)


def test_a_fast_drive_is_never_named_into_the_pool() -> None:
    assert next_target("fast", FSTAB, [], nothing) == "/mnt/fast"
    everything = FSTAB.replace("/mnt/disk* ", "/mnt/f* ")
    with pytest.raises(DiskError):
        next_target("fast", everything, [], nothing)


def test_saltbox_own_union_is_not_the_pool() -> None:
    line = "/mnt/local:/mnt/remote /mnt/unionfs fuse.mergerfs defaults 0 0\n"
    assert find_pool(line) is None


def test_the_lines_added_to_fstab() -> None:
    changed = add_lines(FSTAB, "/mnt/disk3", find_pool(FSTAB))
    new = "LABEL=disk3 /mnt/disk3 ext4 defaults,nofail,x-systemd.device-timeout=10s 0 2\n"
    pool = "/mnt/disk* /mnt/local fuse.mergerfs allow_other,category.create=mfs 0 0\n"
    assert changed.endswith(new + pool)
    assert changed.replace(new, "") == FSTAB  # nothing else is touched
    named = FSTAB.replace("/mnt/disk* ", "/mnt/disk1=RW:/mnt/disk2=RW ")
    changed = add_lines(named, "/mnt/disk3", find_pool(named))
    assert "/mnt/disk1=RW:/mnt/disk2=RW:/mnt/disk3=RW /mnt/local " in changed
    assert add_lines("a", "/mnt/fast", None).startswith("a\nLABEL=fast /mnt/fast ext4 ")


# -- the job -------------------------------------------------------------------------------------
@pytest.fixture
def job(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Preparation, Host]:
    (tmp_path / "fstab").write_text(FSTAB)
    host = Host(
        POOLED,
        drive("/dev/sdx", part("/dev/sdx1", "ntfs", label="Backup"), serial="AB-12cd"),
        drive("/dev/sdy"),
    )
    monkeypatch.setattr(disks.os.path, "ismount", lambda path: True)
    made = Preparation(host, etc=tmp_path, say=lambda text: None)

    def never(*args: Any, **kwargs: Any) -> str:
        raise AssertionError("something was written")

    monkeypatch.setattr(made, "_do", never)
    return made, host


def test_the_job_checks_everything_again(job: tuple[Preparation, Host]) -> None:
    made, host = job
    by_path = {d.path: d for d in survey(host, FSTAB)}
    full, blank = by_path["/dev/sdx"], by_path["/dev/sdy"]
    assert full.code == "12CD"
    with pytest.raises(DiskError, match="erasing it was not confirmed"):
        made.prepare("/dev/sdx", full.fingerprint, "pool", "/mnt/disk3")
    with pytest.raises(DiskError, match="erasing it was not confirmed"):
        made.prepare("/dev/sdx", full.fingerprint, "pool", "/mnt/disk3", erase="DY00")
    with pytest.raises(DiskError, match="In the pool"):
        made.prepare("/dev/sda", by_path["/dev/sda"].fingerprint, "pool", "/mnt/disk3")
    with pytest.raises(DiskError, match="not free any more; the next one is /mnt/disk3"):
        made.prepare("/dev/sdy", blank.fingerprint, "pool", "/mnt/disk2")
    # Another drive took its name since the person looked.
    host.devices[2] = drive("/dev/sdy", serial="ANOTHER")
    with pytest.raises(DiskError, match="not the same as when it was chosen"):
        made.prepare("/dev/sdy", blank.fingerprint, "pool", "/mnt/disk3")
    host.devices.pop()
    with pytest.raises(DiskError, match="no longer there"):
        made.prepare("/dev/sdy", blank.fingerprint, "pool", "/mnt/disk3")


def test_the_command_says_why_it_stopped(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(self: Preparation, *args: str) -> None:
        raise DiskError("/dev/sdx is no longer there")

    monkeypatch.setattr(Preparation, "prepare", refuse)
    args = ["--disk=/dev/sdx", "--fingerprint=0", "--use=pool", "--target=/mnt/disk3"]
    assert disks.main(args) == 1
    assert capsys.readouterr().out == "Stopped: /dev/sdx is no longer there.\n"


# -- the page's routes ---------------------------------------------------------------------------
@pytest.fixture
def box(scratch_layout: Layout, fake_sb: Path, tmp_path: Path) -> Any:
    fast = drive("/dev/sdf", part("/dev/sdf1", "ext4", ["/mnt/fast"]), rota=False)
    host = Host(SYSTEM, POOLED, drive("/dev/sdx", part("/dev/sdx1", "ntfs"), serial="12CD"), fast)
    (tmp_path / "fstab").write_text(FSTAB)
    scratch_layout.appdata.mkdir(exist_ok=True)
    (scratch_layout.appdata / "plex").mkdir()
    sab_dir = scratch_layout.appdata / "sabnzbd"
    sab_dir.mkdir()
    (sab_dir / "sabnzbd.ini").write_text("[misc]\napi_key = sab-key\n")
    network = FakeNetwork()
    sab = network.add("sabnzbd", FakeSab("sab-key"))
    services = Services(
        scratch_layout,
        disk_run=host,
        fstab=tmp_path / "fstab",
        disk_command=[sys.executable, "-c", "import sys; print(sys.argv[1:])"],
        app_setup_factory=lambda layout: AppSetup(
            layout, transport=network, resolver=lambda name: name
        ),
    )
    return services, TestClient(create_app(services=services)), host, sab


def test_the_page_lists_drives_and_starts_the_job(box: Any) -> None:
    services, client, _, _ = box
    data = client.get("/api/disks").json()
    assert data["pool"] == "/mnt/local"
    assert data["targets"]["pool"].startswith("/mnt/disk")
    disk = next(d for d in data["disks"] if d["free_to_use"])
    body = {"path": disk["path"], "fingerprint": disk["fingerprint"], "use": "pool"}
    body["target"] = data["targets"]["pool"]
    refused = client.post("/api/disks/add", json=body)
    assert refused.status_code == 409 and "type 12CD" in refused.json()["detail"]
    assert client.post("/api/disks/add", json={**body, "path": "/dev/../etc"}).status_code == 422
    system = next(d for d in data["disks"] if d["state"] == "system")
    wrong = {**body, "path": system["path"], "fingerprint": system["fingerprint"]}
    assert client.post("/api/disks/add", json=wrong).status_code == 409
    started = client.post("/api/disks/add", json={**body, "erase": "12cd"})
    assert started.status_code == 202 and started.json()["kind"] == "disk"
    services.jobs.wait(10)
    log = Path(services.jobs.runner.job(started.json()["id"]).log_path).read_text()
    assert "--disk=/dev/sdx" in log and "--erase=12cd" in log


def test_a_fast_drive_takes_transcodes(box: Any) -> None:
    services, client, _, _ = box
    (fast,) = client.get("/api/disks").json()["fast"]
    assert (fast["mount"], fast["transcodes"]) == ("/mnt/fast", False)
    done = client.post("/api/disks/fast", json={"mount": "/mnt/fast", "job": "transcodes"})
    assert done.json()["job"]["tags"] == ["plex"]
    assert services.inventory.get(service.TRANSCODES_KEY) == "/mnt/fast/transcodes/plex"
    services.jobs.wait(10)
    assert client.get("/api/disks").json()["fast"][0]["transcodes"] is True
    other = client.post("/api/disks/fast", json={"mount": "/mnt/disk1", "job": "transcodes"})
    assert other.status_code == 409  # a pool drive is not one


def test_transcodes_stay_put_when_the_job_cannot_start(
    box: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from saltbox_ui.runner import JobRunning

    services, client, _, _ = box

    def busy(*args: Any, **kwargs: Any) -> None:
        raise JobRunning("a job is already running")

    monkeypatch.setattr(services.jobs, "start", busy)
    done = client.post("/api/disks/fast", json={"mount": "/mnt/fast", "job": "transcodes"})
    assert done.status_code == 409
    assert services.inventory.get(service.TRANSCODES_KEY) is None


def test_a_fast_drive_takes_unfinished_downloads(box: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    _, client, _, sab = box
    made: list[str] = []
    monkeypatch.setattr(service, "_make_like", lambda new, old: made.append(str(new)))
    body = {"mount": "/mnt/fast", "job": "incomplete"}
    sab.queue_empty = False
    refused = client.post("/api/disks/fast", json=body)
    assert refused.status_code == 409 and "queue is empty" in refused.json()["detail"]
    sab.queue_empty = True
    assert client.post("/api/disks/fast", json=body).json() == {"job": None}
    assert sab.download_dir == "/mnt/fast/incomplete/sabnzbd" == made[-1]
    assert client.get("/api/disks").json()["fast"][0]["incomplete"] is True


def test_the_folder_keeps_the_owner_and_rights(tmp_path: Path) -> None:
    old = tmp_path / "old"
    old.mkdir(mode=0o775)
    os.chmod(old, 0o775)
    service._make_like(tmp_path / "incomplete" / "sabnzbd", old)
    assert (tmp_path / "incomplete" / "sabnzbd").stat().st_mode & 0o777 == 0o775
