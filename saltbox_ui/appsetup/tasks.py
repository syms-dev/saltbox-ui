"""The connections between apps that the Saltbox docs ask people to make by hand.

Every task checks the app's current state before changing anything and adds
only what is missing, so running setup again is always safe. The values come
from the Saltbox app docs: root folders under ``/mnt/unionfs/Media``,
qBittorrent with a per-app category, Autoscan webhooks with Import, Upgrade,
Rename and delete events, Prowlarr syncing to each app, and Plex libraries on
the same paths.

Steps that need a browser sign-in (Seerr) or have no stable API (Bazarr) are
reported as manual, with the exact values to enter.
"""

from __future__ import annotations

import configparser
import json
import os
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .. import safefs, yamlio
from . import vpnport
from .discover import ARR_ROLES, Discovery, Service, arr_client
from .http import Client, Response, SetupError, Transport

MEDIA_ROOT = "/mnt/unionfs/Media"
ROOT_FOLDERS = {"sonarr": "TV", "radarr": "Movies", "lidarr": "Music"}
# An instance named "<role>4k" (radarr4k) is the 4K copy of the library, in "Movies-4K".
FOURK = "4k"
# "sonarranime" keeps the anime shows, in a library of their own.
ANIME = "sonarranime"
ANIME_LIBRARY = "Anime"


def root_folder_for(arr: Service) -> str | None:
    """The media folder an instance keeps its library in; None for one we can't tell."""
    if arr.role not in ROOT_FOLDERS:
        return None
    if arr.name == arr.role:
        return f"{MEDIA_ROOT}/{ROOT_FOLDERS[arr.role]}"
    if arr.name == f"{arr.role}{FOURK}":
        return f"{MEDIA_ROOT}/{ROOT_FOLDERS[arr.role]}-4K"
    if arr.name == ANIME:
        return f"{MEDIA_ROOT}/{ANIME_LIBRARY}"
    return None


TORRENTS = "/mnt/unionfs/downloads/torrents/qbittorrent"
QBIT_PREFERENCES = {
    "save_path": f"{TORRENTS}/completed/",
    "temp_path_enabled": True,
    "temp_path": f"{TORRENTS}/incoming/",
    "export_dir": f"{TORRENTS}/torrents/",
    "export_dir_fin": f"{TORRENTS}/torrents/",
    # "Run external program on torrent completion", as the qBittorrent docs page asks
    "autorun_enabled": True,
    "autorun_program": '/usr/bin/unrar x -r "%F/." "%F/"',
}
# Autoscan wants events that point at one file on disk; everything else stays off.
AUTOSCAN_EVENTS = {
    "onDownload",
    "onReleaseImport",
    "onUpgrade",
    "onRename",
    "onSeriesDelete",
    "onEpisodeFileDelete",
    "onEpisodeFileDeleteForUpgrade",
    "onMovieDelete",
    "onMovieFileDelete",
    "onMovieFileDeleteForUpgrade",
    "onArtistDelete",
    "onTrackFileDelete",
    "onTrackFileDeleteForUpgrade",
}
# Settings from each app's page in the Saltbox docs. Only keys the running
# version actually has are compared and changed; "(optional)" items are left.
ARR_MEDIA_MANAGEMENT = {
    "sonarr": {
        "createEmptySeriesFolders": False,
        "deleteEmptyFolders": False,
        "skipFreeSpaceCheckWhenImporting": False,
        "copyUsingHardlinks": True,
        "importExtraFiles": True,
        "extraFileExtensions": "srt,sub,idx",
        "autoUnmonitorPreviouslyDownloadedEpisodes": False,
        "enableMediaInfo": False,
        "fileDate": "none",
        "recycleBin": "",
        "setPermissionsLinux": False,
    },
    "radarr": {
        "createEmptyMovieFolders": False,
        "autoRenameFolders": False,
        "pathsDefaultStatic": False,
        "skipFreeSpaceCheckWhenImporting": False,
        "copyUsingHardlinks": True,
        "importExtraFiles": True,
        "extraFileExtensions": "srt,sub,idx",
        "autoUnmonitorPreviouslyDownloadedMovies": False,
        "enableMediaInfo": False,
        "fileDate": "none",
        "recycleBin": "",
        "setPermissionsLinux": False,
    },
    "lidarr": {
        "createEmptyArtistFolders": False,
        "deleteEmptyFolders": False,
        "skipFreeSpaceCheckWhenImporting": False,
        "minimumFreeSpaceWhenImporting": 100,
        "copyUsingHardlinks": True,
        "importExtraFiles": True,
        "extraFileExtensions": "srt",
        "autoUnmonitorPreviouslyDownloadedTracks": False,
        "downloadPropersAndRepacks": "preferAndUpgrade",
        "watchLibraryForChanges": True,
        "rescanAfterRefresh": "never",
        "allowFingerprinting": "newFiles",
        "fileDate": "albumReleaseDate",
        "recycleBin": "",
        "recycleBinCleanupDays": 0,
        "setPermissionsLinux": False,
    },
}
# Naming: rename and illegal characters per the docs. The format strings are left
# alone: the docs call them a preference and their examples out of date.
ARR_NAMING = {
    "sonarr": {"renameEpisodes": True, "replaceIllegalCharacters": True},
    "radarr": {
        "renameMovies": True,
        "replaceIllegalCharacters": True,
        "colonReplacementFormat": "delete",
    },
    "lidarr": {"renameTracks": True, "replaceIllegalCharacters": True},
}
ARR_DOWNLOAD_HANDLING = {
    "enableCompletedDownloadHandling": True,
    "removeCompletedDownloads": True,
    "autoRedownloadFailed": True,
    "removeFailedDownloads": True,
}
# How long an app gets to look at its settings and folders again.
RECHECK_SECONDS = 30
# Minutes a new torrent waits for an NZB of the same thing, when both are set up.
TORRENT_DELAY = 60
ARR_GENERAL = {
    "bindAddress": "*",
    "urlBase": "",
    "enableSsl": False,
    "proxyEnabled": False,
    "launchBrowser": False,
    "logLevel": "debug",
    "analyticsEnabled": False,
    "updateAutomatically": False,
}
# Plex server settings from the Library, Network, Transcoder, DLNA, Scheduled
# Tasks and Remote Access tabs of the Plex docs page, by preference id.
PLEX_PREFERENCES = {
    "autoEmptyTrash": True,
    "allowMediaDeletion": True,
    "GenerateBIFBehavior": "never",
    "GenerateIntroMarkerBehavior": "never",
    "GenerateChapterThumbBehavior": "never",
    "LoudnessAnalysisBehavior": "never",
    "MusicAnalysisBehavior": "never",
    "secureConnections": 1,
    "GdmEnabled": False,
    "TranscoderTempDirectory": "/transcode",
    "TranscoderThrottleBuffer": 150,
    "HardwareAcceleratedCodecs": True,
    "TranscodeCountLimit": 0,
    "DlnaEnabled": False,
    "DlnaReportTimeline": False,
    "ButlerTaskRefreshLibraries": False,
    "ButlerTaskUpgradeMediaAnalysis": False,
    "ButlerTaskDeepMediaAnalysis": False,
    "PublishServerOnPlexOnlineKey": False,
}
# Per library: "Enable video preview thumbnails" off (movie and TV libraries).
PLEX_LIBRARY_PREFS = {
    "movie": {"enableBIFGeneration": False},
    "show": {"enableBIFGeneration": False},
}

