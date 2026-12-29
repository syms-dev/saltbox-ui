from __future__ import annotations

import json
import urllib.parse
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from saltbox_ui.anime import Anime, AnimeError, certain, profile_for, why_anime
from saltbox_ui.appsetup.http import Client, Response, SetupError
from saltbox_ui.config import Inventory
from saltbox_ui.daemon import Services, create_app
from saltbox_ui.layout import Layout
from tests.fake_apps import FakeNetwork

TV = "/mnt/unionfs/Media/TV"
ANIME = "/mnt/unionfs/Media/Anime"
PROFILES = [{"id": 1, "name": "Any"}, {"id": 5, "name": "[Anime] Remux-1080p"}]


class FakeSonarr:
    """A Sonarr's series, episodes and commands, as its v3 API serves them (v4.0's code).

    ``disk`` is shared between two of them: video path -> (tvdb id, season, episode).
    """

    def __init__(self, disk: dict[str, tuple[int, int, int]], known: dict[int, list], folder: str):
        self.disk = disk
        self.known = known  # tvdb id -> its episodes, as TheTVDB lists them
        self.series: dict[int, dict[str, Any]] = {}
        self.episodes: dict[int, list[dict[str, Any]]] = {}
        self.commands: list[dict[str, Any]] = []
        self.queue: list[dict[str, Any]] = []
        self.tags: list[dict[str, Any]] = []
        self.rootfolders = [{"id": 1, "path": folder}]
        self.deleted: list[dict[str, str]] = []
        self.unrecognised: set[str] = set()
        self.move_fails = ""  # "", "error" (path put back) or "restart" (stopped part way)
        self.down = False
        self.log: list[str] = []

    def add(self, tvdb: int, title: str, **extra: Any) -> dict[str, Any]:
        ident = len(self.series) + len(self.deleted) + 1
        show = {
            "id": ident,
            "tvdbId": tvdb,
            "title": title,
            "path": f"{self.rootfolders[0]['path']}/{title}",
            "rootFolderPath": self.rootfolders[0]["path"],
            "seriesType": "standard",
            "genres": [],
            "monitored": True,
            "seasonFolder": True,
            "monitorNewItems": "all",
            "seasons": [{"seasonNumber": 1, "monitored": True}],
            "tags": [],
            "statistics": {"sizeOnDisk": 0, "episodeFileCount": 0},
            **extra,
        }
        self.series[ident] = show
        self.episodes[ident] = [
            {
                "id": ident * 1000 + i,
                "seasonNumber": s,
                "episodeNumber": e,
                "hasFile": False,
                "monitored": True,
            }
            for i, (s, e) in enumerate(self.known[tvdb])
        ]
        self.scan(ident)
        return show

    def scan(self, ident: int) -> None:
        show = self.series[ident]
        have = {
            (s, e)
            for path, (tvdb, s, e) in self.disk.items()
            if path.startswith(show["path"] + "/")
            and tvdb == show["tvdbId"]
            and path not in self.unrecognised
        }
        for episode in self.episodes[ident]:
            episode["hasFile"] = (episode["seasonNumber"], episode["episodeNumber"]) in have
        show["statistics"] = {"sizeOnDisk": len(have) * 10**9, "episodeFileCount": len(have)}

    def run(self, command: dict[str, Any]) -> None:
        """What Sonarr does when it gets to a command."""
        command.update(
            status="completed", started="2026-12-29T10:00:00Z", ended="2026-12-29T10:01:00Z"
        )
        if command["name"] == "RescanSeries":
            self.scan(command["body"]["seriesId"])
        if command["name"] == "MoveSeries":
            body = command["body"]
            videos = [p for p in self.disk if p.startswith(body["sourcePath"] + "/")]
            if self.move_fails == "error":
                self.series[body["seriesId"]]["path"] = body["sourcePath"]
                return
            if self.move_fails == "restart":
                command["status"] = "orphaned"
                videos = videos[:1]
            for path in videos:
                self.disk[body["destinationPath"] + path.removeprefix(body["sourcePath"])] = (
                    self.disk.pop(path)
                )

    def work(self) -> None:
        for command in self.commands:
            if command["status"] in ("queued", "started"):
                self.run(command)

    def command(self, name: str, **body: Any) -> dict[str, Any]:
        command = {"id": len(self.commands) + 1, "name": name, "status": "queued", "body": body}
        self.commands.append(command)
        return command

    def handle(self, method: str, path: str, headers: dict[str, str], body: bytes | None):
        def send(status: int, data: Any = None) -> Response:
            return Response(status, json.dumps(data).encode() if data is not None else b"")

        if self.down:
            raise SetupError("cannot reach it")
        parts = urllib.parse.urlsplit(path)
        query = dict(urllib.parse.parse_qsl(parts.query))
        data = json.loads(body) if body else None
        resource = parts.path.removeprefix("/api/v3/")
        self.log.append(f"{method} {resource}")
        match method, resource.split("/"):
            case "GET", ["series"]:
                return send(200, list(self.series.values()))
            case "GET", ["series", ident]:
                return send(200, self.series[int(ident)])
            case "POST", ["series"]:
                assert data["addOptions"]["monitor"] == "skip"
                kept = {k: v for k, v in data.items() if k not in ("title", "addOptions")}
                show = self.add(data["tvdbId"], data["title"], **kept)
                # Added empty; the refresh Sonarr queues itself reads the folder.
                for episode in self.episodes[show["id"]]:
                    episode["hasFile"] = False
                self.command("RefreshSeries", seriesIds=[show["id"]])
                return send(201, show)
            case "PUT", ["series", "editor"]:
                for ident in data["seriesIds"]:
                    changes = {k: data[k] for k in ("monitored", "seriesType") if k in data}
                    self.series[ident].update(changes)
                return send(202, [])
            case "PUT", ["series", ident]:
                show = self.series[int(ident)]
                if query.get("moveFiles") == "true":
                    self.command(
                        "MoveSeries",
                        seriesId=show["id"],
                        sourcePath=show["path"],
                        destinationPath=data["path"],
                    )
                show.update(data)
                return send(202, show)
            case "DELETE", ["series", ident]:
                self.deleted.append({"tvdb": self.series.pop(int(ident))["tvdbId"], **query})
                return send(200, {})
            case "GET", ["episode"]:
                return send(200, self.episodes[int(query["seriesId"])])
            case "PUT", ["episode", "monitor"]:
                for episodes in self.episodes.values():
                    for episode in episodes:
                        if episode["id"] in data["episodeIds"]:
                            episode["monitored"] = data["monitored"]
                return send(202, [])
            case "GET", ["queue", "details"]:
                wanted = query.get("seriesId")
                return send(200, [q for q in self.queue if wanted in (None, str(q["seriesId"]))])
            case "GET", ["filesystem", "mediafiles"]:
                return send(
                    200, [{"path": p} for p in self.disk if p.startswith(query["path"] + "/")]
                )
            case "GET", ["command"]:
                return send(200, self.commands)
            case "GET", ["command", ident]:
                return send(200, self.commands[int(ident) - 1])
            case "POST", ["command"]:
                name = data.pop("name")
                return send(201, self.command(name, **data))
            case "GET", ["qualityprofile"]:
                return send(200, PROFILES)
            case "GET", ["rootfolder"]:
                return send(200, self.rootfolders)
            case "GET", ["tag"]:
                return send(200, self.tags)
            case "POST", ["tag"]:
                self.tags.append({"id": len(self.tags) + 1, "label": data["label"]})
                return send(201, self.tags[-1])
        return send(404, {"message": "Not Found"})


