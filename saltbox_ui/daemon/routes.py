"""HTTP and WebSocket routes.

Everything is a thin call into the engine. Writes go through the same
``ConfigService`` and ``Inventory`` the TUI and ``sbx`` use, so a file edited
in the browser keeps its comments and passes the same validation.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import subprocess
import time
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Request, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, Field

from .. import __version__, gitsafe, safefs
from ..catalog.catalog import is_listed_app
from ..config.service import CONFIG_FILES
from ..runner import JobRunning
from ..secrets import (
    HIDDEN,
    Redactor,
    UnknownPlaceholder,
    mask_text,
    mask_tree,
    secret_values,
    tree_secrets,
    unmask_text,
)
from ..state import (
    cached_tags,
    disk_usage,
    list_containers,
    mounts,
    read_all_facts,
    read_motd_services,
    read_port_assignments,
    read_role_facts,
    reboot_required,
    redact_value,
    systemd_units,
)
from ..state.containers import CONTAINER_ACTIONS, container_action, container_logs
from ..state.host import reboot as reboot_host
from ..state.host import reboot_packages
from ..state.system import (
    backup_summary,
    container_stats,
    host_stats,
    tailscale_serve,
    tailscale_serve_status,
    tailscale_status,
    uptime_seconds,
)
from ..yamlio import (
    coerce_scalar,
    find_duplicate_keys,
    load_plain_text,
    load_text,
    write_atomic,
)

DEPENDS_ON_LABEL = "com.github.saltbox.depends_on"
router = APIRouter()
log = logging.getLogger("saltbox_ui.daemon")

STREAM_POLL_SECONDS = 0.25


def services(request: Request):
    return request.app.state.services


# -- meta and overview ---------------------------------------------------------
# Every open page asks for ``/meta`` every ten seconds; this is three runs of git.
CHECKOUT_TTL_SECONDS = 60.0


@router.get("/meta")
def meta(request: Request) -> dict[str, Any]:
    svc = services(request)
    return {
        "version": __version__,
        "layout": svc.layout.as_dict(),
        "saltbox": svc.shared("the Saltbox checkout", CHECKOUT_TTL_SECONDS).get(
            lambda: _git_describe(svc.layout.repo)
        ),
        "web": bool(svc.web_dir and (svc.web_dir / "index.html").exists()),
        # A page compares these with what it first saw: the daemon restarted, or the web
        # app it is running is no longer the one being served.
        "started_at": _started_at(),
        "build": _web_build(svc),
        "domain": _domain(svc),
        "user": _account(svc, "user.name"),
    }


def _started_at() -> float:
    from .app import STARTED_AT

    return STARTED_AT


def _web_build(svc) -> str | None:
    """Identifies the built web app: its index.html names the hashed script and style."""
    import hashlib

    try:
        index = (svc.web_dir / "index.html").read_bytes()
    except (OSError, TypeError, AttributeError):
        return None
    return hashlib.sha256(index).hexdigest()[:12]


def _account(svc, dotted: str) -> str | None:
    try:
        value = svc.config.get("accounts", dotted)
    except Exception:  # missing or unreadable accounts.yml
        return None
    return str(value) if value else None


def _domain(svc) -> str | None:
    """The box's domain from accounts.yml, for page titles; None until it is set."""
    try:
        value = svc.config.get("accounts", "user.domain")
    except Exception:  # missing or unreadable accounts.yml
        return None
    return str(value) if value and str(value) != "testsaltbox.ml" else None


@router.get("/overview")
def overview(request: Request) -> dict[str, Any]:
    svc = services(request)
    svc.updates.ensure_fresh()
    layout = svc.layout
    containers = _containers_or_none()
    issues = _config_issues(svc)
    return {
        "host": {
            "disks": disk_usage(),
            "reboot_required": reboot_required(svc.reboot_flag),
            "reboot_packages": reboot_packages(svc.reboot_flag),
            # How long ago the server started: the web app watches the apps come back after it.
            "uptime": (svc.uptime or uptime_seconds)(),
            "mounts": mounts(),
            "units": systemd_units(),
        },
        "install": {
            "installed": layout.facts_dir.exists() or (layout.appdata / "traefik").is_dir(),
            "configs_present": layout.config_file("accounts").exists(),
            "roles_with_facts": sorted(
                p.stem for p in layout.facts_dir.glob("*.ini") if layout.facts_dir.exists()
            ),
        },
        "containers": _container_summary(containers),
        "updates": _updates_summary(svc, containers),
        "services": read_motd_services(layout),
        "jobs": {
            **_jobs_status(svc),
            "recent": [_job_view(svc, j) for j in svc.runner.jobs(limit=5)],
        },
        "config_issues": {
            name: [i.as_dict() for i in found] for name, found in issues.items() if found
        },
        # From the Doctor's last check only: reading the overview never runs the checks.
        "doctor": {"open": svc.doctor.open_count()},
    }


CONFIG_ISSUES_TTL_SECONDS = 60.0


def _config_issues(svc) -> dict[str, list[Any]]:
    """What is wrong in the config files, checked again when one of them changes.

    Checking parses every file and runs ``rclone``, which was most of the time Home took to
    answer, every 15 seconds, for files that rarely change. The time limit is for what the
    checks look at besides the files (the remotes, a folder that has to exist).
    """
    stamps = []
    for path in [*(svc.config.path(name) for name in CONFIG_FILES), svc.layout.inventory]:
        try:
            info = path.stat()
            stamps.append((info.st_mtime_ns, info.st_size, info.st_ino))
        except OSError:
            stamps.append(None)
    kept = svc.shared("the config files", CONFIG_ISSUES_TTL_SECONDS)
    return kept.get(svc.config.validate_all, key=tuple(stamps))


# -- apps ------------------------------------------------------------------
@router.get("/apps")
def apps(request: Request, all: bool = False) -> list[dict[str, Any]]:
    svc = services(request)
    containers = _containers_or_none()
    by_name = {c["name"]: c for c in containers or []}
    owners = _owners(svc, containers)
    updates = svc.updates.status_by_container()
    svc.updates.ensure_fresh()
    result = []
    for app in svc.catalog.apps(include_hidden=True):
        instances = svc.inventory.instances(app.role, app.default_instances or [app.role])
        names = _containers_of(app, instances, owners)
        # Besides the apps people pick, the list carries what runs anyway: Traefik,
        # Authelia, a database installed by hand. Those are marked ``core``.
        listed = _is_listed(app)
        if not all and not listed and not names:
            continue
        data = app.as_dict()
        data["instances"] = instances
        data["core"] = not listed
        # Most apps keep their config in <appdata>/<instance>; some (Autoheal, Watchtower)
        # keep none, so a container under the instance's name counts too.
        data["installed"] = any(
            (svc.layout.appdata / name).is_dir() or name in by_name for name in instances
        )
        data["containers"] = [_container_view(by_name[name], updates.get(name)) for name in names]
        data["urls"] = [url for c in data["containers"] for url in c["urls"]]
        data["update_available"] = any(c["update"] == "update" for c in data["containers"])
        result.append(data)
    return sorted(result, key=lambda item: str(item["title"]).lower())


@router.get("/apps/{repo}/{role}")
def app_detail(request: Request, repo: str, role: str, reveal: bool = False) -> dict[str, Any]:
    svc = services(request)
    app = svc.catalog.app(role, repo)
    if app is None:
        raise HTTPException(404, f"unknown app {repo}/{role}")
    defaults = svc.catalog.defaults(role, repo)
    instances = svc.inventory.instances(role, app.default_instances or [role])
    found = _containers_or_none()
    containers = {c["name"]: c for c in found or []}
    updates = svc.updates.status_by_container()
    views = [
        _container_view(containers[name], updates.get(name))
        for name in _containers_of(app, instances, _owners(svc, found))
    ]
    overrides = svc.inventory.overrides_for(role, instances)
    return {
        "app": app.as_dict(),
        "containers": views,
        "urls": [url for view in views for url in view["urls"]],
        "update_available": any(view["update"] == "update" for view in views),
        "installed": bool(views) or any((svc.layout.appdata / n).is_dir() for n in instances),
        "core": not _is_listed(app),
        "instances": instances,
        "fields": [f.as_dict() for f in defaults.visible()] if defaults else [],
        "overrides": (overrides if reveal else mask_tree(overrides)),
        "facts": _facts_for(svc, role),
    }


class OverrideUpdate(BaseModel):
    values: dict[str, Any] = Field(default_factory=dict)
    unset: list[str] = Field(default_factory=list)


@router.put("/apps/{repo}/{role}/overrides")
def update_overrides(request: Request, repo: str, role: str, body: OverrideUpdate) -> dict:
    svc = services(request)
    if svc.catalog.app(role, repo) is None:
        raise HTTPException(404, f"unknown app {repo}/{role}")
    values = {key: _coerce(value) for key, value in body.values.items()}
    if values:
        svc.inventory.update(values)
    removed = [key for key in body.unset if svc.inventory.unset(key)]
    svc.__dict__.pop("_redactor", None)
    instances = svc.inventory.instances(role, [role])
    return {"overrides": svc.inventory.overrides_for(role, instances), "removed": removed}


@router.get("/catalog/categories")
def categories(request: Request) -> dict[str, list[str]]:
    return services(request).catalog.categories()


@router.get("/catalog/tags")
def tags(request: Request) -> dict[str, Any]:
    return cached_tags(services(request).layout)


# -- config ----------------------------------------------------------------
@router.get("/config")
def config_files(request: Request) -> list[dict[str, Any]]:
    svc = services(request)
    return [
        {
            "name": name,
            "filename": spec.filename,
            "exists": svc.config.exists(name),
            "source": svc.config.source(name),
            "optional": spec.optional,
            "schema": spec.schema is not None,
        }
        for name, spec in CONFIG_FILES.items()
    ]


