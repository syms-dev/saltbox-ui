from __future__ import annotations

import json
from pathlib import Path

import pytest

from saltbox_ui.appsetup import AppSetup, summarize
from saltbox_ui.appsetup.discover import discover, sabnzbd_api_key, xml_api_key
from saltbox_ui.appsetup.tasks import Task as SetupTask
from saltbox_ui.appsetup.tasks import check_all, sab_folders
from saltbox_ui.config import ConfigService, Inventory
from saltbox_ui.layout import Layout
from saltbox_ui.plex import write_plex_facts
from tests.fake_apps import FakeArr, FakeNetwork, FakePlex, FakeQbit, FakeSab, qbit_log

KEYS = {"sonarr": "s" * 32, "radarr": "r" * 32, "lidarr": "l" * 32, "prowlarr": "p" * 32}


def install(layout: Layout, *apps: str) -> None:
    for app in apps:
        folder = layout.appdata / app
        folder.mkdir(parents=True, exist_ok=True)
        if app in KEYS:
            (folder / "config.xml").write_text(
                f"<Config>\n  <Port>1</Port>\n  <ApiKey>{KEYS[app]}</ApiKey>\n</Config>\n"
            )


@pytest.fixture
def box(scratch_layout: Layout):
    config = ConfigService(scratch_layout)
    config.ensure_exists("accounts")
    config.set("accounts", "user.name", "seed")
    config.set("accounts", "user.pass", "a-long-password-123")
    install(
        scratch_layout,
        "sonarr",
        "radarr",
        "lidarr",
        "prowlarr",
        "qbittorrent",
        "autoscan",
        "plex",
        "bazarr",
        "seerr",
    )
    write_plex_facts(scratch_layout, instance="plex", client_id="Saltboxabc", token="plex-token")
    net = FakeNetwork()
    apps = {role: net.add(role, FakeArr(role, key)) for role, key in KEYS.items()}
    apps["qbittorrent"] = net.add("qbittorrent", FakeQbit("seed", "a-long-password-123"))
    apps["plex"] = net.add("plex", FakePlex("plex-token"))
    made: list[Path] = []
    setup = AppSetup(
        scratch_layout,
        transport=net,
        resolver=lambda name: name,
        ensure_dir=made.append,
        dir_exists=lambda path: path in made,
        log_reader=lambda name: qbit_log(net.apps[name]) if name == "qbittorrent" else "",
    )
    return setup, apps, net, made


def by_id(tasks):
    return {task.id: task for task in tasks}


def test_discovery_reads_keys_ports_and_login(scratch_layout: Layout) -> None:
    install(scratch_layout, "sonarr", "qbittorrent")
    config = ConfigService(scratch_layout)
    config.ensure_exists("accounts")
    config.set("accounts", "user.pass", "pw-123456789012")
    Inventory(scratch_layout.inventory).update({"sonarr_role_web_port": "18989"})
    found = discover(scratch_layout)
    sonarr = found.first("sonarr")
    assert sonarr.api_key == KEYS["sonarr"]
    assert sonarr.port == 18989
    assert sonarr.url == "http://sonarr:18989"
    assert found.first("radarr") is None
    assert found.first("qbittorrent").api_key == ""
    assert found.password == "pw-123456789012"


def test_key_readers(tmp_path: Path) -> None:
    xml = tmp_path / "config.xml"
    xml.write_text("<Config><ApiKey> abc123 </ApiKey></Config>")
    assert xml_api_key(xml) == "abc123"
    assert xml_api_key(tmp_path / "missing.xml") == ""
    ini = tmp_path / "sabnzbd.ini"
    ini.write_text("__version__ = 19\n[misc]\nhost = ::\napi_key = sabkey\n")
    assert sabnzbd_api_key(ini) == "sabkey"


def test_status_before_setup(box) -> None:
    setup, *_ = box
    tasks = setup.status()
    counts = summarize(tasks)
    assert counts["error"] == 0
    status = {task.id: task.status for task in tasks}
    assert status["qbittorrent:login"] == "done"
    assert status["sonarr:downloadclient"] == "done"  # stock values already match the docs
    assert status["sonarr:mediamanagement"] == "todo"
    assert status["plex:preferences"] == "todo"
    assert counts["manual"] == 2  # Bazarr and Seerr
    ids = set(by_id(tasks))
    assert {
        "qbittorrent:folders",
        "sonarr:rootfolder",
        "sonarr:qbittorrent",
        "sonarr:autoscan",
        "prowlarr:sonarr",
        "prowlarr:radarr",
        "prowlarr:lidarr",
        "prowlarr:qbittorrent",
        "plex:radarr",
        "plex:sonarr",
        "plex:lidarr",
    } <= ids
    seerr = by_id(tasks)["seerr"]
    assert KEYS["radarr"] in seerr.detail and "pick your Plex server" in seerr.detail
    assert "Import Users From Plex" in seerr.detail
    assert "a-long-password" not in " ".join(t.detail for t in tasks)


def test_apply_connects_everything(box) -> None:
    setup, apps, _net, made = box
    tasks = setup.apply()
    errors = [(t.id, t.detail) for t in tasks if t.status == "error"]
    assert errors == []
    assert summarize(tasks)["todo"] == 0

    assert apps["qbittorrent"].preferences["save_path"].endswith("/qbittorrent/completed/")
    assert apps["qbittorrent"].preferences["temp_path_enabled"] is True
    assert Path("/mnt/unionfs/downloads/torrents/qbittorrent/incoming") in made
    assert Path("/mnt/unionfs/Media/Music") in made

    sonarr = apps["sonarr"]
    assert [f["path"] for f in sonarr.rootfolders] == ["/mnt/unionfs/Media/TV"]
    client = sonarr.downloadclients[0]
    values = {f["name"]: f["value"] for f in client["fields"]}
    assert values["host"] == "qbittorrent" and values["port"] == 8080
    assert values["username"] == "seed" and values["password"] == "a-long-password-123"
    assert values["tvCategory"] == "sonarr"
    assert values["tvImportedCategory"] is None
    hook = sonarr.notifications[0]
    hook_values = {f["name"]: f["value"] for f in hook["fields"]}
    assert hook_values["url"] == "http://autoscan:3030/triggers/sonarr"
    assert hook_values["method"] == 1
    assert hook["onDownload"] and hook["onUpgrade"] and hook["onEpisodeFileDelete"]
    assert not hook["onGrab"] and not hook["onHealthIssue"]

    lidarr_root = apps["lidarr"].rootfolders[0]
    assert lidarr_root["defaultQualityProfileId"] == 4
    assert lidarr_root["defaultMetadataProfileId"] == 7
    assert {f["name"]: f["value"] for f in apps["lidarr"].downloadclients[0]["fields"]}[
        "musicCategory"
    ] == "lidarr"

    linked = {
        item["implementation"]: {f["name"]: f["value"] for f in item["fields"]}
        for item in apps["prowlarr"].applications
    }
    assert linked["Sonarr"]["baseUrl"] == "http://sonarr:8989"
    assert linked["Sonarr"]["prowlarrUrl"] == "http://prowlarr:9696"
    assert linked["Radarr"]["apiKey"] == KEYS["radarr"]
    assert apps["prowlarr"].applications[0]["syncLevel"] == "fullSync"
    prowlarr_client = {f["name"]: f["value"] for f in apps["prowlarr"].downloadclients[0]["fields"]}
    assert prowlarr_client["category"] == "prowlarr"

    plex = apps["plex"]
    assert sorted(s["title"] for s in plex.sections) == ["Movies", "Music", "TV Shows"]
    movies = next(s for s in plex.sections if s["title"] == "Movies")
    assert movies["agent"] == "tv.plex.agents.movie"
    assert movies["Location"][0]["path"] == "/mnt/unionfs/Media/Movies"
    assert sorted(plex.refreshed) == ["1", "2", "3"]


