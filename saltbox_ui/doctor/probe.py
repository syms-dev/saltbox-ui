"""Everything the Doctor reads from the server, behind one object tests can replace.

Each reader returns plain data and never raises for a missing tool or file: a
check then has less to go on and reports less, rather than failing. Commands
run through a replaceable runner, with argument lists only (never a shell
string built from what was read).
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

Runner = Callable[[list[str]], tuple[int, str]]

# Link speeds as ethtool names them: "2500baseT/Full" is 2500 Mb/s.
LINK_MODE = re.compile(r"\b(\d+)base[A-Za-z0-9]*(?:/Full)?\b")
ETHTOOL_SECTIONS = (
    "Supported link modes",
    "Advertised link modes",
    "Link partner advertised link modes",
)

# Reads the folders *underneath* mount points: in a private mount namespace, a bind
# mount of / shows the root filesystem without anything mounted on top of it. Nothing
# done here is visible outside the namespace.
_UNDERNEATH = (
    'd=$(mktemp -d) || exit 1; mount --bind / "$d" || { rmdir "$d"; exit 1; }; '
    'cmd="$1"; shift; '
    'for p in "$@"; do if out=$($cmd "$d$p" 2>&1); then echo "ok $p ${out%% *}"; '
    'else echo "fail $p"; fi; done; umount "$d"; rmdir "$d"'
)
# The only two things done to those folders: read their attributes, or make them immutable.
UNDERNEATH_COMMANDS = ("lsattr -d", "chattr +i")
SAFE_PATH = re.compile(r"/[A-Za-z0-9._/-]+")


def _default_run(args: list[str]) -> tuple[int, str]:
    from ..state.system import run

    return run(args)


@dataclass
class Probe:
    run: Runner = field(default=_default_run)
    containers: Callable[[], list[dict[str, Any]]] = field(default=lambda: [])
    plex_sessions: Callable[[], list[dict[str, Any]]] = field(default=lambda: [])
    inventory: Callable[[], dict[str, Any]] = field(default=lambda: {})
    settings: Callable[[str], dict[str, Any]] = field(default=lambda name: {})
    sys_net: Path = Path("/sys/class/net")
    fstab_path: Path = Path("/etc/fstab")
    nvidia_gpus: Path = Path("/proc/driver/nvidia/gpus")
    dev_dri: Path = Path("/dev/dri")

    # -- containers ----------------------------------------------------------------------
    def inspect(self, name: str) -> dict[str, Any] | None:
        code, out = self.run(["docker", "inspect", name])
        if code != 0:
            return None
        try:
            data = json.loads(out)
        except ValueError:
            return None
        return data[0] if isinstance(data, list) and data and isinstance(data[0], dict) else None

    @staticmethod
    def env_of(inspected: dict[str, Any]) -> dict[str, str]:
        env = (inspected.get("Config") or {}).get("Env") or []
        return dict(item.split("=", 1) for item in env if isinstance(item, str) and "=" in item)

    @staticmethod
    def gpu_access(inspected: dict[str, Any]) -> list[str]:
        """Which GPUs a container was given: ``nvidia`` (a device request) and/or ``dri``."""
        host = inspected.get("HostConfig") or {}
        found = []
        for request in host.get("DeviceRequests") or []:
            capabilities = [c for group in request.get("Capabilities") or [] for c in group]
            if request.get("Driver") == "nvidia" or "gpu" in capabilities:
                found.append("nvidia")
                break
        devices = host.get("Devices") or []
        if any(str(d.get("PathOnHost", "")).startswith("/dev/dri") for d in devices):
            found.append("dri")
        if "nvidia" not in found and inspected.get("HostConfig", {}).get("Runtime") == "nvidia":
            found.append("nvidia")
        return found

    def gpus(self) -> list[str]:
        """GPUs on the host: ``nvidia`` when its driver is loaded, ``dri`` for Intel/AMD."""
        found = []
        try:
            if self.nvidia_gpus.is_dir() and any(self.nvidia_gpus.iterdir()):
                found.append("nvidia")
        except OSError:
            pass
        try:
            if any(path.name.startswith("renderD") for path in self.dev_dri.iterdir()):
                found.append("dri")
        except OSError:
            pass
        return found

    # -- network ---------------------------------------------------------------------------
    def _ip_json(self, args: list[str]) -> list[dict[str, Any]]:
        code, out = self.run(["ip", "-j", *args])
        if code != 0:
            return []
        try:
            data = json.loads(out or "[]")
        except ValueError:
            return []
        return [item for item in data if isinstance(item, dict)] if isinstance(data, list) else []

    def default_iface(self) -> str | None:
        routes = self._ip_json(["route", "show", "default"])
        return str(routes[0].get("dev")) if routes and routes[0].get("dev") else None

    def ipv4(self, iface: str) -> list[str]:
        addresses = []
        for link in self._ip_json(["-4", "addr", "show", "dev", iface]):
            for info in link.get("addr_info") or []:
                if info.get("family") == "inet" and info.get("local"):
                    addresses.append(str(info["local"]))
        return addresses

    def link(self, iface: str) -> dict[str, Any]:
        """Negotiated speed (Mb/s), and the speeds each end offers (empty when unknown)."""
        speed: int | None = None
        try:
            value = int((self.sys_net / iface / "speed").read_text().strip())
            speed = value if value > 0 else None
        except (OSError, ValueError):
            pass
        modes: dict[str, set[int]] = {section: set() for section in ETHTOOL_SECTIONS}
        code, out = self.run(["ethtool", iface])
        if code == 0:
            current = None
            for line in out.splitlines():
                head, sep, rest = line.partition(":")
                if sep and head.strip() in modes:
                    current = head.strip()
                    line = rest
                elif sep and not line.startswith((" " * 8, "\t\t")):
                    current = None
                if current is not None:
                    modes[current].update(int(n) for n in LINK_MODE.findall(line))
        return {
            "speed": speed,
            "supported": modes["Supported link modes"],
            "advertised": modes["Advertised link modes"],
            "partner": modes["Link partner advertised link modes"],
            "ethtool": code == 0,
        }

    # -- disks -------------------------------------------------------------------------------
    def fstab(self) -> str:
        try:
            return self.fstab_path.read_text(encoding="utf-8")
        except OSError:
            return ""

    def blockdevices(self) -> list[dict[str, Any]]:
        columns = "NAME,PATH,TYPE,SIZE,MODEL,FSTYPE,PARTTYPE,LABEL,UUID,MOUNTPOINTS,ROTA,TRAN"
        code, out = self.run(["lsblk", "-J", "-b", "-o", columns])
        if code != 0:
            return []
        try:
            return list((json.loads(out) or {}).get("blockdevices") or [])
        except (ValueError, AttributeError):
            return []

    def filesystem_of(self, path: str) -> str | None:
        """The mount point of the filesystem a path is on ("/" for the root filesystem)."""
        code, out = self.run(["findmnt", "-n", "-o", "TARGET", "--target", path])
        return out.strip().splitlines()[0] if code == 0 and out.strip() else None

    @staticmethod
    def mount_source(inspected: dict[str, Any], destination: str) -> str | None:
        """The host folder a container sees at ``destination``."""
        for mount in inspected.get("Mounts") or []:
            if mount.get("Destination") == destination and mount.get("Source"):
                return str(mount["Source"])
        return None

    def mount_info(self, path: str) -> dict[str, str] | None:
        """The filesystem ``path`` is on: its source (a device, or a pool's branches),
        type and mount point."""
        code, out = self.run(["findmnt", "-J", "-o", "SOURCE,FSTYPE,TARGET", "--target", path])
        if code != 0:
            return None
        try:
            found = (json.loads(out) or {}).get("filesystems") or []
        except (ValueError, AttributeError):
            return None
        if not found or not isinstance(found[0], dict):
            return None
        return {k: str(found[0].get(k) or "") for k in ("source", "fstype", "target")}

    def free_bytes(self, path: str) -> int | None:
        code, out = self.run(["df", "-B1", "--output=avail", path])
        lines = out.split() if code == 0 else []
        return int(lines[-1]) if lines and lines[-1].isdigit() else None

    def underneath(self, command: str, paths: list[str]) -> dict[str, str | None]:
        """Run ``lsattr -d`` or ``chattr +i`` on the root-filesystem folders under ``paths``.

        Returns each path's attribute flags for ``lsattr`` ("" for ``chattr``), or None
        where the command failed.
        """
        if command not in UNDERNEATH_COMMANDS:
            raise ValueError(f"not a command for mount points: {command}")
        paths = [p for p in paths if SAFE_PATH.fullmatch(p) and ".." not in p.split("/")]
        if not paths:
            return {}
        argv = ["unshare", "-m", "--propagation", "private", "--", "sh", "-c", _UNDERNEATH]
        code, out = self.run([*argv, "sh", command, *paths])
        result: dict[str, str | None] = dict.fromkeys(paths)
        if code != 0:
            return result
        for line in out.splitlines():
            status, _, rest = line.partition(" ")
            path, _, flags = rest.partition(" ")
            if path in result:
                result[path] = flags.strip() if status == "ok" else None
        return result
