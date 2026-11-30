from __future__ import annotations

import json
import urllib.parse
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from saltbox_ui.appsetup.http import Client, Response
from saltbox_ui.daemon import Services, create_app
from saltbox_ui.fourk import MAX_AUTO_REMOVALS, FourK, FourKError, profile_for
from saltbox_ui.layout import Layout
from tests.fake_apps import FakeNetwork

FOLDER = "/mnt/unionfs/Media/Movies-4K"


def film(tmdb: int, title: str, **extra: Any) -> dict[str, Any]:
    return {"tmdbId": tmdb, "title": title, "year": 2000 + tmdb % 30, "tags": [], **extra}


class FakeRadarr:
    """A Radarr's films, tags and quality profiles, as its v3 API serves them."""

    def __init__(
        self,
        movies: list[dict[str, Any]],
        profiles: list[dict[str, Any]],
        disk: dict[str, dict[str, Any]] | None = None,
    ):
        self.movies = [dict(m, id=i + 1) for i, m in enumerate(movies)]
        # Files on the shared disk, by path: what a rescan sees and an import moves.
        self.disk = disk if disk is not None else {}
        self.commands: list[dict[str, Any]] = []
        self.tags: list[dict[str, Any]] = []
        self.profiles = profiles
        self.added: list[dict[str, Any]] = []
        self.deleted: list[tuple[int, dict[str, list[str]]]] = []
        self.next_id = 100

    def _send(self, status: int, data: Any = None) -> Response:
        return Response(status, json.dumps(data).encode() if data is not None else b"")

    def handle(self, method: str, path: str, headers: dict[str, str], body: bytes | None):
        parts = urllib.parse.urlsplit(path)
        query = urllib.parse.parse_qs(parts.query)
        resource = parts.path.removeprefix("/api/v3/")
        data = json.loads(body) if body else None
        match method, resource.split("/"):
            case "GET", ["movie"]:
                return self._send(200, self.movies)
            case "GET", ["movie", "lookup", "tmdb"]:
                tmdb = int(query["tmdbId"][0])
                return self._send(200, {"tmdbId": tmdb, "title": f"Looked up {tmdb}", "images": []})
            case "POST", ["movie"]:
                for key in ("tmdbId", "qualityProfileId", "rootFolderPath"):
                    if not data.get(key):
                        return self._send(400, [{"errorMessage": f"{key} is required"}])
                self.next_id += 1
                added = dict(data, id=self.next_id, hasFile=False, sizeOnDisk=0)
                self.movies.append(added)
                self.added.append(added)
                return self._send(201, added)
            case "DELETE", ["movie", ident]:
                self.movies = [m for m in self.movies if m["id"] != int(ident)]
                self.deleted.append((int(ident), query))
                return self._send(200)
            case "PUT", ["movie", "editor"]:
                for movie in self.movies:
                    if movie["id"] in data["movieIds"] and "qualityProfileId" in data:
                        movie["qualityProfileId"] = data["qualityProfileId"]
                        continue
                    if movie["id"] in data["movieIds"]:
                        tags = set(movie["tags"])
                        tags = (
                            tags | set(data["tags"])
                            if data["applyTags"] == "add"
                            else tags - set(data["tags"])
                        )
                        movie["tags"] = sorted(tags)
                return self._send(202, [])
            case "GET", ["tag"]:
                return self._send(200, self.tags)
            case "POST", ["tag"]:
                tag = {"id": len(self.tags) + 1, "label": data["label"]}
                self.tags.append(tag)
                return self._send(201, tag)
            case "GET", ["qualityprofile"]:
                return self._send(200, self.profiles)
            case "GET", ["qualitydefinition"]:
                return self._send(200, QUALITY_DEFINITIONS)
            case "GET", ["manualimport"]:
                folder = query["folder"][0]
                assert "movieId" not in query  # with it, Radarr ignores the folder
                found = [
                    {"path": path, "folderName": folder.rsplit("/", 1)[-1], **info["item"]}
                    for path, info in self.disk.items()
                    if path.startswith(folder + "/")
                ]
                return self._send(200, found)
            case "POST", ["command"]:
                command = dict(data, id=len(self.commands) + 1, polls=0)
                self.commands.append(command)
                return self._send(201, {"id": command["id"], "status": "queued"})
            case "GET", ["command", ident]:
                command = self.commands[int(ident) - 1]
                command["polls"] += 1
                if command["polls"] == 1 and command["name"] == "ManualImport":
                    return self._send(200, {"status": "started", "started": "2026-11-30T20:00:00Z"})
                self._run(command)
                return self._send(
                    200,
                    {
                        "status": command.get("result", "completed"),
                        "started": "2026-11-30T20:00:00Z",
                        "ended": "2026-11-30T20:05:00Z",
                    },
                )
        return self._send(404, {"message": "Not Found"})

    def _run(self, command: dict[str, Any]) -> None:
        if command.get("done"):
            return
        command["done"] = True
        if command["name"] == "ManualImport" and command.get("result") != "failed":
            for item in command["files"]:
                info = self.disk.pop(item["path"])
                movie = next(m for m in self.movies if m["id"] == item["movieId"])
                new = (
                    f"{movie['rootFolderPath']}/{movie['title']}/{item['path'].rsplit('/', 1)[-1]}"
                )
                self.disk[new] = info
                movie.update(hasFile=True, movieFile=dict(info["file"], path=new))
        if command["name"] == "RescanMovie":
            movie = next(m for m in self.movies if m["id"] == command["movieId"])
            if (movie.get("movieFile") or {}).get("path") not in self.disk:
                movie.update(hasFile=False, movieFile=None)


