from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from saltbox_ui.daemon import Services, create_app
from saltbox_ui.daemon import doctor as doctor_service
from saltbox_ui.doctor import checks
from saltbox_ui.doctor.checks import Check, run_checks
from saltbox_ui.doctor.fixes import BACKUP_NAME, FixError, add_nofail, make_mounts_optional
from saltbox_ui.doctor.model import Finding
from saltbox_ui.doctor.probe import Probe
from saltbox_ui.layout import Layout
from saltbox_ui.media import _conversion

EFI = "c12a7328-f81f-11d2-ba4b-00a0c93ec93b"
LINUX = "0fc63daf-8483-4772-8e79-3d69d8477de4"

ETHTOOL_100 = """Settings for enp2s0:
\tSupported ports: [ TP ]
\tSupported link modes:   100baseT/Full
\t                        1000baseT/Full
\t                        2500baseT/Full
\t                        10000baseT/Full
\tSupported pause frame use: Symmetric
\tSupports auto-negotiation: Yes
\tAdvertised link modes:  100baseT/Full
\t                        1000baseT/Full
\t                        2500baseT/Full
\t                        10000baseT/Full
\tAdvertised pause frame use: Symmetric
\tLink partner advertised link modes:  10baseT/Half 10baseT/Full
\t                                     100baseT/Half 100baseT/Full
\t                                     1000baseT/Full
\t                                     2500baseT/Full
\tSpeed: 100Mb/s
\tDuplex: Full
"""

FSTAB = """# /etc/fstab
UUID=1111-root / ext4 defaults 0 1
UUID=AAAA-EFI /boot/efi vfat umask=0077 0 1
LABEL=media /mnt/disk1 ext4 defaults 0 2
LABEL=media2\t/mnt/disk2  ext4  defaults,noatime  0 2   # second drive
LABEL=media3 /mnt/disk3 ext4 defaults,nofail 0 2
/mnt/disk* /mnt/local fuse.mergerfs allow_other,category.create=mfs 0 0
server:/share /mnt/nas nfs defaults 0 0
"""


def disk(path: str, model: str, size: int, children: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "name": path.rsplit("/", 1)[-1],
        "path": path,
        "type": "disk",
        "size": size,
        "model": model,
        "children": children,
    }


def part(path: str, *, fstype="ext4", parttype=LINUX, label=None, uuid=None, mounts=()) -> dict:
    return {
        "name": path.rsplit("/", 1)[-1],
        "path": path,
        "type": "part",
        "fstype": fstype,
        "parttype": parttype,
        "label": label,
        "uuid": uuid,
        "mountpoints": list(mounts),
    }


def blockdevices(*, with_disk2: bool = True, other_boot: bool = True) -> list[dict[str, Any]]:
    devices = [
        disk(
            "/dev/sda",
            "Samsung SSD 850",
            250_059_350_016,
            [
                part(
                    "/dev/sda1", fstype="vfat", parttype=EFI, uuid="AAAA-EFI", mounts=["/boot/efi"]
                ),
                part("/dev/sda2", uuid="1111-root", mounts=["/"]),
            ],
        ),
        disk(
            "/dev/sdb",
            "ST8000DM004",
            8e12,
            [part("/dev/sdb1", label="media", mounts=["/mnt/disk1"])],
        ),
        disk("/dev/sdd", "WD60", 6e12, [part("/dev/sdd1", label="media3", mounts=["/mnt/disk3"])]),
    ]
    if with_disk2:
        devices.append(
            disk(
                "/dev/sdc",
                "USB",
                9.1e12,
                [part("/dev/sdc1", label="media2", mounts=["/mnt/disk2"])],
            )
        )
    if other_boot:
        devices.append(
            disk(
                "/dev/nvme0n1",
                "Samsung SSD 970",
                512_110_190_592,
                [
                    part("/dev/nvme0n1p1", fstype="vfat", parttype=EFI.upper()),
                    part("/dev/nvme0n1p2"),
                ],
            )
        )
    return devices


def plex_inspect(
    advertise: str = "http://192.168.1.34:32400,https://plex.example.com:443",
    gpu: bool = True,
) -> dict[str, Any]:
    host: dict[str, Any] = {"DeviceRequests": None, "Devices": []}
    if gpu:
        host["DeviceRequests"] = [{"Driver": "", "Count": -1, "Capabilities": [["gpu"]]}]
    return {"Config": {"Env": [f"ADVERTISE_IP={advertise}", "TZ=UTC"]}, "HostConfig": host}