def test_apply_twice_changes_nothing(box) -> None:
    setup, apps, *_ = box
    setup.apply()
    tasks = setup.apply()
    assert summarize(tasks)["todo"] == 0
    assert len(apps["sonarr"].rootfolders) == 1
    assert len(apps["sonarr"].downloadclients) == 1
    assert len(apps["sonarr"].notifications) == 1
    assert len(apps["prowlarr"].applications) == 3
    assert len(apps["plex"].sections) == 3


def test_failures_are_reported_per_task(box) -> None:
    setup, apps, net, _ = box
    apps["qbittorrent"].password = "changed-in-the-ui"
    net.down.add("radarr")
    tasks = by_id(setup.apply())
    assert tasks["qbittorrent:login"].status == "error"
    assert "rejected user 'seed'" in tasks["qbittorrent:login"].detail
    assert tasks["qbittorrent:folders"].status == "error"
    assert tasks["radarr:rootfolder"].status == "error"
    assert "cannot reach radarr:7878" in tasks["radarr:rootfolder"].detail
    assert tasks["sonarr:rootfolder"].status == "done"
    assert tasks["plex:sonarr"].status == "done"


def test_missing_api_key_and_sabnzbd(box, scratch_layout: Layout) -> None:
    setup, apps, net, _ = box
    (scratch_layout.appdata / "lidarr" / "config.xml").write_text("<Config></Config>")
    install(scratch_layout, "sabnzbd")
    (scratch_layout.appdata / "sabnzbd" / "sabnzbd.ini").write_text("[misc]\napi_key = sabkey\n")
    sab = net.add("sabnzbd", FakeSab("sabkey"))
    tasks = by_id(setup.apply())
    assert tasks["lidarr:apikey"].status == "manual"
    assert "prowlarr:lidarr" not in tasks
    assert tasks["sabnzbd:categories"].status == "done"
    assert {"sonarr", "radarr"} <= set(sab.categories)
    assert all(c["implementation"] != "Sabnzbd" for c in apps["lidarr"].downloadclients)
    client = next(c for c in apps["sonarr"].downloadclients if c["implementation"] == "Sabnzbd")
    values = {f["name"]: f["value"] for f in client["fields"]}
    assert values["apiKey"] == "sabkey" and values["tvCategory"] == "sonarr"
    # categories are created before any app is pointed at them
    calls = [url for _, url in net.calls]
    first_category = next(i for i, u in enumerate(calls) if "section=categories" in u)
    first_sab_client = next(
        i for i, (m, u) in enumerate(net.calls) if m == "POST" and "downloadclient" in u
    )
    assert first_category < first_sab_client


def test_sabnzbd_category_folders_are_created(box, scratch_layout: Layout) -> None:
    """SABnzbd makes a category's folder with its first download; until then Radarr reports
    that the directory does not appear to exist inside the container."""
    setup, _, net, made = box
    install(scratch_layout, "sabnzbd")
    (scratch_layout.appdata / "sabnzbd" / "sabnzbd.ini").write_text("[misc]\napi_key = sabkey\n")
    sab = net.add("sabnzbd", FakeSab("sabkey"))
    complete = Path("/mnt/unionfs/downloads/nzbs/sabnzbd/complete")
    # Set up before this step existed: the categories are there, the folders are not.
    sab.categories += ["sonarr", "radarr", "lidarr"]
    sab.dirs = {"sonarr": "sonarr", "radarr": "films*", "lidarr": "lidarr"}
    before = by_id(check_all(setup.tasks()))["sabnzbd:categories"]
    assert before.status == "todo"
    assert f"will create {complete}/sonarr, {complete}/films" in before.detail
    assert by_id(setup.apply())["sabnzbd:categories"].status == "done"
    assert {complete / "sonarr", complete / "films", complete / "lidarr"} <= set(made)
    assert by_id(check_all(setup.tasks()))["sabnzbd:categories"].status == "done"


def test_sabnzbd_folders_only_where_both_sides_see_the_same_path() -> None:
    def folders(complete: str, where: str = "radarr") -> list[Path]:
        rows = [{"name": "radarr", "dir": where}]
        return sab_folders({"misc": {"complete_dir": complete}, "categories": rows}, ["radarr"])

    assert folders("/mnt/unionfs/complete") == [Path("/mnt/unionfs/complete/radarr")]
    assert folders("/mnt/unionfs/complete", "") == [Path("/mnt/unionfs/complete")]
    assert folders("Downloads/complete") == []  # inside SABnzbd's own config folder
    assert folders("/data/complete") == []
    assert folders("/mnt/unionfs/complete", "/etc/x") == []
    assert folders("/mnt/unionfs/complete", "../../../etc") == []


def with_sabnzbd(net: FakeNetwork, layout: Layout, *, servers: int = 1) -> None:
    install(layout, "sabnzbd")
    (layout.appdata / "sabnzbd" / "sabnzbd.ini").write_text("[misc]\napi_key = sabkey\n")
    net.add("sabnzbd", FakeSab("sabkey", servers=servers))


def folder_missing(name: str) -> dict:
    """Radarr's own words (RemotePathMappingCheckDockerFolderMissing)."""
    return {
        "source": "RemotePathMappingCheck",
        "type": "error",
        "message": "You are using docker; download client SABnzbd places downloads in "
        f"/mnt/unionfs/downloads/nzbs/sabnzbd/complete/{name} but this directory does not "
        "appear to exist inside the container.  Review your remote path mappings and "
        "container volume settings.",
    }


