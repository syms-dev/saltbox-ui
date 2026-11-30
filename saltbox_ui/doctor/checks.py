"""The Doctor's checks. Each reads the server through a Probe and returns findings.

Every check here comes from a problem that happened on a real Saltbox server and
was found by hand, after something had already gone wrong.
"""

from __future__ import annotations

import ipaddress
import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from .model import Finding, Fix, Severity
from .probe import Probe

log = logging.getLogger("saltbox_ui.doctor")


@dataclass
class Check:
    id: str
    title: str
    run: Callable[[Probe], list[Finding]]


# -- helpers --------------------------------------------------------------------------------
def _speed(mbps: int) -> str:
    if mbps >= 1000:
        value = mbps / 1000
        return f"{value:g} Gb/s"
    return f"{mbps} Mb/s"


def _size(size: Any) -> str:
    try:
        value = float(size)
    except (TypeError, ValueError):
        return "?"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1000:
            return f"{value:.0f} {unit}" if unit in ("B", "KB") else f"{value:.1f} {unit}"
        value /= 1000
    return f"{value:.1f} PB"


def _plex_containers(probe: Probe) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    """Running Plex containers with what `docker inspect` says about each."""
    found = []
    for container in probe.containers():
        image = str(container.get("image_ref") or container.get("image") or "").lower()
        if container.get("status") != "running" or "plex" not in image or "plex-" in image:
            continue
        inspected = probe.inspect(str(container["name"]))
        if inspected is not None:
            found.append((container, inspected))
    return found


def _private_ipv4(url: str) -> str | None:
    try:
        host = urlsplit(url.strip()).hostname or ""
        address = ipaddress.ip_address(host)
    except ValueError:
        return None
    if address.version == 4 and address.is_private and not address.is_loopback:
        return str(address)
    return None


# -- Plex's advertised address (#4) ---------------------------------------------------------------
def plex_address(probe: Probe) -> list[Finding]:
    iface = probe.default_iface()
    here = probe.ipv4(iface) if iface else []
    if not here:
        return []  # without the server's own address there is nothing to compare
    findings = []
    for container, inspected in _plex_containers(probe):
        advertise = probe.env_of(inspected).get("ADVERTISE_IP")
        if advertise is None:
            continue
        name = str(container["name"])
        urls = [url.strip() for url in advertise.split(",") if url.strip()]
        lan = [ip for ip in (_private_ipv4(url) for url in urls) if ip]
        if any(ip in here for ip in lan):
            continue
        current = here[0]
        if lan:
            title = f"Plex advertises {', '.join(lan)}, but this server is now {current}"
            detail = (
                "Devices at home try the old address, find nothing, and fall back to your "
                "public address. Plex then treats them as remote: lower quality and more "
                "converting, even on your own Wi-Fi."
            )
            key = f"plex-address:{name}:{','.join(lan)}>{current}"
        else:
            title = "Devices at home reach Plex through the internet"
            detail = (
                f"Plex only tells devices about {', '.join(urls)}. At home they then stream "
                "out through your public address and back (through Cloudflare too, if it "
                "proxies Plex), so Plex treats them as remote: lower quality and more converting."
            )
            key = f"plex-address:{name}:none>{current}"
        fix = None
        if name == "plex":
            fix = Fix(
                id="plex-advertise",
                label=f"Advertise {current}",
                confirm=(
                    f"Sets plex_role_open_main_ports: true and plex_role_lan_ip: {current} in "
                    "your Saltbox inventory, then runs sb install plex (Plex restarts, down "
                    "for about a minute). Port 32400 opens on your home network only; it is "
                    f"not forwarded to the internet. Reserve {current} for this server in your "
                    "router so it can't change again."
                ),
                args={"ip": current},
                job=True,
            )
        findings.append(
            Finding(
                check="plex-address",
                key=key,
                severity="warn",
                title=title,
                detail=detail,
                evidence=[f"ADVERTISE_IP={advertise}", f"{iface}: {', '.join(here)}"],
                fix=fix,
            )
        )
    return findings


