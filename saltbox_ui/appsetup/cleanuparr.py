"""Set up Cleanuparr: its login, the apps it watches, and what it does with stuck torrents.

Cleanuparr starts with nobody's login, no apps and every cleaner off. Its settings are
only reachable through its API, whose key is in ``users.db`` once the login exists.

What it is told to remove is kept small: a torrent from a public tracker that has not
moved for two hours, while the internet works. Private trackers can count a removed
torrent against you, so theirs are left alone, and so is every choice already made in
Cleanuparr itself.
"""

from __future__ import annotations

import sqlite3
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .. import safefs
from .discover import ARR_ROLES, Service
from .http import Client, SetupError
from .tasks import SetupContext, Task, sab_blocker

APP = "Cleanuparr"
# The version Cleanuparr's own settings page fills in for each app (arr-app-meta.ts).
ARR_VERSIONS = {"sonarr": 4, "radarr": 6, "lidarr": 3}
# How Cleanuparr shows a saved secret; sent back, it means "the one you have".
MASK = "\u2022" * 8
# It looks every five minutes (its default), so this many times in a row is two hours.
STUCK_STRIKES = 24
STUCK_RULE = {
    "name": "Stuck for 2 hours",
    "enabled": True,
    "maxStrikes": STUCK_STRIKES,
    "privacyType": "Public",
    "contentType": "All",
    "minCompletionPercentage": 0,
    "maxCompletionPercentage": 100,
    "resetStrikesOnProgress": True,
    "deletePrivateTorrentsFromClient": False,
    "changeCategory": False,
}
# The address Cleanuparr's docs suggest for telling an outage from a stuck torrent.
ONLINE_CHECK = "https://github.com"
DB_LIMIT = 32 * 1024 * 1024
DB_SECONDS = 2.0


def _read_user(path: Path) -> tuple[Any, ...] | None:
    """The key's row from a database whose content, structure included, is the app's to
    choose: only from a plain table (a view can be a query that never ends), and with
    limits on how long it may take and how large a value may be."""
    database = sqlite3.connect(path)
    try:
        database.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 1024 * 1024)
        deadline = time.monotonic() + DB_SECONDS
        database.set_progress_handler(lambda: time.monotonic() > deadline, 10_000)
        database.execute("PRAGMA trusted_schema = OFF")
        plain = database.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'users' COLLATE NOCASE"
            " AND sql LIKE 'CREATE TABLE%'"
        ).fetchone()
        if plain is None:
            return None
        return database.execute("SELECT api_key FROM users WHERE setup_completed = 1").fetchone()
    finally:
        database.close()


def read_api_key(folder: Path, base: Path) -> str:
    """The API key of a Cleanuparr whose login is set up; empty when there is none.

    The database belongs to the app and is in use, so its two files are read without
    following links and opened as a copy: nothing is written, or locked, in the folder.
    """
    for _attempt in range(3):  # Cleanuparr may tidy one file into the other in between
        try:
            with tempfile.TemporaryDirectory(prefix="saltbox-ui-") as tmp:
                copy = Path(tmp) / "users.db"
                copy.write_bytes(safefs.read_bytes(folder / "users.db", limit=DB_LIMIT, base=base))
                try:
                    recent = safefs.read_bytes(folder / "users.db-wal", limit=DB_LIMIT, base=base)
                except FileNotFoundError:
                    recent = b""
                if recent:
                    copy.with_name("users.db-wal").write_bytes(recent)
                row = _read_user(copy)
        except sqlite3.Error:
            continue
        except OSError:
            return ""
        key = str(row[0]) if row else ""
        if len(key) == 64 and all(c in "0123456789abcdef" for c in key):
            return key
    return ""


def address(url: Any) -> str:
    """``host:port`` of a URL, to tell whether two entries are the same app."""
    try:
        parts = urlsplit(str(url or ""))
        return f"{parts.hostname}:{parts.port or (443 if parts.scheme == 'https' else 80)}"
    except ValueError:
        return ""


