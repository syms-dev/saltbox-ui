"""4K copies on request: every film in 1080p, a 4K copy only of the films you mark.

A film is marked with the ``4k`` tag in the first (1080p) Radarr: from Saltbox UI,
or in Radarr itself. A sync adds each marked film to the 4K Radarr (``radarr4k``)
and searches for it. Removing the mark removes the 4K copy and its files, and
never touches the 1080p one.

Only copies this sync added are ever removed: a film added to the 4K Radarr by
hand, or by a 4K request in Overseerr, is left alone. Nothing is removed when the
``4k`` tag is gone from Radarr altogether (deleted or renamed: that is not a
choice about any film), or when the 1080p film itself is gone. A scheduled sync
that would remove more than a few copies at once holds them until you confirm.
"""

from __future__ import annotations

import json
import logging
import posixpath
import threading
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from . import safefs
from .appsetup.http import Client, SetupError

log = logging.getLogger("saltbox_ui.fourk")

TAG = "4k"
INSTANCE = "radarr4k"
# A scheduled sync removes at most this many copies without asking.
MAX_AUTO_REMOVALS = 3
SCHEDULE_SECONDS = 900.0
FILMS_SHOWN = 30
# A 4K quality profile, by what its name says (Recyclarr's, Radarr's own "Ultra-HD").
PROFILE_HINTS = ("uhd", "2160", "4k", "ultra")

Clients = Callable[[], "tuple[Client, Client] | None"]


class FourKError(Exception):
    """Something the person can act on; the message says what."""