class Server:
    """A fake server: what each command prints, and what was run."""

    def __init__(self, tmp: Path):
        self.ran: list[list[str]] = []
        self.ip = "192.168.1.34"
        self.inspect: dict[str, Any] = {"plex": plex_inspect()}
        self.ethtool = ETHTOOL_100.replace("Speed: 100Mb/s", "Speed: 2500Mb/s")
        self.devices = blockdevices(other_boot=False)
        self.flags = {"/mnt/disk1": "----i---------e-------"}
        self.underneath_ok = True
        self.verify: dict[str, int | None] = {"before": 2, "after": 2}
        self.sessions: list[dict[str, Any]] = []
        self.containers = [
            {"name": "plex", "status": "running", "image_ref": "plexinc/pms-docker:latest"}
        ]
        self.inventory: dict[str, Any] = {}
        self.settings: dict[str, dict[str, Any]] = {"accounts": {}, "adv_settings": {}}
        # What findmnt says each folder is on, and the space left on /opt.
        self.mounts: dict[str, dict[str, str]] = {}
        self.free = 100 * 10**9
        self.root = tmp
        (tmp / "net" / "enp2s0").mkdir(parents=True)
        (tmp / "net" / "enp2s0" / "speed").write_text("2500\n")
        (tmp / "nvidia").mkdir()
        (tmp / "nvidia" / "0000:01:00.0").mkdir()
        (tmp / "dri").mkdir()
        (tmp / "etc").mkdir()
        (tmp / "etc" / "fstab").write_text(
            "UUID=1111-root / ext4 defaults 0 1\nLABEL=media /mnt/disk1 ext4 defaults,nofail 0 2\n"
        )

    def speed(self, mbps: int) -> None:
        (self.root / "net" / "enp2s0" / "speed").write_text(f"{mbps}\n")
        self.ethtool = ETHTOOL_100.replace("Speed: 100Mb/s", f"Speed: {mbps}Mb/s")

    def run(self, args: list[str]) -> tuple[int, str]:
        self.ran.append(args)
        match args:
            case ["ip", "-j", "route", "show", "default"]:
                return 0, json.dumps(
                    [{"dst": "default", "gateway": "192.168.1.1", "dev": "enp2s0"}]
                )
            case ["ip", "-j", "-4", "addr", "show", "dev", "enp2s0"]:
                info = [{"family": "inet", "local": self.ip, "prefixlen": 24}]
                return 0, json.dumps([{"ifname": "enp2s0", "addr_info": info}])
            case ["docker", "inspect", name]:
                found = self.inspect.get(name)
                return (0, json.dumps([found])) if found else (1, f"no such object: {name}")
            case ["ethtool", _]:
                return (0, self.ethtool) if self.ethtool else (127, "ethtool is not installed")
            case ["lsblk", *_]:
                return 0, json.dumps({"blockdevices": self.devices})
            case ["findmnt", "-n", "-o", "TARGET", "--target", _]:
                return 0, "/\n"
            case ["sh", "-c", script, "sh", path] if "findmnt --verify" in script:
                which = "before" if path.startswith(str(self.root)) else "after"
                errors = self.verify[which]
                if errors is None:
                    return 127, "findmnt is not installed"
                # As findmnt prints it: a missing drive is an error too.
                summary = f"0 parse errors, {errors} errors, 1 warning"
                return 0, f"/mnt/disk2\n   [E] unreachable on boot\n\n{summary}\n"
            case ["unshare", *rest]:
                command, paths = rest[8], rest[9:]
                if not self.underneath_ok:
                    return 1, "unshare: not permitted"
                lines = []
                for path in paths:
                    if command == "chattr +i":
                        self.flags[path] = "----i---------e-------"
                        lines.append(f"ok {path} ")
                    else:
                        lines.append(f"ok {path} {self.flags.get(path, '--------------e-------')}")
                return 0, "\n".join(lines) + "\n"
            case ["systemctl", "daemon-reload"]:
                return 0, ""
            case ["findmnt", "-J", "-o", "SOURCE,FSTYPE,TARGET", "--target", path]:
                found = self.mounts.get(path)
                return (0, json.dumps({"filesystems": [found]})) if found else (1, "")
            case ["df", "-B1", "--output=avail", _]:
                return 0, f"      Avail\n{self.free}\n"
        return 127, f"{args[0]} is not here"

    def probe(self) -> Probe:
        return Probe(
            run=self.run,
            containers=lambda: self.containers,
            plex_sessions=lambda: self.sessions,
            inventory=lambda: self.inventory,
            settings=lambda name: self.settings.get(name, {}),
            sys_net=self.root / "net",
            fstab_path=self.root / "etc" / "fstab",
            nvidia_gpus=self.root / "nvidia",
            dev_dri=self.root / "dri",
        )