def test_an_app_looks_again_once_the_sabnzbd_folder_is_there(box, scratch_layout: Layout) -> None:
    setup, apps, net, _ = box
    with_sabnzbd(net, scratch_layout)
    other = {"source": "IndexerStatusCheck", "type": "warning", "message": "Indexers down"}
    apps["radarr"].health = [folder_missing("radarr"), other]
    # About another folder whose name only starts the same: not this app's own.
    apps["sonarr"].health = [folder_missing("sonarr4k")]
    before = by_id(check_all(setup.tasks()))
    assert before["radarr:sabfolder"].status == "todo"
    assert before["sonarr:sabfolder"].status == "done"
    after = by_id(setup.apply())
    assert after["radarr:sabfolder"].status == "done"
    assert apps["radarr"].health == [other]
    assert apps["radarr"].commands == ["CheckHealth"]
    assert apps["sonarr"].commands == []


def test_an_app_that_still_cannot_see_the_folder_is_named(box, scratch_layout: Layout) -> None:
    setup, apps, net, _ = box
    with_sabnzbd(net, scratch_layout)
    apps["radarr"].health = [folder_missing("radarr")]
    apps["radarr"].sees_folders = False
    task = by_id(setup.apply())["radarr:sabfolder"]
    assert task.status == "error"
    assert "is on the server, but radarr can't see it. Restart radarr" in task.detail


def test_torrents_wait_for_an_nzb(box, scratch_layout: Layout) -> None:
    setup, apps, net, _ = box
    assert not any("usenetfirst" in task.id for task in setup.tasks())  # no Usenet, no choice
    with_sabnzbd(net, scratch_layout)
    # A profile for tagged series only: not the default, and none of this step's business.
    tagged = {**apps["sonarr"].delayprofiles[0], "id": 2, "order": 1, "tags": [3]}
    apps["sonarr"].delayprofiles.insert(0, dict(tagged))
    before = by_id(check_all(setup.tasks()))
    assert before["sonarr:usenetfirst"].status == "todo"
    assert "torrents wait 60 minutes" in before["sonarr:usenetfirst"].detail
    assert "lidarr:usenetfirst" not in before  # its delay profiles have another shape
    after = by_id(setup.apply())
    for role in ("sonarr", "radarr"):
        assert after[f"{role}:usenetfirst"].status == "done"
        profile = apps[role].delayprofiles[-1]
        assert (profile["preferredProtocol"], profile["torrentDelay"]) == ("usenet", 60)
        assert profile["enableTorrent"] and profile["usenetDelay"] == 0
    assert apps["sonarr"].delayprofiles[0] == tagged


@pytest.mark.parametrize(
    ("chosen", "status", "says"),
    [
        ({"preferredProtocol": "torrent"}, "skip", "take torrents first"),
        ({"enableUsenet": False}, "skip", "take torrents first"),
        ({"enableTorrent": False}, "done", "uses only Usenet"),
        ({"torrentDelay": 240}, "done", "torrents wait 240 minutes"),
    ],
)
def test_a_protocol_choice_already_made_is_kept(
    box, scratch_layout: Layout, chosen: dict, status: str, says: str
) -> None:
    setup, apps, net, _ = box
    with_sabnzbd(net, scratch_layout)
    apps["radarr"].delayprofiles[0].update(chosen)
    kept = dict(apps["radarr"].delayprofiles[0])
    task = by_id(setup.apply())["radarr:usenetfirst"]
    assert task.status == status and says in task.detail
    assert apps["radarr"].delayprofiles == [kept]


def test_torrents_do_not_wait_without_a_usenet_server(box, scratch_layout: Layout) -> None:
    setup, apps, net, _ = box
    with_sabnzbd(net, scratch_layout, servers=0)
    assert by_id(setup.apply())["sonarr:usenetfirst"].status == "skip"
    assert apps["sonarr"].delayprofiles[0]["torrentDelay"] == 0


def test_sabnzbd_without_a_usenet_server_is_skipped(box, scratch_layout: Layout) -> None:
    setup, apps, net, _ = box
    install(scratch_layout, "sabnzbd")
    (scratch_layout.appdata / "sabnzbd" / "sabnzbd.ini").write_text("[misc]\napi_key = sabkey\n")
    net.add("sabnzbd", FakeSab("sabkey", servers=0))
    tasks = by_id(setup.apply())
    assert tasks["sabnzbd:categories"].status == "skip"
    assert "no Usenet server" in tasks["sabnzbd:categories"].detail
    assert tasks["sonarr:sabnzbd"].status == "skip"
    assert all(c["implementation"] != "Sabnzbd" for c in apps["sonarr"].downloadclients)
    assert summarize(list(tasks.values()))["error"] == 0


@pytest.mark.parametrize("status_on_fail", [401, 200])
def test_qbittorrent_changed_password_is_left_alone(box, status_on_fail) -> None:
    setup, apps, *_ = box
    apps["qbittorrent"].password = "changed-in-the-ui"
    apps["qbittorrent"].status_on_fail = status_on_fail
    tasks = by_id(setup.status())
    login = tasks["qbittorrent:login"]
    assert login.status == "error"
    assert "rejected user 'seed'" in login.detail and "set it back" in login.detail
    assert tasks["qbittorrent:folders"].status == "todo"
    assert "waits for the qBittorrent login" in tasks["qbittorrent:folders"].detail
    setup.apply()
    assert apps["qbittorrent"].password == "changed-in-the-ui"  # never overwritten


@pytest.mark.parametrize("success_status", [200, 204])
def test_qbittorrent_temporary_password_is_replaced(box, success_status) -> None:
    setup, apps, *_ = box
    qbit = apps["qbittorrent"]
    qbit.user, qbit.password, qbit.temporary = "admin", None, "HeQUhwCLP"
    qbit.status_on_success = success_status
    status = by_id(setup.status())
    assert status["qbittorrent:login"].status == "todo"
    assert "temporary 'admin' password" in status["qbittorrent:login"].detail

    tasks = by_id(setup.apply())
    assert tasks["qbittorrent:login"].status == "done"
    assert (qbit.user, qbit.password) == ("seed", "a-long-password-123")
    assert tasks["qbittorrent:folders"].status == "done"
    assert tasks["sonarr:qbittorrent"].status == "done"
    assert summarize(list(tasks.values()))["error"] == 0


def test_qbittorrent_ban_and_renamed_cookie(box) -> None:
    setup, apps, *_ = box
    apps["qbittorrent"].cookie_name = "QBT_SID_8080"
    assert by_id(setup.apply())["qbittorrent:folders"].status == "done"
    apps["qbittorrent"].password = "nope"
    apps["qbittorrent"].status_on_fail = 403
    task = by_id(setup.status())["qbittorrent:login"]
    assert task.status == "error" and "banned" in task.detail