PLEX_LIBRARIES = {
    "radarr": ("Movies", "movie", "tv.plex.agents.movie", "Plex Movie"),
    "sonarr": ("TV Shows", "show", "tv.plex.agents.series", "Plex TV Series"),
    "lidarr": ("Music", "artist", "tv.plex.agents.music", "Plex Music"),
}

STATUSES = ("done", "todo", "manual", "skip", "error")


@dataclass
class Task:
    id: str
    app: str
    title: str
    check: Callable[[], tuple[str, str]]
    apply: Callable[[], None] | None = None
    status: str = "todo"
    detail: str = ""

    def refresh(self) -> Task:
        try:
            self.status, self.detail = self.check()
        except SetupError as error:
            self.status, self.detail = "error", str(error)
        except Exception as error:  # one broken check must not take the others down
            self.status, self.detail = "error", f"{type(error).__name__}: {error}"
        return self

    def as_dict(self) -> dict[str, str]:
        return {
            "id": self.id,
            "app": self.app,
            "title": self.title,
            "status": self.status,
            "detail": self.detail,
            "automatic": "yes" if self.apply else "no",
        }


@dataclass
class SetupContext:
    found: Discovery
    transport: Transport | None = None
    ensure_dir: Callable[[Path], None] | None = None
    dir_exists: Callable[[Path], bool] = Path.is_dir
    log_reader: Callable[[str], str] | None = None
    container_reader: Callable[[str, str], str] | None = None
    unit_dir: Path = Path("/etc/systemd/system")
    systemctl: Callable[..., tuple[int, str]] | None = None
    appdata: Path = Path("/opt")
    # Restarts a container, for an app that reads its config only when it starts.
    restart: Callable[[str], None] | None = None
    _qbit_cookie: str = field(default="", repr=False)
    _sab_servers: dict[str, int] = field(default_factory=dict, repr=False)

    # -- clients -----------------------------------------------------------
    def arr(self, service: Service) -> Client:
        return arr_client(service, self.transport)

    def plex(self, service: Service) -> Client:
        return Client(
            service.host_url,
            headers={"X-Plex-Token": self.found.plex_token},
            transport=self.transport,
            name=service.name,
        )

    def qbit_login(self, service: Service, user: str, password: str) -> tuple[str, int]:
        """Log in; returns the session cookie (empty when refused) and the HTTP status."""
        client = Client(service.host_url, transport=self.transport, name=service.name)
        response = client.request(
            "POST",
            "/api/v2/auth/login",
            form={"username": user, "password": password},
            headers={"Referer": service.host_url},
            ok=(200, 204, 401, 403),
        )
        if response.status == 403:
            raise SetupError(
                f"{service.name}: this server's address is banned after too many failed "
                "logins; restart qBittorrent to lift the ban"
            )
        cookie = session_cookie(response.headers.get("set-cookie", ""))
        # qBittorrent answers "200 Ok." up to 5.0 and "204 No Content" from 5.1 on success;
        # a failed login is "200 Fails." on older versions and 401 on newer ones.
        succeeded = response.status == 204 or (response.status == 200 and "Ok" in response.text)
        if not succeeded:
            cookie = ""
        return cookie, response.status

    def qbit_temporary_login(self, service: Service) -> tuple[str, str] | None:
        """qBittorrent's own user and temporary password, from its log, when it has no password.

        qBittorrent 4.6.1 and later invent a password on every start until one is
        set, and print it. Saltbox sets the login only when it creates the config,
        so an install interrupted at the wrong moment leaves qBittorrent here.
        """
        if self.log_reader is None:
            return None
        text = self.log_reader(service.name)
        passwords = TEMP_PASSWORD_RE.findall(text)
        if not passwords:
            return None
        users = TEMP_USER_RE.findall(text)
        return (users[-1] if users else "admin"), passwords[-1]

    def qbit(self, service: Service) -> Client:
        if not self._qbit_cookie:
            cookie, _status = self.qbit_login(service, self.found.user, self.found.password)
            if not cookie:
                raise QbitLoginError(
                    f"{service.name}: rejected user '{self.found.user}' with the password from "
                    "accounts.yml, so the other apps can't log in either"
                )
            self._qbit_cookie = cookie
        client = Client(service.host_url, transport=self.transport, name=service.name)
        client.headers["Cookie"] = self._qbit_cookie
        client.headers["Referer"] = service.host_url
        return client

    def sab(self, service: Service) -> Client:
        return SabClient(
            service.host_url, service.api_key, transport=self.transport, name=service.name
        )

    def sab_servers(self, service: Service) -> int:
        """How many Usenet servers SABnzbd has; categories are pointless without one."""
        if service.name not in self._sab_servers:
            data = self.sab(service).get(
                "/api", params={"mode": "get_config", "section": "servers", "output": "json"}
            )
            servers = ((data or {}).get("config") or {}).get("servers") or []
            self._sab_servers[service.name] = len(servers)
        return self._sab_servers[service.name]

    def make_dir(self, path: str) -> None:
        if self.ensure_dir is not None:
            self.ensure_dir(Path(path))


class QbitLoginError(SetupError):
    """qBittorrent refused the accounts.yml login."""


TEMP_PASSWORD_RE = re.compile(r"temporary password is provided for this session:\s*(\S+)", re.I)
TEMP_USER_RE = re.compile(r"administrator username is:\s*(\S+)", re.I)


class SabClient(Client):
    """SABnzbd's API takes the key as a query parameter on every call."""

    def __init__(self, base_url: str, api_key: str, **kwargs: Any):
        super().__init__(base_url, **kwargs)
        self.api_key = api_key

    def request(self, method: str, path: str, **kwargs: Any) -> Response:
        params = {**(kwargs.pop("params", None) or {}), "apikey": self.api_key}
        response = super().request(method, path, params=params, **kwargs)
        data = response.json()
        if isinstance(data, dict) and data.get("status") is False:
            raise SetupError(f"{self.name}: {data.get('error') or 'request refused'}")
        return response


# -- helpers -----------------------------------------------------------------
def session_cookie(header: str) -> str:
    """The qBittorrent session cookie (``SID`` or a renamed one) from Set-Cookie lines."""
    pairs = [line.split(";", 1)[0].strip() for line in header.splitlines() if "=" in line]
    for pair in pairs:
        if "sid" in pair.split("=", 1)[0].lower():
            return pair
    return pairs[0] if pairs else ""


def schema_item(client: Client, resource: str, implementation: str) -> dict[str, Any]:
    for item in client.get(f"/{resource}/schema") or []:
        if str(item.get("implementation", "")).lower() == implementation.lower():
            return item
    raise SetupError(f"{client.name}: no '{implementation}' option in {resource}")


def set_fields(item: dict[str, Any], values: dict[str, Any]) -> None:
    for entry in item.get("fields", []):
        if entry.get("name") in values:
            entry["value"] = values[entry["name"]]


def field_value(item: dict[str, Any], name: str) -> Any:
    for entry in item.get("fields", []):
        if entry.get("name") == name:
            return entry.get("value")
    return None