@router.get("/config/{name}")
def config_file(request: Request, name: str, reveal: bool = False) -> dict[str, Any]:
    svc = services(request)
    if name not in CONFIG_FILES:
        raise HTTPException(404, f"unknown config file {name}")
    path = svc.config.path(name)
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    if not text:
        default = svc.config.default_path(name)
        text = default.read_text(encoding="utf-8") if default and default.exists() else ""
    data = svc.config.load_plain(name) if (path.exists() or text) else {}
    return {
        "name": name,
        "path": str(path),
        "source": svc.config.source(name),
        "text": text if reveal else mask_text(text),
        "data": data if reveal else mask_tree(data),
        "hidden": len(secret_values(text)),
        "issues": [i.as_dict() for i in svc.config.validate(name)],
    }


class ConfigText(BaseModel):
    text: str


@router.put("/config/{name}")
def write_config_file(request: Request, name: str, body: ConfigText) -> dict[str, Any]:
    svc = services(request)
    if name not in CONFIG_FILES:
        raise HTTPException(404, f"unknown config file {name}")
    path = svc.config.path(name)
    default = svc.config.default_path(name)
    text = _unmask(body.text, path if path.exists() or default is None else default)
    _check_yaml(text)
    write_atomic(path, text if text.endswith("\n") else text + "\n")
    svc.__dict__.pop("_redactor", None)
    return {"name": name, "issues": [i.as_dict() for i in svc.config.validate(name)]}


class ConfigValue(BaseModel):
    path: str
    value: Any


@router.patch("/config/{name}")
def set_config_value(request: Request, name: str, body: ConfigValue) -> dict[str, Any]:
    svc = services(request)
    if name not in CONFIG_FILES:
        raise HTTPException(404, f"unknown config file {name}")
    svc.config.set(name, body.path, _coerce(body.value))
    svc.__dict__.pop("_redactor", None)
    return {"name": name, "issues": [i.as_dict() for i in svc.config.validate(name)]}


@router.post("/config/validate")
def validate_config(request: Request, api: bool = False) -> dict[str, list[dict[str, str]]]:
    svc = services(request)
    results = svc.config.validate_all(api_checks=api)
    return {name: [i.as_dict() for i in found] for name, found in results.items()}


@router.get("/inventory")
def inventory(request: Request, reveal: bool = False) -> dict[str, Any]:
    svc = services(request)
    path = svc.layout.inventory
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    data = svc.inventory.as_dict()
    return {
        "path": str(path),
        "text": text if reveal else mask_text(text),
        "data": data if reveal else mask_tree(data),
        "hidden": len(secret_values(text)),
        "issues": [i.as_dict() for i in svc.config.validate_inventory()],
    }


@router.put("/inventory")
def write_inventory(request: Request, body: ConfigText) -> dict[str, Any]:
    svc = services(request)
    text = _unmask(body.text, svc.layout.inventory)
    _check_yaml(text)
    write_atomic(svc.layout.inventory, text if text.endswith("\n") else text + "\n")
    svc.__dict__.pop("_redactor", None)
    return {"issues": [i.as_dict() for i in svc.config.validate_inventory()]}


# -- state -----------------------------------------------------------------
@router.get("/state/facts")
def facts(request: Request, secrets: bool = False) -> dict[str, Any]:
    return read_all_facts(services(request).layout, redact=not secrets)


@router.get("/state/ports")
def ports(request: Request) -> dict[str, Any]:
    return read_port_assignments(services(request).layout)


@router.get("/state/containers")
def containers(request: Request) -> list[dict[str, Any]]:
    try:
        # Without the labels: any image or compose file can put anything in them, a password
        # for its own web page included, and no page needs them.
        return [{k: v for k, v in c.items() if k != "labels"} for c in list_containers()]
    except Exception as error:
        raise HTTPException(503, f"docker unavailable: {error}") from error


@router.get("/state/motd")
def motd(request: Request, secrets: bool = False) -> list[dict[str, Any]]:
    return read_motd_services(services(request).layout, redact=not secrets)


@router.get("/state/host")
def host(request: Request) -> dict[str, Any]:
    svc = services(request)
    return {
        "disks": disk_usage(),
        "mounts": mounts(),
        "units": systemd_units(),
        "reboot_required": reboot_required(svc.reboot_flag),
        "reboot_packages": reboot_packages(svc.reboot_flag),
    }


# -- drives --------------------------------------------------------------------
class DiskAdd(BaseModel):
    path: str = Field(pattern=r"^/dev/[A-Za-z0-9._-]+$", max_length=64)
    fingerprint: str = Field(pattern=r"^[0-9a-f]{32}$")
    use: Literal["pool", "fast"]
    target: str = Field(pattern=r"^/mnt/[A-Za-z0-9._/-]+$", max_length=64)
    # What the person typed to agree to erasing it; empty for a drive with nothing on it.
    erase: str = Field(default="", pattern=r"^[A-Za-z0-9_-]*$", max_length=32)


class FastDriveJob(BaseModel):
    mount: str = Field(pattern=r"^/mnt/[A-Za-z0-9._-]+$", max_length=64)
    job: Literal["transcodes", "incomplete"]


@router.get("/disks")
def disks_overview(request: Request) -> dict[str, Any]:
    """Every drive and what it is for, where a new one would go, and the fast drives."""
    from ..disks import DiskError
    from . import drives

    try:
        return drives.overview(services(request))
    except DiskError as error:
        raise HTTPException(503, str(error)) from error


@router.post("/disks/add", status_code=202)
def disks_add(request: Request, body: DiskAdd) -> dict[str, Any]:
    """Erase a drive that is not in use, mount it, and add it to the pool, as a job."""
    from ..disks import DiskError
    from . import drives

    svc = services(request)
    try:
        return _job_view(svc, drives.add(svc, **body.model_dump()))
    except DiskError as error:
        raise HTTPException(409, str(error)) from error
    except JobRunning as error:
        raise HTTPException(409, str(error)) from error


class SwapBegin(BaseModel):
    mount: str = Field(pattern=r"^/mnt/[A-Za-z0-9._/-]+$", max_length=64)
    path: str = Field(pattern=r"^/dev/[A-Za-z0-9._-]+$", max_length=64)
    fingerprint: str = Field(pattern=r"^[0-9a-f]{32}$")
    erase: str = Field(default="", pattern=r"^[A-Za-z0-9_-]*$", max_length=32)


class SwapStep(BaseModel):
    step: Literal["again", "finish", "cancel", "clear"]
    # Change over although the files listed could not be copied.
    accept_missing: bool = False


@router.get("/disks/swap")
def swap_status(request: Request) -> dict[str, Any]:
    """The drive being replaced and how far it is, or null."""
    from . import drives

    return {"swap": drives.swap_view(services(request))}


@router.post("/disks/swap", status_code=202)
def swap_begin(request: Request, body: SwapBegin) -> dict[str, Any]:
    """Start copying a drive to a new one, which is erased."""
    from ..disks import DiskError
    from . import drives

    svc = services(request)
    try:
        drives.swap_begin(svc, **body.model_dump())
    except DiskError as error:
        raise HTTPException(409, str(error)) from error
    return {"swap": drives.swap_view(svc)}


@router.post("/disks/swap/step", status_code=202)
def swap_step(request: Request, body: SwapStep) -> dict[str, Any]:
    """Carry the copy on, change the drives over (a job), give up, or put the record away."""
    from ..disks import DiskError
    from . import drives

    svc = services(request)
    try:
        job = drives.swap_step(svc, body.step, body.accept_missing)
    except (DiskError, JobRunning) as error:
        raise HTTPException(409, str(error)) from error
    return {
        "job": _job_view(svc, job) if job is not None else None,
        "swap": drives.swap_view(svc),
    }


@router.post("/disks/fast", status_code=202)
def disks_fast(request: Request, body: FastDriveJob) -> dict[str, Any]:
    """Give a fast drive a job: Plex's transcodes (a job rebuilds Plex), or SABnzbd's
    unfinished downloads."""
    from ..appsetup.http import SetupError
    from ..disks import DiskError
    from . import drives

    svc = services(request)
    try:
        job = drives.give_job(svc, body.mount, body.job)
    except (DiskError, SetupError) as error:
        raise HTTPException(409, _redactor(svc)(str(error))) from error
    except JobRunning as error:
        raise HTTPException(409, str(error)) from error
    return {"job": _job_view(svc, job) if job is not None else None}


@router.post("/host/reboot", status_code=202)
def host_reboot(request: Request) -> dict[str, Any]:
    """Restart the server. Refused while a job runs: a reboot would cut it off half way."""
    svc = services(request)
    if svc.jobs.busy or svc.runner.is_locked() is not None:
        raise HTTPException(409, "a job is running; wait for it to finish or cancel it first")
    (svc.reboot or reboot_host)()
    return {"rebooting": True}


# -- updates -------------------------------------------------------------------
@router.get("/updates")
def updates_status(request: Request) -> dict[str, Any]:
    svc = services(request)
    svc.updates.ensure_fresh()
    return svc.updates.cached()


@router.post("/updates/check", status_code=202)
def updates_check(request: Request) -> dict[str, Any]:
    svc = services(request)
    started = svc.updates.refresh()
    return {"started": started, **svc.updates.cached()}


@router.post("/apps/{repo}/{role}/update", status_code=202)
def update_app(request: Request, repo: str, role: str) -> dict[str, Any]:
    svc = services(request)
    app = svc.catalog.app(role, repo)
    if app is None:
        raise HTTPException(404, f"unknown app {repo}/{role}")
    return _start_update(svc, [app])


class UninstallRequest(BaseModel):
    delete_data: bool = False