BEBOP, FRIEREN, DARK, TOTORO = 1, 2, 3, 4


class Box:
    def __init__(self, tmp_path: Path):
        self.disk: dict[str, tuple[int, int, int]] = {}
        known = {tvdb: [(0, 1), (1, 1), (1, 2), (1, 3)] for tvdb in (BEBOP, FRIEREN, DARK, TOTORO)}
        net = FakeNetwork()
        for title, tvdb in (("Cowboy Bebop", BEBOP), ("Dark", DARK)):
            for episode in (1, 2):
                self.disk[f"{TV}/{title}/Season 01/{title} S01E0{episode}.mkv"] = (tvdb, 1, episode)
        self.tv = net.add("sonarr", FakeSonarr(self.disk, known, TV))
        self.anime = net.add("sonarranime", FakeSonarr(self.disk, known, ANIME))
        self.bebop = self.tv.add(BEBOP, "Cowboy Bebop", genres=["Animation", "Anime"], tags=[1])
        self.tv.tags = [{"id": 1, "label": "3-sam"}]
        self.dark = self.tv.add(DARK, "Dark", genres=["Drama"])
        self.plex_told = 0
        clients = tuple(
            Client(f"http://{n}:8989/api/v3", transport=net, name=n)
            for n in ("sonarr", "sonarranime")
        )
        self.engine = Anime(tmp_path / "anime.json", lambda: clients, ANIME, moved=self.told)

    def told(self) -> None:
        self.plex_told += 1

    def tick(self, times: int = 1) -> None:
        """Both Sonarrs work through their commands, then the daemon's minute comes."""
        for _ in range(times):
            self.tv.work()
            self.anime.work()
            self.engine.tick(clock=lambda: 1.0)

    def files(self, folder: str) -> int:
        return sum(1 for path in self.disk if path.startswith(folder + "/"))