def test_a_4k_instance_gets_its_own_folder_and_others_are_left_to_you(
    box, scratch_layout: Layout
) -> None:
    setup, _apps, net, made = box
    Inventory(scratch_layout.inventory).update(
        {"sonarr_instances": ["sonarr", "sonarr4k", "sonarr2"]}
    )
    for name, key in (("sonarr4k", "k4k"), ("sonarr2", "k2")):
        install(scratch_layout, name)
        (scratch_layout.appdata / name / "config.xml").write_text(
            f"<Config><ApiKey>{key}</ApiKey></Config>"
        )
        net.add(name, FakeArr("sonarr", key))
    tasks = by_id(setup.apply())
    assert tasks["sonarr4k:rootfolder"].status == "done"
    assert tasks["sonarr4k:rootfolder"].detail == "/mnt/unionfs/Media/TV-4K"
    assert Path("/mnt/unionfs/Media/TV-4K") in made
    assert tasks["sonarr2:rootfolder"].status == "manual"
    assert tasks["sonarr4k:autoscan"].status == "done"
    hook = net.apps["sonarr4k"].notifications[0]
    assert {f["name"]: f["value"] for f in hook["fields"]}["url"].endswith("/triggers/sonarr4k")


AUTOSCAN_CONFIG = """# written by Saltbox
port: 3030
triggers:
  sonarr:
    - name: sonarr # /triggers/sonarr
      priority: 2
  radarr:
    - name: radarr # /triggers/radarr
      priority: 2
      rewrite:
        - from: /movies/
          to: /data/Movies/
  lidarr:
    - name: lidarr # /triggers/lidarr
      priority: 2
targets:
  plex:
    - url: http://plex:32400
"""


def test_autoscan_gets_a_trigger_for_an_instance_added_later(box, scratch_layout: Layout) -> None:
    _, _apps, net, made = box
    config = scratch_layout.appdata / "autoscan" / "config.yml"
    config.write_text(AUTOSCAN_CONFIG)
    config.chmod(0o664)
    Inventory(scratch_layout.inventory).update({"radarr_instances": ["radarr", "radarr4k"]})
    install(scratch_layout, "radarr4k")
    (scratch_layout.appdata / "radarr4k" / "config.xml").write_text(
        "<Config><ApiKey>r4k</ApiKey></Config>"
    )
    net.add("radarr4k", FakeArr("radarr", "r4k"))
    restarted: list[str] = []
    setup = AppSetup(
        scratch_layout,
        transport=net,
        resolver=lambda name: name,
        ensure_dir=made.append,
        log_reader=lambda name: qbit_log(net.apps[name]) if name == "qbittorrent" else "",
        restart=restarted.append,
    )
    before = by_id(setup.status())
    assert before["radarr:autoscan-trigger"].status == "done"
    assert before["radarr4k:autoscan-trigger"].status == "todo"
    tasks = by_id(setup.apply())
    assert tasks["radarr4k:autoscan-trigger"].status == "done"
    assert tasks["radarr4k:rootfolder"].detail == "/mnt/unionfs/Media/Movies-4K"
    assert restarted == ["autoscan"]
    text = config.read_text()
    assert "    - name: radarr4k\n      priority: 2\n" in text
    assert text.startswith("# written by Saltbox\n")  # the rest is kept, comments too
    assert text.count("/data/Movies/") == 1  # the first instance's rewrite isn't copied
    assert config.stat().st_mode & 0o777 == 0o664
    setup.apply()
    assert restarted == ["autoscan"]  # nothing more to add


def test_without_plex_token_libraries_are_manual(box, scratch_layout: Layout) -> None:
    setup, *_ = box
    (scratch_layout.appdata / "saltbox" / "plex.ini").unlink()
    tasks = by_id(setup.status())
    assert tasks["plex:sonarr"].status == "manual"


# -- faces -------------------------------------------------------------------
async def test_setup_screen_connects_everything(box) -> None:
    from textual.widgets import Button, Static

    from saltbox_ui.tui.setup_screen import SetupApp
    from saltbox_ui.tui.widgets import CheckRow

    setup, apps, *_ = box
    app = SetupApp(setup)
    async with app.run_test(size=(120, 60)) as pilot:
        await app.workers.wait_for_complete()
        await pilot.pause()
        rows = {row.check_id: row for row in app.screen.query(CheckRow)}
        assert rows["sonarr:rootfolder"].status == "todo"
        assert rows["bazarr"].status == "manual"
        summary = str(app.screen.query_one("#setup-summary", Static).content)
        assert "to connect" in summary and "by hand" in summary
        assert not app.screen.query_one("#setup_apply", Button).disabled

        await pilot.click("#setup_apply")
        await pilot.pause(0.3)
        await app.workers.wait_for_complete()
        await pilot.pause()
        rows = {row.check_id: row for row in app.screen.query(CheckRow)}
        assert rows["sonarr:rootfolder"].status == "done"
        assert rows["plex:radarr"].status == "done"
        summary = str(app.screen.query_one("#setup-summary", Static).content)
        assert "to connect" not in summary and "failed" not in summary
        assert app.screen.query_one("#setup_apply", Button).disabled  # nothing left
        await pilot.click("#setup_close")
        await pilot.pause()
    assert apps["sonarr"].rootfolders


async def test_done_screen_opens_setup(box, scratch_layout: Layout, fake_sb) -> None:
    from saltbox_ui.installer import InstallerSession
    from saltbox_ui.installer.plan import InstallPlan
    from saltbox_ui.tui.app import STEPS, InstallerApp
    from saltbox_ui.tui.installer.screens import DoneScreen
    from saltbox_ui.tui.setup_screen import SetupScreen

    setup, *_ = box
    session = InstallerSession(
        scratch_layout, plan=InstallPlan(phase="done", user_name="seed", domain="example.com")
    )
    app = InstallerApp(session, app_setup_factory=lambda layout: setup)
    async with app.run_test(size=(120, 60)) as pilot:
        app.show_step(STEPS.index(DoneScreen))
        await pilot.pause()
        await pilot.click("#connect_apps")
        await pilot.pause()
        assert isinstance(app.screen, SetupScreen)
        await app.workers.wait_for_complete()
        await pilot.pause()
        await pilot.click("#setup_close")
        await pilot.pause()
        assert isinstance(app.screen, DoneScreen)


def test_daemon_setup_routes(box, scratch_layout: Layout) -> None:
    from fastapi.testclient import TestClient

    from saltbox_ui.daemon import Services, create_app

    setup, apps, *_ = box
    client = TestClient(
        create_app(services=Services(scratch_layout, app_setup_factory=lambda layout: setup))
    )
    status = client.get("/api/setup").json()
    assert status["summary"]["todo"] > 0
    assert all("a-long-password-123" not in t["detail"] for t in status["tasks"])
    applied = client.post("/api/setup/apply").json()
    assert applied["summary"]["todo"] == 0 and applied["summary"]["error"] == 0
    assert apps["prowlarr"].applications