# As Radarr's /qualitydefinition lists them (a few of them).
QUALITY_DEFINITIONS = [
    {"quality": {"id": i, "name": n, "source": src, "resolution": r, "modifier": m}}
    for i, n, src, r, m in (
        (7, "Bluray-1080p", "bluray", 1080, "none"),
        (19, "Bluray-2160p", "bluray", 2160, "none"),
        (30, "Remux-1080p", "bluray", 1080, "remux"),
        (31, "Remux-2160p", "bluray", 2160, "remux"),
        (3, "WEBDL-1080p", "webdl", 1080, "none"),
        (18, "WEBDL-2160p", "webdl", 2160, "none"),
    )
]

LIBRARY = [film(1, "Dune"), film(2, "Troy"), film(3, "The Odyssey"), film(4, "Arrival")]


@pytest.fixture
def library(tmp_path: Path):
    net = FakeNetwork()
    hd = net.add("radarr", FakeRadarr(LIBRARY, [{"id": 1, "name": "HD Bluray + WEB"}]))
    uhd = net.add(
        "radarr4k",
        FakeRadarr([], [{"id": 1, "name": "Any"}, {"id": 5, "name": "UHD Bluray + WEB"}]),
    )
    clients = (
        Client("http://radarr:7878/api/v3", transport=net, name="radarr"),
        Client("http://radarr4k:7878/api/v3", transport=net, name="radarr4k"),
    )
    fourk = FourK(tmp_path / "fourk.json", lambda: clients, FOLDER)
    return fourk, hd, uhd


def tag(radarr: FakeRadarr, tmdb: int, on: bool = True) -> None:
    if not radarr.tags:
        radarr.tags.append({"id": 9, "label": "4k"})
    movie = next(m for m in radarr.movies if m["tmdbId"] == tmdb)
    movie["tags"] = [9] if on else []


def test_a_4k_profile_is_chosen_by_its_name() -> None:
    assert profile_for([{"id": 1, "name": "Any"}, {"id": 2, "name": "Ultra-HD"}])["id"] == 2
    assert profile_for([{"id": 3, "name": "HD-1080p"}])["id"] == 3
    assert profile_for([]) is None


