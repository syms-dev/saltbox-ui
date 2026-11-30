"""The Doctor's checks. Each reads the server through a Probe and returns findings.

Every check here comes from a problem that happened on a real Saltbox server and
was found by hand, after something had already gone wrong.
"""

from __future__ import annotations

import ipaddress
import logging
from collections.abc import Callable
from dataclasses import dataclass
from fnmatch import fnmatch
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


# -- Plex behind Cloudflare's proxy (#5) ---------------------------------------------------------
def _flag(value: Any) -> bool | None:
    """A yes/no setting as Saltbox reads it; None for a template or anything unclear."""
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in {"yes", "true", "1", "on"}:
        return True
    if text in {"no", "false", "0", "off", ""}:
        return False
    return None


def _cloudflare_enabled(accounts: dict[str, Any]) -> bool:
    """Whether Saltbox manages DNS records in Cloudflare (it has credentials for it)."""
    cloudflare = accounts.get("cloudflare") or {}
    if not isinstance(cloudflare, dict):
        return False

    def filled(key: str) -> bool:
        return bool(str(cloudflare.get(key) or "").strip())

    return filled("scoped_token") or (filled("api") and filled("email"))


def _role_var(inventory: dict[str, Any], instance: str, suffix: str) -> tuple[str | None, Any]:
    """The inventory key that decides ``suffix`` for an instance, as Saltbox's role_var looks."""
    for key in (f"{instance}{suffix}", f"plex_role{suffix}"):
        if key in inventory:
            return key, inventory[key]
    return None, None


def plex_cloudflare(probe: Probe) -> list[Finding]:
    plex = _plex_containers(probe)
    if not plex or not _cloudflare_enabled(probe.settings("accounts")):
        return []
    inventory = probe.inventory()
    dns = (probe.settings("adv_settings") or {}).get("dns") or {}
    findings = []
    for container, _ in plex:
        name = str(container["name"])
        _, enabled = _role_var(inventory, name, "_dns_enabled")
        if enabled is not None and _flag(enabled) is False:
            continue  # Saltbox doesn't manage this record
        key, value = _role_var(inventory, name, "_dns_proxy")
        if key is not None:
            proxied, source = _flag(value), f"{key}: {value} in your inventory"
        else:
            proxied = _flag(dns.get("proxied") if isinstance(dns, dict) else None)
            source = f"dns.proxied: {dns.get('proxied')} in adv_settings.yml, used for every app"
        if proxied is not True:
            continue
        setting = key or "plex_role_dns_proxy"
        fix = None
        if name == "plex":
            fix = Fix(
                id="plex-dns-only",
                label="Make Plex DNS only",
                confirm=(
                    f"Sets {setting}: false in your Saltbox inventory and runs sb install plex, "
                    "which turns Plex's record to DNS only in Cloudflare (Plex restarts, down for "
                    "about a minute). Your other apps stay as they are. Plex's record then shows "
                    "your home's public address, as Plex's own remote access already tells "
                    "plex.tv."
                ),
                args={"key": setting},
                job=True,
            )
        findings.append(
            Finding(
                check="plex-cloudflare",
                key=f"plex-cloudflare:{name}",
                severity="warn",
                title="Plex's address goes through Cloudflare's proxy",
                detail=(
                    "Saltbox sets Plex's DNS record to proxied (the orange cloud), so every "
                    "viewer reaches Plex through Cloudflare. Plex then sees them all as remote, "
                    "streams take a detour through Cloudflare, and Cloudflare's terms limit "
                    "serving video through its proxy. Plex works best with its record DNS only."
                ),
                evidence=[source],
                fix=fix,
            )
        )
    return findings


# -- the transcode folder's drive (#6) ---------------------------------------------------------
# Drive-managed SMR models their makers have listed: fine for films, slow for constant writes.
SMR_MODELS = (
    "WDC WD20EFAX",
    "WDC WD30EFAX",
    "WDC WD40EFAX",
    "WDC WD60EFAX",
    "ST2000DM008",
    "ST4000DM004",
    "ST8000DM004",
    "ST5000LM000",
)
TRANSCODE_TARGET = "/opt/transcodes/plex"
TRANSCODE_FREE_BYTES = 30 * 10**9