@pytest.fixture
def server(tmp_path: Path) -> Server:
    return Server(tmp_path)


def software_stream(title: str = "Troy") -> dict[str, Any]:
    return {
        "title": title,
        "video_decision": "transcode",
        "hw_decode": "",
        "hw_encode": "",
        "source_codec": "hevc",
        "codec": "h264",
    }


# -- the healthy server ---------------------------------------------------------------------------
def test_a_healthy_server_has_nothing_to_report(server: Server) -> None:
    assert run_checks(server.probe()) == ([], [])


# -- Plex's address -------------------------------------------------------------------------------
def test_plex_advertising_an_old_address_is_found_with_a_fix(server: Server) -> None:
    server.ip = "192.168.1.50"
    [finding] = checks.plex_address(server.probe())
    assert finding.title == "Plex advertises 192.168.1.34, but this server is now 192.168.1.50"
    assert finding.key == "plex-address:plex:192.168.1.34>192.168.1.50"
    assert finding.fix is not None and finding.fix.args == {"ip": "192.168.1.50"}
    assert finding.fix.job and "plex_role_lan_ip: 192.168.1.50" in finding.fix.confirm
    assert "enp2s0: 192.168.1.50" in finding.evidence


def test_plex_with_only_its_public_address_is_reached_through_the_internet(server: Server) -> None:
    server.inspect["plex"] = plex_inspect("https://plex.example.com:443")
    [finding] = checks.plex_address(server.probe())
    assert finding.title == "Devices at home reach Plex through the internet"
    assert finding.key == "plex-address:plex:none>192.168.1.34"
    assert finding.fix is not None


def test_a_second_plex_instance_is_reported_without_a_fix(server: Server) -> None:
    server.containers = [
        {"name": "plex2", "status": "running", "image_ref": "plexinc/pms-docker:latest"},
        {"name": "plex-meta-manager", "status": "running", "image_ref": "kometa/plex-meta-manager"},
    ]
    server.inspect = {"plex2": plex_inspect("http://10.0.0.9:32400")}
    [finding] = checks.plex_address(server.probe())
    assert finding.fix is None
    assert ["docker", "inspect", "plex-meta-manager"] not in server.ran


def test_without_the_servers_address_plex_is_not_judged(server: Server) -> None:
    server.ip = ""
    server.run = lambda args: (1, "") if args[:2] == ["ip", "-j"] else Server.run(server, args)
    assert checks.plex_address(server.probe()) == []


# -- Plex converting on the CPU -------------------------------------------------------------------
def test_a_hardware_conversion_is_fine(server: Server) -> None:
    server.sessions = [{**software_stream(), "hw_decode": "nvdec", "hw_encode": "nvenc"}]
    assert checks.plex_cpu_transcode(server.probe()) == []


def test_cpu_conversion_with_a_gpu_plex_cannot_use(server: Server) -> None:
    server.sessions = [software_stream(), {"title": "Dune", "video_decision": "copy"}]
    server.inspect["plex"] = plex_inspect(gpu=False)
    [finding] = checks.plex_cpu_transcode(server.probe())
    assert finding.key == "plex-cpu:no-access"
    assert finding.title == 'Plex is converting "Troy" on the CPU'
    assert "nvidia_enabled: true" in finding.detail
    assert finding.fix is not None and finding.fix.id == "rebuild-plex"
    assert finding.evidence[-1] == "GPUs on the server: NVIDIA; given to Plex: none"