def test_marking_a_film_adds_a_4k_copy_and_searches_for_it(library) -> None:
    fourk, hd, uhd = library
    result = fourk.mark(2, True)
    assert result["added"] == ["Troy"]
    assert hd.tags == [{"id": 1, "label": "4k"}]  # created on first use
    assert next(m for m in hd.movies if m["tmdbId"] == 2)["tags"] == [1]
    [copy] = uhd.added
    assert copy["tmdbId"] == 2 and copy["qualityProfileId"] == 5
    assert copy["rootFolderPath"] == FOLDER
    assert copy["addOptions"] == {"searchForMovie": True} and copy["monitored"] is True
    films = fourk.films()
    assert films["films"][0] == {
        "tmdb_id": 2,
        "title": "Troy",
        "year": 2002,
        "marked": True,
        "copy": {"has_file": False, "size": 0, "ours": True},
    }
    assert films["marked"] == 1 and films["profile"] == "UHD Bluray + WEB"


def test_unmarking_removes_only_the_4k_copy(library) -> None:
    fourk, hd, uhd = library
    fourk.mark(2, True)
    copy_id = uhd.added[0]["id"]
    result = fourk.mark(2, False)
    assert result["removed"] == ["Troy"]
    assert uhd.deleted == [(copy_id, {"deleteFiles": ["true"], "addImportExclusion": ["false"]})]
    assert any(m["tmdbId"] == 2 for m in hd.movies)  # the 1080p film stays


def test_marks_made_in_radarr_are_picked_up_by_the_sync(library) -> None:
    fourk, hd, _uhd = library
    tag(hd, 1)
    tag(hd, 3)
    assert fourk.sync()["added"] == ["Dune", "The Odyssey"]
    assert fourk.sync()["added"] == []  # already there


def test_copies_added_another_way_are_never_removed(library) -> None:
    fourk, hd, uhd = library
    tag(hd, 1)
    # A 4K request (Overseerr) put Troy in the 4K Radarr directly; it isn't ours.
    uhd.movies.append({"id": 50, "tmdbId": 2, "title": "Troy", "hasFile": True})
    fourk.sync()
    tag(hd, 1, on=False)
    result = fourk.sync()
    assert result["removed"] == ["Dune"]
    assert [ident for ident, _ in uhd.deleted] == [uhd.added[0]["id"]]
    assert any(m["tmdbId"] == 2 for m in uhd.movies)


def test_nothing_is_removed_when_the_tag_itself_is_gone(library) -> None:
    fourk, hd, uhd = library
    tag(hd, 1)
    fourk.sync()
    hd.tags.clear()  # the tag was deleted or renamed in Radarr
    for movie in hd.movies:
        movie["tags"] = []
    assert fourk.sync() == {"added": [], "removed": [], "held": [], "errors": []}
    assert uhd.deleted == []


def test_nothing_is_removed_when_the_1080p_film_is_gone(library) -> None:
    fourk, hd, _uhd = library
    tag(hd, 1)
    fourk.sync()
    hd.movies = [m for m in hd.movies if m["tmdbId"] != 1]
    assert fourk.sync()["removed"] == []


def test_a_scheduled_sync_holds_many_removals_until_confirmed(library) -> None:
    fourk, hd, uhd = library
    for tmdb in (1, 2, 3, 4):
        tag(hd, tmdb)
    fourk.sync()
    assert MAX_AUTO_REMOVALS < 4
    for tmdb in (1, 2, 3, 4):
        tag(hd, tmdb, on=False)
    held = fourk.sync()
    assert held["removed"] == [] and len(held["held"]) == 4
    assert uhd.deleted == []
    assert fourk.films()["held"] == [1, 2, 3, 4]
    done = fourk.sync(confirmed=True)
    assert len(done["removed"]) == 4 and fourk.films()["held"] == []


def test_searching_the_library(library) -> None:
    fourk, *_ = library
    films = fourk.films("odys")
    assert [f["title"] for f in films["films"]] == ["The Odyssey"]
    assert films["marked"] is None  # only counted over the whole library