class Cleanuparr:
    def __init__(self, ctx: SetupContext, service: Service):
        self.ctx = ctx
        self.service = service

    def key(self) -> str:
        return read_api_key(self.ctx.appdata / self.service.name, self.ctx.appdata)

    def client(self, *, login: bool = True) -> Client:
        headers = {}
        if login:
            key = self.key()
            if not key:
                raise SetupError(f"{self.service.name} has no login yet")
            headers["X-Api-Key"] = key
        return Client(
            self.service.host_url,
            headers=headers,
            transport=self.ctx.transport,
            name=self.service.name,
        )

    def login_fits(self) -> bool:
        """Cleanuparr's own limits (CreateAccountRequest.cs)."""
        found = self.ctx.found
        return 3 <= len(found.user) <= 50 and 8 <= len(found.password) <= 128

    # -- the steps -----------------------------------------------------------
    def login_task(self) -> Task:
        ctx, name = self.ctx, self.service.name

        def check() -> tuple[str, str]:
            status = self.client(login=False).get("/api/auth/status") or {}
            if status.get("setupCompleted"):
                if self.key():
                    return "done", "has a login"
                return "error", f"has a login, but its key can't be read from {name}'s users.db"
            if not self.login_fits():
                return "manual", (
                    f"Open {name} and create a login (it wants a name of 3 to 50 characters "
                    "and a password of 8 to 128, which yours in accounts.yml isn't), then "
                    "run this again"
                )
            return "todo", f"will create the login {ctx.found.user} with the accounts.yml password"

        def apply() -> None:
            client = self.client(login=False)
            created = client.request(
                "POST",
                "/api/auth/setup/account",
                json_body={"username": ctx.found.user, "password": ctx.found.password},
                ok=(200, 201, 409),
            )
            if created.status == 409:
                raise SetupError(
                    f"someone started creating a login in {name}; open it and finish, then "
                    "run this again"
                )
            client.post("/api/auth/setup/complete")

        return Task(f"{name}:login", APP, "Login", check, apply)

    def step(
        self,
        ident: str,
        title: str,
        plan: str,
        check: Callable[[], tuple[str, str]],
        apply: Callable[[], None],
    ) -> Task:
        """A step that needs the login; until that exists, it says what it will do."""

        def checked() -> tuple[str, str]:
            if self.key():
                return check()
            return ("todo", plan) if self.login_fits() else ("skip", "waits for a login")

        return Task(f"{self.service.name}:{ident}", APP, title, checked, apply)

    def app_task(self, arr: Service) -> Task:
        resource = f"/api/configuration/{arr.role}"

        def body(entry: dict[str, Any]) -> dict[str, Any]:
            return {
                "enabled": True,
                "name": entry.get("name") or arr.name,
                "url": arr.url,
                "apiKey": arr.api_key,
                "version": entry.get("version") or ARR_VERSIONS[arr.role],
                "externalUrl": entry.get("externalUrl"),
            }

        def entries() -> list[dict[str, Any]]:
            return (self.client().get(resource) or {}).get("instances") or []

        def reachable(entry: dict[str, Any]) -> None:
            self.ctx.arr(arr).get("/health")  # its own trouble is not Cleanuparr's
            self.client().post(
                f"{resource}/instances/test",
                {
                    "url": entry["url"],
                    "apiKey": MASK,
                    "version": entry.get("version") or ARR_VERSIONS[arr.role],
                    "instanceId": entry["id"],
                },
            )

        return self.connection(
            arr, entries, reachable, f"{resource}/instances", body, lambda entry: entry.get("url")
        )

    def download_client_task(self, service: Service) -> Task:
        resource = "/api/configuration/download_client"
        qbit = service.role == "qbittorrent"
        kind = "qBittorrent" if qbit else "Sabnzbd"
        found = self.ctx.found
        login = (
            {"username": found.user, "password": found.password, "apiKey": None}
            if qbit
            else {"username": None, "password": None, "apiKey": service.api_key}
        )

        def body(entry: dict[str, Any]) -> dict[str, Any]:
            kept = {key: value for key, value in entry.items() if key not in ("id", "type")}
            return {
                "name": service.name,
                **kept,
                "enabled": True,
                "typeName": kind,
                "host": service.url,
                **login,
            }

        def entries() -> list[dict[str, Any]]:
            clients = (self.client().get(resource) or {}).get("clients") or []
            return [client for client in clients if client.get("typeName") == kind]

        def reachable(entry: dict[str, Any]) -> None:
            fields = ("typeName", "host", "username", "password", "apiKey", "urlBase")
            extra = ("httpAuthType", "httpAuthUsername", "httpAuthPassword")
            tested = {key: entry[key] for key in (*fields, *extra) if entry.get(key) is not None}
            self.client().post(f"{resource}/test", {**tested, "clientId": entry["id"]})

        def ready() -> tuple[str, str] | None:
            if qbit:
                # Too many wrong passwords and qBittorrent bans the address they come from,
                # so Cleanuparr only gets a login that was just seen to work.
                self.ctx.qbit(service)
                return None
            return sab_blocker(self.ctx, service)

        return self.connection(
            service,
            entries,
            reachable,
            resource,
            body,
            lambda entry: entry.get("host"),
            ready=ready,
        )

    def connection(
        self,
        service: Service,
        entries: Callable[[], list[dict[str, Any]]],
        reachable: Callable[[dict[str, Any]], None],
        path: str,
        body: Callable[[dict[str, Any]], dict[str, Any]],
        url_of: Callable[[dict[str, Any]], Any],
        ready: Callable[[], tuple[str, str] | None] = lambda: None,
    ) -> Task:
        def current() -> dict[str, Any] | None:
            listed = entries()
            for entry in listed:
                if address(url_of(entry)) == address(service.url):
                    return entry
            for entry in listed:
                if str(entry.get("name", "")).lower() == service.name.lower():
                    return entry
            return None

        def check() -> tuple[str, str]:
            blocked = ready()
            if blocked:
                return blocked
            entry = current()
            if entry is None:
                return "todo", f"will connect {service.name}"
            if not entry.get("enabled"):
                return "skip", f"left alone: {service.name} is turned off in {self.service.name}"
            try:
                reachable(entry)
            except SetupError as error:
                return "todo", f"will update {service.name}'s address and key ({error})"
            return "done", f"{service.name} is connected"

        def apply() -> None:
            entry = current()
            if entry is None:
                self.client().post(path, body({}))
            else:
                self.client().put(f"{path}/{entry['id']}", body(entry))

        plan = f"will connect {service.name}"
        return self.step(service.name, f"Connect {service.name}", plan, check, apply)

    def stuck_task(self) -> Task:
        plan = (
            "will remove torrents from public trackers that have been stuck for 2 hours and "
            "search for another; private trackers are left alone"
        )

        def state() -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any]]:
            client = self.client()
            return (
                client.get("/api/configuration/queue_cleaner") or {},
                client.get("/api/queue-rules/stall") or [],
                client.get("/api/configuration/general") or {},
            )

        def check() -> tuple[str, str]:
            cleaner, rules, general = state()
            note = "; its Dry Run is on, so nothing is really removed" * bool(general.get("dryRun"))
            if not rules:
                return "todo", plan + note
            if not cleaner.get("enabled") or not any(rule.get("enabled") for rule in rules):
                return "skip", f"left alone: turned off in {self.service.name}"
            names = ", ".join(str(rule.get("name")) for rule in rules if rule.get("enabled"))
            return "done", f"removes stuck torrents ({names}){note}"

        def apply() -> None:
            client = self.client()
            cleaner, _rules, general = state()
            # The outage check first and the rule last: stopped halfway, nothing is
            # removed yet and the next run picks it up again.
            if not general.get("connectivityCheckEnabled"):
                general["connectivityCheckEnabled"] = True
                general["connectivityCheckUrls"] = general.get("connectivityCheckUrls") or [
                    ONLINE_CHECK
                ]
                client.put("/api/configuration/general", general)
            cleaner["enabled"] = True
            cleaner["downloadingMetadataMaxStrikes"] = (
                cleaner.get("downloadingMetadataMaxStrikes") or STUCK_STRIKES
            )
            client.put("/api/configuration/queue_cleaner", cleaner)
            client.post("/api/queue-rules/stall", STUCK_RULE)

        return self.step("stuck", "Stuck torrents", plan, check, apply)

    def tasks(self) -> list[Task]:
        found = self.ctx.found
        tasks = [self.login_task()]
        for role in ARR_ROLES:
            tasks += [self.app_task(arr) for arr in found.installed(role) if arr.api_key]
        qbit, sab = found.first("qbittorrent"), found.first("sabnzbd")
        if qbit:
            tasks.append(self.download_client_task(qbit))
        if sab and sab.api_key:
            tasks.append(self.download_client_task(sab))
        if qbit:
            tasks.append(self.stuck_task())
        return tasks


def cleanuparr_tasks(ctx: SetupContext) -> list[Task]:
    service = ctx.found.first("cleanuparr")
    return Cleanuparr(ctx, service).tasks() if service else []