# -- Plex converting on the CPU (#3) -------------------------------------------------------------
GPU_NAMES = {"nvidia": "NVIDIA", "dri": "Intel/AMD"}


def plex_cpu_transcode(probe: Probe) -> list[Finding]:
    sessions = [
        s
        for s in probe.plex_sessions()
        if s.get("video_decision") == "transcode" and not (s.get("hw_decode") or s.get("hw_encode"))
    ]
    gpus = probe.gpus()
    if not sessions or not gpus:
        return []  # nothing converting on the CPU, or no GPU it could have used
    plex = _plex_containers(probe)
    access = probe.gpu_access(plex[0][1]) if plex else []
    titles = sorted({str(s.get("title") or "a stream") for s in sessions})
    gpu_names = " and ".join(GPU_NAMES.get(g, g) for g in gpus)
    fix = None
    if not access:
        cause = "no-access"
        detail = (
            f"This server has a GPU ({gpu_names}), but Plex's container can't use it, so "
            "every conversion runs on the CPU: fine for one 1080p stream, too slow for 4K. "
        )
        if "nvidia" in gpus:
            detail += (
                "Check that your inventory has nvidia_enabled: true and that sb install "
                "nvidia finished, then rebuild Plex so it gets the card."
            )
        else:
            detail += "Rebuild Plex so it gets the GPU."
        fix = Fix(
            id="rebuild-plex",
            label="Rebuild Plex",
            confirm="Runs sb install plex. Plex restarts and is down for about a minute.",
            job=True,
        )
    else:
        cause = "not-used"
        detail = (
            "Plex's container can use the GPU, but Plex didn't for this stream. In Plex, go "
            'to Settings, Transcoder: tick "Use hardware acceleration when available" and '
            '"Use hardware-accelerated video encoding", and choose the GPU under '
            '"Hardware transcoding device". Some files can still need the CPU: an unusual '
            "codec, or picture subtitles burned into 4K."
        )
    evidence = [
        f"{s.get('title')}: {s.get('source_codec') or '?'} to {s.get('codec') or '?'}, "
        f"decoding {s.get('hw_decode') or 'on the CPU'}, "
        f"encoding {s.get('hw_encode') or 'on the CPU'}"
        for s in sessions
    ]
    given = ", ".join(access) or "none"
    evidence.append(f"GPUs on the server: {gpu_names}; given to Plex: {given}")
    quoted = ", ".join(f'"{t}"' for t in titles[:3])
    return [
        Finding(
            check="plex-cpu",
            key=f"plex-cpu:{cause}",
            severity="warn",
            title=f"Plex is converting {quoted} on the CPU",
            detail=detail,
            evidence=evidence,
            fix=fix,
        )
    ]


# -- disks that can stop the server starting (#7) --------------------------------------------------
SYSTEM_MOUNTS = {"/", "/boot", "/boot/efi", "/efi", "/usr", "/var", "/tmp"}
# Local filesystems a missing drive takes down; network shares and rclone fail differently.
LOCAL_TYPES = {"ext2", "ext3", "ext4", "xfs", "btrfs", "f2fs", "ntfs", "ntfs3", "exfat", "vfat"}
POOL_TYPES = {"fuse.mergerfs", "mergerfs"}
BOOT_PARTTYPES = {
    "c12a7328-f81f-11d2-ba4b-00a0c93ec93b",  # EFI system partition
    "21686148-6449-6e6f-744e-656564454649",  # BIOS boot partition
}


@dataclass
class MountLine:
    spec: str
    target: str
    fstype: str
    options: list[str]


def fstab_entries(text: str) -> list[MountLine]:
    entries = []
    for line in text.splitlines():
        line = line.split("#", 1)[0].strip()
        fields = line.split()
        if len(fields) < 4:
            continue
        spec, target, fstype, options = fields[:4]
        entries.append(MountLine(spec, target, fstype, options.split(",")))
    return entries