def test_without_a_4k_radarr_it_says_so(tmp_path: Path) -> None:
    fourk = FourK(tmp_path / "fourk.json", lambda: None, FOLDER)
    with pytest.raises(FourKError, match="Radarr 4K is not set up yet"):
        fourk.films()
    assert fourk.tick() is None


def test_an_unknown_film_cannot_be_marked(library) -> None:
    fourk, *_ = library
    with pytest.raises(FourKError, match="not in your Radarr"):
        fourk.mark(999, True)


def test_the_routes(library, scratch_layout: Layout) -> None:
    fourk, _hd, _ = library
    svc = Services(scratch_layout)
    svc.fourk = fourk
    http = TestClient(create_app(services=svc))
    assert http.get("/api/fourk/films", params={"q": "dune"}).json()["films"][0]["title"] == "Dune"
    marked = http.post("/api/fourk/mark", json={"tmdb_id": 1, "marked": True}).json()
    assert marked["added"] == ["Dune"]
    assert http.post("/api/fourk/mark", json={"tmdb_id": 999, "marked": True}).status_code == 409
    assert http.post("/api/fourk/sync", json={"confirmed": False}).json()["added"] == []
    svc.fourk = FourK(scratch_layout.state_dir / "x.json", lambda: None, FOLDER)
    assert http.get("/api/fourk/films").status_code == 409


# -- 4K films already in the 1080p library ----------------------------------------------------
UHD_FILE = {
    "quality": {
        "quality": {"id": 19, "name": "Bluray-2160p", "source": "bluray", "resolution": 2160}
    }
}
HD_FILE = {
    "quality": {
        "quality": {
            "id": 7,
            "name": "Bluray-1080p",
            "source": "bluray",
            "resolution": 1080,
            "modifier": "none",
        },
        "revision": {"version": 1},
    }
}


def quality(name: str, resolution: int, allowed: bool) -> dict[str, Any]:
    return {"quality": {"name": name, "resolution": resolution}, "items": [], "allowed": allowed}


HD_ONLY = {
    "id": 1,
    "name": "HD Bluray + WEB",
    "items": [
        quality("Bluray-1080p", 1080, True),
        quality("Bluray-2160p", 2160, False),
        {"name": "WEB 2160p", "allowed": False, "items": [quality("WEBDL-2160p", 2160, True)]},
    ],
}
ANY = {
    "id": 2,
    "name": "Any",
    "items": [
        quality("Bluray-1080p", 1080, True),
        {"name": "WEB 2160p", "allowed": True, "items": [quality("WEBDL-2160p", 2160, False)]},
    ],
}


@pytest.fixture
def mixed(tmp_path: Path):
    """A 1080p Radarr holding 4K files: Troy and Dune on a 1080p profile, Arrival on Any."""
    disk: dict[str, dict[str, Any]] = {}
    movies = []
    for tmdb, title, profile, file in (
        (1, "Dune", 1, UHD_FILE),
        (2, "Troy", 1, UHD_FILE),
        (4, "Arrival", 2, UHD_FILE),
        (3, "The Odyssey", 1, HD_FILE),
        # Labelled from its name as 1080p; Radarr measured the picture as 4K (a wide film).
        (5, "Mission: Impossible", 1, dict(HD_FILE, mediaInfo={"resolution": "3840x1600"})),
        # Really 1080p, measured so.
        (6, "Rush Hour 2", 1, dict(HD_FILE, mediaInfo={"resolution": "1920x800"})),
    ):
        path = f"/mnt/unionfs/Media/Movies/{title} ({2000 + tmdb})/{title}.mkv"
        info = {"file": dict(file, size=60 * 10**9), "item": {"quality": file["quality"]}}
        disk[path] = info
        movies.append(
            film(
                tmdb,
                title,
                hasFile=True,
                qualityProfileId=profile,
                movieFile=dict(info["file"], path=path),
            )
        )
    net = FakeNetwork()
    hd = net.add("radarr", FakeRadarr(movies, [HD_ONLY, ANY], disk))
    uhd = net.add("radarr4k", FakeRadarr([], [{"id": 5, "name": "UHD Bluray + WEB"}], disk))
    clients = (
        Client("http://radarr:7878/api/v3", transport=net, name="radarr"),
        Client("http://radarr4k:7878/api/v3", transport=net, name="radarr4k"),
    )
    return FourK(tmp_path / "fourk.json", lambda: clients, FOLDER), hd, uhd, disk