def _disk_of(device: str, devices: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The whole disk a device (a partition, an LVM volume…) lives on."""
    device = device.split("[", 1)[0]  # "/dev/sda2[/opt]": a folder of that filesystem
    for disk in devices:
        if any(node.get("path") == device for node in _walk([disk])):
            return disk
    return None


def _disks_under(probe: Probe, path: str, devices: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The disks a folder's files are written to: one, or each drive of a mergerfs pool."""
    info = probe.mount_info(path)
    if info is None:
        return []
    if info["fstype"] not in POOL_TYPES:
        disk = _disk_of(info["source"], devices)
        return [] if disk is None else [disk]
    # A pool's branches, from its fstab line (mergerfs's own name for it can leave out
    # their common start). "/mnt/disk*" matches the drives mounted under /mnt.
    line = next((e for e in fstab_entries(probe.fstab()) if e.target == info["target"]), None)
    spec = line.spec if line is not None else info["source"]
    patterns = [b.split("=", 1)[0] for b in spec.split(":") if b.startswith("/")]
    found: list[dict[str, Any]] = []
    for pattern in patterns:
        if any(c in pattern for c in "*?["):
            matched = [
                disk
                for disk in devices
                if any(
                    fnmatch(point, pattern)
                    for node in _walk([disk])
                    for point in node.get("mountpoints") or []
                    if point
                )
            ]
        else:
            inner = probe.mount_info(pattern)
            disk = None
            if inner is not None and inner["fstype"] not in POOL_TYPES:
                disk = _disk_of(inner["source"], devices)
            matched = [] if disk is None else [disk]
        found.extend(d for d in matched if d not in found)
    return found


def _smr(disk: dict[str, Any]) -> bool:
    model = str(disk.get("model") or "").upper().replace("_", " ")
    return any(model.startswith(m) or model.startswith(m.removeprefix("WDC ")) for m in SMR_MODELS)


def _rotational(disk: dict[str, Any]) -> bool:
    return str(disk.get("rota")).lower() in {"true", "1"}


def _describe_disk(disk: dict[str, Any]) -> str:
    kinds = []
    if str(disk.get("tran") or "") == "usb":
        kinds.append("USB")
    if _smr(disk):
        kinds.append("SMR")
    kinds.append("hard drive" if _rotational(disk) else "SSD")
    model = str(disk.get("model") or "").strip() or "unknown model"
    return f"{disk.get('path')}: {model}, {' '.join(kinds)}, {_size(disk.get('size'))}"


def transcode_drive(probe: Probe) -> list[Finding]:
    plex = _plex_containers(probe)
    if not plex:
        return []
    devices = probe.blockdevices()
    root = next(
        (d for d in devices if any("/" in (n.get("mountpoints") or []) for n in _walk([d]))),
        None,
    )
    findings = []
    for container, inspected in plex:
        name = str(container["name"])
        folder = probe.mount_source(inspected, "/transcode")
        if folder is None:
            continue
        disks = _disks_under(probe, folder, devices)
        usb = [d for d in disks if str(d.get("tran") or "") == "usb"]
        smr = [d for d in disks if _smr(d)]
        spinning = [d for d in disks if _rotational(d)]
        if usb or smr:
            severity: Severity = "warn"
            what = "a USB drive" if usb else "an SMR drive"
        elif spinning:
            severity, what = "info", "a hard drive"
        else:
            continue
        fix = None
        if (
            name == "plex"
            and root is not None
            and root not in disks
            and not _rotational(root)
            and str(root.get("tran") or "") != "usb"
            and (probe.free_bytes("/opt") or 0) >= TRANSCODE_FREE_BYTES
        ):
            fix = Fix(
                id="transcodes-to-ssd",
                label="Move transcodes to the SSD",
                confirm=(
                    f"Sets plex_role_paths_transcodes_location: {TRANSCODE_TARGET} in your Saltbox "
                    "inventory and runs sb install plex, which creates the folder on the system "
                    "SSD and gives it to Plex (Plex restarts, down for about a minute). Plex "
                    f"empties it as streams end. Leftover files in {folder} can be deleted after."
                ),
                args={"path": TRANSCODE_TARGET},
                job=True,
            )
        findings.append(
            Finding(
                check="transcode-drive",
                key=f"transcode-drive:{name}:{folder}",
                severity=severity,
                title=f"Plex converts streams on {what}",
                detail=(
                    "Every converted stream is written to Plex's transcode folder as it plays. "
                    + (
                        "USB and SMR drives slow down under constant writes, and streams stall. "
                        if usb or smr
                        else "A hard drive copes, but it is the same disk your films are read "
                        "from; an SSD is faster and quieter. "
                    )
                    + "An SSD with 30 GB free is plenty."
                ),
                evidence=[f"/transcode in {name} is {folder}", *map(_describe_disk, disks)],
                fix=fix,
            )
        )
    return findings


CHECKS: list[Check] = [
    Check("boot-disks", "Disks that can stop the server starting", boot_disks),
    Check("plex-address", "Plex's local address", plex_address),
    Check("plex-cpu", "Plex converting on the CPU", plex_cpu_transcode),
    Check("plex-cloudflare", "Plex behind Cloudflare's proxy", plex_cloudflare),
    Check("transcode-drive", "The drive Plex converts streams on", transcode_drive),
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