def category_fields(item: dict[str, Any], category: str) -> dict[str, str]:
    """Every '...Category' field except the post-import ones, set to ``category``."""
    return {
        entry["name"]: category
        for entry in item.get("fields", [])
        if str(entry.get("name", "")).lower().endswith("category")
        and "imported" not in str(entry.get("name", "")).lower()
    }


def same_path(a: str, b: str) -> bool:
    return a.rstrip("/") == b.rstrip("/")


# -- tasks -------------------------------------------------------------------
def qbit_login_task(ctx: SetupContext, qbit: Service) -> Task:
    user, password = ctx.found.user, ctx.found.password

    def check() -> tuple[str, str]:
        cookie, _status = ctx.qbit_login(qbit, user, password)
        if cookie:
            ctx._qbit_cookie = cookie
            return "done", f"logs in as {user} with the accounts.yml password"
        if ctx.qbit_temporary_login(qbit):
            return (
                "todo",
                "qBittorrent is still on its own temporary 'admin' password; will set its "
                f"login to {user} and the accounts.yml password",
            )
        return (
            "error",
            f"rejected user '{user}' with the password from accounts.yml. If you changed "
            "qBittorrent's login in its web UI, set it back to that user and password",
        )

    def apply() -> None:
        temporary = ctx.qbit_temporary_login(qbit)
        if not temporary:
            raise SetupError(
                f"{qbit.name}: no temporary password in its log; restart it with "
                f"'sudo docker restart {qbit.name}' and try again"
            )
        cookie, _status = ctx.qbit_login(qbit, *temporary)
        if not cookie:
            raise SetupError(
                f"{qbit.name}: the temporary password from its log was refused; restart it "
                f"with 'sudo docker restart {qbit.name}' and try again"
            )
        client = Client(qbit.host_url, transport=ctx.transport, name=qbit.name)
        client.headers.update(Cookie=cookie, Referer=qbit.host_url)
        client.request(
            "POST",
            "/api/v2/app/setPreferences",
            form={"json": json.dumps({"web_ui_username": user, "web_ui_password": password})},
        )
        ctx._qbit_cookie = ""

    return Task(f"{qbit.name}:login", "qBittorrent", "Login", check, apply)


def qbit_vpn_port_task(ctx: SetupContext, qbit: Service) -> Task:
    gluetun = ctx.found.qbit_vpn

    def current_port() -> int | None:
        reader = ctx.container_reader or vpnport.docker_cat
        return vpnport.forwarded_port(gluetun, reader, ctx.log_reader)

    def check() -> tuple[str, str]:
        port = current_port()
        if port is None:
            return (
                "skip",
                f"{gluetun} hasn't reported a forwarded port. Check that "
                'gluetun_vpn_port_forwarding is "on" and the server supports P2P',
            )
        try:
            client = ctx.qbit(qbit)
        except QbitLoginError:
            return "todo", "waits for the qBittorrent login"
        listening = (client.get("/api/v2/app/preferences") or {}).get("listen_port")
        if listening == port:
            return "done", f"listens on the VPN's forwarded port {port}"
        return "todo", f"will listen on the VPN's forwarded port {port} (now {listening})"

    def apply() -> None:
        port = current_port()
        if port is None:
            raise SetupError(f"{gluetun}: no forwarded port to use yet")
        ctx.qbit(qbit).request(
            "POST",
            "/api/v2/app/setPreferences",
            form={"json": json.dumps({"listen_port": port, "random_port": False, "upnp": False})},
        )

    return Task(f"{qbit.name}:vpnport", "qBittorrent", "VPN port", check, apply)


def port_timer_task(ctx: SetupContext) -> Task:
    systemctl = ctx.systemctl or vpnport.default_systemctl

    def check() -> tuple[str, str]:
        if vpnport.timer_installed(ctx.unit_dir, systemctl):
            return "done", f"re-checked every {vpnport.INTERVAL}"
        return "todo", f"will re-check the port every {vpnport.INTERVAL}, as it changes"

    def apply() -> None:
        try:
            vpnport.install_timer(ctx.unit_dir, systemctl)
        except (OSError, RuntimeError) as error:
            raise SetupError(f"port sync timer: {error}") from error

    return Task("portsync:timer", "qBittorrent", "Keep VPN port in sync", check, apply)


def qbit_folders_task(ctx: SetupContext, qbit: Service) -> Task:
    def check() -> tuple[str, str]:
        try:
            client = ctx.qbit(qbit)
        except QbitLoginError:
            return "todo", "waits for the qBittorrent login"
        prefs = client.get("/api/v2/app/preferences") or {}
        if same_path(str(prefs.get("save_path", "")), QBIT_PREFERENCES["save_path"]):
            return "done", f"saves to {QBIT_PREFERENCES['save_path']}"
        return "todo", f"currently saves to {prefs.get('save_path') or 'the image default'}"

    def apply() -> None:
        for sub in ("completed", "incoming", "torrents"):
            ctx.make_dir(f"{TORRENTS}/{sub}")
        ctx.qbit(qbit).request(
            "POST", "/api/v2/app/setPreferences", form={"json": json.dumps(QBIT_PREFERENCES)}
        )

    return Task(f"{qbit.name}:folders", "qBittorrent", "Download folders", check, apply)


def root_folder_task(ctx: SetupContext, arr: Service) -> Task:
    folder = root_folder_for(arr) or ""
    title = "Root folder"

    def check() -> tuple[str, str]:
        if not folder:
            return "manual", f"pick a root folder for {arr.name} yourself"
        folders = ctx.arr(arr).get("/rootfolder") or []
        if any(same_path(str(f.get("path", "")), folder) for f in folders):
            return "done", folder
        return "todo", f"will add {folder}"

    def apply() -> None:
        ctx.make_dir(folder)
        client = ctx.arr(arr)
        body: dict[str, Any] = {"path": folder}
        if arr.role == "lidarr":
            quality = client.get("/qualityprofile") or []
            metadata = client.get("/metadataprofile") or []
            if not quality or not metadata:
                raise SetupError(f"{arr.name}: no quality or metadata profile to use")
            body.update(
                name=ROOT_FOLDERS["lidarr"],
                defaultQualityProfileId=quality[0]["id"],
                defaultMetadataProfileId=metadata[0]["id"],
                defaultMonitorOption="all",
                defaultNewItemMonitorOption="all",
                defaultTags=[],
            )
        client.post("/rootfolder", body)

    return Task(f"{arr.name}:rootfolder", arr.role.capitalize(), title, check, apply)


def download_client_task(
    ctx: SetupContext,
    app: Service,
    client_service: Service,
    *,
    implementation: str,
    label: str,
    category: str,
    values: dict[str, Any],
    requires: Callable[[], tuple[str, str] | None] | None = None,
) -> Task:
    def check() -> tuple[str, str]:
        blocked = requires() if requires else None
        if blocked:
            return blocked
        existing = ctx.arr(app).get("/downloadclient") or []
        for item in existing:
            if str(item.get("implementation", "")).lower() == implementation.lower():
                return "done", f"{item.get('name', label)} is set up"
        return "todo", f"will add {label} with category '{category}'"

    def apply() -> None:
        client = ctx.arr(app)
        item = schema_item(client, "downloadclient", implementation)
        set_fields(item, {**values, **category_fields(item, category)})
        item.update(name=label, enable=True, priority=1, tags=[])
        for key in ("removeCompletedDownloads", "removeFailedDownloads"):
            if key in item:
                item[key] = True
        client.post("/downloadclient", item)

    return Task(
        f"{app.name}:{client_service.name}",
        app.role.capitalize(),
        f"{label} downloads",
        check,
        apply,
    )