def _uninstall_plan(svc, app, request: Request | None = None) -> dict[str, Any]:
    """What uninstalling ``app`` would remove, and what stands in the way."""
    from .. import references, uninstall

    containers = _containers_or_none() or []
    instances = svc.inventory.instances(app.role, app.default_instances or [app.role])
    names = _containers_of(app, instances, _owners(svc, containers))
    blockers = []
    if not _is_listed(app):
        blockers.append(f"{app.title} is part of Saltbox itself or something other apps rely on")
    if svc.jobs.busy or svc.runner.is_locked() is not None:
        blockers.append("a job is running")
    blockers += uninstall.dependents(set(names), containers)
    folders = [
        str(path)
        for name in instances
        if (path := uninstall.data_folder(svc.layout.appdata, name)) is not None
    ]
    # Other apps' settings that name it (read now: its API key is in its own folder).
    found, mentions = None, []
    if request is not None and (names or folders):
        try:
            setup = _app_setup(request)
            found = setup.discover()
            transport = getattr(setup, "transport", None)
            mentions = references.plan(svc.layout, found, app.role, instances, transport)
        except Exception as error:  # a broken neighbour must not stop an uninstall
            log.warning("could not tell which apps name %s: %s", app.role, error)
    return {
        "containers": names,
        "folders": folders,
        "instances": instances,
        "blockers": blockers,
        "references": [mention.view() for mention in mentions],
        "_found": found,
        "_references": mentions,
    }


def _public(plan: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in plan.items() if not key.startswith("_")}


@router.get("/apps/{repo}/{role}/release-notes")
def release_notes(request: Request, repo: str, role: str) -> dict[str, Any]:
    """The upstream release notes for the update the app has waiting, when GitHub has them."""
    svc = services(request)
    app = svc.catalog.app(role, repo)
    if app is None:
        raise HTTPException(404, f"unknown app {repo}/{role}")
    instances = svc.inventory.instances(role, app.default_instances or [role])
    found = _containers_or_none()
    updates = svc.updates.status_by_container()
    waiting = [
        update
        for name in _containers_of(app, instances, _owners(svc, found))
        if (update := updates.get(name)) and update.get("status") == "update"
    ]
    target = next((u for u in waiting if u.get("remote_version")), None)
    if target is None:
        return {"project": "", "releases_url": "", "releases": [], "more": False, "error": ""}
    return svc.release_notes.for_update(
        app.role, str(target.get("local_version", "")), str(target["remote_version"])
    )


@router.get("/apps/{repo}/{role}/uninstall")
def uninstall_preview(request: Request, repo: str, role: str) -> dict[str, Any]:
    svc = services(request)
    app = svc.catalog.app(role, repo)
    if app is None:
        raise HTTPException(404, f"unknown app {repo}/{role}")
    return _public(_uninstall_plan(svc, app, request))


@router.post("/apps/{repo}/{role}/uninstall")
def uninstall_app(request: Request, repo: str, role: str, body: UninstallRequest) -> dict[str, Any]:
    """Remove the app's containers; delete its settings folders only when asked to."""
    from .. import uninstall

    svc = services(request)
    app = svc.catalog.app(role, repo)
    if app is None:
        raise HTTPException(404, f"unknown app {repo}/{role}")
    plan = _uninstall_plan(svc, app, request)
    if plan["blockers"]:
        raise HTTPException(409, "; ".join(plan["blockers"]))
    if not plan["containers"] and not plan["folders"]:
        raise HTTPException(409, f"{app.title} is not installed")
    removed, deleted = [], []
    try:
        for name in plan["containers"]:
            uninstall.remove_container(name)
            removed.append(name)
        if body.delete_data:
            for name in plan["instances"]:
                if uninstall.data_folder(svc.layout.appdata, name) is not None:
                    deleted.append(str(uninstall.delete_folder(svc.layout.appdata, name)))
    except uninstall.UninstallError as error:
        done = f" (already removed: {', '.join(removed + deleted)})" if removed or deleted else ""
        raise HTTPException(502, f"{error}{done}") from error
    svc.forget("the media apps", "qBittorrent")
    svc.updates.refresh()
    kept = [folder for folder in plan["folders"] if folder not in deleted]
    cleaned, not_cleaned = [], []
    if plan["_references"]:
        from .. import references

        setup = _app_setup(request)
        cleaned, not_cleaned = references.apply(
            svc.layout,
            plan["_found"],
            app.role,
            plan["_references"],
            getattr(setup, "transport", None),
            restart=lambda name: container_action(name, "restart"),
        )
    return {
        "removed": removed,
        "deleted": deleted,
        "kept": kept,
        "cleaned": cleaned,
        "not_cleaned": not_cleaned,
    }


@router.post("/updates/apply", status_code=202)
def update_all(request: Request) -> dict[str, Any]:
    svc = services(request)
    apps = [group["app"] for group in pending_updates(svc, _containers_or_none())[0]]
    if not apps:
        raise HTTPException(409, "nothing to update")
    return _start_update(svc, apps)


@router.post("/saltbox/update", status_code=202)
def update_saltbox(request: Request) -> dict[str, Any]:
    """Run ``sb update``: reset the checkouts to their branches and refresh settings."""
    svc = services(request)
    try:
        job = svc.jobs.start("update")
    except JobRunning as error:
        raise HTTPException(409, str(error)) from error
    return _job_view(svc, job)


def _start_update(svc, apps: list) -> dict[str, Any]:
    """Re-run each app's tag, which pulls its image and recreates its container.

    Containers routed through another container (qBittorrent inside Gluetun)
    cannot start against a recreated one, so their apps are re-run as well.
    """
    tags: list[str] = []
    names: set[str] = set()
    for app in apps:
        tag = app.sb_tag or app.install_tag or app.role
        if tag not in tags:
            tags.append(tag)
        names.update(svc.inventory.instances(app.role, app.default_instances or [app.role]))
    for container in _containers_or_none() or []:
        mode = str(container.get("network_mode", ""))
        if mode.startswith("container:") and mode.split(":", 1)[1] in names:
            dependent = _app_for_container(svc, container["name"])
            tag = dependent and (dependent.sb_tag or dependent.install_tag or dependent.role)
            if tag and tag not in tags:
                tags.append(tag)
    try:
        job = svc.jobs.start("install", tags=tags)
    except JobRunning as error:
        raise HTTPException(409, str(error)) from error
    return _job_view(svc, job)


def _app_for_container(svc, name: str):
    for app in svc.catalog.apps(include_hidden=True):
        if name in svc.inventory.instances(app.role, app.default_instances or [app.role]):
            return app
    return None


def _is_listed(app) -> bool:
    """An app someone picks, as opposed to core (Traefik) and tools, databases, Authelia."""
    return app.section == "apps" and is_listed_app(app)


def _owners(svc, containers: list[dict[str, Any]] | None) -> dict[str, Any]:
    """The app each container belongs to, by container name.

    A container belongs to the role it is an instance of (``sonarr``,
    ``traefik``). One that is nobody's instance belongs to the app whose
    container names it in Saltbox's ``depends_on`` label: ``authelia-redis`` is
    created by the Authelia role, and re-running that role is what updates it.
    """
    by_name = {c["name"]: c for c in containers or []}
    owners: dict[str, Any] = {}
    for app in svc.catalog.apps(include_hidden=True):
        for name in svc.inventory.instances(app.role, app.default_instances or [app.role]):
            if name in by_name:
                owners.setdefault(name, app)
    for name, app in list(owners.items()):
        labels = by_name[name].get("labels") or {}
        for needed in str(labels.get(DEPENDS_ON_LABEL, "")).split(","):
            if needed.strip() in by_name:
                owners.setdefault(needed.strip(), app)
    return owners


def _containers_of(app, instances: list[str], owners: dict[str, Any]) -> list[str]:
    """Names of the running containers of ``app``: its instances, then what they brought."""
    own = [name for name in instances if name in owners]
    extra = sorted(
        name
        for name, owner in owners.items()
        if name not in instances and (owner.repo, owner.role) == (app.repo, app.role)
    )
    return own + extra


def pending_updates(
    svc, containers: list[dict[str, Any]] | None
) -> tuple[list[dict[str, Any]], list[str]]:
    """Containers with a newer image, grouped by the app that updates them.

    Returns the groups (``app`` and its ``containers``, by app title) and the
    containers no Saltbox role is known for. Home, the apps list, "Update all"
    and nightly maintenance all count from here, so they agree.
    """
    cached = svc.updates.cached()
    pending = sorted(
        {
            name
            for status in cached.get("images", {}).values()
            if status.get("status") == "update"
            for name in status.get("containers", [])
        }
    )
    owners = _owners(svc, containers)
    groups: dict[tuple[str, str], dict[str, Any]] = {}
    unknown = []
    for name in pending:
        # Without a container list (docker not answering) the name alone still says whose it is.
        owner = owners.get(name) or _app_for_container(svc, name)
        if owner is None:
            unknown.append(name)
            continue
        group = groups.setdefault((owner.repo, owner.role), {"app": owner, "containers": []})
        group["containers"].append(name)
    return sorted(groups.values(), key=lambda g: g["app"].title.lower()), unknown


def _updates_summary(svc, containers: list[dict[str, Any]] | None) -> dict[str, Any]:
    cached = svc.updates.cached()
    groups, unknown = pending_updates(svc, containers)
    return {
        "checked_at": cached.get("checked_at"),
        "running": cached["running"],
        "pending": sorted([name for g in groups for name in g["containers"]] + unknown),
        # What to show and update: one entry per app, however many of its containers.
        "apps": [
            {
                "repo": g["app"].repo,
                "role": g["app"].role,
                "title": g["app"].title,
                "containers": g["containers"],
                "core": not _is_listed(g["app"]),
            }
            for g in groups
        ],
        # New images on containers Saltbox did not create, or that are gone from the catalog.
        "unknown": unknown,
        "saltbox": [
            repo["name"] for repo in cached.get("repos", []) if repo.get("status") == "update"
        ],
    }