@pytest.fixture
def box(tmp_path: Path) -> Box:
    return Box(tmp_path)


def test_what_counts_as_anime() -> None:
    assert why_anime({"genres": ["Animation", "Anime"]}) == "genre Anime"
    assert why_anime({"seriesType": "anime"}) == "set to Anime in Sonarr"
    japanese = {"genres": ["Animation"], "originalLanguage": {"name": "Japanese"}}
    assert why_anime(japanese) == "Japanese animation" and not certain(japanese)
    assert why_anime({"genres": ["Animation"], "originalLanguage": {"name": "English"}}) == ""
    assert profile_for(PROFILES) == PROFILES[1]
    assert profile_for(PROFILES[:1]) == PROFILES[0] and profile_for([]) is None


def test_the_list_offers_anime_and_a_search_finds_the_rest(box: Box) -> None:
    listed = box.engine.shows()
    assert [(s["title"], s["why"], s["blocked"]) for s in listed["shows"]] == [
        ("Cowboy Bebop", "genre Anime", "")
    ]
    assert listed["shows"][0]["episodes"] == 2
    assert listed["profile"] == "[Anime] Remux-1080p"
    assert [s["title"] for s in box.engine.shows("dar")["shows"]] == ["Dark"]
    box.tv.queue = [{"seriesId": box.bebop["id"]}]
    assert "download" in box.engine.shows()["shows"][0]["blocked"]


def test_a_show_moves_with_everything_about_it(box: Box) -> None:
    box.tv.episodes[box.bebop["id"]][3]["monitored"] = False  # S01E03: not wanted
    started = box.engine.move([BEBOP])
    assert started == {"started": ["Cowboy Bebop"], "skipped": []}
    assert box.tv.series[box.bebop["id"]]["monitored"] is False  # nothing new is fetched
    assert box.engine.shows()["progress"]["total"] == 1
    box.tick(6)
    assert box.files(f"{TV}/Cowboy Bebop") == 0 and box.files(f"{ANIME}/Cowboy Bebop") == 2
    (moved,) = box.anime.series.values()
    assert moved["path"] == f"{ANIME}/Cowboy Bebop"
    assert (moved["seriesType"], moved["qualityProfileId"]) == ("anime", 5)
    assert moved["monitored"] is True
    episodes = box.anime.episodes[moved["id"]]
    assert [e["monitored"] for e in episodes] == [True, True, True, False]
    assert box.anime.tags == [{"id": 1, "label": "3-sam"}] and moved["tags"] == [1]
    # The first Sonarr forgot it, and was told to leave the files.
    assert box.tv.deleted == [
        {"tvdb": BEBOP, "deleteFiles": "false", "addImportListExclusion": "true"}
    ]
    assert list(box.tv.series) == [box.dark["id"]]
    assert box.files(f"{TV}/Dark") == 2
    assert box.plex_told == 1
    after = box.engine.shows()
    assert after["moving"] == 0 and after["progress"] is None and after["in_anime"] == 1
    # Asked for by hand: nothing is searched for.
    assert not [c for c in box.anime.commands if "Search" in c["name"]]