def autoscan_task(ctx: SetupContext, arr: Service, autoscan: Service) -> Task:
    url = f"{autoscan.url}/triggers/{arr.name}"

    def check() -> tuple[str, str]:
        for item in ctx.arr(arr).get("/notification") or []:
            if str(item.get("implementation", "")).lower() == "webhook" and "autoscan" in str(
                field_value(item, "url") or ""
            ):
                return "done", "Autoscan is notified of new files"
        return "todo", f"will add a webhook to {url}"

    def apply() -> None:
        client = ctx.arr(arr)
        item = schema_item(client, "notification", "Webhook")
        set_fields(
            item,
            {"url": url, "method": 1, "username": ctx.found.user, "password": ctx.found.password},
        )
        for key, value in list(item.items()):
            if key.startswith("on") and isinstance(value, bool):
                supported = item.get("supports" + key[0].upper() + key[1:], True)
                item[key] = key in AUTOSCAN_EVENTS and bool(supported)
        item.update(name="Autoscan", tags=[])
        client.post("/notification", item)

    return Task(f"{arr.name}:autoscan", arr.role.capitalize(), "Autoscan webhook", check, apply)


def autoscan_triggers(text: str, role: str) -> list[str]:
    """The trigger names Autoscan's config has for an app role (``triggers.radarr``)."""
    yamlio.check_app_text(text)
    data = yamlio.load_plain_text(text) or {}
    triggers = data.get("triggers") if isinstance(data, dict) else None
    entries = triggers.get(role) if isinstance(triggers, dict) else None
    return [str(e.get("name")) for e in entries or [] if isinstance(e, dict)]


def add_autoscan_trigger(text: str, role: str, name: str) -> str:
    """``text`` with a trigger for ``name`` at the role's priority; the rest of the file,
    comments included, is kept. Path rewrites are not copied: they name the first
    instance's folders."""
    yamlio.check_app_text(text)
    data = yamlio.load_text(text)
    triggers = data.get("triggers") if data is not None else None
    if triggers is None:
        raise SetupError("Autoscan's config has no triggers section to add to")
    entries = triggers.get(role)
    priority = 2
    if entries:
        first = entries[0]
        priority = first.get("priority", priority) if isinstance(first, dict) else priority
    entry = yamlio.load_text(f"name: {name}\npriority: {int(priority)}\n")
    if entries is None:
        triggers[role] = yamlio.load_text(f"- name: {name}\n  priority: {int(priority)}\n")
    else:
        entries.append(entry)
    return yamlio.dump_text(data)


def autoscan_trigger_task(ctx: SetupContext, arr: Service, autoscan: Service) -> Task:
    """Autoscan answers only the triggers its config lists, and Saltbox writes that config
    once, when Autoscan is first installed: an instance added later has none."""
    folder = ctx.appdata / autoscan.name

    def read() -> str | None:
        return safefs.read_text_or_none(folder / "config.yml", base=ctx.appdata)

    def check() -> tuple[str, str]:
        text = read()
        if text is None:
            return "done", "Saltbox writes Autoscan's config with every instance"
        if arr.name in autoscan_triggers(text, arr.role):
            return "done", f"Autoscan listens for {arr.name}"
        return "todo", f"will add a {arr.name} trigger to Autoscan's config and restart Autoscan"

    def apply() -> None:
        with safefs.open_dir(folder) as directory:
            text = safefs.read_text("config.yml", dir_fd=directory)
            if arr.name in autoscan_triggers(text, arr.role):
                return
            changed = add_autoscan_trigger(text, arr.role, arr.name)
            info = os.stat("config.yml", dir_fd=directory, follow_symlinks=False)
            safefs.replace_file(
                directory,
                "config.yml",
                changed.encode("utf-8"),
                mode=info.st_mode & 0o777,
                owner=(info.st_uid, info.st_gid),
            )
        if ctx.restart is not None:
            ctx.restart(autoscan.name)  # it reads its config when it starts

    return Task(f"{arr.name}:autoscan-trigger", "Autoscan", f"Trigger for {arr.name}", check, apply)


def prowlarr_app_task(ctx: SetupContext, prowlarr: Service, arr: Service) -> Task:
    implementation = arr.role.capitalize()

    def check() -> tuple[str, str]:
        for item in ctx.arr(prowlarr).get("/applications") or []:
            if str(item.get("implementation", "")).lower() == arr.role and same_path(
                str(field_value(item, "baseUrl") or ""), arr.url
            ):
                return "done", f"indexers sync to {arr.name}"
        return "todo", f"will sync indexers to {arr.name}"

    def apply() -> None:
        if not arr.api_key:
            raise SetupError(f"{arr.name}: API key not found in its config.xml")
        client = ctx.arr(prowlarr)
        item = schema_item(client, "applications", implementation)
        set_fields(item, {"prowlarrUrl": prowlarr.url, "baseUrl": arr.url, "apiKey": arr.api_key})
        item.update(name=arr.name.capitalize(), syncLevel="fullSync", tags=[])
        client.post("/applications", item)

    return Task(
        f"{prowlarr.name}:{arr.name}", "Prowlarr", f"Sync to {arr.name.capitalize()}", check, apply
    )


FLARESOLVERR_TAG = "flaresolverr"


def prowlarr_flaresolverr_task(ctx: SetupContext, prowlarr: Service, solver: Service) -> Task:
    """Prowlarr sends indexers tagged ``flaresolverr`` through FlareSolverr.

    Running FlareSolverr does nothing on its own: Prowlarr needs it as an indexer
    proxy, and only uses it for indexers carrying the proxy's tag.
    """
    address = f"{solver.url}/"

    def tag_id(client: Client) -> int | None:
        for tag in client.get("/tag") or []:
            if str(tag.get("label", "")).lower() == FLARESOLVERR_TAG:
                return int(tag["id"])
        return None

    def tagged_indexers(client: Client, tag: int | None) -> list[str]:
        if tag is None:
            return []
        return [
            str(i.get("name", ""))
            for i in client.get("/indexer") or []
            if tag in (i.get("tags") or [])
        ]

    def check() -> tuple[str, str]:
        client = ctx.arr(prowlarr)
        for proxy in client.get("/indexerProxy") or []:
            if str(proxy.get("implementation", "")).lower() == "flaresolverr":
                tag = tag_id(client)
                tagged = tagged_indexers(client, tag)
                hint = (
                    f"Indexers using it: {', '.join(tagged)}."
                    if tagged
                    else "No indexer uses it yet."
                )
                return (
                    "done",
                    f"FlareSolverr at {field_value(proxy, 'host') or address}. {hint} Give an "
                    f"indexer blocked by Cloudflare the '{FLARESOLVERR_TAG}' tag (Indexers, edit, "
                    "Tags) to send it through FlareSolverr.",
                )
        return "todo", f"will add FlareSolverr ({address}) as Prowlarr's indexer proxy"

    def apply() -> None:
        client = ctx.arr(prowlarr)
        tag = tag_id(client)
        if tag is None:
            tag = int(client.post("/tag", {"label": FLARESOLVERR_TAG})["id"])
        item = schema_item(client, "indexerProxy", "FlareSolverr")
        set_fields(item, {"host": address, "requestTimeout": 60})
        item.update(name="FlareSolverr", tags=[tag])
        client.post("/indexerProxy", item)

    return Task(f"{prowlarr.name}:flaresolverr", "Prowlarr", "FlareSolverr", check, apply)