def test_the_4k_radarr_is_added_installed_and_connected_on_its_own(
    box, scratch_layout: Layout, fake_sb: Path, monkeypatch
) -> None:
    from fastapi.testclient import TestClient

    from saltbox_ui.daemon import Services, create_app
    from saltbox_ui.daemon import routes as daemon_routes

    setup, apps, net, _ = box
    running = [{"name": n, "status": "running"} for n in ("radarr", "sonarr", "prowlarr")]
    monkeypatch.setattr(daemon_routes, "_containers_or_none", lambda: running)
    svc = Services(scratch_layout, app_setup_factory=lambda layout: setup)
    client = TestClient(create_app(services=svc))
    status = client.get("/api/fourk").json()
    assert status == {
        "instance": "radarr4k",
        "folder": "/mnt/unionfs/Media/Movies-4K",
        "radarr": True,
        "listed": False,
        "installed": False,
        "running": False,
        "connect": None,
    }
    job = client.post("/api/fourk/setup").json()
    assert job["kind"] == "install" and job["tags"] == ["radarr"]
    svc.jobs.wait()
    assert Inventory(scratch_layout.inventory).get("radarr_instances") == ["radarr", "radarr4k"]

    # Installed and started: Connect apps' steps for it alone.
    install(scratch_layout, "radarr4k")
    (scratch_layout.appdata / "radarr4k" / "config.xml").write_text(
        "<Config><ApiKey>r4k</ApiKey></Config>"
    )
    net.add("radarr4k", FakeArr("radarr", "r4k"))
    running.append({"name": "radarr4k", "status": "running"})
    status = client.get("/api/fourk").json()
    ids = {t["id"] for t in status["connect"]["tasks"]}
    assert "radarr4k:rootfolder" in ids and "prowlarr:radarr4k" in ids
    assert not any(i.startswith("sonarr:") for i in ids)
    applied = client.post("/api/fourk/connect").json()
    assert applied["summary"]["error"] == 0 and applied["summary"]["todo"] == 0
    assert any(a.get("name") == "Radarr4k" for a in apps["prowlarr"].applications)
    assert not apps["sonarr"].rootfolders  # nothing else was touched
    # Asked again, nothing changes in the inventory.
    client.post("/api/fourk/setup")
    svc.jobs.wait()
    assert Inventory(scratch_layout.inventory).get("radarr_instances") == ["radarr", "radarr4k"]


def test_the_anime_sonarr_is_installed_and_then_connects_itself(
    box, scratch_layout: Layout, fake_sb: Path, monkeypatch
) -> None:
    from fastapi.testclient import TestClient

    from saltbox_ui import recyclarr
    from saltbox_ui.daemon import Services, create_app
    from saltbox_ui.daemon import routes as daemon_routes

    setup, apps, net, _ = box
    running = [{"name": n, "status": "running"} for n in ("radarr", "sonarr", "prowlarr")]
    monkeypatch.setattr(daemon_routes, "_containers_or_none", lambda: running)
    svc = Services(scratch_layout, app_setup_factory=lambda layout: setup)
    synced: list[str] = []
    monkeypatch.setattr(svc.jobs, "start_recyclarr", lambda: synced.append("sync"))
    install(scratch_layout, "recyclarr")
    web_1080p = recyclarr.PROFILES["sonarr"][0].trash_id
    recyclarr.write_config(scratch_layout, setup.discover(), {"sonarr": [web_1080p]})
    client = TestClient(create_app(services=svc))
    status = client.get("/api/anime").json()
    assert status["folder"] == "/mnt/unionfs/Media/Anime" and status["sonarr"]
    assert not status["installed"] and not status["connecting"]
    job = client.post("/api/anime/setup").json()
    assert job["kind"] == "install" and job["tags"] == ["sonarr"]
    svc.jobs.wait()
    assert Inventory(scratch_layout.inventory).get("sonarr_instances") == ["sonarr", "sonarranime"]
    svc.anime_tick()  # it has not started yet: waited for
    assert client.get("/api/anime").json()["connecting"] is True

    install(scratch_layout, "sonarranime")
    (scratch_layout.appdata / "sonarranime" / "config.xml").write_text(
        "<Config><ApiKey>anime1</ApiKey></Config>"
    )
    net.add("sonarranime", FakeArr("sonarr", "anime1"))
    running.append({"name": "sonarranime", "status": "running"})
    monkeypatch.setattr(svc.anime, "tick", lambda: None)  # moving is tested on its own
    svc.anime_tick()
    status = client.get("/api/anime").json()
    assert status["connecting"] is False
    assert status["connect"]["summary"]["todo"] == status["connect"]["summary"]["error"] == 0
    tasks = {t["id"]: t for t in status["connect"]["tasks"]}
    assert tasks["sonarranime:rootfolder"]["detail"] == "/mnt/unionfs/Media/Anime"
    assert tasks["plex:sonarranime"]["title"] == "Anime library"
    assert tasks["plex:sonarranime"]["detail"] == "'Anime' uses /mnt/unionfs/Media/Anime"
    assert "plex:sonarranime:sharing" not in tasks
    assert any(a.get("name") == "Sonarranime" for a in apps["prowlarr"].applications)
    assert not apps["sonarr"].rootfolders  # nothing else was touched
    # Its profile: added to the saved Recyclarr config, and synced once.
    config = (scratch_layout.appdata / "recyclarr" / "recyclarr.yml").read_text()
    assert "  sonarranime:" in config and "type: anime" in config
    assert synced == ["sync"]
    svc.anime_tick()
    assert synced == ["sync"]


def test_a_recyclarr_config_written_by_hand_is_left_alone(box, scratch_layout: Layout) -> None:
    from saltbox_ui.daemon import Services

    setup, _apps, net, _ = box
    Inventory(scratch_layout.inventory).update({"sonarr_instances": ["sonarr", "sonarranime"]})
    install(scratch_layout, "sonarranime", "recyclarr")
    (scratch_layout.appdata / "sonarranime" / "config.xml").write_text(
        "<Config><ApiKey>anime1</ApiKey></Config>"
    )
    net.add("sonarranime", FakeArr("sonarr", "anime1"))
    config = scratch_layout.appdata / "recyclarr" / "recyclarr.yml"
    config.write_text("sonarr:\n  sonarr:\n    base_url: http://sonarr:8989\n")
    before = config.read_text()
    Services(scratch_layout, app_setup_factory=lambda layout: setup).anime_connect()
    assert config.read_text() == before


def test_seerr_has_to_look_in_the_anime_library(box, scratch_layout: Layout) -> None:
    setup, _apps, net, _ = box
    Inventory(scratch_layout.inventory).update({"sonarr_instances": ["sonarr", "sonarranime"]})
    install(scratch_layout, "sonarranime")
    (scratch_layout.appdata / "sonarranime" / "config.xml").write_text(
        "<Config><ApiKey>anime1</ApiKey></Config>"
    )
    net.add("sonarranime", FakeArr("sonarr", "anime1"))
    settings = scratch_layout.appdata / "seerr" / "settings.json"
    for libraries, status in (
        ([{"name": "TV Shows", "enabled": True}, {"name": "Anime", "enabled": False}], "manual"),
        ([{"name": "TV Shows", "enabled": True}, {"name": "Anime", "enabled": True}], "done"),
        ("nonsense", "manual"),
    ):
        settings.write_text(json.dumps({"plex": {"ip": "plex", "libraries": libraries}}))
        step = by_id(setup.status())["seerr:sonarranime"]
        assert step.status == status
    assert "switch on Anime" in step.detail and "Move new anime by itself" in step.detail


