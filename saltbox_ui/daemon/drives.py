"""The Storage page's drives: what each is for, adding one, and jobs for a fast one."""

from __future__ import annotations

import os
import stat
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from ..appsetup.http import SetupError
from ..disks import Disk, DiskError, find_pool, next_target, survey
from ..diskswap import replaceable
from ..doctor.probe import _default_run
from ..runner import Job
from ..state.host import disk_usage

TRANSCODES_KEY = "plex_role_paths_transcodes_location"
PLEX_TAGS = ["plex"]
SAB_CONFIG = {"mode": "get_config", "section": "misc", "output": "json"}


def _read(svc: Any) -> tuple[list[Disk], str]:
    try:
        fstab = svc.fstab.read_text(encoding="utf-8")
    except OSError as error:
        raise DiskError(f"cannot read {svc.fstab}: {error}") from error
    return survey(svc.disk_run or _default_run, fstab), fstab


def _fast_mounts(disks: list[Disk]) -> list[tuple[Disk, str]]:
    """SSDs mounted on their own directly under /mnt: not the pool's, not the system's."""
    return [
        (disk, mount)
        for disk in disks
        if disk.state == "used" and disk.kind != "HDD" and not disk.usb
        for mount in disk.mounts
        if mount.count("/") == 2 and mount.startswith("/mnt/") and mount != "/mnt/local"
    ]


def _sab(svc: Any) -> Any:
    """SABnzbd's API client, or None when it isn't installed or running."""
    from ..appsetup import AppSetup
    from ..appsetup.tasks import SabClient

    setup = (svc.app_setup_factory or AppSetup)(svc.layout)
    sab = setup.discover().first("sabnzbd")
    if sab is None or not sab.api_key:
        return None
    transport = getattr(setup, "transport", None)
    return SabClient(sab.host_url, sab.api_key, transport=transport, name=sab.name)


def _incomplete(client: Any) -> str:
    data = client.get("/api", params=SAB_CONFIG) or {}
    return str(((data.get("config") or {}).get("misc") or {}).get("download_dir") or "")


def _plex_installed(svc: Any) -> bool:
    return (svc.layout.appdata / "plex").is_dir()


def overview(svc: Any) -> dict[str, Any]:
    disks, fstab = _read(svc)
    pool = find_pool(fstab)
    targets: dict[str, str | None] = {}
    for use in ("pool", "fast"):
        try:
            targets[use] = next_target(use, fstab, disks)
        except DiskError:
            targets[use] = None
    fast = _fast_mounts(disks)
    incomplete = ""
    if fast:
        try:
            client = _sab(svc)
            incomplete = _incomplete(client) if client is not None else ""
        except SetupError:
            incomplete = ""  # not answering: nothing can be offered for it now
    transcodes = str(svc.inventory.get(TRANSCODES_KEY) or "")
    return {
        "disks": [disk.as_dict() for disk in disks],
        "pool": pool.target if pool is not None else None,
        "replaceable": _replaceable(disks, fstab),
        "targets": targets,
        "fast": [
            {
                "mount": mount,
                "model": disk.model,
                "transcodes": transcodes.startswith(f"{mount}/") if _plex_installed(svc) else None,
                "incomplete": incomplete.startswith(f"{mount}/") if incomplete else None,
            }
            for disk, mount in fast
        ],
    }


def add(svc: Any, *, path: str, fingerprint: str, use: str, target: str, erase: str) -> Job:
    """Start preparing a drive. The job checks everything again before it writes anything;
    checking here as well answers at once when the drive has changed."""
    disks, _ = _read(svc)
    disk = next((d for d in disks if d.path == path), None)
    if disk is None:
        raise DiskError(f"{path} is no longer there")
    if not disk.free_to_use:
        raise DiskError(f"{path} can't be used: {disk.note}")
    if disk.fingerprint != fingerprint:
        raise DiskError(f"{path} is not the same as when it was chosen. Choose it again")
    if disk.state == "data" and erase.strip().upper() != disk.code:
        raise DiskError(f"to erase {path}, type {disk.code}")
    # -I: Python must not pick up code from the folder the job runs in.
    command = svc.disk_command or [sys.executable, "-I", "-m", "saltbox_ui.disks"]
    command = [*command, f"--disk={path}", f"--fingerprint={fingerprint}", f"--use={use}"]
    return svc.jobs.start_command([*command, f"--target={target}", f"--erase={erase}"], "disk")


def give_job(svc: Any, mount: str, job: str) -> Job | None:
    disks, _ = _read(svc)
    if mount not in [m for _, m in _fast_mounts(disks)]:
        raise DiskError(f"{mount} is not a fast drive of its own")
    if job == "transcodes":
        if not _plex_installed(svc):
            raise DiskError("Plex isn't installed")
        before = svc.inventory.get(TRANSCODES_KEY)
        svc.inventory.update({TRANSCODES_KEY: f"{mount}/transcodes/plex"})
        try:
            return svc.jobs.start("install", tags=PLEX_TAGS)
        except Exception:  # not started: the setting must not wait for the next Plex install
            if before is None:
                svc.inventory.unset(TRANSCODES_KEY)
            else:
                svc.inventory.update({TRANSCODES_KEY: before})
            raise
    client = _sab(svc)
    if client is None:
        raise DiskError("SABnzbd isn't installed, or isn't running")
    old = _incomplete(client)
    new = f"{mount}/incomplete/{client.name}"
    if old == new:
        return None
    if not old.startswith("/mnt/"):
        raise DiskError("SABnzbd keeps its unfinished downloads outside /mnt, so it is left alone")
    _make_like(Path(new), Path(old))
    params = {"mode": "set_config", "section": "misc", "keyword": "download_dir", "value": new}
    client.get("/api", params={**params, "output": "json"})
    # SABnzbd answers the same whether it took the folder or not: read it back.
    if _incomplete(client) != new:
        raise DiskError(
            "SABnzbd changes this folder only while nothing is downloading. Wait until its "
            "queue is empty, then try again"
        )
    return None