def plex_library_task(
    ctx: SetupContext, plex: Service, role: str, instance: Service | None = None
) -> Task:
    """A Plex library on a role's folder; one of its own for a 4K or anime instance."""
    title_name, kind, agent, scanner = PLEX_LIBRARIES[role]
    folder = f"{MEDIA_ROOT}/{ROOT_FOLDERS[role]}"
    task_id = f"{plex.name}:{role}"
    if instance is not None:
        title_name = ANIME_LIBRARY if instance.name == ANIME else f"{title_name} 4K"
        folder = root_folder_for(instance) or folder
        task_id = f"{plex.name}:{instance.name}"
    wanted_prefs = PLEX_LIBRARY_PREFS.get(kind, {})

    def sections() -> list[dict[str, Any]]:
        data = ctx.plex(plex).get("/library/sections") or {}
        return list((data.get("MediaContainer") or {}).get("Directory") or [])

    def section() -> dict[str, Any] | None:
        for item in sections():
            for location in item.get("Location") or []:
                if same_path(str(location.get("path", "")), folder):
                    return item
        return None

    def current_prefs(key: str) -> dict[str, Any]:
        return plex_settings(ctx.plex(plex).get(f"/library/sections/{key}/prefs"))

    def pref_changes(key: str) -> dict[str, Any]:
        if not wanted_prefs:
            return {}
        return plex_differences(current_prefs(key), wanted_prefs)

    def check() -> tuple[str, str]:
        if not ctx.found.plex_token:
            return "manual", "no Plex token found; add the library in Plex yourself"
        found = section()
        if found is None:
            return "todo", f"will add '{title_name}' on {folder} and scan it"
        changes = pref_changes(str(found.get("key")))
        if changes:
            reported = ", ".join(
                f"{k}={current_prefs(str(found.get('key'))).get(k)!r}" for k in changes
            )
            return (
                "todo",
                f"'{found.get('title')}': will turn off video preview thumbnails "
                f"(Plex reports {reported})",
            )
        return "done", f"'{found.get('title')}' uses {folder}"

    def apply() -> None:
        client = ctx.plex(plex)
        found = section()
        if found is None:
            params = {
                "name": title_name,
                "type": kind,
                "agent": agent,
                "scanner": scanner,
                "language": "en-US",
                "location": folder,
            }
            params.update({f"prefs[{k}]": plex_value(v) for k, v in wanted_prefs.items()})
            client.request("POST", "/library/sections", params=params)
            found = section()
            if found is None:
                raise SetupError(f"{plex.name}: the '{title_name}' library was not created")
            # Autoscan only updates libraries that have been scanned once.
            client.request("GET", f"/library/sections/{found.get('key')}/refresh")
        changes = pref_changes(str(found.get("key")))
        if changes:
            # What Plex's own "Edit library" sends: the library, its agent and prefs[...].
            params = {"agent": str(found.get("agent") or agent)}
            params.update({f"prefs[{k}]": plex_value(v) for k, v in changes.items()})
            client.request("PUT", f"/library/sections/{found.get('key')}", params=params)

    return Task(task_id, "Plex", f"{title_name} library", check, apply)


def plex_sharing_task(plex: Service, instance: Service) -> Task:
    """Who gets the 4K library is Plex's sharing, set per friend on plex.tv: a step to do."""
    title = f"{PLEX_LIBRARIES[instance.role][0]} 4K"
    return manual_task(
        f"{plex.name}:{instance.name}:sharing",
        "Plex",
        f"Who sees {title}",
        f"Share '{title}' only with people who watch on a 4K screen with a fast connection; "
        "everyone else should get the 1080p library, which plays without converting. In Plex: "
        "Settings, Manage Library Access, then each person's libraries.",
    )


def sab_blocker(ctx: SetupContext, sab: Service) -> tuple[str, str] | None:
    if ctx.sab_servers(sab) == 0:
        return "skip", "skipped: SABnzbd has no Usenet server yet"
    return None


def sab_folders(config: dict[str, Any], categories: list[str]) -> list[Path]:
    """Where SABnzbd puts the finished downloads of ``categories``, as Sonarr and Radarr work
    it out: the category's folder inside the complete folder.

    Only folders under /mnt, which Saltbox mounts at the same path in every container; any
    other path means something else inside the container than on the server.
    """
    complete = str((config.get("misc") or {}).get("complete_dir") or "")
    if not complete.startswith("/mnt/"):
        return []
    dirs = {
        str(c.get("name", "")).lower(): str(c.get("dir") or "").rstrip("*")
        for c in config.get("categories") or []
    }
    paths = [Path(os.path.normpath(Path(complete, dirs.get(c.lower(), c)))) for c in categories]
    return [path for path in dict.fromkeys(paths) if path.is_relative_to("/mnt")]


def sab_categories_task(ctx: SetupContext, sab: Service, categories: list[str]) -> Task:
    """A category per app, and its folder. SABnzbd makes the folder only when the category's
    first download finishes, and until then Sonarr and Radarr report "this directory does
    not appear to exist inside the container"."""

    def absent_folders() -> list[Path]:
        data = ctx.sab(sab).get("/api", params={"mode": "get_config", "output": "json"}) or {}
        folders = sab_folders(data.get("config") or {}, categories)
        return [folder for folder in folders if not ctx.dir_exists(folder)]

    def missing() -> list[str]:
        data = ctx.sab(sab).get("/api", params={"mode": "get_cats", "output": "json"}) or {}
        have = {str(c).lower() for c in data.get("categories") or []}
        return [c for c in categories if c.lower() not in have]

    def check() -> tuple[str, str]:
        if sab_blocker(ctx, sab):
            return (
                "skip",
                "SABnzbd has no Usenet server. Add your provider in SABnzbd and run this "
                "again, or ignore it if you don't use Usenet",
            )
        absent = missing()
        if absent:
            return "todo", f"will add categories {', '.join(absent)} and their folders"
        folders = absent_folders()
        if folders:
            return "todo", f"will create {', '.join(map(str, folders))}"
        return "done", f"categories {', '.join(categories)} and their folders exist"

    def apply() -> None:
        client = ctx.sab(sab)
        for category in missing():
            client.get(
                "/api",
                params={
                    "mode": "set_config",
                    "section": "categories",
                    "keyword": category,
                    "name": category,
                    "dir": category,
                    "output": "json",
                },
            )
        for folder in absent_folders():
            ctx.make_dir(str(folder))

    return Task(f"{sab.name}:categories", "SABnzbd", "Categories", check, apply)


