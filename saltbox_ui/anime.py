"""Anime in a library of its own: a second Sonarr (``sonarranime``) with its own folder.

Only series: anime films stay in Movies. A show already in the first Sonarr can be moved.
Sonarr does the moving, one show at a time:

1. the first Sonarr stops monitoring the show and moves its folder into ``Anime``;
2. once its old folder has no video left, the show is added to Sonarr Anime, on the same
   folder, with the same seasons and episodes monitored;
3. once Sonarr Anime has every episode the first one had, the first Sonarr forgets the
   show. It is never asked to delete a file.

A step that can't be completed leaves the show in the first Sonarr, and says why. Where
each move is, is kept on disk, so a restart in the middle carries on.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import safefs
from .appsetup.http import Client, SetupError
from .fourk import COMMAND_FAILED, HISTORY_KEPT, _when, run_progress

log = logging.getLogger("saltbox_ui.anime")

INSTANCE = "sonarranime"
SCHEDULE_SECONDS = 900.0
SHOWS_SHOWN = 30
# Times Sonarr Anime is asked to look at a moved show's folder again.
MAX_RESCANS = 3
RUNNING = {"queued", "started"}

Clients = Callable[[], "tuple[Client, Client] | None"]
Key = tuple[int, int]


class AnimeError(Exception):
    """Something the person can act on; the message says what."""


def profile_for(profiles: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Sonarr Anime's profile for its shows: one named for anime, else the first."""
    for profile in profiles:
        if "anime" in str(profile.get("name", "")).lower():
            return profile
    return profiles[0] if profiles else None


def why_anime(show: dict[str, Any]) -> str:
    """What says a show is anime, in a few words; "" when nothing does.

    Animation alone is not enough: that is also every Western cartoon.
    """
    genres = {str(g).lower() for g in show.get("genres") or []}
    if show.get("seriesType") == "anime":
        return "set to Anime in Sonarr"
    if "anime" in genres:
        return "genre Anime"
    if (
        "animation" in genres
        and str((show.get("originalLanguage") or {}).get("name")) == "Japanese"
    ):
        return "Japanese animation"
    return ""


def certain(show: dict[str, Any]) -> bool:
    """Whether a show is anime without a doubt: enough to move it without being asked."""
    return show.get("seriesType") == "anime" or "anime" in {
        str(g).lower() for g in show.get("genres") or []
    }


def _tvdb(show: dict[str, Any]) -> int:
    return int(show.get("tvdbId") or 0)


def _key(episode: dict[str, Any]) -> Key:
    return int(episode.get("seasonNumber") or 0), int(episode.get("episodeNumber") or 0)


def _with_files(episodes: list[dict[str, Any]]) -> set[Key]:
    return {_key(e) for e in episodes if e.get("hasFile")}


def _plural(count: int, one: str) -> str:
    return f"{count} {one}" if count == 1 else f"{count} {one}s"