def _container_view(container: dict[str, Any], update: dict[str, Any] | None) -> dict[str, Any]:
    return {
        "name": container["name"],
        "status": container["status"],
        "health": container["health"],
        "urls": list(container.get("urls") or []),
        "image": container.get("image_ref") or container.get("image", ""),
        "update": (update or {}).get("status", "unknown"),
        "update_detail": (update or {}).get("detail", ""),
        # What the update brings: the running image's version and the published one's.
        "version": (update or {}).get("local_version", ""),
        "update_version": (update or {}).get("remote_version", ""),
    }


# -- system -----------------------------------------------------------------------
RESOURCES_TTL_SECONDS = 5.0


@router.get("/resources")
def resources(request: Request) -> dict[str, Any]:
    """Host load and memory, and CPU and memory per container (refreshed every 5 s)."""
    svc = services(request)
    return svc.shared("the resource figures", RESOURCES_TTL_SECONDS).get(_read_resources)


def _read_resources() -> dict[str, Any]:
    data: dict[str, Any] = {"host": host_stats(), "containers": [], "error": ""}
    try:
        data["containers"] = container_stats()
    except RuntimeError as error:
        data["error"] = str(error)
    return data


@router.get("/tailscale")
def tailscale(request: Request) -> dict[str, Any]:
    svc = services(request)
    status = tailscale_status()
    if status.get("running") and svc.tailscale_socket:
        status["serve"] = tailscale_serve_status(svc.tailscale_socket)
    return status


class TailscaleServe(BaseModel):
    enabled: bool


@router.post("/tailscale/serve")
def tailscale_serve_toggle(request: Request, body: TailscaleServe) -> dict[str, Any]:
    """Open (or close) the web app on this server's tailnet address, for its owner only."""
    svc = services(request)
    if not svc.tailscale_socket:
        raise HTTPException(409, "the daemon was started without its Unix sockets")
    ok, message = tailscale_serve(svc.tailscale_socket, body.enabled)
    if not ok:
        hint = ""
        if "HTTPS" in message or "https" in message:
            hint = (
                " Turn on MagicDNS and HTTPS certificates in the Tailscale admin console"
                " (DNS page)."
            )
        raise HTTPException(502, f"tailscale serve failed: {message}{hint}")
    return tailscale(request)


@router.get("/backups")
def backups(request: Request) -> dict[str, Any]:
    svc = services(request)
    try:
        config = (
            svc.config.load_plain("backup_config") if svc.config.exists("backup_config") else {}
        )
        user = str(svc.config.get("accounts", "user.name") or "")
    except Exception:  # an unreadable file shows as "not configured"
        config, user = {}, ""
    summary = backup_summary(config, user)
    runs = [j for j in svc.runner.jobs(limit=200) if "backup" in j.tags or "backup2" in j.tags]
    summary["last_job"] = _job_view(svc, runs[0]) if runs else None
    return summary


@router.post("/backups/run", status_code=202)
def run_backup(request: Request) -> dict[str, Any]:
    """``sb install backup``: Saltbox stops the apps, archives /opt, starts them again."""
    svc = services(request)
    try:
        job = svc.jobs.start("install", tags=["backup"])
    except JobRunning as error:
        raise HTTPException(409, str(error)) from error
    return _job_view(svc, job)


# -- media ---------------------------------------------------------------------------
MEDIA_TTL_SECONDS = 15.0


@router.get("/media")
def media(request: Request) -> dict[str, Any]:
    """VPN, downloads, Plex sessions and the week ahead, each section on its own."""
    kept = services(request).shared("the media apps", MEDIA_TTL_SECONDS)
    return kept.get(lambda: _read_media(request))


def _read_media(request: Request) -> dict[str, Any]:
    from ..appsetup.vpnport import docker_cat
    from ..media import media_snapshot

    svc = services(request)
    setup = _app_setup(request)
    found = setup.discover()
    data = media_snapshot(
        found,
        _containers_or_none() or [],
        transport=getattr(setup, "transport", None),
        read_file=getattr(setup, "container_reader", None) or docker_cat,
        read_log=getattr(setup, "log_reader", None),
    )
    redact = _redactor(svc)
    for section in data.values():
        if isinstance(section, dict) and section.get("error"):
            section["error"] = redact(str(section["error"]))
    return data


# -- drive health -----------------------------------------------------------------------
DRIVES_TTL_SECONDS = 300.0


@router.get("/drives")
def drives(request: Request) -> dict[str, Any]:
    """Each drive's health as Scrutiny judges it. ``installed`` is false without Scrutiny."""
    svc = services(request)
    data = svc.shared("Scrutiny", DRIVES_TTL_SECONDS).get(lambda: _read_drives(request))
    # What has been dismissed can change between two reads of the same cached answer.
    dismissed = {k for k, v in svc.dismissals.all().items() if v.get("kind") != "fixed"}
    return {
        **data,
        "drives": [{**d, "dismissed": d.get("key") in dismissed} for d in data["drives"]],
    }


def _read_drives(request: Request) -> dict[str, Any]:
    from .. import drives as drive_health

    setup = _app_setup(request)
    scrutiny = setup.discover().first("scrutiny")
    data: dict[str, Any] = {"installed": scrutiny is not None, "error": "", "drives": []}
    if scrutiny is not None:
        try:
            data["drives"] = drive_health.health(scrutiny, getattr(setup, "transport", None))
        except Exception as error:  # Scrutiny stopped or still starting
            data["error"] = _redactor(services(request))(str(error))
    return data


class Dismissal(BaseModel):
    key: str = Field(min_length=1, max_length=300)
    label: str = Field(default="", max_length=300)
    # "dismissed": stop reporting it until it changes. "fixed": stop reporting it unless
    # it happens again after now.
    kind: Literal["dismissed", "fixed"] = "dismissed"


@router.post("/dismissals")
def dismiss(request: Request, body: Dismissal) -> dict[str, Any]:
    """Stop reporting an issue (by the key the daemon gave it): for good, or until it recurs."""
    try:
        services(request).dismissals.add(body.key, body.label, body.kind)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    return {"dismissed": True, "kind": body.kind}


@router.post("/dismissals/restore")
def restore_dismissed(request: Request, body: Dismissal) -> dict[str, Any]:
    return {"restored": services(request).dismissals.remove(body.key)}


# -- problems in the logs ---------------------------------------------------------------
PROBLEMS_TTL_SECONDS = 600.0
# An issue not seen for this long has most likely been dealt with.
QUIET_SECONDS = 6 * 3600.0


def _has_cloud_storage(svc) -> bool:
    """Whether settings.yml sets up rclone remotes. Unknown counts as yes: the cautious side."""
    try:
        settings = svc.config.load_plain("settings") or {}
    except Exception:
        return True
    rclone = settings.get("rclone")
    if not isinstance(rclone, dict):
        return True
    enabled = str(rclone.get("enabled", True)).lower() in {"true", "yes", "1"}
    return enabled and bool(rclone.get("remotes"))


def _problems_scan(svc) -> dict[str, Any]:
    from .. import logcheck

    containers = _containers_or_none()
    names = [c["name"] for c in containers or [] if c.get("managed")]
    cloud = _has_cloud_storage(svc)
    found = logcheck.scan(
        names, getattr(svc, "log_runner", None), cloud=cloud, roots=svc.storage_roots
    )
    owners = _owners(svc, containers)
    redact = _redactor(svc)
    result = []
    for name in sorted(found):
        owner = owners.get(name)
        result.append(
            {
                "name": name,
                "app": None
                if owner is None
                else {"repo": owner.repo, "role": owner.role, "title": owner.title},
                "groups": [
                    {
                        **group,
                        # Mask, then cut: a secret that straddled the cut would otherwise
                        # show its head (the redactor matches whole values only).
                        "message": redact(group["message"])[: logcheck.MAX_MESSAGE],
                        "subjects": [redact(subject) for subject in group["subjects"]],
                    }
                    for group in found[name]
                ],
            }
        )
    return {
        "available": containers is not None,
        "checked_at": time.time(),
        "window": logcheck.SINCE,
        "scanned": len(names),
        "cloud_storage": cloud,
        "containers": result,
    }


def _problems(svc, refresh: bool = False) -> dict[str, Any]:
    kept = svc.shared("the apps' logs", PROBLEMS_TTL_SECONDS)
    data = kept.get(lambda: _problems_scan(svc), fresh=refresh)
    # Dismissals and explanations can change between two reads of the same cached scan.
    marks = svc.dismissals.all()
    explained = svc.__dict__.get("_explanations") or {}
    now = time.time()
    return {
        **data,
        "quiet_after": QUIET_SECONDS,
        "containers": [
            {
                **container,
                "groups": [
                    {
                        **g,
                        **_state(g, marks.get(g["key"]), now),
                        "explanation": explained.get(g["key"]),
                    }
                    for g in container["groups"]
                ],
            }
            for container in data["containers"]
        ],
    }


def _state(group: dict[str, Any], mark: Any, now: float) -> dict[str, Any]:
    """Where an issue stands: dismissed, marked fixed (and whether it came back), or quiet.

    An issue is marked fixed by the person, or by a fix this app made. It stays out of
    sight while its latest occurrence is older than the mark, and comes back, saying
    so, if it happens again. One that has not happened for ``QUIET_SECONDS`` has most
    likely been dealt with; it steps aside, and leaves on its own once its last
    occurrence is older than the day of log that is read.
    """
    from ..logcheck import seen_at

    last = seen_at(group.get("last_seen") or "")
    mark = mark if isinstance(mark, dict) else {}
    fixed_at = float(mark.get("at") or 0) if mark.get("kind") == "fixed" else None
    returned = fixed_at is not None and last is not None and last > fixed_at
    return {
        "dismissed": bool(mark) and mark.get("kind") != "fixed",
        "last_seen_at": last,
        "fixed_at": fixed_at,
        "fixed": fixed_at is not None and not returned,
        "returned": returned,
        "quiet": last is not None and now - last > QUIET_SECONDS and not returned,
    }