def data_mounts(text: str) -> list[MountLine]:
    """Mounts a missing drive can break: local data filesystems and mergerfs pools."""
    return [
        entry
        for entry in fstab_entries(text)
        if entry.target.startswith("/")
        and entry.target not in SYSTEM_MOUNTS
        and (entry.fstype in LOCAL_TYPES or entry.fstype in POOL_TYPES)
    ]


def _walk(devices: list[dict[str, Any]]) -> list[dict[str, Any]]:
    found = []
    for device in devices:
        found.append(device)
        found.extend(_walk(device.get("children") or []))
    return found


def _present(spec: str, devices: list[dict[str, Any]]) -> bool | None:
    """Whether the device an fstab line names is attached; None when that can't be told."""
    every = _walk(devices)
    kind, _, value = spec.partition("=")
    if kind in ("UUID", "LABEL", "PARTUUID") and value:
        field = {"UUID": "uuid", "LABEL": "label", "PARTUUID": "partuuid"}[kind]
        return any(str(d.get(field) or "") == value for d in every)
    for prefix, field in (("/dev/disk/by-uuid/", "uuid"), ("/dev/disk/by-label/", "label")):
        if spec.startswith(prefix):
            return any(str(d.get(field) or "") == spec[len(prefix) :] for d in every)
    if spec.startswith("/dev/") and not spec.startswith("/dev/disk/"):
        return any(d.get("path") == spec for d in every)
    return None


def boot_disks(probe: Probe) -> list[Finding]:
    text = probe.fstab()
    devices = probe.blockdevices()
    findings: list[Finding] = []
    mounts = data_mounts(text)

    for entry in mounts:
        if "nofail" in entry.options:
            continue
        present = _present(entry.spec, devices) if entry.fstype not in POOL_TYPES else None
        severity: Severity = "danger" if present is False else "warn"
        if present is False:
            title = f"The drive for {entry.target} is missing: the next restart will stop"
        else:
            title = f"If the drive for {entry.target} is ever missing, the server won't start"
        findings.append(
            Finding(
                check="boot-disks",
                key=f"boot-disks:required:{entry.target}",
                severity=severity,
                title=title,
                detail=(
                    f"{entry.target} is listed in /etc/fstab without nofail, so Ubuntu treats it "
                    "as required. If the drive is missing at boot, the server stops in emergency "
                    "mode with no SSH, no Tailscale and no apps, until someone fixes it at the "
                    "keyboard."
                ),
                evidence=[f"{entry.spec} {entry.target} {entry.fstype} (no nofail)"],
                fix=Fix(
                    id="fstab-nofail",
                    label="Make it optional",
                    confirm=(
                        f"Adds nofail to the {entry.target} line in /etc/fstab (and, for a "
                        "drive, x-systemd.device-timeout=10s: wait 10 seconds for it, not 90), "
                        "keeps a copy of the current file as "
                        "/etc/fstab.saltbox-ui.bak, checks the result with findmnt --verify and "
                        "reloads systemd. The drive stays mounted; nothing else changes."
                    ),
                    args={"targets": [entry.target]},
                ),
            )
        )

    # Folders under mount points, where writes land while a drive is missing.
    candidates = [
        entry.target
        for entry in mounts
        if probe.filesystem_of(entry.target.rsplit("/", 1)[0] or "/") == "/"
    ]
    flags = probe.underneath("lsattr -d", candidates) if candidates else {}
    unprotected = sorted(
        path for path, value in flags.items() if value is not None and "i" not in value
    )
    if unprotected:
        findings.append(
            Finding(
                check="boot-disks",
                key=f"boot-disks:folders:{','.join(unprotected)}",
                severity="warn",
                title="If a drive goes missing, downloads can fill the system disk",
                detail=(
                    f"While {', '.join(unprotected)} isn't mounted, it is an ordinary folder on "
                    "the system disk: anything written there (downloads, transcodes, other apps) "
                    "fills it, and Plex sees an empty library."
                ),
                evidence=[f"{path}: writable underneath" for path in unprotected],
                fix=Fix(
                    id="protect-folders",
                    label="Protect these folders",
                    confirm=(
                        f"Makes the folders underneath {', '.join(unprotected)} immutable "
                        "(chattr +i) on the system disk. The drives aren't touched and still "
                        "mount normally; only writing into the empty folders is refused while "
                        "a drive is missing."
                    ),
                    args={"targets": unprotected},
                ),
            )
        )

    # Another disk with a boot partition can start a different system.
    root = next(
        (d for d in devices if any("/" in (n.get("mountpoints") or []) for n in _walk([d]))),
        None,
    )
    for disk in devices:
        if disk is root or disk.get("type") != "disk":
            continue
        boot = [
            n
            for n in _walk(disk.get("children") or [])
            if str(n.get("parttype") or "").lower() in BOOT_PARTTYPES
        ]
        if not boot:
            continue
        model = str(disk.get("model") or "").strip() or str(disk.get("path") or disk.get("name"))
        findings.append(
            Finding(
                check="boot-disks",
                key=f"boot-disks:other-boot:{disk.get('path') or disk.get('name')}",
                severity="warn",
                title=(
                    "Another disk can start a different system: "
                    f"{model} ({_size(disk.get('size'))})"
                ),
                detail=(
                    f"{disk.get('path')} has its own boot partition. If the BIOS starts from it "
                    "instead of the system disk, a different system boots, and none of your "
                    "server's apps, SSH or Tailscale start. Keep the system disk first in the "
                    "BIOS boot order, or remove that boot partition if the disk is only for data."
                ),
                evidence=[f"{n.get('path')}: {n.get('fstype') or 'boot partition'}" for n in boot],
            )
        )
    return findings