def test_cpu_conversion_with_the_gpu_given_points_at_plexs_settings(server: Server) -> None:
    server.sessions = [software_stream()]
    [finding] = checks.plex_cpu_transcode(server.probe())
    assert finding.key == "plex-cpu:not-used"
    assert "Use hardware acceleration when available" in finding.detail
    assert finding.fix is None


def test_cpu_conversion_without_any_gpu_is_not_a_finding(server: Server) -> None:
    server.sessions = [software_stream()]
    (server.root / "nvidia" / "0000:01:00.0").rmdir()
    assert checks.plex_cpu_transcode(server.probe()) == []


def test_an_intel_gpu_is_found_by_its_render_node(server: Server) -> None:
    (server.root / "nvidia" / "0000:01:00.0").rmdir()
    (server.root / "dri" / "renderD128").touch()
    assert server.probe().gpus() == ["dri"]
    inspected = {"HostConfig": {"Devices": [{"PathOnHost": "/dev/dri"}]}}
    assert Probe.gpu_access(inspected) == ["dri"]


# -- Plex behind Cloudflare's proxy ----------------------------------------------------------------
def cloudflare(server: Server) -> None:
    server.settings["accounts"] = {"cloudflare": {"api": "k", "email": "me@example.com"}}


def test_without_cloudflare_the_proxy_setting_means_nothing(server: Server) -> None:
    server.settings["adv_settings"] = {"dns": {"proxied": "yes"}}
    assert checks.plex_cloudflare(server.probe()) == []


def test_the_default_proxy_setting_puts_plex_behind_cloudflare(server: Server) -> None:
    cloudflare(server)
    server.settings["adv_settings"] = {"dns": {"proxied": True}}
    [finding] = checks.plex_cloudflare(server.probe())
    assert finding.key == "plex-cloudflare:plex"
    assert finding.evidence == ["dns.proxied: True in adv_settings.yml, used for every app"]
    assert finding.fix is not None and finding.fix.args == {"key": "plex_role_dns_proxy"}
    assert "Your other apps stay as they are" in finding.fix.confirm


def test_plexs_own_setting_wins_over_the_default(server: Server) -> None:
    cloudflare(server)
    server.settings["adv_settings"] = {"dns": {"proxied": "yes"}}
    server.inventory = {"plex_role_dns_proxy": False}
    assert checks.plex_cloudflare(server.probe()) == []
    server.inventory = {"plex_role_dns_proxy": False, "plex_dns_proxy": "yes"}
    [finding] = checks.plex_cloudflare(server.probe())
    assert finding.fix is not None and finding.fix.args == {"key": "plex_dns_proxy"}
    server.inventory = {"plex_role_dns_proxy": "{{ dns_proxied }}"}
    assert checks.plex_cloudflare(server.probe()) == []  # a template: not guessed at
    server.inventory = {"plex_role_dns_enabled": False, "plex_role_dns_proxy": True}
    assert checks.plex_cloudflare(server.probe()) == []  # Saltbox doesn't manage the record


# -- the transcode folder's drive ------------------------------------------------------------------
def transcoding_on(server: Server, folder: str) -> None:
    inspected = plex_inspect()
    inspected["Mounts"] = [{"Source": folder, "Destination": "/transcode"}]
    server.inspect["plex"] = inspected


def usb_pool(server: Server) -> None:
    server.devices = blockdevices(other_boot=False)
    for device in server.devices:
        device["rota"] = device["path"] != "/dev/sda"
        device["tran"] = "usb" if device["path"] == "/dev/sdc" else "sata"
    (server.root / "etc" / "fstab").write_text(FSTAB)
    server.mounts["/mnt/local/transcodes/plex"] = {
        "source": "disk1:disk2:disk3",  # mergerfs's own name leaves out the common start
        "fstype": "fuse.mergerfs",
        "target": "/mnt/local",
    }


def test_transcodes_on_a_pool_with_a_usb_drive_are_found_with_a_fix(server: Server) -> None:
    usb_pool(server)
    transcoding_on(server, "/mnt/local/transcodes/plex")
    [finding] = checks.transcode_drive(server.probe())
    assert (finding.severity, finding.title) == ("warn", "Plex converts streams on a USB drive")
    assert finding.evidence[0] == "/transcode in plex is /mnt/local/transcodes/plex"
    assert "/dev/sdc: USB, USB hard drive, 9.1 TB" in finding.evidence
    assert "/dev/sdb: ST8000DM004, SMR hard drive, 8.0 TB" in finding.evidence
    assert finding.fix is not None and finding.fix.args == {"path": "/opt/transcodes/plex"}