def test_plex_gets_a_separate_4k_library_and_a_sharing_step(box, scratch_layout: Layout) -> None:
    setup, _apps, net, _ = box
    Inventory(scratch_layout.inventory).update({"radarr_instances": ["radarr", "radarr4k"]})
    install(scratch_layout, "radarr4k")
    (scratch_layout.appdata / "radarr4k" / "config.xml").write_text(
        "<Config><ApiKey>r4k</ApiKey></Config>"
    )
    net.add("radarr4k", FakeArr("radarr", "r4k"))
    tasks = by_id(setup.apply())
    assert tasks["plex:radarr4k"].status == "done"
    assert tasks["plex:radarr4k"].title == "Movies 4K library"
    assert tasks["plex:radarr"].detail.endswith("uses /mnt/unionfs/Media/Movies")
    assert tasks["plex:radarr4k"].detail == "'Movies 4K' uses /mnt/unionfs/Media/Movies-4K"
    sharing = tasks["plex:radarr4k:sharing"]
    assert sharing.status == "manual" and "Manage Library Access" in sharing.detail


def test_seerr_is_checked_for_a_4k_server_pointing_at_radarr4k(box, scratch_layout: Layout) -> None:
    setup, _apps, net, _ = box
    Inventory(scratch_layout.inventory).update({"radarr_instances": ["radarr", "radarr4k"]})
    install(scratch_layout, "radarr4k")
    (scratch_layout.appdata / "radarr4k" / "config.xml").write_text(
        "<Config><ApiKey>r4k</ApiKey></Config>"
    )
    net.add("radarr4k", FakeArr("radarr", "r4k"))
    settings = scratch_layout.appdata / "seerr" / "settings.json"

    def seerr(*servers: dict) -> SetupTask:
        settings.write_text(json.dumps({"public": {"initialized": True}, "radarr": list(servers)}))
        return by_id(setup.status())["seerr:radarr4k"]

    step = seerr({"hostname": "radarr", "is4k": False})
    assert step.status == "manual" and "Tick 4K Server" in step.detail
    assert "/mnt/unionfs/Media/Movies-4K" in step.detail
    wrong = seerr({"hostname": "radarr", "is4k": False}, {"hostname": "radarr", "is4k": True})
    assert wrong.status == "manual" and "points at radarr, not radarr4k" in wrong.detail
    done = seerr({"hostname": "radarr", "is4k": False}, {"hostname": "radarr4k", "is4k": True})
    assert (done.status, done.detail) == ("done", "4K requests go to radarr4k")


def test_the_4k_radarr_needs_radarr_first(scratch_layout: Layout, monkeypatch) -> None:
    from fastapi.testclient import TestClient

    from saltbox_ui.daemon import Services, create_app
    from saltbox_ui.daemon import routes as daemon_routes

    monkeypatch.setattr(daemon_routes, "_containers_or_none", lambda: [])
    client = TestClient(create_app(services=Services(scratch_layout)))
    answer = client.post("/api/fourk/setup")
    assert answer.status_code == 409 and "install Radarr first" in answer.json()["detail"]