def _make_like(new: Path, old: Path) -> None:
    """Create ``new`` with the owner and rights ``old`` has, so SABnzbd can write to it."""
    try:
        like = os.stat(old)
        for folder in (new.parent, new):
            folder.mkdir(exist_ok=True)
            os.chown(folder, like.st_uid, like.st_gid)
            os.chmod(folder, stat.S_IMODE(like.st_mode))
    except OSError as error:
        raise DiskError(f"could not make {new}: {error}") from error


# -- replacing a drive ---------------------------------------------------------------------------
COPY_UNIT = "saltbox-ui-drive-copy"
RESUMES = 20


def _replaceable(disks: list[Disk], fstab: str) -> list[dict[str, Any]]:
    found = [(disk, mount) for disk in disks if (mount := replaceable(disk, fstab))]
    usage = {
        path: entry
        for entry in disk_usage(tuple(mount for _, mount in found), mount_root=None)
        for path in entry.get("paths") or [entry["path"]]
    }
    return [
        {"mount": mount, "path": disk.path, "used": int(usage.get(mount, {}).get("used") or 0)}
        for disk, mount in found
    ]


def _swap_args(svc: Any) -> list[str]:
    # -I: Python must not pick up code from the folder it runs in.
    return svc.swap_command or [sys.executable, "-I", "-m", "saltbox_ui.diskswap"]


def _spawn(svc: Any) -> None:
    """Copy in a unit of its own: it can take hours, and must outlive a restart of the daemon."""
    command = [*_swap_args(svc), "copy", f"--state-dir={svc.layout.state_dir}"]
    if svc.swap_spawn is not None:
        svc.swap_spawn(command)
        return
    unit = ["systemd-run", "--quiet", "--collect", f"--unit={COPY_UNIT}"]
    done = subprocess.run(
        [*unit, *command], capture_output=True, text=True, check=False, timeout=30
    )
    if done.returncode != 0:
        raise DiskError(f"the copy could not be started: {done.stderr.strip()[-300:]}")


def swap_view(svc: Any) -> dict[str, Any] | None:
    view = svc.swap.view()
    if view is None:
        return None
    hidden = {"erase", "fingerprint", "uuid"}
    for side in ("old", "new"):
        view[side] = {k: v for k, v in view[side].items() if k not in hidden}
    keep = ("phase", "mount", "old", "new", "total", "copied", "speed", "started", "active")
    keep += ("error", "missing", "missing_count", "unreadable", "not_started", "finished")
    return {k: view[k] for k in keep if k in view}


def swap_begin(svc: Any, *, mount: str, path: str, fingerprint: str, erase: str) -> None:
    svc.swap.begin(mount, path, fingerprint, erase)
    try:
        _spawn(svc)
    except Exception:
        svc.swap.cancel()  # nothing was written to either drive
        raise


def swap_step(svc: Any, step: str, accept_missing: bool = False) -> Job | None:
    if step == "again":
        svc.swap.again()
        _spawn(svc)
    elif step == "cancel":
        svc.swap.cancel()
    elif step == "clear":
        svc.swap.clear()
    else:
        state = svc.swap.state()
        if state is None or state["phase"] != "copied":
            raise DiskError("the copy isn't finished yet")
        command = [*_swap_args(svc), "finish", f"--state-dir={svc.layout.state_dir}"]
        if accept_missing:
            command.append("--accept-missing")
        return svc.jobs.start_command(command, "diskswap")
    return None


def tick(svc: Any) -> None:
    """Each minute: put an interrupted change-over right, carry on a copy the server's restart
    cut off, and say once when a copy is ready or has stopped."""
    state = svc.swap.state()
    if state is None:
        return
    if state["phase"] == "finishing":
        if not svc.jobs.busy:
            svc.swap.repair()
        return
    if state["phase"] == "copying" and not state.get("error"):
        fresh = time.time() - float(state.get("spawned") or 0) < 60
        if not fresh and not svc.swap.running() and int(state.get("resumes") or 0) < RESUMES:
            svc.swap.again(resumed=True)
            _spawn(svc)
        return
    news = "ready" if state["phase"] == "copied" and not state.get("error") else state.get("error")
    if state["phase"] == "done" or not news or svc.swap.announced(str(news)):
        return
    model = state["new"]["model"]
    if news == "ready":
        title = "The new drive is ready to change over"
        text = f"Everything on {state['mount']} is copied to {model}. Finish it on Storage."
    else:
        title, text = "Replacing a drive has stopped", f"{news}. See Storage."
    svc.automation.alert("disk", title, text)