@router.get("/problems")
def problems(request: Request, refresh: bool = False) -> dict[str, Any]:
    """Errors that keep recurring in the apps' logs, with an explanation for the known ones.

    Reading a day of every container's log takes a few seconds, so the result
    is kept for ten minutes; ``refresh`` reads again.
    """
    return _problems(services(request), refresh)


class ProblemFix(BaseModel):
    key: str


@router.post("/problems/fix")
def problems_fix(request: Request, body: ProblemFix) -> dict[str, Any]:
    """Apply the fix the last scan offered for one finding, then scan again."""
    from .. import logcheck

    svc = services(request)
    group = next(
        (
            g
            for container in _problems(svc)["containers"]
            for g in container["groups"]
            if g["key"] == body.key
        ),
        None,
    )
    action = group["action"] if group else None
    if action is None:
        raise HTTPException(409, "there is no fix on offer for this; check again first")
    try:
        if action["id"] != "create-anchor":
            raise ValueError(f"unknown fix {action['id']}")
        created = logcheck.create_anchors(action["targets"], svc.storage_roots[1])
    except (ValueError, OSError) as error:
        raise HTTPException(422, str(error)) from error
    # Fixed now: it stays out of sight unless the app logs it again.
    title = (group.get("rule") or {}).get("title") or body.key
    svc.dismissals.add(body.key, str(title), "fixed")
    return {"fixed": action["id"], "created": created, "problems": _problems(svc, refresh=True)}


# -- the Doctor ---------------------------------------------------------------------------
@router.get("/doctor")
def doctor(request: Request, refresh: bool = False) -> dict[str, Any]:
    """What the Doctor's checks find on this server, each with the fix it offers.

    The answer is kept for a minute; ``refresh`` checks again.
    """
    svc = services(request)
    data = svc.doctor.results(refresh)
    redact = _redactor(svc)
    for finding in data["findings"]:
        finding["evidence"] = [redact(line) for line in finding["evidence"]]
    data["errors"] = [redact(error) for error in data["errors"]]
    return data


class DoctorFix(BaseModel):
    key: str = Field(min_length=1, max_length=300)


@router.post("/doctor/fix")
def doctor_fix(request: Request, body: DoctorFix) -> dict[str, Any]:
    """Make the fix the Doctor offers for one finding (it checks again first)."""
    from .doctor import DoctorError

    svc = services(request)
    try:
        done = svc.doctor.fix(body.key)
    except DoctorError as error:
        raise HTTPException(error.status, _redactor(svc)(str(error))) from error
    job = done.pop("job")
    return {**done, "job": _job_view(svc, job) if job is not None else None}


# -- updating this app -------------------------------------------------------------------
SELF_TTL_SECONDS = 1800.0


def _self_status(svc, refresh: bool = False) -> dict[str, Any]:
    from .. import selfupdate

    kept = svc.shared("the latest version", SELF_TTL_SECONDS)
    return kept.get(svc.self_status or selfupdate.status, fresh=refresh)


@router.get("/self")
def self_status(request: Request, refresh: bool = False) -> dict[str, Any]:
    """This app's version, how it is installed, and whether a newer one is there."""
    return _self_status(services(request), refresh)


@router.post("/self/update", status_code=202)
def self_update(request: Request) -> dict[str, Any]:
    """Update this app (pull and rebuild, or install the newest wheel), then restart it."""
    import sys

    svc = services(request)
    status = _self_status(svc, refresh=True)
    if not status["can_update"]:
        raise HTTPException(409, status["detail"] or "this install cannot update itself")
    if not status["update_available"]:
        raise HTTPException(409, "already up to date")
    # -I: Python must not pick up code from the folder the job runs in (a checkout
    # that is not root's), nor from the environment.
    command = svc.self_command or [sys.executable, "-I", "-m", "saltbox_ui.selfupdate"]
    try:
        job = svc.jobs.start_command(command, "selfupdate")
    except JobRunning as error:
        raise HTTPException(409, str(error)) from error
    return _job_view(svc, job)


# -- explanations by Claude --------------------------------------------------------------
EXPLAIN_STATUS_TTL_SECONDS = 60.0
EXPLAIN_LOG_LINES = 800


def _saltbox_user(svc) -> str:
    """The user Saltbox runs as: ``user.name`` in accounts.yml, else who owns the checkout."""
    try:
        name = str(((svc.config.load_plain("accounts") or {}).get("user") or {}).get("name") or "")
    except Exception:
        name = ""
    if name:
        return name
    try:
        import pwd

        return pwd.getpwuid(svc.layout.repo.stat().st_uid).pw_name
    except (OSError, KeyError):
        return "root"


def _claude(svc) -> tuple[str, str | None, Any]:
    """The Saltbox user, their ``claude`` command and a way to run it as them."""
    import pwd

    from .. import explain

    user = _saltbox_user(svc)
    if svc.claude is not None:
        return user, svc.claude[0], svc.claude[1]
    try:
        home = Path(pwd.getpwnam(user).pw_dir)
    except KeyError:
        return user, None, None
    cli = explain.find_cli(home)
    return user, cli, explain.runner_as(user) if cli else None


def _explain_status(svc, fresh: bool = False) -> dict[str, Any]:
    from .. import explain

    def read() -> dict[str, Any]:
        user, cli, run = _claude(svc)
        return explain.status(user, cli=cli, run=run)

    return svc.shared("Claude Code", EXPLAIN_STATUS_TTL_SECONDS).get(read, fresh=fresh)


@router.get("/explain")
def explain_status(request: Request, refresh: bool = False) -> dict[str, Any]:
    """Whether Claude Code is installed and signed in for the Saltbox user."""
    return _explain_status(services(request), refresh)


class ExplainRequest(BaseModel):
    key: str
    again: bool = False


@router.post("/problems/explain")
def problems_explain(request: Request, body: ExplainRequest) -> dict[str, Any]:
    """Ask Claude what one recurring error means. It is told the error and the log around
    it (secrets masked); it can run nothing, and its answer is only shown."""
    from .. import docs as saltbox_docs
    from .. import explain, logcheck

    svc = services(request)
    explained = svc.__dict__.setdefault("_explanations", {})
    if body.key in explained and not body.again:
        return explained[body.key]
    found = next(
        (
            (container, group)
            for container in _problems(svc)["containers"]
            for group in container["groups"]
            if group["key"] == body.key
        ),
        None,
    )
    if found is None:
        raise HTTPException(404, "that issue is not in the last scan; check again first")
    container, group = found
    user, cli, run = _claude(svc)
    if cli is None or run is None:
        raise HTTPException(409, f"Claude Code is not installed for {user} on this server")
    name = container["name"]
    try:
        lines = container_logs(name, EXPLAIN_LOG_LINES, getattr(svc, "log_runner", None))
    except RuntimeError:
        lines = []
    redact = _redactor(svc)
    around = explain.context(
        [redact(logcheck.split_time(line)[1]) for line in lines],
        lambda line: logcheck.line_key(name, line) == body.key,
    )
    app = (container.get("app") or {}).get("title") or name
    role = (container.get("app") or {}).get("role") or name
    pages = saltbox_docs.pages_for(role, "\n".join([group["message"], *around]))
    prompt = explain.build_prompt(
        app, name, group["message"], group["count"], around, saltbox_docs.as_prompt(pages)
    )
    try:
        answer = explain.explain(prompt, cli=cli, run=run)
    except explain.ExplainError as error:
        svc.forget("Claude Code")  # most likely the sign-in: look again
        raise HTTPException(502, redact(str(error))) from error
    explained[body.key] = {
        **answer,
        "asked_at": time.time(),
        "lines_sent": len(around),
        "docs": [{"title": page.title, "url": page.url} for page in pages],
    }
    return explained[body.key]


# -- seeding --------------------------------------------------------------------------
SEEDING_TTL_SECONDS = 60.0
# Apps in the catalogs that manage finished torrents by finer rules than one global limit.
SEEDING_TOOLS = ("tqm", "qbit_manage", "cleanuparr")


class SeedingLimits(BaseModel):
    ratio: float | None = None
    days: float | None = None


def _seeding_status(request: Request, *, fresh: bool = False) -> dict[str, Any]:
    kept = services(request).shared("qBittorrent", SEEDING_TTL_SECONDS)
    return kept.get(lambda: _read_seeding(request), fresh=fresh)


def _read_seeding(request: Request) -> dict[str, Any]:
    from .. import seeding

    svc = services(request)
    setup = _app_setup(request)
    found = setup.discover()
    qbit = found.first("qbittorrent")
    tools = []
    for role in SEEDING_TOOLS:
        app = svc.catalog.app(role)
        if app is not None:
            instances = svc.inventory.instances(app.role, app.default_instances or [app.role])
            installed = any((svc.layout.appdata / name).is_dir() for name in instances)
            tools.append(
                {"repo": app.repo, "role": app.role, "title": app.title, "installed": installed}
            )
    data: dict[str, Any] = {"installed": qbit is not None, "error": "", "tools": tools}
    if qbit is not None:
        try:
            data.update(
                seeding.status(qbit, found.user, found.password, getattr(setup, "transport", None))
            )
        except Exception as error:  # qBittorrent stopped, or it refused the login
            data["error"] = _redactor(svc)(str(error))
    return data


@router.get("/seeding")
def seeding_status(request: Request) -> dict[str, Any]:
    """qBittorrent's seeding limits and how many finished torrents seed or sit stopped."""
    return _seeding_status(request)