def test_the_first_sonarr_keeps_a_show_until_the_other_has_every_episode(box: Box) -> None:
    lost = f"{ANIME}/Cowboy Bebop/Season 01/Cowboy Bebop S01E02.mkv"
    box.anime.unrecognised.add(lost)
    box.engine.move([BEBOP])
    box.tick(10)
    assert box.bebop["id"] in box.tv.series and not box.tv.deleted
    (waiting,) = box.engine.shows()["waiting"]
    assert "recognises 1 of its 2 episodes" in waiting
    assert len([c for c in box.anime.commands if c["name"] == "RescanSeries"]) == 3
    # Matched by hand in Sonarr Anime: the move finishes by itself.
    box.anime.unrecognised.clear()
    box.anime.scan(1)
    box.tick()
    assert len(box.tv.deleted) == 1 and box.engine.shows()["waiting"] == []


def test_a_failed_move_leaves_the_show_where_it_was(box: Box) -> None:
    box.tv.move_fails = "error"
    box.engine.move([BEBOP])
    box.tick(3)
    show = box.tv.series[box.bebop["id"]]
    assert show["path"] == f"{TV}/Cowboy Bebop" and show["monitored"] is True
    assert not box.anime.series and not box.tv.deleted
    (why,) = box.engine.shows()["failed"]
    assert "could not move its folder" in why and "Nothing was deleted" in why
    # Tried again, it goes through, and the message goes.
    box.tv.move_fails = ""
    assert box.engine.move([BEBOP])["started"] == ["Cowboy Bebop"]
    box.tick(6)
    assert len(box.tv.deleted) == 1 and box.engine.shows()["failed"] == []


def test_a_sonarr_restarted_in_the_middle_of_a_move(box: Box) -> None:
    box.tv.move_fails = "restart"
    box.engine.move([BEBOP])
    box.tick(3)
    assert box.files(TV + "/Cowboy Bebop") == 1 and box.files(ANIME) == 1
    assert box.tv.series[box.bebop["id"]]["path"] == f"{TV}/Cowboy Bebop"
    assert not box.anime.series and not box.tv.deleted
    assert "1 video did move" in box.engine.shows()["failed"][0]
    box.tv.move_fails = ""
    assert box.engine.move([BEBOP])["started"] == ["Cowboy Bebop"]  # its own files are no obstacle
    box.tick(6)
    assert box.files(TV + "/Cowboy Bebop") == 0 and box.files(ANIME) == 2
    assert len(box.tv.deleted) == 1


def test_what_is_not_moved(box: Box) -> None:
    box.disk[f"{ANIME}/Cowboy Bebop/other.mkv"] = (99, 1, 1)
    result = box.engine.move([BEBOP, 77])
    assert result["started"] == []
    whys = {s["title"]: s["why"] for s in result["skipped"]}
    assert "already videos in" in whys["Cowboy Bebop"] and "not in your first" in whys["77"]
    del box.disk[f"{ANIME}/Cowboy Bebop/other.mkv"]
    box.tv.queue = [{"seriesId": box.bebop["id"]}]
    assert "under way" in box.engine.move([BEBOP])["skipped"][0]["why"]
    box.tv.queue = []
    box.anime.rootfolders = []
    with pytest.raises(AnimeError, match="connect Sonarr Anime first"):
        box.engine.move([BEBOP])
    assert not box.tv.commands


