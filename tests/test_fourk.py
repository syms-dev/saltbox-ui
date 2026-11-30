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

    def __init__(self, movies: list[dict[str, Any]], profiles: list[dict[str, Any]]):
        self.movies = [dict(m, id=i + 1) for i, m in enumerate(movies)]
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
        return self._send(404, {"message": "Not Found"})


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