@router.put("/seeding")
def seeding_save(request: Request, body: SeedingLimits) -> dict[str, Any]:
    """Set qBittorrent's global seeding limits; a torrent stops at whichever comes first."""
    from .. import seeding
    from ..appsetup.http import SetupError

    setup = _app_setup(request)
    found = setup.discover()
    qbit = found.first("qbittorrent")
    if qbit is None:
        raise HTTPException(409, "qBittorrent is not installed")
    try:
        seeding.set_limits(
            qbit,
            found.user,
            found.password,
            getattr(setup, "transport", None),
            ratio=body.ratio,
            days=body.days,
        )
    except seeding.SeedingError as error:
        raise HTTPException(422, str(error)) from error
    except SetupError as error:
        raise HTTPException(502, _redactor(services(request))(str(error))) from error
    return _seeding_status(request, fresh=True)


# -- recyclarr ------------------------------------------------------------------------
class RecyclarrSelection(BaseModel):
    sonarr: list[str] = Field(default_factory=list)
    radarr: list[str] = Field(default_factory=list)


class RecyclarrSync(BaseModel):
    preview: bool = False


def _recyclarr_status(request: Request) -> dict[str, Any]:
    from .. import recyclarr

    svc = services(request)
    found = _app_setup(request).discover()
    containers = {c["name"]: c for c in _containers_or_none() or []}
    data = recyclarr.status(svc.layout, found, containers)
    runs = [j for j in svc.runner.jobs(limit=200) if j.kind == "recyclarr"]
    data["last_job"] = _job_view(svc, runs[0]) if runs else None
    return data


@router.get("/recyclarr")
def recyclarr_status(request: Request) -> dict[str, Any]:
    return _recyclarr_status(request)


RECYCLARR_USAGE_TTL_SECONDS = 60.0


def _recyclarr_usage(request: Request, fresh: bool = False) -> dict[str, Any]:
    """For each Sonarr and Radarr: its profiles, how many items use each, what is missing."""
    kept = services(request).shared("the quality profiles", RECYCLARR_USAGE_TTL_SECONDS)
    return kept.get(lambda: _read_recyclarr_usage(request), fresh=fresh)


def _read_recyclarr_usage(request: Request) -> dict[str, Any]:
    from .. import recyclarr

    svc = services(request)
    setup = _app_setup(request)
    found = setup.discover()
    transport = getattr(setup, "transport", None)
    try:
        text = safefs.read_text(
            recyclarr.config_dir(svc.layout) / "recyclarr.yml", base=svc.layout.appdata
        )
    except OSError:
        text = ""
    redact = _redactor(svc)
    instances = []
    for app in recyclarr.PROFILES:
        using = [s for s in found.installed(app) if s.api_key]
        planned = recyclarr.planned_names(text, app, [s.name for s in using])
        for service in using:
            try:
                instances.append(recyclarr.usage(service, planned[service.name], transport))
            except Exception as error:  # the app is stopped or still starting
                instances.append({"name": service.name, "app": app, "error": redact(str(error))})
    return {"instances": instances}


@router.get("/recyclarr/usage")
def recyclarr_usage(request: Request) -> dict[str, Any]:
    return _recyclarr_usage(request)


# -- disc images in Radarr -----------------------------------------------------------------
def _radarrs(request: Request) -> tuple[list[Any], Any]:
    setup = _app_setup(request)
    found = setup.discover()
    return [s for s in found.installed("radarr") if s.api_key], getattr(setup, "transport", None)


@router.get("/discimages")
def disc_images(request: Request) -> dict[str, Any]:
    """Films each Radarr has as disc images (.iso, .img), and the profile each is on."""
    from .. import discimages

    radarrs, transport = _radarrs(request)
    redact = _redactor(services(request))
    instances = []
    for service in radarrs:
        try:
            instances.append(discimages.find(service, transport))
        except Exception as error:  # stopped, starting, or not Radarr after all
            instances.append({"name": service.name, "error": redact(str(error))})
    return {"instances": instances}


class DiscImagesReplace(BaseModel):
    instance: str = Field(min_length=1, max_length=64)
    # False: search for better copies and keep the images until they arrive.
    # True: delete the images through Radarr first, then search.
    delete: bool = False


@router.post("/discimages/replace")
def disc_images_replace(request: Request, body: DiscImagesReplace) -> dict[str, Any]:
    """Have one Radarr find proper copies of its disc images. Which films is worked out here,
    from Radarr, never taken from the request."""
    from .. import discimages
    from ..appsetup.http import SetupError

    radarrs, transport = _radarrs(request)
    service = next((s for s in radarrs if s.name == body.instance), None)
    if service is None:
        raise HTTPException(404, f"no Radarr called {body.instance}")
    try:
        if body.delete:
            return discimages.delete(service, transport)
        return discimages.search(service, transport)
    except SetupError as error:
        raise HTTPException(502, _redactor(services(request))(str(error))) from error
    except (TypeError, KeyError, AttributeError, ValueError) as error:
        raise HTTPException(502, f"{body.instance} gave an answer that makes no sense") from error


class RecyclarrAssign(BaseModel):
    instance: str
    profile_id: int


@router.post("/recyclarr/assign")
def recyclarr_assign(request: Request, body: RecyclarrAssign) -> dict[str, Any]:
    """Move every series or film of one Sonarr or Radarr onto one of its quality profiles."""
    from .. import recyclarr
    from ..appsetup.http import SetupError

    setup = _app_setup(request)
    found = setup.discover()
    service = next(
        (
            s
            for app in recyclarr.PROFILES
            for s in found.installed(app)
            if s.name == body.instance and s.api_key
        ),
        None,
    )
    if service is None:
        raise HTTPException(404, f"no Sonarr or Radarr called {body.instance}")
    uhd_file = None
    if service.role == "radarr":
        from ..fourk import is_uhd

        sizes = services(request).fourk.plex_sizes()

        def uhd_file(item: dict[str, Any]) -> bool:
            return bool(item.get("hasFile")) and is_uhd(item, sizes)

    try:
        result = recyclarr.assign(
            service, body.profile_id, getattr(setup, "transport", None), uhd_file=uhd_file
        )
    except recyclarr.RecyclarrError as error:
        raise HTTPException(404, str(error)) from error
    except SetupError as error:
        raise HTTPException(502, _redactor(services(request))(str(error))) from error
    except (TypeError, KeyError, AttributeError, ValueError) as error:
        # Not what Sonarr or Radarr answers: whatever is on that port is something else.
        raise HTTPException(502, f"{body.instance} gave an answer that makes no sense") from error
    return {**result, "usage": _recyclarr_usage(request, fresh=True)}


@router.put("/recyclarr")
def recyclarr_save(request: Request, body: RecyclarrSelection) -> dict[str, Any]:
    """Write recyclarr.yml and secrets.yml for the chosen TRaSH profiles."""
    from .. import recyclarr

    svc = services(request)
    found = _app_setup(request).discover()
    try:
        result = recyclarr.write_config(svc.layout, found, body.model_dump())
    except recyclarr.RecyclarrError as error:
        raise HTTPException(400, str(error)) from error
    svc.__dict__.pop("_redactor", None)  # the new secrets.yml holds keys to hide
    svc.forget("the quality profiles")  # which profiles count as synced has changed
    return {**result, "status": _recyclarr_status(request)}


@router.post("/recyclarr/sync", status_code=202)
def recyclarr_sync(request: Request, body: RecyclarrSync) -> dict[str, Any]:
    """``recyclarr sync`` (or ``--preview``) in its container, with a live log."""
    svc = services(request)
    container = next((c for c in _containers_or_none() or [] if c["name"] == "recyclarr"), None)
    if container is None or container["status"] != "running":
        raise HTTPException(409, "the recyclarr container is not running")
    try:
        job = svc.jobs.start_recyclarr(preview=body.preview)
    except JobRunning as error:
        raise HTTPException(409, str(error)) from error
    return _job_view(svc, job)


# -- automation -------------------------------------------------------------------------
class AutomationSettings(BaseModel):
    alerts: dict[str, Any] = Field(default_factory=dict)
    maintenance: dict[str, Any] = Field(default_factory=dict)


def _automation_view(svc, settings: dict[str, Any], reveal: bool = False) -> dict[str, Any]:
    from .automation import EVENTS

    automation = svc.automation
    own = str(settings["alerts"].get("url") or "")
    view = json.loads(json.dumps(settings))
    if own and not reveal:
        view["alerts"]["url"] = HIDDEN
    from_accounts = not own and bool(automation.apprise_url(settings))
    return {
        "settings": view,
        "events": EVENTS,
        "apprise_available": automation.notifier.available(),
        "url_from_accounts": from_accounts,
        "next_maintenance": automation.next_maintenance(),
        "history": automation.history(),
    }


@router.get("/automation")
def automation_status(request: Request, reveal: bool = False) -> dict[str, Any]:
    svc = services(request)
    return _automation_view(svc, svc.automation.settings(), reveal)


@router.put("/automation")
def automation_save(request: Request, body: AutomationSettings) -> dict[str, Any]:
    svc = services(request)
    data = body.model_dump()
    if data["alerts"].get("url") == HIDDEN:  # the masked value came back unchanged
        data["alerts"].pop("url")
    try:
        saved = svc.automation.save(data)
    except ValueError as error:
        raise HTTPException(400, str(error)) from error
    return _automation_view(svc, saved)


@router.post("/automation/test")
def automation_test(request: Request) -> dict[str, Any]:
    ok, message = services(request).automation.test()
    return {"ok": ok, "message": _redactor(services(request))(message)}


@router.post("/automation/maintenance", status_code=202)
def automation_maintenance_now(request: Request) -> dict[str, Any]:
    """Run tonight's maintenance now."""
    started = services(request).automation.start_maintenance()
    if not started:
        raise HTTPException(409, "maintenance is already running")
    return {"started": True}