def folder_seen_task(ctx: SetupContext, arr: Service, sab: Service) -> Task:
    """Clear an old "this directory does not appear to exist inside the container".

    Sonarr, Radarr and Lidarr look for SABnzbd's folder when they start, when a download
    client changes and every six hours, and keep showing the last answer in between. Once
    the folder is there, have the app look again; if it still can't see it, say so.
    """

    def folder() -> Path | None:
        data = ctx.sab(sab).get("/api", params={"mode": "get_config", "output": "json"}) or {}
        return next(iter(sab_folders(data.get("config") or {}, [arr.name])), None)

    def complains(path: Path) -> bool:
        # The whole path: "complete/radarr" is also the start of "complete/radarr4k".
        whole = re.compile(re.escape(str(path)) + r"(?![\w/-])")
        return any(
            item.get("source") == "RemotePathMappingCheck"
            and whole.search(str(item.get("message", "")))
            for item in ctx.arr(arr).get("/health") or []
        )

    def check() -> tuple[str, str]:
        blocked = sab_blocker(ctx, sab)
        if blocked:
            return blocked
        path = folder()
        if path is None:
            return "skip", "SABnzbd saves outside /mnt, so there is nothing to compare"
        if complains(path):
            return "todo", f"{arr.name} says {path} is missing; will have it look again"
        return "done", f"{arr.name} has no complaint about {path}"

    def apply() -> None:
        path = folder()
        if path is None or not ctx.dir_exists(path):
            raise SetupError(f"{path or 'the folder'} is not on the server yet")
        client = ctx.arr(arr)
        command = client.post("/command", {"name": "CheckHealth"})
        deadline = time.monotonic() + RECHECK_SECONDS
        while str(client.get(f"/command/{command['id']}").get("status")) in ("queued", "started"):
            if time.monotonic() > deadline:
                raise SetupError(f"{arr.name} is still checking; press Check again in a minute")
            time.sleep(0.5)
        if complains(path):
            raise SetupError(
                f"{path} is on the server, but {arr.name} can't see it. Restart {arr.name}, "
                "then run this again"
            )

    return Task(f"{arr.name}:sabfolder", arr.role.capitalize(), "SABnzbd folder", check, apply)


def differences(current: dict[str, Any], desired: dict[str, Any]) -> dict[str, Any]:
    """Desired values for keys the app has and that differ from what it has now."""
    return {
        key: value for key, value in desired.items() if key in current and current[key] != value
    }


def arr_settings_task(
    ctx: SetupContext, arr: Service, resource: str, desired: dict[str, Any], title: str
) -> Task:
    path = f"/config/{resource}"

    def check() -> tuple[str, str]:
        current = ctx.arr(arr).get(path) or {}
        changes = differences(current, desired)
        if not changes:
            return "done", "matches the Saltbox docs"
        return "todo", "will set " + ", ".join(sorted(changes))

    def apply() -> None:
        client = ctx.arr(arr)
        current = client.get(path) or {}
        current.update(differences(current, desired))
        client.put(f"{path}/{current.get('id', 1)}", current)

    return Task(f"{arr.name}:{resource}", arr.role.capitalize(), title, check, apply)


def usenet_first_task(ctx: SetupContext, arr: Service, sab: Service) -> Task:
    """Usenet before torrents: the app's default delay profile holds torrents back a while.

    Sonarr and Radarr rank releases by quality, then custom format score, and only then by
    protocol (``DownloadDecisionComparer.cs``). Fresh out of the box they already prefer
    Usenet at that last step, but take a torrent at once when it is posted first; the delay
    gives the NZB time to appear. A choice already made (torrents first, one protocol only,
    another delay) is left alone.
    """

    def default_profile() -> dict[str, Any]:
        for profile in ctx.arr(arr).get("/delayprofile") or []:
            if not profile.get("tags"):  # the others apply only to what carries their tag
                return profile
        raise SetupError(f"{arr.name}: no default delay profile")

    def check() -> tuple[str, str]:
        blocked = sab_blocker(ctx, sab)
        if blocked:
            return blocked
        profile = default_profile()
        if not profile.get("enableTorrent"):
            return "done", "uses only Usenet"
        if (
            not profile.get("enableUsenet")
            or str(profile.get("preferredProtocol")).lower() != "usenet"
        ):
            return "skip", (
                f"left alone: {arr.name} is set to take torrents first. To change it, choose "
                f"Prefer Usenet in {arr.name}, Settings, Profiles, Delay Profiles"
            )
        usenet, torrent = (int(profile.get(k) or 0) for k in ("usenetDelay", "torrentDelay"))
        if torrent > usenet:
            return "done", f"torrents wait {torrent} minutes for an NZB"
        return "todo", f"will make torrents wait {usenet + TORRENT_DELAY} minutes for an NZB"

    def apply() -> None:
        profile = default_profile()
        profile["torrentDelay"] = int(profile.get("usenetDelay") or 0) + TORRENT_DELAY
        ctx.arr(arr).put(f"/delayprofile/{profile['id']}", profile)

    return Task(f"{arr.name}:usenetfirst", arr.role.capitalize(), "Prefer Usenet", check, apply)


def plex_value(value: Any) -> str:
    """Plex reports booleans as true/false, 1/0 or "true"/"false"; compare them as 1/0."""
    if isinstance(value, bool):
        return "1" if value else "0"
    text = str(value).strip()
    if text.lower() in ("true", "false"):
        return "1" if text.lower() == "true" else "0"
    return text


def plex_settings(data: Any) -> dict[str, Any]:
    settings = ((data or {}).get("MediaContainer") or {}).get("Setting") or []
    return {str(s.get("id")): s.get("value") for s in settings if isinstance(s, dict)}


def plex_differences(current: dict[str, Any], desired: dict[str, Any]) -> dict[str, Any]:
    return {
        key: value
        for key, value in desired.items()
        if key in current and plex_value(current[key]) != plex_value(value)
    }


def plex_preferences_task(ctx: SetupContext, plex: Service) -> Task:
    def check() -> tuple[str, str]:
        if not ctx.found.plex_token:
            return "manual", "no Plex token found; set these in Plex's settings yourself"
        current = plex_settings(ctx.plex(plex).get("/:/prefs"))
        unknown = sorted(set(PLEX_PREFERENCES) - set(current))
        changes = plex_differences(current, PLEX_PREFERENCES)
        note = f" ({', '.join(unknown)} not in this Plex version)" if unknown else ""
        if not changes:
            return "done", "matches the Saltbox docs" + note
        return "todo", "will set " + ", ".join(sorted(changes)) + note

    def apply() -> None:
        client = ctx.plex(plex)
        changes = plex_differences(plex_settings(client.get("/:/prefs")), PLEX_PREFERENCES)
        if changes:
            client.request("PUT", "/:/prefs", params={k: plex_value(v) for k, v in changes.items()})

    return Task(f"{plex.name}:preferences", "Plex", "Server settings", check, apply)


def manual_task(task_id: str, app: str, title: str, text: str) -> Task:
    return Task(task_id, app, title, lambda: ("manual", text))