# -- network link slower than it can run (#2) -----------------------------------------------------
def network_speed(probe: Probe) -> list[Finding]:
    iface = probe.default_iface()
    if not iface:
        return []
    link = probe.link(iface)
    speed = link["speed"]
    if speed is None:
        return []
    ours = link["advertised"] or link["supported"]
    theirs = link["partner"]
    common = ours & theirs if ours and theirs else set()
    best = max(common) if common else None
    guessed = False
    if best is None and speed <= 100 and (not link["ethtool"] or max(ours, default=0) >= 1000):
        best, guessed = 1000, True  # almost nothing sold in a decade links below gigabit
    if best is None or speed >= best:
        return []
    evidence = [f"{iface}: linked at {_speed(speed)}"]
    if ours:
        evidence.append("this port offers: " + ", ".join(_speed(s) for s in sorted(ours)))
    if theirs:
        evidence.append("the other end offers: " + ", ".join(_speed(s) for s in sorted(theirs)))
    can = "most likely" if guessed else "both"
    return [
        Finding(
            check="link-speed",
            key=f"link-speed:{iface}:{speed}<{best}",
            severity="warn",
            title=f"The network is running at {_speed(speed)}; {can} ends can do {_speed(best)}",
            detail=(
                "That is usually the cable: gigabit and faster need all four wire pairs, while "
                "100 Mb/s gets by on two, so a damaged cable or a plug that isn't fully in "
                "quietly drops to 100. Try another cable (Cat6) and make sure both ends click "
                "in. Everything the server sends, streams included, is capped at this speed "
                "until then."
            ),
            evidence=evidence,
        )
    ]


CHECKS: list[Check] = [
    Check("boot-disks", "Disks that can stop the server starting", boot_disks),
    Check("plex-address", "Plex's local address", plex_address),
    Check("plex-cpu", "Plex converting on the CPU", plex_cpu_transcode),
    Check("link-speed", "Network link speed", network_speed),
]


def run_checks(probe: Probe, checks: list[Check] | None = None) -> tuple[list[Finding], list[str]]:
    """Every check's findings; a check that fails is reported, and the others still run."""
    findings: list[Finding] = []
    errors: list[str] = []
    for check in checks if checks is not None else CHECKS:
        try:
            findings.extend(check.run(probe))
        except Exception as error:  # one broken reader must not hide the other checks
            log.exception("doctor check %s failed", check.id)
            errors.append(f"{check.title}: {error}")
    order = {"danger": 0, "warn": 1, "info": 2}
    findings.sort(key=lambda f: order.get(f.severity, 3))
    return findings, errors