# -- containers ----------------------------------------------------------------
def _managed_container(name: str) -> dict[str, Any]:
    """The Saltbox-managed container called ``name``; 404 for anything else."""
    containers = _containers_or_none()
    if containers is None:
        raise HTTPException(503, "docker is not reachable from the daemon")
    for container in containers:
        if container["name"] == name and container["managed"]:
            return container
    raise HTTPException(404, f"no Saltbox container named {name}")


@router.post("/containers/{name}/{action}")
def container_act(request: Request, name: str, action: str) -> dict[str, Any]:
    """Start, stop or restart one of Saltbox's containers."""
    if action not in CONTAINER_ACTIONS:
        raise HTTPException(404, f"unknown action {action}")
    svc = services(request)
    _managed_container(name)
    try:
        container_action(name, action)
    except RuntimeError as error:
        raise HTTPException(502, str(error)) from error
    update = svc.updates.status_by_container().get(name)
    return _container_view(_managed_container(name), update)


@router.get("/containers/{name}/logs")
def container_log(request: Request, name: str, tail: int = 300) -> dict[str, Any]:
    _managed_container(name)
    try:
        lines = container_logs(name, tail)
    except RuntimeError as error:
        raise HTTPException(502, str(error)) from error
    redact = _redactor(services(request))
    return {"name": name, "lines": [redact(line) for line in lines]}


# -- app setup ---------------------------------------------------------------
def _app_setup(request: Request):
    from ..appsetup import AppSetup

    svc = services(request)
    factory = getattr(svc, "app_setup_factory", None) or AppSetup
    return factory(svc.layout)


@router.get("/setup")
def setup_status(request: Request, reveal: bool = False) -> dict[str, Any]:
    tasks = _app_setup(request).status()
    return _setup_view(services(request), tasks, reveal)


@router.post("/setup/apply")
def setup_apply(request: Request, reveal: bool = False) -> dict[str, Any]:
    tasks = _app_setup(request).apply()
    return _setup_view(services(request), tasks, reveal)


def _setup_view(svc, tasks: list, reveal: bool) -> dict[str, Any]:
    """Task list; API keys in the manual steps are hidden unless asked for."""
    from ..appsetup import summarize

    redact = _redactor(svc)
    views = []
    for task in tasks:
        view = task.as_dict()
        if not reveal:
            view["detail"] = redact(view["detail"])
        views.append(view)
    return {"summary": summarize(tasks), "tasks": views}


# -- 4K copies ---------------------------------------------------------------
FOURK_INSTANCE = "radarr4k"


def _fourk_tasks(request: Request, apply: bool) -> list:
    """Connect apps' steps for the 4K instance alone (and SABnzbd's list of categories)."""
    from ..appsetup.tasks import apply_all, check_all

    tasks = [
        task
        for task in _app_setup(request).tasks()
        if FOURK_INSTANCE in task.id.split(":") or task.id.endswith(":categories")
    ]
    return apply_all(tasks) if apply else check_all(tasks)


@router.get("/fourk")
def fourk(request: Request) -> dict[str, Any]:
    """Where the 4K library stands: the second Radarr, and whether it is connected."""
    from ..appsetup.tasks import MEDIA_ROOT, ROOT_FOLDERS

    svc = services(request)
    by_name = {c["name"]: c for c in _containers_or_none() or []}

    def present(name: str) -> bool:
        return name in by_name or (svc.layout.appdata / name).is_dir()

    running = (by_name.get(FOURK_INSTANCE) or {}).get("status") == "running"
    return {
        "instance": FOURK_INSTANCE,
        "folder": f"{MEDIA_ROOT}/{ROOT_FOLDERS['radarr']}-4K",
        "radarr": present("radarr"),
        "listed": FOURK_INSTANCE in svc.inventory.instances("radarr", ["radarr"]),
        "installed": present(FOURK_INSTANCE),
        "running": running,
        "connect": _setup_view(svc, _fourk_tasks(request, apply=False), False) if running else None,
    }


@router.post("/fourk/setup")
def fourk_setup(request: Request) -> dict[str, Any]:
    """Add radarr4k to Saltbox's Radarr instances and install it (``sb install radarr``)."""
    svc = services(request)
    if not fourk(request)["radarr"]:
        raise HTTPException(409, "install Radarr first: the 4K copy is a second Radarr")
    instances = svc.inventory.instances("radarr", ["radarr"])
    if FOURK_INSTANCE not in instances:
        svc.inventory.update({"radarr_instances": [*instances, FOURK_INSTANCE]})
    try:
        job = svc.jobs.start("install", tags=["radarr"])
    except JobRunning as error:
        raise HTTPException(409, str(error)) from error
    return _job_view(svc, job)


def _fourk_call(svc, action: Any) -> dict[str, Any]:
    from ..appsetup.http import SetupError
    from ..fourk import FourKError

    try:
        return action()
    except FourKError as error:
        raise HTTPException(409, str(error)) from error
    except SetupError as error:
        raise HTTPException(502, _redactor(svc)(str(error))) from error


@router.get("/fourk/films")
def fourk_films(request: Request, q: str = "") -> dict[str, Any]:
    """Films in the 1080p Radarr (matching ``q``), marked ones first, with their 4K copy."""
    svc = services(request)
    return _fourk_call(svc, lambda: svc.fourk.films(q[:100]))


class FourKMark(BaseModel):
    tmdb_id: int = Field(gt=0)
    marked: bool


@router.post("/fourk/mark")
def fourk_mark(request: Request, body: FourKMark) -> dict[str, Any]:
    """Mark a film for 4K (a copy is added and searched for), or unmark it (the copy and
    its files are removed; the 1080p film is not touched)."""
    svc = services(request)
    return _fourk_call(svc, lambda: svc.fourk.mark(body.tmdb_id, body.marked))


class FourKSync(BaseModel):
    # Remove every copy whose film was unmarked, however many (the scheduled sync holds
    # more than a few until someone confirms).
    confirmed: bool = False


@router.post("/fourk/sync")
def fourk_sync(request: Request, body: FourKSync) -> dict[str, Any]:
    svc = services(request)
    return _fourk_call(svc, lambda: svc.fourk.sync(confirmed=body.confirmed))


@router.get("/fourk/found")
def fourk_found(request: Request) -> dict[str, Any]:
    """Films in the 1080p Radarr whose file is 4K, and whether each can be moved."""
    svc = services(request)
    return _fourk_call(svc, svc.fourk.found)


class FourKMove(BaseModel):
    tmdb_ids: list[int] = Field(min_length=1, max_length=500)


@router.post("/fourk/move")
def fourk_move(request: Request, body: FourKMove) -> dict[str, Any]:
    """Move these films' 4K files to Radarr 4K (Radarr moves them); the 1080p Radarr then
    looks again and searches for a 1080p copy."""
    svc = services(request)
    return _fourk_call(svc, lambda: svc.fourk.move(body.tmdb_ids))


@router.post("/fourk/connect")
def fourk_connect(request: Request) -> dict[str, Any]:
    """Connect the 4K Radarr: its folder, download clients, Prowlarr, Autoscan, settings."""
    return _setup_view(services(request), _fourk_tasks(request, apply=True), False)


# -- anime ------------------------------------------------------------------
@router.get("/anime")
def anime(request: Request) -> dict[str, Any]:
    """Where the anime library stands: the second Sonarr, and whether it is connected."""
    from ..anime import INSTANCE

    svc = services(request)
    by_name = {c["name"]: c for c in _containers_or_none() or []}

    def present(name: str) -> bool:
        return name in by_name or (svc.layout.appdata / name).is_dir()

    running = (by_name.get(INSTANCE) or {}).get("status") == "running"
    return {
        "instance": INSTANCE,
        "folder": svc.anime.folder,
        "sonarr": present("sonarr"),
        "recyclarr": present("recyclarr"),
        "bazarr": present("bazarr"),
        "listed": INSTANCE in svc.inventory.instances("sonarr", ["sonarr"]),
        "installed": present(INSTANCE),
        "running": running,
        # Set up from here and not connected yet: that happens by itself.
        "connecting": svc.anime.state().get("setup") is not None,
        "connect": _setup_view(svc, svc.anime_tasks(apply=False), False) if running else None,
    }


@router.post("/anime/setup")
def anime_setup(request: Request) -> dict[str, Any]:
    """Add sonarranime to Saltbox's Sonarr instances and install it (``sb install sonarr``);
    it is connected by itself once it runs."""
    from ..anime import INSTANCE

    svc = services(request)
    if not anime(request)["sonarr"]:
        raise HTTPException(409, "install Sonarr first: the anime library is a second Sonarr")
    instances = svc.inventory.instances("sonarr", ["sonarr"])
    if INSTANCE not in instances:
        svc.inventory.update({"sonarr_instances": [*instances, INSTANCE]})
    try:
        job = svc.jobs.start("install", tags=["sonarr"])
    except JobRunning as error:
        raise HTTPException(409, str(error)) from error
    svc.anime.update(setup=0)
    return _job_view(svc, job)


@router.post("/anime/connect")
def anime_connect(request: Request) -> dict[str, Any]:
    """Connect the anime Sonarr: its folder, download clients, Prowlarr, Autoscan, Plex
    library, settings, and its profile through Recyclarr."""
    svc = services(request)
    return _setup_view(svc, svc.anime_connect(), False)


def _anime_call(svc, action: Any) -> dict[str, Any]:
    from ..anime import AnimeError
    from ..appsetup.http import SetupError

    try:
        return action()
    except AnimeError as error:
        raise HTTPException(409, str(error)) from error
    except SetupError as error:
        raise HTTPException(502, _redactor(svc)(str(error))) from error