def test_an_smr_drive_alone_is_named(server: Server) -> None:
    usb_pool(server)
    transcoding_on(server, "/mnt/disk1/transcodes")
    server.mounts["/mnt/disk1/transcodes"] = {
        "source": "/dev/sdb1",
        "fstype": "ext4",
        "target": "/mnt/disk1",
    }
    [finding] = checks.transcode_drive(server.probe())
    assert finding.title == "Plex converts streams on an SMR drive"


def test_a_plain_hard_drive_is_only_a_note(server: Server) -> None:
    usb_pool(server)
    transcoding_on(server, "/mnt/disk3/transcodes")
    server.mounts["/mnt/disk3/transcodes"] = {
        "source": "/dev/sdd1",
        "fstype": "ext4",
        "target": "/mnt/disk3",
    }
    [finding] = checks.transcode_drive(server.probe())
    assert (finding.severity, finding.title) == ("info", "Plex converts streams on a hard drive")


def test_transcodes_on_the_system_ssd_are_fine(server: Server) -> None:
    usb_pool(server)
    transcoding_on(server, "/opt/transcodes/plex")
    server.mounts["/opt/transcodes/plex"] = {
        "source": "/dev/sda2[/opt]",
        "fstype": "ext4",
        "target": "/",
    }
    assert checks.transcode_drive(server.probe()) == []


def test_no_move_is_offered_without_room_on_the_ssd(server: Server) -> None:
    usb_pool(server)
    transcoding_on(server, "/mnt/local/transcodes/plex")
    server.free = 10 * 10**9
    [finding] = checks.transcode_drive(server.probe())
    assert finding.fix is None


# -- disks that can stop the server starting ------------------------------------------------------
def test_data_mounts_are_mounts_a_missing_drive_can_break() -> None:
    assert [m.target for m in checks.data_mounts(FSTAB)] == [
        "/mnt/disk1",
        "/mnt/disk2",
        "/mnt/disk3",
        "/mnt/local",
    ]


def test_required_mounts_are_found_and_a_missing_drive_is_urgent(server: Server) -> None:
    (server.root / "etc" / "fstab").write_text(FSTAB)
    server.devices = blockdevices(with_disk2=False, other_boot=False)
    found = {f.key: f for f in checks.boot_disks(server.probe())}
    disk2 = found["boot-disks:required:/mnt/disk2"]
    assert disk2.severity == "danger"
    assert disk2.title == "The drive for /mnt/disk2 is missing: the next restart will stop"
    assert found["boot-disks:required:/mnt/disk1"].severity == "warn"
    assert found["boot-disks:required:/mnt/local"].severity == "warn"
    assert "boot-disks:required:/mnt/disk3" not in found  # already nofail
    assert disk2.fix is not None and disk2.fix.args == {"targets": ["/mnt/disk2"]}
    # The danger comes first.
    assert run_checks(server.probe())[0][0].key == "boot-disks:required:/mnt/disk2"


def test_writable_folders_under_mount_points_are_found(server: Server) -> None:
    (server.root / "etc" / "fstab").write_text(FSTAB)
    found = {f.key: f for f in checks.boot_disks(server.probe())}
    finding = found["boot-disks:folders:/mnt/disk2,/mnt/disk3,/mnt/local"]
    assert finding.fix is not None and finding.fix.id == "protect-folders"
    assert finding.fix.args["targets"] == ["/mnt/disk2", "/mnt/disk3", "/mnt/local"]


def test_unreadable_folders_under_mount_points_are_not_guessed_at(server: Server) -> None:
    (server.root / "etc" / "fstab").write_text(FSTAB)
    server.underneath_ok = False
    assert not any("folders" in f.key for f in checks.boot_disks(server.probe()))


def test_another_disk_with_a_boot_partition_is_found(server: Server) -> None:
    server.devices = blockdevices(other_boot=True)
    [finding] = checks.boot_disks(server.probe())
    assert finding.key == "boot-disks:other-boot:/dev/nvme0n1"
    assert finding.title == "Another disk can start a different system: Samsung SSD 970 (512.1 GB)"
    assert finding.fix is None