def bazarr_text(found: Discovery) -> str:
    lines = ["In Bazarr: Settings, then Sonarr and Radarr. Enable each and enter:"]
    for role in ("sonarr", "radarr"):
        service = found.first(role)
        if service:
            lines.append(
                f"{role.capitalize()}: address {service.name}, port {service.port}, "
                f"API key {service.api_key or '(see its Settings, General)'}"
            )
    lines.append("Then pick your subtitle languages and providers.")
    return "\n".join(lines)


def seerr_text(found: Discovery) -> str:
    """The Overseerr setup steps from the Saltbox docs, which Seerr's page points to."""
    lines = [
        "Open Seerr in your browser, then:",
        "1. Sign in with your Plex account.",
        "2. Click the refresh icon, pick your Plex server, Save Changes, then switch on the "
        "libraries to offer and click Continue.",
    ]
    step = 3
    for role, label in (("radarr", "Radarr"), ("sonarr", "Sonarr")):
        service = found.first(role)
        if service:
            folder = f"{MEDIA_ROOT}/{ROOT_FOLDERS[role]}"
            lines.append(
                f"{step}. Add {label} Server: tick Default server, hostname {service.name}, "
                f"port {service.port}, API key {service.api_key or '(see its Settings, General)'}, "
                f"click Test, then pick a quality, root folder {folder} and minimum availability."
            )
            step += 1
    lines.append(f"{step}. Finish Setup, then Settings, Users, Import Users From Plex.")
    return "\n".join(lines)


# -- steps done by hand, checked from the apps' own settings files -------------------
def _truthy(value: object) -> bool:
    # Only scalars are looked at: the file is the app's, and may hold anything.
    if isinstance(value, bool):
        return value
    return isinstance(value, str | int) and str(value).strip().lower() in {"true", "yes", "1"}


def read_bazarr_settings(directory: Path, base: Path | None = None) -> dict[str, Any] | None:
    """Bazarr's settings: config/config.yaml (Bazarr 1.4+) or config/config.ini (older)."""
    for candidate in ("config/config.yaml", "config.yaml", "data/config/config.yaml"):
        path = directory / candidate
        text = safefs.read_text_or_none(path, base=base)
        if text is not None:
            try:
                yamlio.check_app_text(text)
                data = yamlio.load_plain_text(text)
            except Exception:  # half-written by Bazarr: treat as not readable yet
                return None
            return data if isinstance(data, dict) else None
    for candidate in ("config/config.ini", "config.ini"):
        path = directory / candidate
        text = safefs.read_text_or_none(path, base=base)
        if text is not None:
            parser = configparser.ConfigParser(interpolation=None)
            try:
                parser.read_string(text)
            except configparser.Error:
                return None
            return {section: dict(parser.items(section)) for section in parser.sections()}
    return None


def bazarr_task(ctx: SetupContext, bazarr: Service) -> Task:
    """Bazarr linked to every installed Sonarr and Radarr, with a subtitle provider."""

    def check() -> tuple[str, str]:
        settings = read_bazarr_settings(ctx.appdata / bazarr.name, ctx.appdata)
        if settings is None:
            return "manual", f"Bazarr has not saved its settings yet.\n{bazarr_text(ctx.found)}"
        general = settings.get("general") or {}
        missing = []
        for role in ("sonarr", "radarr"):
            service = ctx.found.first(role)
            if service is None:
                continue
            section = settings.get(role) or {}
            if not _truthy(general.get(f"use_{role}")) or not section.get("apikey"):
                missing.append(f"{role.capitalize()} is not linked")
            elif service.api_key and str(section.get("apikey")) != service.api_key:
                missing.append(f"{role.capitalize()}'s API key in Bazarr is not {service.name}'s")
        providers = general.get("enabled_providers") or []
        if isinstance(providers, str):
            providers = [p for p in providers.strip("[]").replace("'", "").split(",") if p.strip()]
        if not providers:
            missing.append("no subtitle provider is enabled")
        if not missing:
            linked = [r.capitalize() for r in ("sonarr", "radarr") if ctx.found.first(r)]
            return (
                "done",
                f"linked to {' and '.join(linked)}, {len(providers)} subtitle provider(s)",
            )
        return "manual", "Still to do: " + "; ".join(missing) + ".\n" + bazarr_text(ctx.found)

    return Task("bazarr", "Bazarr", "Link apps", check)


def seerr_task(ctx: SetupContext, seerr: Service) -> Task:
    """Seerr set up: signed in, a Plex server with libraries, Sonarr and Radarr added."""

    def check() -> tuple[str, str]:
        path = ctx.appdata / seerr.name / "settings.json"
        try:
            settings = json.loads(safefs.read_text(path, base=ctx.appdata))
        except (OSError, ValueError, RecursionError):
            return "manual", seerr_text(ctx.found)
        missing = []
        if not _truthy((settings.get("public") or {}).get("initialized")):
            missing.append("the first-run setup is not finished")
        plex = settings.get("plex") or {}
        if not plex.get("ip"):
            missing.append("no Plex server is chosen")
        elif not any(lib.get("enabled") for lib in plex.get("libraries") or []):
            missing.append("no Plex library is switched on")
        for role in ("radarr", "sonarr"):
            if ctx.found.first(role) and not settings.get(role):
                missing.append(f"no {role.capitalize()} server is added")
        if not missing:
            return "done", "set up with Plex, " + " and ".join(
                r.capitalize() for r in ("radarr", "sonarr") if settings.get(r)
            )
        return "manual", "Still to do: " + "; ".join(missing) + ".\n" + seerr_text(ctx.found)

    return Task("seerr", "Seerr", "First run", check)


def seerr_4k_task(ctx: SetupContext, seerr: Service, arr: Service) -> Task:
    """Seerr sends 4K requests to the 4K instance: a server marked 4K, added in Seerr."""
    label = arr.role.capitalize()
    folder = root_folder_for(arr) or ""
    key = arr.api_key or "(see its Settings, General)"
    steps = (
        f"In Seerr: Settings, Services, Add {label} Server. Tick 4K Server and Default Server; "
        f"hostname {arr.name}, port {arr.port}, API key {key}; "
        f"click Test, then choose a 2160p quality profile, root folder {folder} and minimum "
        "availability, and save. Then, under Settings, Users, give the people who should be able "
        "to ask for 4K the Request 4K permission."
    )

    def check() -> tuple[str, str]:
        path = ctx.appdata / seerr.name / "settings.json"
        try:
            settings = json.loads(safefs.read_text(path, base=ctx.appdata))
        except (OSError, ValueError, RecursionError):
            return "manual", steps
        servers = settings.get(arr.role) if isinstance(settings, dict) else None
        for server in servers if isinstance(servers, list) else []:
            if not isinstance(server, dict) or not _truthy(server.get("is4k")):
                continue
            if str(server.get("hostname", "")).lower() == arr.name:
                return "done", f"4K requests go to {arr.name}"
            return "manual", (
                f"Seerr's 4K {label} server points at {server.get('hostname')}, not {arr.name}. "
                + steps
            )
        return "manual", steps

    return Task(f"seerr:{arr.name}", "Seerr", f"4K requests to {arr.name}", check)