class Anime:
    def __init__(
        self,
        state_path: Path,
        clients: Clients,
        folder: str,
        moved: Callable[[], None] = lambda: None,
    ):
        self.state_path = state_path
        self.clients = clients
        self.folder = folder
        # Called when shows have changed folder, for Plex to look at both.
        self.moved = moved
        self._lock = threading.Lock()  # one pass over the moves at a time
        self._writing = threading.Lock()  # one change to the state file at a time
        self._last_scheduled: float | None = None

    # -- state -----------------------------------------------------------------------------
    def state(self) -> dict[str, Any]:
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def update(self, **values: Any) -> None:
        with self._writing:
            safefs.write_private(self.state_path, json.dumps({**self.state(), **values}))

    def _clients(self) -> tuple[Client, Client]:
        found = self.clients()
        if found is None:
            raise AnimeError("Sonarr Anime is not set up yet")
        return found

    # -- reading ---------------------------------------------------------------------------
    def shows(self, query: str = "") -> dict[str, Any]:
        """Shows in the first Sonarr that are anime, whether each can be moved, and how moves
        are going. With ``query``, any show whose title has it: the choice is yours."""
        if self.state().get("moving") and self._lock.acquire(blocking=False):
            # Someone is watching: carry the moves on now, not at the next minute.
            try:
                self._advance()
            except SetupError as error:
                log.warning("anime move: %s", error)
            finally:
                self._lock.release()
        tv, anime = self._clients()
        mine = anime.get("/series") or []
        there = {_tvdb(s) for s in mine}
        downloading = {item.get("seriesId") for item in tv.get("/queue/details") or []}
        state = self.state()
        moving = state.get("moving") or {}
        words = query.casefold().split()
        shows = []
        library = tv.get("/series") or []
        for show in library:
            why = why_anime(show)
            title = str(show.get("title", ""))
            if words:
                if not all(word in title.casefold() for word in words):
                    continue
            elif not why:
                continue
            tvdb = _tvdb(show)
            if str(tvdb) in moving:
                blocked = "being moved now"
            elif tvdb in there:
                blocked = "Sonarr Anime already has this show; remove it from one of them"
            elif show.get("id") in downloading:
                blocked = "a download for it is under way; it can move once that is in"
            else:
                blocked = ""
            stats = show.get("statistics") or {}
            shows.append(
                {
                    "tvdb_id": tvdb,
                    "title": title,
                    "year": show.get("year"),
                    "size": int(stats.get("sizeOnDisk") or 0),
                    "episodes": int(stats.get("episodeFileCount") or 0),
                    "why": why,
                    "certain": certain(show),
                    "blocked": blocked,
                }
            )
        shows.sort(key=lambda s: s["title"].casefold())
        listed = shows[:SHOWS_SHOWN] if words else shows
        profile = profile_for(anime.get("/qualityprofile") or [])
        still = {str(_tvdb(s)) for s in library}
        failed = state.get("failed") or {}
        return {
            "shows": listed,
            "more": len(shows) - len(listed),
            "moving": len(moving),
            "progress": run_progress(state),
            "waiting": [
                f"{step['title']}: {step['note']}" for step in moving.values() if step.get("note")
            ],
            "failed": [str(f["text"]) for tvdb, f in failed.items() if tvdb in still],
            "auto": bool(state.get("auto")),
            "in_anime": len(mine),
            "profile": str(profile.get("name", "")) if profile else None,
        }

    def set_auto(self, on: bool) -> None:
        """Whether anime that turns up in the first Sonarr is moved without being asked."""
        self.update(auto=on)
        self._last_scheduled = None  # look at the next tick, not in a quarter of an hour

    # -- moving ----------------------------------------------------------------------------
    def move(self, tvdb_ids: list[int], *, search: bool = False) -> dict[str, Any]:
        """Start moving these shows; ``tick`` (or watching the page) carries them on.

        ``search`` looks for missing episodes once a show has moved: for a request that
        was moved before its first search was done.
        """
        with self._lock:
            return self._move(set(tvdb_ids), search)

    def _move(self, wanted: set[int], search: bool) -> dict[str, Any]:
        tv, anime = self._clients()
        folders = {str(f.get("path", "")).rstrip("/") for f in anime.get("/rootfolder") or []}
        if self.folder not in folders:
            raise AnimeError(f"connect Sonarr Anime first: it does not use {self.folder} yet")
        there = {_tvdb(s) for s in anime.get("/series") or []}
        library = {_tvdb(s): s for s in tv.get("/series") or []}
        tags = {t.get("id"): str(t.get("label", "")) for t in tv.get("/tag") or []}
        state = self.state()
        moving, failed = dict(state.get("moving") or {}), dict(state.get("failed") or {})
        batch = dict(state.get("batch") or {})
        if not moving:
            batch = {"total": 0, "done": 0}  # a new run of moves
        taken = {str(step["to"]) for step in moving.values()}
        result: dict[str, Any] = {"started": [], "skipped": []}

        for tvdb in sorted(wanted):
            show = library.get(tvdb)
            title = str(show.get("title", "")) if show else str(tvdb)
            try:
                if show is None:
                    raise AnimeError("it is not in your first Sonarr")
                if str(tvdb) in moving:
                    raise AnimeError("it is being moved already")
                if tvdb in there:
                    raise AnimeError("Sonarr Anime already has it")
                if tv.get("/queue/details", params={"seriesId": show["id"]}):
                    raise AnimeError("a download for it is under way")
                source = str(show.get("path", "")).rstrip("/")
                target = f"{self.folder}/{source.rsplit('/', 1)[-1]}"
                before = failed.get(str(tvdb)) or {}
                if target in taken or (
                    # Files an earlier try of this same move left there may be added to.
                    target != before.get("to")
                    and tv.get("/filesystem/mediafiles", params={"path": target})
                ):
                    raise AnimeError(f"there are already videos in {target}")
                episodes = tv.get("/episode", params={"seriesId": show["id"]}) or []
            except (AnimeError, SetupError) as error:
                result["skipped"].append({"title": title, "why": str(error)})
                continue
            step = {
                "title": title,
                "size": int((show.get("statistics") or {}).get("sizeOnDisk") or 0),
                "state": "waiting",
                "tv_id": show["id"],
                "anime_id": None,
                "from": source,
                "to": target,
                "command": None,
                "rescans": 0,
                "note": "",
                "monitored": bool(show.get("monitored")),
                "tags": [tags[t] for t in show.get("tags") or [] if t in tags],
                "files": sorted(_with_files(episodes)),
                "unmonitored": sorted(_key(e) for e in episodes if not e.get("monitored")),
                "search": search,
                "at": time.time(),
            }
            # Written down before Sonarr is asked, so a restart now can't lose it.
            moving[str(tvdb)] = step
            taken.add(target)
            self.update(moving=moving)
            body = {k: v for k, v in show.items() if k != "rootFolderPath"}
            try:
                tv.put(
                    f"/series/{show['id']}",
                    {**body, "path": target, "monitored": False},
                    params={"moveFiles": "true"},
                )
            except SetupError as error:
                if not self._asked(tv, step):
                    moving.pop(str(tvdb))
                    result["skipped"].append({"title": title, "why": str(error)})
                    continue
            failed.pop(str(tvdb), None)
            batch["total"] = int(batch.get("total") or 0) + 1
            result["started"].append(title)
        self.update(moving=moving, failed=failed, batch=batch)
        return result

    @staticmethod
    def _asked(tv: Client, step: dict[str, Any]) -> bool:
        """Whether Sonarr took a move although its answer was an error or never came."""
        try:
            show = tv.get(f"/series/{step['tv_id']}") or {}
        except SetupError:
            return True  # can't tell: the next step finds out
        return step["to"] in (show.get("path"), show.get("pendingPath"))

    def _advance(self) -> list[str]:
        """Carry each move on a step. Returns the shows that finished."""
        state = self.state()
        moving = dict(state.get("moving") or {})
        if not moving:
            return []
        tv, anime = self._clients()
        failed = dict(state.get("failed") or {})
        history = list(state.get("history") or [])
        batch = dict(state.get("batch") or {"total": len(moving), "done": 0})
        tv_commands = tv.get("/command") or []
        library = {s.get("id"): s for s in tv.get("/series") or []}
        finished = []
        for tvdb, step in list(moving.items()):
            show = library.get(step["tv_id"])
            try:
                if step["state"] in ("waiting", "moving"):
                    text = self._moved(tv, tv_commands, step, show, history)
                    if text:
                        failed[tvdb] = {"text": f"{step['title']}: {text}", "to": step["to"]}
                        moving.pop(tvdb)
                elif step["anime_id"] is None:
                    self._add(anime, int(tvdb), step, show)
                elif self._handed_over(tv, anime, step, show):
                    moving.pop(tvdb)
                    finished.append(str(step["title"]))
                    batch["done"] = int(batch.get("done") or 0) + 1
            except (AnimeError, SetupError) as error:
                step["note"] = f"{error}. It is tried again by itself; nothing was deleted."
            self.update(moving=moving, failed=failed, history=history[-HISTORY_KEPT:], batch=batch)
        if finished:
            self.moved()
        return finished

    @staticmethod
    def _moved(
        tv: Client,
        commands: list[dict[str, Any]],
        step: dict[str, Any],
        show: dict[str, Any] | None,
        history: list[dict[str, Any]],
    ) -> str:
        """Step 1: whether the first Sonarr has moved the folder. Returns why it could not."""
        if step["command"] is None:
            for command in commands:
                body = command.get("body") or {}
                if command.get("name") == "MoveSeries" and body.get("seriesId") == step["tv_id"]:
                    step["command"] = command["id"]
        command = {}
        if step["command"] is not None:
            # One Sonarr no longer remembers has ended: the folders below say how.
            answer = tv.request("GET", f"/command/{step['command']}", ok=(200, 404))
            command = (answer.json() or {}) if answer.status == 200 else {}
        status = str(command.get("status", ""))
        started, ended = _when(command.get("started")), _when(command.get("ended"))
        if started is not None:
            step["started"] = started
        if status in RUNNING:
            step["state"] = "moving" if status == "started" else "waiting"
            return ""
        if show is None:
            return "it is no longer in your first Sonarr"
        path = str(show.get("path", "")).rstrip("/")
        left = tv.get("/filesystem/mediafiles", params={"path": step["from"]}) or []
        if path != step["to"] or left or status in COMMAND_FAILED:
            # Sonarr puts the old path back itself when a move fails, not when it is
            # restarted in the middle of one.
            body = {k: v for k, v in show.items() if k != "rootFolderPath"}
            tv.put(
                f"/series/{show['id']}",
                {**body, "path": step["from"], "monitored": step["monitored"]},
            )
            some = tv.get("/filesystem/mediafiles", params={"path": step["to"]}) or []
            text = "Sonarr could not move its folder; its log says why. Nothing was deleted."
            if some:
                text += f" {_plural(len(some), 'video')} did move, to {step['to']}."
            return f"{text} Move it again to carry on."
        if ended is not None and started is not None and ended > started and step["size"] > 0:
            history.append({"size": step["size"], "seconds": ended - started})
        step["state"] = "finishing"
        return ""

    def _add(
        self, anime: Client, tvdb: int, step: dict[str, Any], show: dict[str, Any] | None
    ) -> None:
        """Step 2: the show in Sonarr Anime, on its moved folder, not monitored yet."""
        if show is None:
            raise AnimeError("it is no longer in your first Sonarr: add it in Sonarr Anime")
        existing = next((s for s in anime.get("/series") or [] if _tvdb(s) == tvdb), None)
        if existing is None:
            profile = profile_for(anime.get("/qualityprofile") or [])
            if profile is None:
                raise AnimeError("Sonarr Anime has no quality profile")
            existing = anime.post(
                "/series",
                {
                    "title": show.get("title"),
                    "tvdbId": tvdb,
                    "path": step["to"],
                    "qualityProfileId": profile["id"],
                    "seriesType": "anime",
                    "seasonFolder": bool(show.get("seasonFolder", True)),
                    "monitored": False,
                    "monitorNewItems": show.get("monitorNewItems") or "all",
                    "seasons": [
                        {"seasonNumber": s.get("seasonNumber"), "monitored": s.get("monitored")}
                        for s in show.get("seasons") or []
                    ],
                    "tags": self._tags(anime, step["tags"]),
                    "addOptions": {"monitor": "skip", "searchForMissingEpisodes": False},
                },
            )
        step["anime_id"] = existing["id"]
        step["note"] = ""

    @staticmethod
    def _tags(anime: Client, labels: list[str]) -> list[int]:
        if not labels:
            return []
        ids = {str(t.get("label", "")): int(t["id"]) for t in anime.get("/tag") or []}
        for label in labels:
            if label not in ids:
                ids[label] = int(anime.post("/tag", {"label": label})["id"])
        return [ids[label] for label in labels]

    @staticmethod
    def _handed_over(
        tv: Client, anime: Client, step: dict[str, Any], show: dict[str, Any] | None
    ) -> bool:
        """Step 3: once Sonarr Anime has every episode, the first Sonarr forgets the show."""
        ident = step["anime_id"]
        for command in anime.get("/command") or []:
            body = command.get("body") or {}
            about = [body.get("seriesId"), *(body.get("seriesIds") or [])]
            if (
                command.get("name") in ("RefreshSeries", "RescanSeries")
                and command.get("status") in RUNNING
                and ident in about
            ):
                return False  # still reading the folder
        episodes = anime.get("/episode", params={"seriesId": ident}) or []
        before: list[dict[str, Any]] = []
        if show is not None:
            before = tv.get("/episode", params={"seriesId": show["id"]}) or []
        # What the first Sonarr had at the start, and anything it has fetched since.
        wanted = {(s, e) for s, e in step["files"]} | _with_files(before)
        missing = wanted - _with_files(episodes)
        if missing:
            if step["rescans"] < MAX_RESCANS:
                step["rescans"] += 1
                anime.post("/command", {"name": "RescanSeries", "seriesId": ident})
            else:
                step["note"] = (
                    f"moved to {step['to']}, but Sonarr Anime recognises "
                    f"{len(wanted) - len(missing)} of its {_plural(len(wanted), 'episode')}. "
                    "It stays in both until it has them all: in Sonarr Anime, open the show and "
                    "use Manage Episodes to match the rest."
                )
            return False
        if show is not None and tv.get("/queue/details", params={"seriesId": show["id"]}):
            step["note"] = "waiting for a download the first Sonarr had already started"
            return False
        unmonitored = {(s, e) for s, e in step["unmonitored"]}
        for flag in (True, False):
            ids = [
                e["id"]
                for e in episodes
                if bool(e.get("monitored")) is not flag and (_key(e) not in unmonitored) is flag
            ]
            if ids:
                anime.put("/episode/monitor", {"episodeIds": ids, "monitored": flag})
        if step["monitored"]:
            anime.put("/series/editor", {"seriesIds": [ident], "monitored": True})
        if show is not None:
            # Files stay; and an import list can't add the show here again.
            tv.request(
                "DELETE",
                f"/series/{show['id']}",
                params={"deleteFiles": "false", "addImportListExclusion": "true"},
            )
        if step.get("search") and step["monitored"]:
            anime.post(
                "/command", {"name": "MissingEpisodeSearch", "seriesId": ident, "monitored": True}
            )
        return True

    # -- the schedule ----------------------------------------------------------------------
    def tick(self, clock: Callable[[], float] = time.monotonic) -> None:
        """Every minute: carry moves on. Every quarter of an hour: move new anime when that
        is on, and give new shows in Sonarr Anime the Anime series type."""
        state = self.state()
        if state.get("moving"):
            try:
                with self._lock:
                    self._advance()
            except (AnimeError, SetupError) as error:
                log.warning("anime move: %s", error)
        now = clock()
        if self._last_scheduled is not None and now - self._last_scheduled < SCHEDULE_SECONDS:
            return
        self._last_scheduled = now
        if self.clients() is None:
            return
        try:
            self._set_types()
            if state.get("auto"):
                failed = state.get("failed") or {}
                new = [
                    s["tvdb_id"]
                    for s in self.shows()["shows"]
                    # One that failed waits for a person.
                    if s["certain"] and not s["blocked"] and str(s["tvdb_id"]) not in failed
                ]
                if new:
                    self.move(new, search=True)
        except (AnimeError, SetupError) as error:
            log.warning("anime: %s", error)

    def _set_types(self) -> None:
        """Give each show added to Sonarr Anime as Standard the Anime type, once: one you set
        back to Standard yourself stays that way."""
        _tv, anime = self._clients()
        seen = set(self.state().get("typed") or [])
        shows = {s["id"]: s for s in anime.get("/series") or []}
        new = [i for i, s in shows.items() if i not in seen]
        if not new:
            return
        standard = [i for i in new if shows[i].get("seriesType") == "standard"]
        if standard:
            anime.put("/series/editor", {"seriesIds": standard, "seriesType": "anime"})
        self.update(typed=sorted(shows))