def test_only_safe_paths_reach_the_mount_namespace(server: Server) -> None:
    probe = server.probe()
    assert probe.underneath("lsattr -d", ["/mnt/x;reboot", "/mnt/../etc", "relative"]) == {}
    with pytest.raises(ValueError):
        probe.underneath("rm -rf", ["/mnt/disk1"])


# -- network link speed ---------------------------------------------------------------------------
def test_a_port_at_100_when_both_ends_do_2500_is_found(server: Server) -> None:
    server.speed(100)
    [finding] = checks.network_speed(server.probe())
    assert finding.title == "The network is running at 100 Mb/s; both ends can do 2.5 Gb/s"
    assert finding.key == "link-speed:enp2s0:100<2500"
    assert "the other end offers: 10 Mb/s, 100 Mb/s, 1 Gb/s, 2.5 Gb/s" in finding.evidence


def test_a_port_at_the_best_common_speed_is_fine(server: Server) -> None:
    assert checks.network_speed(server.probe()) == []


def test_without_ethtool_100_mb_s_is_still_suspicious(server: Server) -> None:
    server.speed(100)
    server.ethtool = ""
    [finding] = checks.network_speed(server.probe())
    assert finding.title == "The network is running at 100 Mb/s; most likely ends can do 1 Gb/s"


# -- a check that breaks --------------------------------------------------------------------------
def test_a_broken_check_is_reported_and_the_others_still_run(server: Server) -> None:
    def broken(probe: Probe) -> list[Finding]:
        raise RuntimeError("unexpected output")

    def fine(probe: Probe) -> list[Finding]:
        return [Finding("x", "x:1", "info", "Something", "Detail")]

    found, errors = run_checks(
        server.probe(), [Check("b", "Broken", broken), Check("f", "F", fine)]
    )
    assert [f.key for f in found] == ["x:1"]
    assert errors == ["Broken: unexpected output"]


# -- the fstab fix --------------------------------------------------------------------------------
def test_nofail_is_added_and_nothing_else_moves() -> None:
    changed = add_nofail(FSTAB, ["/mnt/disk2", "/mnt/disk3"])
    assert (
        "LABEL=media2\t/mnt/disk2  ext4  defaults,noatime,nofail,x-systemd.device-timeout=10s"
        "  0 2   # second drive\n" in changed
    )
    assert "LABEL=media3 /mnt/disk3 ext4 defaults,nofail,x-systemd.device-timeout=10s 0 2\n" in (
        changed
    )
    pool = add_nofail(FSTAB, ["/mnt/local"])
    assert "fuse.mergerfs allow_other,category.create=mfs,nofail 0 0" in pool
    others = [line for line in changed.splitlines() if "disk2" not in line and "disk3" not in line]
    assert others == [
        line for line in FSTAB.splitlines() if "disk2" not in line and "disk3" not in line
    ]


def test_the_fstab_fix_keeps_a_copy_and_checks_the_result(server: Server) -> None:
    etc = server.root / "etc"
    (etc / "fstab").write_text(FSTAB)
    assert make_mounts_optional(["/mnt/disk2"], server.run, etc) == ["/mnt/disk2"]
    assert (etc / BACKUP_NAME).read_text() == FSTAB
    assert "defaults,noatime,nofail,x-systemd" in (etc / "fstab").read_text()
    assert (etc / "fstab").stat().st_mode & 0o777 == 0o644
    assert ["systemctl", "daemon-reload"] in server.ran
    assert make_mounts_optional(["/mnt/disk2"], server.run, etc) == []  # already done


def test_an_fstab_that_fails_verification_is_not_written(server: Server) -> None:
    etc = server.root / "etc"
    (etc / "fstab").write_text(FSTAB)
    server.verify["after"] = 3
    with pytest.raises(FixError, match="more problems by findmnt --verify"):
        make_mounts_optional(["/mnt/disk2"], server.run, etc)
    server.verify["after"] = None
    with pytest.raises(FixError, match="could not check"):
        make_mounts_optional(["/mnt/disk2"], server.run, etc)
    assert (etc / "fstab").read_text() == FSTAB
    assert not (etc / BACKUP_NAME).exists()