def profile_for(profiles: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The 4K Radarr's profile for new copies: one named for 4K, else the first."""
    for hint in PROFILE_HINTS:
        for profile in profiles:
            if hint in str(profile.get("name", "")).lower():
                return profile
    return profiles[0] if profiles else None


UHD = 2160
# How many finished moves the time-left estimate is based on.
HISTORY_KEPT = 20


def _when(value: Any) -> float | None:
    """A Radarr timestamp ("2026-11-30T20:05:00Z") as seconds, or None."""
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


# Radarr's command states that mean it will not run (further).
COMMAND_FAILED = {"failed", "aborted", "cancelled", "orphaned"}


def accepts_uhd(profile: dict[str, Any] | None) -> bool:
    """Whether a Radarr quality profile allows any 2160p quality (a group allows its members)."""

    def walk(items: list[dict[str, Any]], inherited: bool | None) -> bool:
        for item in items or []:
            allowed = inherited if inherited is not None else bool(item.get("allowed"))
            quality = item.get("quality") or {}
            if allowed and int(quality.get("resolution") or 0) >= UHD:
                return True
            if walk(item.get("items") or [], allowed if item.get("items") else None):
                return True
        return False

    return profile is not None and walk(profile.get("items") or [], None)


def quality_of(movie: dict[str, Any]) -> dict[str, Any]:
    """Radarr's quality label for a film's file (``{"name": "Bluray-2160p", ...}``)."""
    return ((movie.get("movieFile") or {}).get("quality") or {}).get("quality") or {}


def file_resolution(movie: dict[str, Any]) -> int:
    return int(quality_of(movie).get("resolution") or 0)


# A 4K picture is about 3840 wide; a wide film is 3840x1600, so width decides, not height.
UHD_WIDTH = 3200


def measured(movie: dict[str, Any]) -> tuple[int, int] | None:
    """The file's picture size as Radarr measured it (its media info), or None if not measured."""
    text = str(((movie.get("movieFile") or {}).get("mediaInfo") or {}).get("resolution") or "")
    width, _, height = text.partition("x")
    if not (width.isdigit() and height.isdigit()) or int(width) == 0:
        return None
    return int(width), int(height)


Sizes = dict[str, tuple[int, int]]
# Plex's own name for a resolution, for a media item it gives no width for.
PLEX_RESOLUTION = {"4k": (3840, 2160), "1080": (1920, 1080), "720": (1280, 720)}


def file_size(
    movie: dict[str, Any], plex: Sizes | None = None
) -> tuple[tuple[int, int] | None, str]:
    """The picture size of a film's file, and who measured it: ``plex``, ``radarr`` or ``""``.

    Plex measures every file it adds, so it comes first (matched by the file's path).
    Radarr measures only when "Analyse video files" is on, and not files from before.
    """
    path = str((movie.get("movieFile") or {}).get("path") or "")
    if plex and path in plex:
        return plex[path], "plex"
    size = measured(movie)
    return (size, "radarr") if size is not None else (None, "")


def is_uhd(movie: dict[str, Any], plex: Sizes | None = None) -> bool:
    """Whether a film's file is 4K: by a measured picture, else by Radarr's quality label.

    The label comes mostly from the file's name when Radarr imported it, so a 4K file
    named without "2160p" is labelled 1080p, 720p or Unknown; a measured size is the truth.
    """
    size, _ = file_size(movie, plex)
    if size is not None:
        return size[0] >= UHD_WIDTH or size[1] >= UHD
    return file_resolution(movie) >= UHD


def plex_sizes(plex: Client | None) -> Sizes:
    """Every film file in Plex's movie libraries, by path, with the picture size Plex measured."""
    if plex is None:
        return {}
    sizes: Sizes = {}
    sections = ((plex.get("/library/sections") or {}).get("MediaContainer") or {}).get("Directory")
    for section in sections or []:
        if section.get("type") != "movie":
            continue
        data = plex.get(f"/library/sections/{section.get('key')}/all", params={"type": "1"}) or {}
        for item in (data.get("MediaContainer") or {}).get("Metadata") or []:
            for media in item.get("Media") or []:
                width, height = int(media.get("width") or 0), int(media.get("height") or 0)
                if not width:
                    width, height = PLEX_RESOLUTION.get(str(media.get("videoResolution")), (0, 0))
                if not width:
                    continue
                for part in media.get("Part") or []:
                    if part.get("file"):
                        sizes[str(part["file"])] = (width, height)
    return sizes


def uhd_quality(current: dict[str, Any], definitions: list[dict[str, Any]]) -> dict[str, Any]:
    """The 2160p quality matching a file's label (Bluray-1080p gives Bluray-2160p), so Radarr 4K
    doesn't take a mislabelled 4K file for a lesser one and replace it."""
    qualities = [d.get("quality") or {} for d in definitions]
    uhd = [q for q in qualities if int(q.get("resolution") or 0) == UHD]
    tests = (
        lambda q: (
            q.get("source") == current.get("source")
            and q.get("modifier") == current.get("modifier")
        ),
        lambda q: q.get("source") == current.get("source"),
        lambda q: q.get("name") == "Bluray-2160p",
    )
    for same in tests:
        found = next((q for q in uhd if same(q)), None)
        if found is not None:
            return found
    return uhd[0] if uhd else current


def hd_profile_for(profiles: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The 1080p Radarr's profile for a film whose 4K file has moved out: one that accepts
    no 2160p quality, preferring the TRaSH Guides' "HD Bluray + WEB", then any "1080p"."""
    hd = [p for p in profiles if not accepts_uhd(p)]
    for wanted in ("hd bluray + web", "1080"):
        for profile in hd:
            if wanted in str(profile.get("name", "")).lower():
                return profile
    return hd[0] if hd else None


class FourK:
    def __init__(
        self,
        state_path: Path,
        clients: Clients,
        folder: str,
        plex: Callable[[], Client | None] = lambda: None,
    ):
        self.state_path = state_path
        self.clients = clients
        self.folder = folder
        # Plex, for the picture sizes it measured (None without Plex or its token).
        self.plex = plex
        self._lock = threading.Lock()
        self._last_scheduled: float | None = None

    # -- state: the copies this sync added, and moves under way -----------------------------
    def _state(self) -> dict[str, Any]:
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def _update(self, **values: Any) -> None:
        safefs.write_private(self.state_path, json.dumps({**self._state(), **values}))

    def _ours(self) -> dict[str, dict[str, Any]]:
        added = self._state().get("added")
        return added if isinstance(added, dict) else {}

    def _save(self, ours: dict[str, dict[str, Any]], held: list[int] | None = None) -> None:
        self._update(added=ours, held=held or [])

    def _held(self) -> list[int]:
        held = self._state().get("held")
        return [int(t) for t in held] if isinstance(held, list) else []

    # -- reading ---------------------------------------------------------------------------
    def _clients(self) -> tuple[Client, Client]:
        found = self.clients()
        if found is None:
            raise FourKError("Radarr 4K is not set up yet")
        return found

    @staticmethod
    def _tag_id(client: Client, create: bool = False) -> int | None:
        for tag in client.get("/tag") or []:
            if str(tag.get("label", "")).lower() == TAG:
                return int(tag["id"])
        if not create:
            return None
        return int(client.post("/tag", {"label": TAG})["id"])

    def _film(
        self,
        movie: dict[str, Any],
        tag: int | None,
        copy: dict[str, Any] | None,
        ours: dict[str, Any],
    ) -> dict[str, Any]:
        tmdb = int(movie.get("tmdbId") or 0)
        return {
            "tmdb_id": tmdb,
            "title": str(movie.get("title", "")),
            "year": movie.get("year"),
            "marked": tag is not None and tag in (movie.get("tags") or []),
            "copy": None
            if copy is None
            else {
                "has_file": bool(copy.get("hasFile")),
                "size": int(copy.get("sizeOnDisk") or 0),
                "ours": str(tmdb) in ours,
            },
        }

    def films(self, query: str = "") -> dict[str, Any]:
        """Films in the 1080p Radarr matching ``query``, marked ones first, with their 4K copy."""
        hd, uhd = self._clients()
        tag = self._tag_id(hd)
        movies = hd.get("/movie") or []
        copies = {int(m.get("tmdbId") or 0): m for m in uhd.get("/movie") or []}
        ours = self._ours()
        needle = query.strip().casefold()
        found = [
            self._film(m, tag, copies.get(int(m.get("tmdbId") or 0)), ours)
            for m in movies
            if not needle or needle in str(m.get("title", "")).casefold()
        ]
        found.sort(key=lambda f: (not f["marked"], f["title"].casefold()))
        profile = profile_for(uhd.get("/qualityprofile") or [])
        return {
            "films": found[:FILMS_SHOWN],
            "more": max(0, len(found) - FILMS_SHOWN),
            "marked": sum(1 for f in found if f["marked"]) if not needle else None,
            "profile": None if profile is None else str(profile.get("name", "")),
            "held": self._held(),
        }

    # -- changing --------------------------------------------------------------------------
    def mark(self, tmdb_id: int, marked: bool) -> dict[str, Any]:
        """Mark or unmark one film, then add or remove its 4K copy at once."""
        hd, _ = self._clients()
        movie = next((m for m in hd.get("/movie") or [] if m.get("tmdbId") == tmdb_id), None)
        if movie is None:
            raise FourKError("that film is not in your Radarr")
        tag = self._tag_id(hd, create=marked)
        if tag is not None:
            hd.put(
                "/movie/editor",
                {
                    "movieIds": [movie["id"]],
                    "tags": [tag],
                    "applyTags": "add" if marked else "remove",
                },
            )
        return self.sync(only={tmdb_id}, confirmed=True)

    def sync(self, *, only: set[int] | None = None, confirmed: bool = False) -> dict[str, Any]:
        """Add a 4K copy of each marked film, remove ours of each unmarked one.

        ``confirmed`` removes any number of copies; otherwise more than
        ``MAX_AUTO_REMOVALS`` are held until someone confirms.
        """
        with self._lock:
            return self._sync(only, confirmed)

    def _sync(self, only: set[int] | None, confirmed: bool) -> dict[str, Any]:
        hd, uhd = self._clients()
        result: dict[str, Any] = {"added": [], "removed": [], "held": [], "errors": []}
        tag = self._tag_id(hd)
        if tag is None:
            return result  # no tag at all: nothing is marked, and nothing is unmarked either
        movies = {int(m.get("tmdbId") or 0): m for m in hd.get("/movie") or []}
        marked = {t for t, m in movies.items() if tag in (m.get("tags") or [])}
        copies = {int(m.get("tmdbId") or 0): m for m in uhd.get("/movie") or []}
        ours = {k: v for k, v in self._ours().items() if int(k) in copies}  # forget deleted ones

        def wanted(tmdb: int) -> bool:
            return only is None or tmdb in only

        to_add = sorted(t for t in marked - set(copies) if wanted(t))
        to_remove = sorted(
            int(k) for k in ours if int(k) not in marked and int(k) in movies and wanted(int(k))
        )
        if to_add:
            profile = profile_for(uhd.get("/qualityprofile") or [])
            if profile is None:
                raise FourKError("Radarr 4K has no quality profile to give the copies")
            for tmdb in to_add:
                try:
                    self._add(uhd, movies[tmdb], int(profile["id"]))
                except SetupError as error:
                    result["errors"].append(f"{movies[tmdb].get('title')}: {error}")
                    continue
                ours[str(tmdb)] = {"title": movies[tmdb].get("title"), "at": time.time()}
                result["added"].append(str(movies[tmdb].get("title")))
        held: list[int] = []
        if len(to_remove) > MAX_AUTO_REMOVALS and not confirmed:
            held = to_remove
            result["held"] = [str(movies[t].get("title")) for t in held]
        else:
            for tmdb in to_remove:
                try:
                    uhd.request(
                        "DELETE",
                        f"/movie/{copies[tmdb]['id']}",
                        params={"deleteFiles": "true", "addImportExclusion": "false"},
                    )
                except SetupError as error:
                    result["errors"].append(f"{movies[tmdb].get('title')}: {error}")
                    continue
                ours.pop(str(tmdb), None)
                result["removed"].append(str(movies[tmdb].get("title")))
        if only is not None:
            held = [t for t in self._held() if t not in only]  # the rest stay held
        self._save(ours, held)
        return result

    def _add(
        self, uhd: Client, movie: dict[str, Any], profile: int, *, search: bool = True
    ) -> dict[str, Any]:
        tmdb = int(movie["tmdbId"])
        found = uhd.get("/movie/lookup/tmdb", params={"tmdbId": str(tmdb)})
        body = dict(found if isinstance(found, dict) else movie)
        body.pop("id", None)
        body.update(
            tmdbId=tmdb,
            qualityProfileId=profile,
            rootFolderPath=self.folder,
            monitored=True,
            minimumAvailability=movie.get("minimumAvailability") or "released",
            tags=[],
            addOptions={"searchForMovie": search},
        )
        return uhd.post("/movie", body)

    # -- 4K films already in the 1080p library ------------------------------------------
    def plex_sizes(self) -> Sizes:
        """Plex's measured sizes; none when Plex can't be read (then Radarr's are used)."""
        try:
            return plex_sizes(self.plex())
        except (SetupError, ValueError, TypeError, AttributeError) as error:
            log.warning("4K: cannot read Plex's libraries: %s", error)
            return {}

    def found(self) -> dict[str, Any]:
        """Films in the 1080p Radarr whose file is 2160p, and whether each can be moved."""
        hd, uhd = self._clients()
        profiles = {p["id"]: p for p in hd.get("/qualityprofile") or []}
        fallback = hd_profile_for(list(profiles.values()))
        copies = {int(m.get("tmdbId") or 0): m for m in uhd.get("/movie") or []}
        moving = self._state().get("moving") or {}
        films = []
        sizes = self.plex_sizes()
        unmeasured = 0
        for movie in hd.get("/movie") or []:
            if not movie.get("hasFile"):
                continue
            size, by = file_size(movie, sizes)
            if not is_uhd(movie, sizes):
                unmeasured += size is None
                continue
            tmdb = int(movie.get("tmdbId") or 0)
            profile = profiles.get(movie.get("qualityProfileId"))
            copy = copies.get(tmdb)
            if str(tmdb) in moving:
                blocked = "being moved now"
            elif copy is not None and copy.get("hasFile"):
                blocked = "Radarr 4K already has a 4K copy; this one is a second"
            elif accepts_uhd(profile) and fallback is None:
                blocked = (
                    f"its profile '{(profile or {}).get('name')}' accepts 4K, and your Radarr "
                    "has no 1080p profile to move it to: save and sync Quality profiles first"
                )
            else:
                blocked = ""
            film_file = movie.get("movieFile") or {}
            switch = accepts_uhd(profile) and fallback is not None
            films.append(
                {
                    "tmdb_id": tmdb,
                    "title": str(movie.get("title", "")),
                    "year": movie.get("year"),
                    "size": int(film_file.get("size") or movie.get("sizeOnDisk") or 0),
                    "quality": str(quality_of(movie).get("name", "")),
                    # As measured ("3840x1600"), and by whom: "plex", "radarr", or "" for a
                    # file only its label calls 4K.
                    "resolution": "x".join(map(str, size or ())),
                    "measured_by": by,
                    "blocked": blocked,
                    # The 1080p profile it is moved to before the search, when its own
                    # would accept 4K (and fetch it again).
                    "profile_to": str(fallback.get("name")) if switch and fallback else "",
                }
            )
        films.sort(key=lambda f: f["title"].casefold())
        failed = self._state().get("failed") or {}
        return {
            "films": films,
            "moving": len(moving),
            "failed": list(failed.values()),
            # Films Radarr has not measured: if any is 4K, only a 2160p label would show it.
            "unmeasured": unmeasured,
            "progress": self.progress(),
        }

    def move(self, tmdb_ids: list[int]) -> dict[str, Any]:
        """Move these films' 4K files to Radarr 4K; the 1080p Radarr then searches for 1080p.

        Radarr 4K imports each file by moving it (its own Manual Import), so Radarr does
        the moving. The 1080p Radarr is only asked to look again once that has finished.
        """
        with self._lock:
            return self._move(set(tmdb_ids))

    def _move(self, wanted: set[int]) -> dict[str, Any]:
        hd, uhd = self._clients()
        candidates = {f["tmdb_id"]: f for f in self.found()["films"]}
        movies = {int(m.get("tmdbId") or 0): m for m in hd.get("/movie") or []}
        copies = {int(m.get("tmdbId") or 0): m for m in uhd.get("/movie") or []}
        state = self._state()
        ours, moving = dict(state.get("added") or {}), dict(state.get("moving") or {})
        failed = dict(state.get("failed") or {})
        result: dict[str, Any] = {"started": [], "skipped": []}
        profile = None
        definitions: list[dict[str, Any]] | None = None
        for tmdb in sorted(wanted):
            film = candidates.get(tmdb)
            if film is None or film["blocked"]:
                why = film["blocked"] if film else "its file is not 4K, or it is not in Radarr"
                result["skipped"].append(
                    {"title": film["title"] if film else str(tmdb), "why": why}
                )
                continue
            movie = movies[tmdb]
            path = str((movie.get("movieFile") or {}).get("path") or "")
            try:
                copy = copies.get(tmdb)
                if copy is None:
                    if profile is None:
                        profile = profile_for(uhd.get("/qualityprofile") or [])
                        if profile is None:
                            raise FourKError("Radarr 4K has no quality profile")
                    copy = self._add(uhd, movie, int(profile["id"]), search=False)
                ours[str(tmdb)] = {"title": movie.get("title"), "at": time.time()}
                items = uhd.get(
                    "/manualimport",
                    params={"folder": posixpath.dirname(path), "filterExistingFiles": "false"},
                )
                item = next((i for i in items or [] if i.get("path") == path), None)
                if item is None:
                    raise FourKError(f"Radarr 4K can't see {path}")
                label = (item.get("quality") or {}).get("quality") or {}
                if int(label.get("resolution") or 0) < UHD:
                    if definitions is None:
                        definitions = uhd.get("/qualitydefinition") or []
                    item["quality"] = {
                        **(item.get("quality") or {}),
                        "quality": uhd_quality(label, definitions),
                    }
                command = uhd.post(
                    "/command",
                    {
                        "name": "ManualImport",
                        "importMode": "move",
                        "files": [
                            {
                                "path": path,
                                "folderName": item.get("folderName"),
                                "movieId": copy["id"],
                                "releaseGroup": item.get("releaseGroup"),
                                "quality": item.get("quality"),
                                "languages": item.get("languages") or [],
                                "indexerFlags": item.get("indexerFlags") or 0,
                            }
                        ],
                    },
                )
            except (FourKError, SetupError) as error:
                result["skipped"].append({"title": film["title"], "why": str(error)})
                continue
            tag = self._tag_id(hd, create=True)
            hd.put("/movie/editor", {"movieIds": [movie["id"]], "tags": [tag], "applyTags": "add"})
            moving[str(tmdb)] = {
                "title": film["title"],
                "size": film["size"],
                "state": "waiting",
                "hd_id": movie["id"],
                "profile_to": film["profile_to"],
                "import": command["id"],
                "rescan": None,
                "at": time.time(),
            }
            failed.pop(str(tmdb), None)
            result["started"].append(film["title"])
        batch = dict(state.get("batch") or {})
        if not state.get("moving"):
            batch = {"total": 0, "done": 0}  # a new run of moves
        batch["total"] = int(batch.get("total") or 0) + len(result["started"])
        self._update(added=ours, moving=moving, failed=failed, batch=batch)
        return result

    def finish_moves(self) -> list[str]:
        """Carry each move on a step: once Radarr 4K has the file, the 1080p Radarr rescans;
        once that is done, it searches for a 1080p copy. Returns the films finished."""
        moving = dict(self._state().get("moving") or {})
        if not moving:
            return []
        hd, uhd = self._clients()
        state = self._state()
        failed = dict(state.get("failed") or {})
        history = list(state.get("history") or [])
        batch = dict(state.get("batch") or {"total": len(moving), "done": 0})
        if any(not step.get("size") for step in moving.values()):
            # Moves started before sizes were kept: read them from Radarr once.
            sizes = {
                m.get("id"): int((m.get("movieFile") or {}).get("size") or m.get("sizeOnDisk") or 0)
                for m in hd.get("/movie") or []
            }
            for step in moving.values():
                step["size"] = step.get("size") or sizes.get(step.get("hd_id"), 0)
        finished = []
        for tmdb, step in list(moving.items()):
            if step.get("rescan") is None:
                command = uhd.get(f"/command/{step['import']}") or {}
                status = str(command.get("status", ""))
                step["state"] = "moving" if status == "started" else step.get("state", "waiting")
                if command.get("started"):
                    step["started"] = _when(command["started"])
                if status in COMMAND_FAILED:
                    failed[tmdb] = (
                        f"{step['title']}: Radarr 4K's import {status}; nothing was moved"
                    )
                    moving.pop(tmdb)
                elif status == "completed":
                    started, ended = _when(command.get("started")), _when(command.get("ended"))
                    if (
                        started is not None
                        and ended is not None
                        and ended > started
                        and int(step.get("size") or 0) > 0
                    ):
                        history.append(
                            {"size": int(step.get("size") or 0), "seconds": ended - started}
                        )
                    rescan = hd.post("/command", {"name": "RescanMovie", "movieId": step["hd_id"]})
                    step["rescan"] = rescan["id"]
                    step["state"] = "finishing"
                continue
            status = str(hd.get(f"/command/{step['rescan']}").get("status", ""))
            if status == "completed" or status in COMMAND_FAILED:
                if step.get("profile_to"):
                    # Only now, with the 4K file gone: a 1080p profile, so the search
                    # can't bring 4K back.
                    profiles = hd.get("/qualityprofile") or []
                    target = next(
                        (p for p in profiles if p.get("name") == step["profile_to"]), None
                    )
                    if target is not None and not accepts_uhd(target):
                        hd.put(
                            "/movie/editor",
                            {"movieIds": [step["hd_id"]], "qualityProfileId": target["id"]},
                        )
                hd.post("/command", {"name": "MoviesSearch", "movieIds": [step["hd_id"]]})
                moving.pop(tmdb)
                finished.append(str(step["title"]))
                batch["done"] = int(batch.get("done") or 0) + 1
        self._update(moving=moving, failed=failed, history=history[-HISTORY_KEPT:], batch=batch)
        return finished

    def progress(self, now: float | None = None) -> dict[str, Any] | None:
        """How a run of moves is going: done of total, the film moving now, how many wait,
        and the time left at the speed the finished moves went (None before the first)."""
        state = self._state()
        moving = state.get("moving") or {}
        if not moving:
            return None
        now = time.time() if now is None else now
        steps = list(moving.values())
        current = next((s for s in steps if s.get("state") == "moving"), None)
        history = state.get("history") or []
        seconds = sum(float(h.get("seconds") or 0) for h in history)
        moved = sum(int(h.get("size") or 0) for h in history)
        rate = moved / seconds if seconds > 0 and moved > 0 else None
        remaining = sum(int(s.get("size") or 0) for s in steps if s.get("state") != "finishing")
        eta = None
        sized = all(int(s.get("size") or 0) > 0 for s in steps)
        if rate and sized:
            eta = remaining / rate
            if current is not None and current.get("started"):
                eta = max(0.0, eta - (now - float(current["started"])))
        batch = state.get("batch") or {}
        return {
            "total": int(batch.get("total") or len(steps)),
            "done": int(batch.get("done") or 0),
            "waiting": sum(1 for s in steps if s.get("state", "waiting") == "waiting"),
            "current": None
            if current is None
            else {
                "title": current.get("title"),
                "size": int(current.get("size") or 0),
                "started": current.get("started"),
            },
            "bytes_per_second": rate,
            "seconds_left": eta,
        }

    # -- the schedule ----------------------------------------------------------------------
    def tick(self, clock: Callable[[], float] = time.monotonic) -> dict[str, Any] | None:
        """Carry moves on every minute; sync every quarter of an hour, catching marks made
        in Radarr itself."""
        if self._state().get("moving"):
            try:
                with self._lock:
                    self.finish_moves()
            except (FourKError, SetupError) as error:
                log.warning("4K move: %s", error)
        now = clock()
        if self._last_scheduled is not None and now - self._last_scheduled < SCHEDULE_SECONDS:
            return None
        self._last_scheduled = now
        if self.clients() is None:
            return None
        try:
            return self.sync()
        except (FourKError, SetupError) as error:
            log.warning("4K sync: %s", error)
            return None