@router.get("/anime/shows")
def anime_shows(request: Request, q: str = "") -> dict[str, Any]:
    """Anime in the first Sonarr (or shows matching ``q``), and how moves are going."""
    svc = services(request)
    return _anime_call(svc, lambda: svc.anime.shows(q[:100]))


class AnimeMove(BaseModel):
    tvdb_ids: list[int] = Field(min_length=1, max_length=500)


@router.post("/anime/move")
def anime_move(request: Request, body: AnimeMove) -> dict[str, Any]:
    """Move these shows, files and all, from the first Sonarr to Sonarr Anime."""
    svc = services(request)
    return _anime_call(svc, lambda: svc.anime.move(body.tvdb_ids))


class AnimeAuto(BaseModel):
    on: bool


@router.put("/anime/auto")
def anime_auto(request: Request, body: AnimeAuto) -> dict[str, Any]:
    """Whether anime that turns up in the first Sonarr is moved without being asked."""
    services(request).anime.set_auto(body.on)
    return {"auto": body.on}


# -- jobs ------------------------------------------------------------------
class JobRequest(BaseModel):
    kind: str = "install"
    tags: list[str] = Field(default_factory=list)
    skip_tags: list[str] = Field(default_factory=list)
    extra_vars: list[str] = Field(default_factory=list)
    verbosity: int = 0
    no_cache: bool = False


class JobAnswer(BaseModel):
    answer: bool


MAX_JOBS = 200


@router.get("/jobs")
def jobs(request: Request, limit: int = 50) -> dict[str, Any]:
    svc = services(request)
    limit = max(1, min(limit, MAX_JOBS))
    return {**_jobs_status(svc), "jobs": [_job_view(svc, j) for j in svc.runner.jobs(limit=limit)]}


@router.post("/jobs", status_code=202)
def start_job(request: Request, body: JobRequest) -> dict[str, Any]:
    svc = services(request)
    try:
        job = svc.jobs.start(
            body.kind,
            tags=body.tags,
            skip_tags=body.skip_tags,
            extra_vars=body.extra_vars,
            verbosity=body.verbosity,
            no_cache=body.no_cache,
        )
    except JobRunning as error:
        raise HTTPException(409, str(error)) from error
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    return _job_view(svc, job)


@router.get("/jobs/{job_id}")
def job(request: Request, job_id: str) -> dict[str, Any]:
    svc = services(request)
    found = svc.runner.job(job_id)
    if found is None:
        raise HTTPException(404, "no such job")
    return _job_view(svc, found)


@router.get("/jobs/{job_id}/log")
def job_log(request: Request, job_id: str, offset: int = 0) -> dict[str, Any]:
    svc = services(request)
    found = svc.runner.job(job_id)
    if found is None:
        raise HTTPException(404, "no such job")
    # Offsets count the log as it is on disk, so they stay true whatever is hidden from
    # it later. One that falls inside a line is moved back to the line's start: cutting
    # there could start in the middle of a secret, which would then not be recognised.
    text = svc.runner.log(job_id)
    start = text.rfind("\n", 0, max(0, min(offset, len(text)))) + 1
    return {
        "job": _job_view(svc, found),
        "offset": len(text),
        "text": _redactor(svc)(text[start:]),
    }


@router.post("/jobs/{job_id}/cancel")
def cancel_job(request: Request, job_id: str) -> dict[str, Any]:
    svc = services(request)
    if svc.runner.job(job_id) is None:
        raise HTTPException(404, "no such job")
    return {"cancelled": svc.jobs.cancel(job_id)}


@router.post("/jobs/{job_id}/answer")
def answer_job(request: Request, job_id: str, body: JobAnswer) -> dict[str, Any]:
    """Answer the yes/no question a running job is waiting on (sb update's migrations)."""
    svc = services(request)
    if svc.runner.job(job_id) is None:
        raise HTTPException(404, "no such job")
    if not svc.jobs.answer(job_id, body.answer):
        raise HTTPException(409, "this job is not waiting for an answer")
    return {"answered": True}


@router.websocket("/jobs/{job_id}/stream")
async def stream_job(websocket: WebSocket, job_id: str) -> None:
    """Send the log as it grows, then the final job record.

    Messages: ``{"type": "log", "text": ...}`` chunks and one
    ``{"type": "done", "job": {...}}`` when the job has finished.
    """
    svc = websocket.app.state.services
    found = svc.runner.job(job_id)
    if found is None:
        await websocket.close(code=4004)
        return
    await websocket.accept()
    log_path = Path(found.log_path or svc.layout.jobs_dir / f"{job_id}.log")
    redact = _redactor(svc)
    offset = 0
    try:
        while True:
            chunk = await asyncio.to_thread(_read_from, log_path, offset)
            # Whole lines only while the job writes, so no secret is split across messages.
            whole = chunk[: chunk.rfind("\n") + 1]
            if whole:
                offset += len(whole.encode("utf-8"))
                await websocket.send_json({"type": "log", "text": redact(whole)})
            current = svc.runner.job(job_id)
            if current and current.status not in {"pending", "running"}:
                tail = await asyncio.to_thread(_read_from, log_path, offset)
                if tail:
                    await websocket.send_json({"type": "log", "text": redact(tail)})
                await websocket.send_json({"type": "done", "job": _job_view(svc, current)})
                break
            await asyncio.sleep(STREAM_POLL_SECONDS)
    except WebSocketDisconnect:
        return
    await websocket.close()


# -- helpers -----------------------------------------------------------------
REDACTOR_TTL_SECONDS = 60.0


def _redactor(svc) -> Redactor:
    """Every secret the server holds, to scrub from logs and instructions; cached a minute."""
    cached = svc.__dict__.get("_redactor")
    now = time.monotonic()
    if cached is not None and now - cached[0] < REDACTOR_TTL_SECONDS:
        return cached[1]
    from ..appsetup.discover import sabnzbd_api_key, xml_api_key

    values: list[str] = []
    texts = [svc.config.path(name) for name in CONFIG_FILES] + [svc.layout.inventory]
    for path in texts:
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            continue
        values += secret_values(text).values()
        # The parsed file too: it knows values the line-by-line reading does not (inline
        # maps, blocks, lists, quoted text with escapes).
        with contextlib.suppress(Exception):
            values += tree_secrets(load_plain_text(text))
    appdata = svc.layout.appdata
    try:
        values += [xml_api_key(path, appdata) for path in appdata.glob("*/config.xml")]
        values += [sabnzbd_api_key(path, appdata) for path in appdata.glob("*/sabnzbd.ini")]
    except OSError:
        pass
    with contextlib.suppress(Exception):  # unreadable facts must not stop the page
        values += tree_secrets(read_all_facts(svc.layout, redact=False))
    redactor = Redactor(values)
    svc.__dict__["_redactor"] = (now, redactor)
    return redactor


def _job_view(svc, job) -> dict[str, Any]:
    """A job record with any secret on its command line (extra vars) hidden."""
    data = job.as_dict()
    redact = _redactor(svc)
    data["command_line"] = redact(data["command_line"])
    data["command"] = [redact(arg) for arg in data["command"]]
    return data


def _jobs_status(svc) -> dict[str, Any]:
    status = svc.jobs.status()
    current = svc.jobs.current
    status["current"] = _job_view(svc, current) if current is not None else None
    return status


def _unmask(text: str, saved_path: Path) -> str:
    """Put saved secrets back in place of the placeholders the browser was shown."""
    try:
        saved = saved_path.read_text(encoding="utf-8")
    except OSError:
        saved = ""
    try:
        return unmask_text(text, saved)
    except UnknownPlaceholder as error:
        raise HTTPException(400, str(error)) from error


def _coerce(value: Any) -> Any:
    """Strings from forms become YAML scalars; an empty string stays a string."""
    if isinstance(value, str) and value.strip():
        return coerce_scalar(value)
    return value


def _read_from(path: Path, offset: int) -> str:
    try:
        with open(path, "rb") as fh:
            fh.seek(offset)
            return fh.read().decode("utf-8", errors="replace")
    except OSError:
        return ""


def _check_yaml(text: str) -> None:
    try:
        duplicates = find_duplicate_keys(text)
        load_text(text)
    except Exception as error:
        raise HTTPException(422, f"invalid YAML: {error}") from error
    if duplicates:
        raise HTTPException(422, f"duplicate keys: {', '.join(duplicates)}")


def _containers_or_none() -> list[dict[str, Any]] | None:
    try:
        return list_containers()
    except Exception:
        return None


def _container_summary(containers: list[dict[str, Any]] | None) -> dict[str, Any]:
    if containers is None:
        return {"available": False, "total": 0, "running": 0, "unhealthy": [], "stopped": []}
    managed = [c for c in containers if c["managed"]]
    return {
        "available": True,
        "total": len(managed),
        "running": sum(1 for c in managed if c["status"] == "running"),
        "unhealthy": [c["name"] for c in managed if c["health"] == "unhealthy"],
        "stopped": [c["name"] for c in managed if c["status"] != "running"],
    }


def _facts_for(svc, role: str) -> dict[str, Any]:
    try:
        data = read_role_facts(svc.layout, role)
    except OSError:
        return {}
    return {
        section: {k: redact_value(k, v) for k, v in values.items()}
        for section, values in data.items()
    }


def _git_describe(repo: Path) -> dict[str, str | None]:
    def run(*args: str) -> str | None:
        try:
            # As the checkout's owner: git would refuse it as root, with good reason.
            out = gitsafe.run(repo, list(args), timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            return None
        return out.stdout.strip() or None if out.returncode == 0 else None

    return {
        "branch": run("rev-parse", "--abbrev-ref", "HEAD"),
        "commit": run("rev-parse", "--short", "HEAD"),
        "remote": run("remote", "get-url", "origin"),
    }