def test_sbx_setup(box, env_layout: Layout, monkeypatch, capsys) -> None:
    import json

    import saltbox_ui.appsetup as appsetup
    from saltbox_ui.cli import main

    setup, *_ = box
    monkeypatch.setattr(appsetup, "AppSetup", lambda layout: setup)
    assert main(["setup", "apply"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["summary"]["error"] == 0
    assert main(["setup", "status"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["summary"]["todo"] == 0


def test_apply_sets_the_docs_settings_and_nothing_else(box) -> None:
    setup, apps, *_ = box
    tasks = by_id(setup.apply())
    assert summarize(list(tasks.values()))["error"] == 0

    qbit = apps["qbittorrent"].preferences
    assert qbit["autorun_enabled"] is True
    assert qbit["autorun_program"] == '/usr/bin/unrar x -r "%F/." "%F/"'
    assert qbit["export_dir"].endswith("/qbittorrent/torrents/")

    sonarr = apps["sonarr"].config
    media = sonarr["mediamanagement"]
    assert media["importExtraFiles"] is True and media["extraFileExtensions"] == "srt,sub,idx"
    assert media["enableMediaInfo"] is False and media["copyUsingHardlinks"] is True
    assert media["chmodFolder"] == "755"  # not a docs setting, left as it was
    assert sonarr["naming"]["renameEpisodes"] is True
    assert sonarr["naming"]["standardEpisodeFormat"].startswith("{Series Title}")  # untouched
    assert sonarr["host"]["logLevel"] == "debug" and sonarr["host"]["analyticsEnabled"] is False
    assert sonarr["host"]["authenticationMethod"] == "external"
    assert apps["radarr"].config["naming"]["colonReplacementFormat"] == "delete"
    lidarr = apps["lidarr"].config["mediamanagement"]
    assert lidarr["allowFingerprinting"] == "newFiles" and lidarr["rescanAfterRefresh"] == "never"
    assert "recycleBinCleanupDays" not in lidarr  # absent in this version, not added

    plex = apps["plex"]
    assert plex.prefs["autoEmptyTrash"] is True and plex.prefs["GdmEnabled"] is False
    assert plex.prefs["GenerateBIFBehavior"] == "never"
    assert plex.prefs["TranscoderThrottleBuffer"] == 150
    assert plex.prefs["PublishServerOnPlexOnlineKey"] is False
    assert plex.prefs["FriendlyName"] == "saltbox"
    assert "MusicAnalysisBehavior not in this Plex version" in tasks["plex:preferences"].detail
    by_type = {sec["type"]: plex.library_prefs[sec["key"]] for sec in plex.sections}
    assert by_type["movie"] == {"enableBIFGeneration": False}
    assert by_type["show"] == {"enableBIFGeneration": False}
    assert by_type["artist"] == {}


def test_settings_run_once(box) -> None:
    setup, apps, *_ = box
    setup.apply()
    puts = list(apps["sonarr"].puts)
    tasks = setup.apply()
    assert apps["sonarr"].puts == puts  # nothing written the second time
    assert summarize(tasks)["todo"] == 0


def test_existing_library_gets_thumbnails_turned_off(box) -> None:
    setup, apps, *_ = box
    plex = apps["plex"]
    plex.sections.append(
        {
            "key": "9",
            "title": "My Movies",
            "type": "movie",
            "agent": "tv.plex.agents.movie",
            "Location": [{"id": 9, "path": "/mnt/unionfs/Media/Movies"}],
        }
    )
    plex.library_prefs["9"] = {"enableBIFGeneration": True}
    task = by_id(setup.status())["plex:radarr"]
    assert task.status == "todo" and "preview thumbnails" in task.detail
    setup.apply()
    assert plex.library_prefs["9"] == {"enableBIFGeneration": False}
    assert not any(sec["title"] == "Movies" for sec in plex.sections)  # not duplicated


def test_plex_library_bools_reported_as_text(box) -> None:
    setup, apps, *_ = box
    apps["plex"].library_bools_as_text = True
    setup.apply()
    tasks = by_id(setup.status())
    assert tasks["plex:radarr"].status == "done"
    assert tasks["plex:sonarr"].status == "done"


def test_plex_library_detail_shows_reported_value(box) -> None:
    setup, apps, *_ = box
    plex = apps["plex"]
    plex.sections.append(
        {
            "key": "9",
            "title": "My Movies",
            "type": "movie",
            "agent": "tv.plex.agents.movie",
            "Location": [{"id": 9, "path": "/mnt/unionfs/Media/Movies"}],
        }
    )
    plex.library_prefs["9"] = {"enableBIFGeneration": True}
    task = by_id(setup.status())["plex:radarr"]
    assert "Plex reports enableBIFGeneration=True" in task.detail


# -- VPN port ---------------------------------------------------------------------
@pytest.fixture
def vpn_box(box, scratch_layout: Layout, tmp_path: Path):
    _setup, apps, net, made = box
    Inventory(scratch_layout.inventory).update(
        {"qbittorrent_docker_network_mode": "container:gluetun"}
    )
    state = {"file": "51413\n", "log": "", "enabled": False, "calls": []}

    def systemctl(*args: str) -> tuple[int, str]:
        state["calls"].append(args)
        if args[:2] == ("enable", "--now"):
            state["enabled"] = True
        if args[0] == "is-enabled":
            return (0, "enabled") if state["enabled"] else (1, "disabled")
        return 0, ""

    vpn = AppSetup(
        scratch_layout,
        transport=net,
        resolver=lambda name: name,
        ensure_dir=made.append,
        log_reader=lambda name: state["log"],
        container_reader=lambda name, path: state["file"] if name == "gluetun" else "",
        unit_dir=tmp_path / "systemd",
        systemctl=systemctl,
    )
    return vpn, apps, state


def test_vpn_port_is_applied_and_kept_in_sync(vpn_box, tmp_path: Path) -> None:
    setup, apps, state = vpn_box
    status = by_id(setup.status())
    assert status["qbittorrent:vpnport"].status == "todo"
    assert "forwarded port 51413" in status["qbittorrent:vpnport"].detail
    assert status["portsync:timer"].status == "todo"

    tasks = by_id(setup.apply())
    assert tasks["qbittorrent:vpnport"].status == "done"
    prefs = apps["qbittorrent"].preferences
    assert prefs["listen_port"] == 51413 and prefs["random_port"] is False
    assert tasks["portsync:timer"].status == "done"
    timer = (tmp_path / "systemd" / "saltbox-ui-portsync.timer").read_text()
    assert "OnUnitActiveSec=5min" in timer
    service = (tmp_path / "systemd" / "saltbox-ui-portsync.service").read_text()
    assert "setup sync-port" in service
    assert ("enable", "--now", "saltbox-ui-portsync.timer") in state["calls"]

    state["file"] = "60001"  # the VPN reconnected and Proton handed out a new port
    synced = setup.sync_port()
    assert synced.status == "done" and "60001" in synced.detail
    assert apps["qbittorrent"].preferences["listen_port"] == 60001


def test_vpn_port_from_log_and_missing(vpn_box) -> None:
    setup, apps, state = vpn_box
    state["file"] = ""
    state["log"] = "INFO [port forwarding] port forwarded is 41000\n"
    assert by_id(setup.apply())["qbittorrent:vpnport"].status == "done"
    assert apps["qbittorrent"].preferences["listen_port"] == 41000
    state["log"] = ""
    task = by_id(setup.status())["qbittorrent:vpnport"]
    assert task.status == "skip" and "gluetun_vpn_port_forwarding" in task.detail


def test_no_vpn_port_tasks_without_gluetun(box) -> None:
    setup, *_ = box
    tasks = by_id(setup.status())
    assert "qbittorrent:vpnport" not in tasks and "portsync:timer" not in tasks
    assert setup.sync_port() is None


def test_one_broken_check_does_not_take_down_the_rest() -> None:
    from saltbox_ui.appsetup.tasks import Task, apply_all, check_all

    def broken() -> tuple[str, str]:
        raise ValueError("'' does not appear to be an IPv4 or IPv6 address")

    def crashing_apply() -> None:
        raise KeyError("missing")

    tasks = [
        Task("a", "qbittorrent", "Login", broken),
        Task("b", "sonarr", "Root folder", lambda: ("done", "")),
        Task("c", "radarr", "Root folder", lambda: ("todo", ""), apply=crashing_apply),
    ]
    checked = check_all(tasks)
    assert [t.status for t in checked] == ["error", "done", "todo"]
    assert "does not appear" in checked[0].detail
    applied = apply_all(tasks)
    assert applied[2].status == "error" and "KeyError" in applied[2].detail


def test_malformed_addresses_are_setup_errors() -> None:
    from saltbox_ui.appsetup.http import SetupError, urllib_transport

    with pytest.raises(SetupError, match="bad address"):
        urllib_transport("GET", "http://[]:8080/api/v2/app/version", {}, None)


def test_resolver_takes_only_ip_addresses(monkeypatch) -> None:
    import importlib
    import subprocess as sp

    discover = importlib.import_module("saltbox_ui.appsetup.discover")

    monkeypatch.setattr(discover, "hosts_file_address", lambda name: None)  # not in /etc/hosts
    monkeypatch.setattr(discover.shutil, "which", lambda name: "/usr/bin/docker")
    cases = [("[] ", None), ("172.19.0.5 ", "172.19.0.5"), ("fd00::5", "[fd00::5]"), ("", None)]
    for output, expected in cases:

        def run(*args, out=output, **kwargs):
            return sp.CompletedProcess(args, 0, out, "")

        monkeypatch.setattr(discover.subprocess, "run", run)
        assert discover.default_resolver("qbittorrent") == expected


# -- steps done by hand, checked from the apps' settings files ---------------------------
def _hand_ctx(tmp_path):
    from saltbox_ui.appsetup.discover import Discovery, Service
    from saltbox_ui.appsetup.tasks import SetupContext

    found = Discovery(
        services={
            "sonarr": [Service("sonarr", "sonarr", 8989, True, api_key="sonarrkey")],
            "radarr": [Service("radarr", "radarr", 7878, True, api_key="radarrkey")],
            "bazarr": [Service("bazarr", "bazarr", 6767, True)],
            "seerr": [Service("seerr", "seerr", 5055, True)],
        }
    )
    return SetupContext(found, appdata=tmp_path), found


def test_bazarr_is_checked_from_its_settings(tmp_path) -> None:
    from saltbox_ui.appsetup.tasks import bazarr_task

    ctx, found = _hand_ctx(tmp_path)
    task = bazarr_task(ctx, found.first("bazarr"))
    assert task.refresh().status == "manual" and "not saved its settings" in task.detail
    config = tmp_path / "bazarr" / "config" / "config.yaml"
    config.parent.mkdir(parents=True)
    config.write_text(
        "general:\n  use_sonarr: true\n  use_radarr: false\n  enabled_providers: []\n"
        "sonarr:\n  apikey: sonarrkey\nradarr:\n  apikey: ''\n"
    )
    task.refresh()
    assert task.status == "manual"
    assert "Radarr is not linked" in task.detail and "no subtitle provider" in task.detail
    assert "Sonarr is not linked" not in task.detail
    config.write_text(
        "general:\n  use_sonarr: true\n  use_radarr: true\n"
        "  enabled_providers: [opensubtitlescom]\n"
        "sonarr:\n  apikey: sonarrkey\nradarr:\n  apikey: radarrkey\n"
    )
    assert task.refresh().status == "done"
    assert "Sonarr and Radarr" in task.detail


def test_bazarr_reads_the_older_ini_settings(tmp_path) -> None:
    from saltbox_ui.appsetup.tasks import bazarr_task

    ctx, found = _hand_ctx(tmp_path)
    ini = tmp_path / "bazarr" / "config" / "config.ini"
    ini.parent.mkdir(parents=True)
    ini.write_text(
        "[general]\nuse_sonarr = True\nuse_radarr = True\nenabled_providers = ['podnapisi']\n"
        "[sonarr]\napikey = wrongkey\n[radarr]\napikey = radarrkey\n"
    )
    task = bazarr_task(ctx, found.first("bazarr")).refresh()
    assert task.status == "manual" and "API key in Bazarr is not sonarr's" in task.detail


def test_seerr_is_checked_from_its_settings(tmp_path) -> None:
    import json

    from saltbox_ui.appsetup.tasks import seerr_task

    ctx, found = _hand_ctx(tmp_path)
    task = seerr_task(ctx, found.first("seerr"))
    assert task.refresh().status == "manual" and "Sign in with your Plex account" in task.detail
    settings = tmp_path / "seerr" / "settings.json"
    settings.parent.mkdir(parents=True)
    settings.write_text(
        json.dumps(
            {
                "public": {"initialized": True},
                "plex": {"ip": "plex", "libraries": [{"name": "Movies", "enabled": False}]},
                "radarr": [{"hostname": "radarr"}],
                "sonarr": [],
            }
        )
    )
    task.refresh()
    assert task.status == "manual"
    assert "no Plex library is switched on" in task.detail and "no Sonarr server" in task.detail
    settings.write_text(
        json.dumps(
            {
                "public": {"initialized": True},
                "plex": {"ip": "plex", "libraries": [{"name": "Movies", "enabled": True}]},
                "radarr": [{"hostname": "radarr"}],
                "sonarr": [{"hostname": "sonarr"}],
            }
        )
    )
    assert task.refresh().status == "done"


def test_a_long_sabnzbd_ini_does_not_stall(tmp_path: Path) -> None:
    import time

    app = tmp_path / "sab"
    app.mkdir()
    (app / "sabnzbd.ini").write_text("a" + " " * 200_000 + "b\n")
    start = time.monotonic()
    assert sabnzbd_api_key(app / "sabnzbd.ini", tmp_path) == ""
    assert time.monotonic() - start < 1.0
    (app / "sabnzbd.ini").write_text("[misc]\napi_key = abcDEF123456\nnzb_key = zzz\n")
    assert sabnzbd_api_key(app / "sabnzbd.ini", tmp_path) == "abcDEF123456"


@pytest.mark.parametrize("keys", [20_000, 7_000])  # too long, and short but growing
def test_a_bazarr_config_with_merge_keys_is_refused(tmp_path: Path, keys: int) -> None:
    import time

    from saltbox_ui.appsetup.tasks import read_bazarr_settings

    cfg = tmp_path / "bazarr" / "config"
    cfg.mkdir(parents=True)
    bomb = (
        "g: &b {"
        + ", ".join(f"k{i}: 1" for i in range(keys))
        + "}\n"
        + "".join(f"m{i}: {{<<: *b}}\n" for i in range(2_000))
    )
    (cfg / "config.yaml").write_text(bomb)
    start = time.process_time()  # its own work, however busy the machine is
    assert read_bazarr_settings(tmp_path / "bazarr", tmp_path) is None
    assert time.process_time() - start < 2.0
    (cfg / "config.yaml").write_text("general:\n  auth:\n    apikey: x\n")
    assert read_bazarr_settings(tmp_path / "bazarr", tmp_path) == {
        "general": {"auth": {"apikey": "x"}}
    }


def test_arr_requests_name_the_container_but_go_to_its_address() -> None:
    """Saltbox sets AllowedHosts on the *arr apps (their domain and Docker names), and they
    answer any other Host with "400 Bad Request - Invalid Hostname". Every *arr request
    therefore names the container in Host while connecting to the resolved address."""
    from saltbox_ui.appsetup.discover import Service, arr_client
    from saltbox_ui.appsetup.http import Response

    seen: list[tuple[str, dict[str, str]]] = []

    def transport(method: str, url: str, headers: dict[str, str], body: bytes | None) -> Response:
        seen.append((url, headers))
        return Response(200, b"[]")

    for role, port, version in (("sonarr", 8989, "v3"), ("prowlarr", 9696, "v1")):
        svc = Service(role, f"{role}4k", port, True, host="172.19.0.7", api_key="k")
        arr_client(svc, transport).get("/system/status")
        url, headers = seen[-1]
        assert url == f"http://172.19.0.7:{port}/api/{version}/system/status"
        assert headers["Host"] == f"{role}4k:{port}" and headers["X-Api-Key"] == "k"


def test_an_html_error_page_reads_as_its_message() -> None:
    from saltbox_ui.appsetup.http import Response, describe_error

    page = (
        b'<!DOCTYPE HTML PUBLIC "-//W3C//DTD HTML 4.01//EN""http://www.w3.org/TR/html4/strict.dtd">'
        b'\n<HTML><HEAD><TITLE>Bad Request</TITLE>\n<META HTTP-EQUIV="Content-Type" '
        b'Content="text/html; charset=us-ascii"></ HEAD >\n<BODY><h2>Bad Request - Invalid '
        b"Hostname</h2>\n<hr><p>HTTP Error 400. The request hostname is invalid.</p>\n"
        b"</BODY></HTML>"
    )
    assert describe_error(Response(400, page)) == (
        "Bad Request - Invalid Hostname HTTP Error 400. The request hostname is invalid."
    )
    assert describe_error(Response(500, b"plain words")) == "plain words"