def test_a_download_that_started_is_waited_for(box: Box) -> None:
    box.engine.move([BEBOP])
    box.tv.queue = [{"seriesId": box.bebop["id"]}]
    box.tick(6)
    assert not box.tv.deleted and "waiting for a download" in box.engine.shows()["waiting"][0]
    # It came in, to the moved folder: Sonarr Anime has to have it too.
    box.disk[f"{ANIME}/Cowboy Bebop/Season 01/Cowboy Bebop S01E03.mkv"] = (BEBOP, 1, 3)
    box.tv.scan(box.bebop["id"])
    box.tv.queue = []
    box.tick(3)
    assert len(box.tv.deleted) == 1
    assert sum(e["hasFile"] for e in box.anime.episodes[1]) == 3


def test_a_restart_of_this_app_or_an_app_that_is_down_loses_nothing(box: Box) -> None:
    box.engine.move([BEBOP])
    box.tick(1)
    box.anime.down = True
    box.tick(2)
    assert not box.tv.deleted
    box.anime.down = False
    again = Anime(box.engine.state_path, box.engine.clients, ANIME, moved=box.told)
    box.engine = again
    box.tick(6)
    assert len(box.tv.deleted) == 1 and len(box.anime.series) == 1


def test_new_anime_moves_by_itself_only_when_asked_to(box: Box) -> None:
    box.tv.add(TOTORO, "Maybe", genres=["Animation"], originalLanguage={"name": "Japanese"})
    box.tick(2)
    assert not box.tv.commands
    box.engine.set_auto(True)
    box.tick(8)
    assert [d["tvdb"] for d in box.tv.deleted] == [BEBOP]  # not the one it isn't sure of
    # A request moved before its first search: what is missing is searched for there.
    search = [c for c in box.anime.commands if c["name"] == "MissingEpisodeSearch"]
    assert [c["body"] for c in search] == [{"seriesId": 1, "monitored": True}]


def test_new_shows_get_the_anime_type_once(box: Box) -> None:
    show = box.anime.add(FRIEREN, "Frieren")
    box.tick()
    assert show["seriesType"] == "anime"
    show["seriesType"] = "standard"  # set back by hand
    box.engine._last_scheduled = None
    box.tick()
    assert show["seriesType"] == "standard"


def test_the_routes(box: Box, scratch_layout: Layout) -> None:
    svc = Services(scratch_layout)
    svc.anime = box.engine
    http = TestClient(create_app(services=svc))
    assert http.get("/api/anime/shows").json()["shows"][0]["title"] == "Cowboy Bebop"
    assert http.put("/api/anime/auto", json={"on": True}).json() == {"auto": True}
    assert http.get("/api/anime/shows").json()["auto"] is True
    moved = http.post("/api/anime/move", json={"tvdb_ids": [BEBOP]}).json()
    assert moved["started"] == ["Cowboy Bebop"]
    box.tv.down = True
    assert http.get("/api/anime/shows").status_code == 502
    svc.anime = Anime(scratch_layout.state_dir / "x.json", lambda: None, ANIME)
    assert http.get("/api/anime/shows").status_code == 409


def test_sonarr_comes_first(scratch_layout: Layout, monkeypatch) -> None:
    from saltbox_ui.daemon import routes as daemon_routes

    monkeypatch.setattr(daemon_routes, "_containers_or_none", lambda: [])
    http = TestClient(create_app(services=Services(scratch_layout)))
    answer = http.post("/api/anime/setup")
    assert answer.status_code == 409 and "install Sonarr first" in answer.json()["detail"]
    assert Inventory(scratch_layout.inventory).instances("sonarr", ["sonarr"]) == ["sonarr"]