def test_a_profile_that_accepts_2160p_is_recognised() -> None:
    from saltbox_ui.fourk import accepts_uhd

    assert accepts_uhd(ANY) is True  # a 2160p quality inside an allowed group
    assert accepts_uhd(HD_ONLY) is False
    assert accepts_uhd(None) is False


def test_4k_files_in_the_1080p_library_are_found_with_what_blocks_each(mixed) -> None:
    fourk, *_ = mixed
    found = {f["title"]: f for f in fourk.found()["films"]}
    # By the measured picture when Radarr has one, else by the label: The Odyssey and Rush
    # Hour 2 are 1080p; Mission: Impossible is 4K although it is labelled 1080p.
    assert set(found) == {"Arrival", "Dune", "Troy", "Mission: Impossible"}
    assert found["Mission: Impossible"]["resolution"] == "3840x1600"
    assert found["Mission: Impossible"]["quality"] == "Bluray-1080p"
    assert fourk.found()["unmeasured"] == 1  # The Odyssey: only its label to go on
    assert found["Dune"]["blocked"] == "" and found["Dune"]["quality"] == "Bluray-2160p"
    assert found["Dune"]["size"] == 60 * 10**9 and found["Dune"]["profile_to"] == ""
    # On a profile that accepts 4K: movable, and put on a 1080p one before the search.
    assert found["Arrival"]["blocked"] == ""
    assert found["Arrival"]["profile_to"] == "HD Bluray + WEB"


def test_without_a_1080p_profile_a_film_on_any_waits(mixed) -> None:
    fourk, hd, *_ = mixed
    hd.profiles = [ANY]
    found = {f["title"]: f for f in fourk.found()["films"]}
    assert "no 1080p profile to move it to" in found["Arrival"]["blocked"]


def test_a_4k_film_moves_to_radarr_4k_and_the_1080p_radarr_then_searches(mixed) -> None:
    fourk, hd, uhd, disk = mixed
    result = fourk.move([1, 99])
    assert result["started"] == ["Dune"]
    assert result["skipped"] == [
        {"title": "99", "why": "its file is not 4K, or it is not in Radarr"}
    ]
    [copy] = uhd.added
    assert copy["addOptions"] == {"searchForMovie": False}  # it has a file coming
    [command] = uhd.commands
    assert command["name"] == "ManualImport" and command["importMode"] == "move"
    assert command["files"][0]["path"].endswith("/Movies/Dune (2001)/Dune.mkv")
    assert command["files"][0]["movieId"] == copy["id"]
    assert next(m for m in hd.movies if m["tmdbId"] == 1)["tags"]  # marked for 4K
    assert fourk.found()["moving"] == 1

    assert fourk.finish_moves() == []  # Radarr 4K is still importing: nothing else yet
    assert hd.commands == []
    assert fourk.finish_moves() == []  # imported: the 1080p Radarr rescans
    assert [c["name"] for c in hd.commands] == ["RescanMovie"]
    assert any(p.startswith(FOLDER) for p in disk)
    assert fourk.finish_moves() == ["Dune"]  # rescanned: it searches for 1080p
    assert [c["name"] for c in hd.commands] == ["RescanMovie", "MoviesSearch"]
    assert hd.commands[1]["movieIds"] == [next(m["id"] for m in hd.movies if m["tmdbId"] == 1)]
    dune = next(m for m in hd.movies if m["tmdbId"] == 1)
    assert dune["hasFile"] is False
    assert next(m for m in uhd.movies if m["tmdbId"] == 1)["hasFile"] is True
    assert fourk.found()["moving"] == 0
    # It is ours now: unmarking it removes the 4K copy, never the 1080p film.
    assert fourk.films("dune")["films"][0]["copy"]["ours"] is True