def test_findmnt_is_read_the_way_it_prints(tmp_path: Path) -> None:
    from saltbox_ui.doctor.fixes import verify

    def says(text: str):
        return lambda args: (0, text)

    assert verify(tmp_path, says("Success, no errors or warnings detected\n")) == (0, 0)
    parse = "findmnt: x: parse error at line 1 -- ignored\n\n1 parse error, 0 errors, 0 warnings\n"
    assert verify(tmp_path, says(parse)) == (1, 0)
    assert verify(tmp_path, says("sh: findmnt: not found\n")) is None


# -- Plex's sessions say how they are converted ---------------------------------------------------
def test_plex_sessions_say_whether_the_gpu_converts() -> None:
    gpu = _conversion(
        {
            "videoDecision": "transcode",
            "transcodeHwDecoding": "nvdec",
            "transcodeHwEncoding": "nvenc",
            "sourceVideoCodec": "hevc",
            "videoCodec": "h264",
        }
    )
    assert (gpu["hw"], gpu["hw_decode"], gpu["source_codec"]) == ("gpu", "nvdec", "hevc")
    assert _conversion({"videoDecision": "transcode"})["hw"] == "cpu"
    assert _conversion({"videoDecision": "copy"})["hw"] == ""
    assert _conversion({})["video_decision"] == ""


@pytest.mark.parametrize(
    ("session", "reason"),
    [
        (
            {"videoDecision": "transcode", "subtitleDecision": "burn", "sourceVideoCodec": "hevc"},
            "Subtitles are burned into the picture",
        ),
        (
            {"videoDecision": "transcode", "sourceVideoCodec": "hevc", "videoCodec": "h264"},
            "HEVC is converted to H.264",
        ),
        (
            {"videoDecision": "transcode", "sourceVideoCodec": "h264", "videoCodec": "h264"},
            "The video is converted at a lower quality",
        ),
        (
            {"videoDecision": "copy", "audioDecision": "transcode", "sourceAudioCodec": "truehd"},
            "Only the sound is converted",
        ),
        ({"videoDecision": "directplay", "audioDecision": "directplay"}, ""),
    ],
)
def test_now_playing_says_why_a_stream_is_converted(session: dict, reason: str) -> None:
    found = _conversion(session)
    assert found["reason"] == reason
    assert bool(found["advice"]) == bool(reason)


# -- the service ----------------------------------------------------------------------------------
class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def box(scratch_layout: Layout, fake_sb: Path, server: Server):
    svc = Services(scratch_layout, doctor_probe=server.probe)
    clock = Clock()
    svc.doctor.clock = clock
    sent: list[tuple[str, str, str | None]] = []
    svc.automation.alert = lambda event, title, body, key=None: (
        sent.append((event, title, key)) or True
    )
    return svc, clock, sent


def test_results_are_kept_for_a_minute(box, server: Server) -> None:
    svc, clock, _ = box
    svc.doctor.results()
    runs = len(server.ran)
    clock.now += 30
    svc.doctor.results()
    assert len(server.ran) == runs
    svc.doctor.results(refresh=True)
    assert len(server.ran) > runs


def test_each_new_finding_is_alerted_once(box, server: Server) -> None:
    svc, clock, sent = box
    server.speed(100)
    svc.automation.tick()
    assert [s[0] for s in sent] == ["doctor"]
    assert sent[0][2] == "link-speed:enp2s0:100<2500"
    clock.now += doctor_service.SCHEDULE_SECONDS
    svc.doctor.tick()
    assert len(sent) == 1  # still the same problem
    # It goes away for an hour and comes back: not news.
    server.speed(2500)
    clock.now += doctor_service.SCHEDULE_SECONDS
    svc.doctor.tick()
    server.speed(100)
    clock.now += doctor_service.SCHEDULE_SECONDS
    svc.doctor.tick()
    assert len(sent) == 1
    # Last seen more than a day ago: a new occurrence is alerted.
    state = json.loads(svc.doctor.state_path.read_text())
    older = {k: v - doctor_service.REALERT_SECONDS - 1 for k, v in state["seen"].items()}
    svc.doctor.state_path.write_text(json.dumps({"seen": older}))
    server.speed(2500)
    clock.now += doctor_service.SCHEDULE_SECONDS
    svc.doctor.tick()
    assert json.loads(svc.doctor.state_path.read_text())["seen"] == {}
    server.speed(100)
    clock.now += doctor_service.SCHEDULE_SECONDS
    svc.doctor.tick()
    assert len(sent) == 2


