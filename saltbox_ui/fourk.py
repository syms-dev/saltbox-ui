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
import threading
import time
from collections.abc import Callable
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


class FourK:
    def __init__(self, state_path: Path, clients: Clients, folder: str):
        self.state_path = state_path
        self.clients = clients
        self.folder = folder
        self._lock = threading.Lock()
        self._last_scheduled: float | None = None

    # -- state: the copies this sync added ----------------------------------------------
    def _ours(self) -> dict[str, dict[str, Any]]:
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        added = data.get("added") if isinstance(data, dict) else None
        return added if isinstance(added, dict) else {}

    def _save(self, ours: dict[str, dict[str, Any]], held: list[int] | None = None) -> None:
        safefs.write_private(self.state_path, json.dumps({"added": ours, "held": held or []}))

    def _held(self) -> list[int]:
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        held = data.get("held") if isinstance(data, dict) else None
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

    def _add(self, uhd: Client, movie: dict[str, Any], profile: int) -> None:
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
            addOptions={"searchForMovie": True},
        )
        uhd.post("/movie", body)

    # -- the schedule ----------------------------------------------------------------------
    def tick(self, clock: Callable[[], float] = time.monotonic) -> dict[str, Any] | None:
        """Sync every quarter of an hour, catching marks made in Radarr itself."""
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