def seerr_anime_task(ctx: SetupContext, seerr: Service) -> Task:
    """Seerr has to know the Anime library, or it never marks an anime request available.

    Which Sonarr a request goes to is not something Seerr can choose by anime: it sends
    every series to its default one (``resolveService`` in its source). The Anime page's
    "Move new anime by itself" takes it from there.
    """
    steps = (
        "In Seerr: Settings, Plex, Sync Libraries, then switch on Anime. Seerr sends every "
        "series request to its default Sonarr, anime included, so leave your first Sonarr as "
        "the default and, on Library, Anime here, turn on Move new anime by itself."
    )

    def check() -> tuple[str, str]:
        path = ctx.appdata / seerr.name / "settings.json"
        try:
            settings = json.loads(safefs.read_text(path, base=ctx.appdata))
        except (OSError, ValueError, RecursionError):
            return "manual", steps
        plex = settings.get("plex") if isinstance(settings, dict) else None
        libraries = plex.get("libraries") if isinstance(plex, dict) else None
        for library in libraries if isinstance(libraries, list) else []:
            if (
                isinstance(library, dict)
                and ANIME_LIBRARY.lower() in str(library.get("name", "")).lower()
                and _truthy(library.get("enabled"))
            ):
                return "done", f"Seerr looks in the '{library.get('name')}' library"
        return "manual", steps

    return Task(f"seerr:{ANIME}", "Seerr", "Anime requests", check)


# -- plan ----------------------------------------------------------------------
def build_tasks(ctx: SetupContext) -> list[Task]:
    found = ctx.found
    tasks: list[Task] = []
    qbit = found.first("qbittorrent")
    sab = found.first("sabnzbd")
    autoscan = found.first("autoscan")
    prowlarr = found.first("prowlarr")
    plex = found.first("plex")

    if qbit:
        tasks.append(qbit_login_task(ctx, qbit))
        tasks.append(qbit_folders_task(ctx, qbit))
        if found.qbit_vpn:
            tasks.append(qbit_vpn_port_task(ctx, qbit))
            tasks.append(port_timer_task(ctx))
    if sab and sab.api_key:
        categories = [arr.name for role in ARR_ROLES for arr in found.installed(role)]
        if categories:
            tasks.append(sab_categories_task(ctx, sab, categories))
    for role in ("sonarr", "radarr", "lidarr"):
        for arr in found.installed(role):
            if not arr.api_key:
                tasks.append(
                    manual_task(
                        f"{arr.name}:apikey",
                        role.capitalize(),
                        "API key",
                        f"no API key in /opt/{arr.name}/config.xml yet; open {arr.name} once "
                        "so it creates one, then check again",
                    )
                )
                continue
            tasks.append(root_folder_task(ctx, arr))
            if qbit:
                tasks.append(
                    download_client_task(
                        ctx,
                        arr,
                        qbit,
                        implementation="QBittorrent",
                        label="qBittorrent",
                        category=arr.name,
                        values={
                            "host": qbit.name,
                            "port": qbit.port,
                            "useSsl": False,
                            "username": found.user,
                            "password": found.password,
                        },
                    )
                )
            if sab and sab.api_key:
                tasks.append(
                    download_client_task(
                        ctx,
                        arr,
                        sab,
                        implementation="Sabnzbd",
                        label="SABnzbd",
                        category=arr.name,
                        values={
                            "host": sab.name,
                            "port": sab.port,
                            "useSsl": False,
                            "apiKey": sab.api_key,
                        },
                        requires=lambda sab=sab: sab_blocker(ctx, sab),
                    )
                )
                tasks.append(folder_seen_task(ctx, arr, sab))
                if qbit and role in ("sonarr", "radarr"):
                    tasks.append(usenet_first_task(ctx, arr, sab))
            if autoscan:
                tasks.append(autoscan_task(ctx, arr, autoscan))
                config = ctx.appdata / autoscan.name / "config.yml"
                if safefs.read_text_or_none(config, base=ctx.appdata) is not None:
                    tasks.append(autoscan_trigger_task(ctx, arr, autoscan))
            tasks.append(
                arr_settings_task(
                    ctx, arr, "mediamanagement", ARR_MEDIA_MANAGEMENT[role], "Media management"
                )
            )
            tasks.append(arr_settings_task(ctx, arr, "naming", ARR_NAMING[role], "Renaming"))
            tasks.append(
                arr_settings_task(
                    ctx, arr, "downloadclient", ARR_DOWNLOAD_HANDLING, "Download handling"
                )
            )
            tasks.append(arr_settings_task(ctx, arr, "host", ARR_GENERAL, "General"))
    if prowlarr and prowlarr.api_key:
        for role in ("sonarr", "radarr", "lidarr"):
            for arr in found.installed(role):
                if arr.api_key:
                    tasks.append(prowlarr_app_task(ctx, prowlarr, arr))
        solver = found.first("flaresolverr")
        if solver:
            tasks.append(prowlarr_flaresolverr_task(ctx, prowlarr, solver))
        if qbit:
            tasks.append(
                download_client_task(
                    ctx,
                    prowlarr,
                    qbit,
                    implementation="QBittorrent",
                    label="qBittorrent",
                    category="prowlarr",
                    values={
                        "host": qbit.name,
                        "port": qbit.port,
                        "useSsl": False,
                        "username": found.user,
                        "password": found.password,
                    },
                )
            )
    if plex:
        tasks.append(plex_preferences_task(ctx, plex))
        for role in ("radarr", "sonarr", "lidarr"):
            if found.installed(role):
                tasks.append(plex_library_task(ctx, plex, role))
            for arr in found.installed(role):
                if arr.name == f"{role}{FOURK}" and role in ("radarr", "sonarr"):
                    tasks.append(plex_library_task(ctx, plex, role, arr))
                    tasks.append(plex_sharing_task(plex, arr))
                elif arr.name == ANIME:
                    tasks.append(plex_library_task(ctx, plex, role, arr))
    bazarr, seerr = found.first("bazarr"), found.first("seerr")
    if bazarr:
        tasks.append(bazarr_task(ctx, bazarr))
    if seerr:
        tasks.append(seerr_task(ctx, seerr))
        for role in ("radarr", "sonarr"):
            for arr in found.installed(role):
                if arr.name == f"{role}{FOURK}":
                    tasks.append(seerr_4k_task(ctx, seerr, arr))
                elif arr.name == ANIME:
                    tasks.append(seerr_anime_task(ctx, seerr))
    return tasks


def check_all(tasks: list[Task]) -> list[Task]:
    return [task.refresh() for task in tasks]


def apply_all(tasks: list[Task], on_task: Callable[[Task], None] | None = None) -> list[Task]:
    """Apply every task still to do, in order, then re-check it."""
    for task in tasks:
        task.refresh()
        if task.status == "todo" and task.apply is not None:
            try:
                task.apply()
            except SetupError as error:
                task.status, task.detail = "error", str(error)
            except Exception as error:  # report it on this task and carry on with the rest
                task.status, task.detail = "error", f"{type(error).__name__}: {error}"
            else:
                task.refresh()
                if task.status == "todo":
                    task.status, task.detail = "error", f"still not set up: {task.detail}"
        if on_task:
            on_task(task)
    return tasks


def summarize(tasks: list[Task]) -> dict[str, int]:
    counts = dict.fromkeys(STATUSES, 0)
    for task in tasks:
        counts[task.status] = counts.get(task.status, 0) + 1
    return counts