def test_the_schedule_runs_the_checks_every_quarter_hour(box, server: Server) -> None:
    svc, clock, _ = box
    svc.doctor.tick()
    runs = len(server.ran)
    clock.now += 600
    svc.doctor.tick()
    assert len(server.ran) == runs
    clock.now += 300
    svc.doctor.tick()
    assert len(server.ran) > runs


def test_a_dismissed_finding_is_not_alerted_or_counted(box, server: Server) -> None:
    svc, _, sent = box
    server.speed(100)
    svc.dismissals.add("link-speed:enp2s0:100<2500", "slow")
    svc.doctor.tick()
    assert sent == []
    assert svc.doctor.open_count() == 0
    assert svc.doctor.results()["findings"][0]["dismissed"] is True


def test_the_plex_fix_sets_the_address_and_rebuilds_plex(box, server: Server) -> None:
    svc, _, _ = box
    server.ip = "192.168.1.50"
    done = svc.doctor.fix("plex-address:plex:192.168.1.34>192.168.1.50")
    assert done["fixed"] == "plex-advertise"
    assert svc.inventory.get("plex_role_lan_ip") == "192.168.1.50"
    assert svc.inventory.get("plex_role_open_main_ports") is True
    assert done["job"].kind == "install"
    svc.jobs.wait()


def test_the_folder_fix_makes_them_immutable(box, server: Server) -> None:
    svc, _, _ = box
    (server.root / "etc" / "fstab").write_text(FSTAB)
    [key] = [f["key"] for f in svc.doctor.results()["findings"] if "folders" in f["key"]]
    assert svc.doctor.fix(key)["changed"] == ["/mnt/disk2", "/mnt/disk3", "/mnt/local"]
    assert not any("folders" in f["key"] for f in svc.doctor.results()["findings"])


def test_the_cloudflare_fix_turns_off_only_plexs_proxy(box, server: Server) -> None:
    svc, _, _ = box
    cloudflare(server)
    server.settings["adv_settings"] = {"dns": {"proxied": True}}
    done = svc.doctor.fix("plex-cloudflare:plex")
    assert svc.inventory.get("plex_role_dns_proxy") is False
    assert done["job"].tags == ["plex"]
    svc.jobs.wait()


def test_the_transcode_fix_points_plex_at_the_ssd(box, server: Server) -> None:
    svc, _, _ = box
    usb_pool(server)
    transcoding_on(server, "/mnt/local/transcodes/plex")
    svc.doctor.fix("transcode-drive:plex:/mnt/local/transcodes/plex")
    assert svc.inventory.get("plex_role_paths_transcodes_location") == "/opt/transcodes/plex"
    svc.jobs.wait()


def test_a_fix_for_something_no_longer_found_is_refused(box) -> None:
    svc, _, _ = box
    with pytest.raises(doctor_service.DoctorError) as error:
        svc.doctor.fix("link-speed:enp2s0:100<2500")
    assert error.value.status == 409


# -- the routes -----------------------------------------------------------------------------------
@pytest.fixture
def http(box, server: Server):
    svc, _, _ = box
    return TestClient(create_app(services=svc))


def test_the_doctor_route_lists_findings_without_fix_arguments(http, server: Server) -> None:
    server.ip = "192.168.1.50"
    data = http.get("/api/doctor").json()
    assert [c["id"] for c in data["checks"]] == [
        "boot-disks",
        "plex-address",
        "plex-cpu",
        "plex-cloudflare",
        "transcode-drive",
        "link-speed",
    ]
    [finding] = data["findings"]
    assert finding["fix"] == {
        "id": "plex-advertise",
        "label": "Advertise 192.168.1.50",
        "confirm": finding["fix"]["confirm"],
        "job": True,
    }
    assert http.get("/api/overview").json()["doctor"] == {"open": 1}


def test_the_fix_route_answers_with_the_job(http, box, server: Server) -> None:
    server.ip = "192.168.1.50"
    answer = http.post(
        "/api/doctor/fix", json={"key": "plex-address:plex:192.168.1.34>192.168.1.50"}
    )
    assert answer.status_code == 200
    assert answer.json()["job"]["kind"] == "install"
    box[0].jobs.wait()
    assert http.post("/api/doctor/fix", json={"key": "nope"}).status_code == 409