def test_a_failed_import_is_reported_and_nothing_else_happens(mixed) -> None:
    fourk, hd, uhd, _ = mixed
    fourk.move([2])
    uhd.commands[0]["result"] = "failed"
    fourk.finish_moves()
    fourk.finish_moves()
    assert hd.commands == []
    assert fourk.found()["failed"] == ["Troy: Radarr 4K's import failed; nothing was moved"]


def test_moves_are_carried_on_by_the_schedule(mixed) -> None:
    fourk, hd, _uhd, _ = mixed
    fourk.move([2])
    for _ in range(3):
        fourk.tick(clock=lambda: 0.0)
    assert [c["name"] for c in hd.commands] == ["RescanMovie", "MoviesSearch"]


def test_the_move_routes(mixed, scratch_layout: Layout) -> None:
    fourk, *_ = mixed
    svc = Services(scratch_layout)
    svc.fourk = fourk
    http = TestClient(create_app(services=svc))
    assert len(http.get("/api/fourk/found").json()["films"]) == 4
    assert http.post("/api/fourk/move", json={"tmdb_ids": [2]}).json()["started"] == ["Troy"]
    assert http.post("/api/fourk/move", json={"tmdb_ids": []}).status_code == 422


def test_a_film_on_any_is_switched_to_1080p_only_after_its_4k_file_has_gone(mixed) -> None:
    fourk, hd, _uhd, _ = mixed
    arrival = next(m for m in hd.movies if m["tmdbId"] == 4)
    assert fourk.move([4])["started"] == ["Arrival"]
    fourk.finish_moves()
    fourk.finish_moves()
    assert arrival["qualityProfileId"] == ANY["id"]  # still Any while the 4K file is there
    fourk.finish_moves()
    assert arrival["qualityProfileId"] == HD_ONLY["id"]
    assert [c["name"] for c in hd.commands] == ["RescanMovie", "MoviesSearch"]


def test_a_mislabelled_4k_file_is_imported_as_2160p(mixed) -> None:
    fourk, _hd, uhd, _ = mixed
    assert fourk.move([5])["started"] == ["Mission: Impossible"]
    quality = uhd.commands[0]["files"][0]["quality"]
    assert quality["quality"]["name"] == "Bluray-2160p" and quality["quality"]["id"] == 19
    assert quality["revision"] == {"version": 1}  # the rest of Radarr's reading is kept


def test_the_2160p_counterpart_keeps_the_source_and_kind() -> None:
    from saltbox_ui.fourk import uhd_quality

    remux = {"name": "Remux-1080p", "source": "bluray", "modifier": "remux", "resolution": 1080}
    web = {"name": "WEBDL-1080p", "source": "webdl", "modifier": "none", "resolution": 1080}
    unknown = {"name": "Unknown", "source": "unknown", "modifier": "none", "resolution": 0}
    assert uhd_quality(remux, QUALITY_DEFINITIONS)["name"] == "Remux-2160p"
    assert uhd_quality(web, QUALITY_DEFINITIONS)["name"] == "WEBDL-2160p"
    assert uhd_quality(unknown, QUALITY_DEFINITIONS)["name"] == "Bluray-2160p"


# -- Plex's measurements -----------------------------------------------------------------------
class FakePlexLibrary:
    """Plex's movie library as /library/sections and /all list it."""

    def __init__(self, files: dict[str, dict[str, Any]]):
        self.files = files

    def handle(self, method: str, path: str, headers: dict[str, str], body: bytes | None):
        assert headers.get("Accept") == "application/json"
        if path == "/library/sections":
            sections = [{"key": "1", "type": "movie"}, {"key": "2", "type": "show"}]
            return Response(200, json.dumps({"MediaContainer": {"Directory": sections}}).encode())
        if path.startswith("/library/sections/1/all"):
            items = [
                {"Media": [{**media, "Part": [{"file": file}]}]}
                for file, media in self.files.items()
            ]
            return Response(200, json.dumps({"MediaContainer": {"Metadata": items}}).encode())
        raise AssertionError(f"Plex was asked for {path}")


def test_plex_measurements_find_4k_files_radarr_labels_720p(mixed) -> None:
    fourk, hd, *_ = mixed
    # The Odyssey: Radarr says Bluray-1080p and never measured it; Plex measured it as 4K.
    odyssey = next(m for m in hd.movies if m["tmdbId"] == 3)
    net = FakeNetwork()
    net.add(
        "plex",
        FakePlexLibrary(
            {
                odyssey["movieFile"]["path"]: {"width": 3840, "height": 2160},
                "/elsewhere/Not In Radarr.mkv": {"videoResolution": "4k"},
            }
        ),
    )
    fourk.plex = lambda: Client("http://plex:32400", transport=net, name="plex")
    found = {f["title"]: f for f in fourk.found()["films"]}
    assert found["The Odyssey"]["resolution"] == "3840x2160"
    assert found["The Odyssey"]["measured_by"] == "plex"
    assert found["Mission: Impossible"]["measured_by"] == "radarr"
    assert found["Dune"]["measured_by"] == ""  # only its 2160p label
    assert fourk.found()["unmeasured"] == 0


def test_plex_that_cant_be_read_falls_back_to_radarr(mixed) -> None:
    fourk, *_ = mixed
    net = FakeNetwork()  # no Plex there
    fourk.plex = lambda: Client("http://plex:32400", transport=net, name="plex")
    assert {f["title"] for f in fourk.found()["films"]} == {
        "Arrival",
        "Dune",
        "Troy",
        "Mission: Impossible",
    }


def test_a_run_of_moves_says_how_far_it_has_got_and_how_long_is_left(mixed) -> None:
    from datetime import UTC, datetime

    fourk, *_ = mixed
    assert fourk.progress() is None
    fourk.move([1, 2, 5])  # 60 GB each
    waiting = fourk.progress()
    assert waiting is not None
    assert (waiting["total"], waiting["done"], waiting["waiting"]) == (3, 0, 3)
    assert waiting["seconds_left"] is None  # no move has finished to go by
    fourk.finish_moves()  # Radarr has started them
    started = datetime(2026, 11, 30, 20, 0, tzinfo=UTC).timestamp()
    moving = fourk.progress(now=started + 60)
    assert moving is not None and moving["current"]["size"] == 60 * 10**9
    fourk.finish_moves()  # each took 5 minutes: 200 MB/s
    fourk.finish_moves()
    assert fourk.progress() is None  # all done
    state = fourk._state()
    assert state["batch"] == {"total": 3, "done": 3}
    assert state["history"][0] == {"size": 60 * 10**9, "seconds": 300.0}


def test_time_left_goes_by_the_speed_of_finished_moves(mixed) -> None:
    fourk, *_ = mixed
    fourk.move([1, 2])
    fourk._update(
        history=[{"size": 60 * 10**9, "seconds": 300.0}],
        moving={
            "1": {"title": "Dune", "size": 60 * 10**9, "state": "moving", "started": 1000.0},
            "2": {"title": "Troy", "size": 60 * 10**9, "state": "waiting"},
        },
    )
    progress = fourk.progress(now=1100.0)
    assert progress is not None
    assert progress["bytes_per_second"] == 200 * 10**6
    assert progress["seconds_left"] == 600.0 - 100.0  # two films at 5 minutes, 100 s in
    assert progress["current"]["title"] == "Dune" and progress["waiting"] == 1


def test_moves_started_before_sizes_were_kept_get_them_from_radarr(mixed) -> None:
    fourk, *_ = mixed
    fourk.move([1])
    state = fourk._state()
    for step in state["moving"].values():
        del step["size"], step["state"]
    fourk._update(moving=state["moving"], batch=None)
    assert fourk.progress()["seconds_left"] is None  # no size: no estimate, not a wrong one
    fourk.finish_moves()
    assert next(iter(fourk._state()["moving"].values()))["size"] == 60 * 10**9
