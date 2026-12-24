"""Connect apps' Cleanuparr steps, against the answers the real 2.11.5 gives."""

from __future__ import annotations

from pathlib import Path

import pytest

from saltbox_ui.appsetup.cleanuparr import read_api_key
from saltbox_ui.appsetup.tasks import check_all
from saltbox_ui.config import ConfigService
from saltbox_ui.layout import Layout
from tests.fake_apps import FakeCleanuparr
from tests.test_appsetup import KEYS, box, by_id, install, with_sabnzbd  # noqa: F401


@pytest.fixture
def cleaner(box, scratch_layout: Layout):  # noqa: F811
    setup, apps, net, _ = box
    install(scratch_layout, "cleanuparr")
    with_sabnzbd(net, scratch_layout)
    fake = net.add("cleanuparr", FakeCleanuparr(scratch_layout.appdata / "cleanuparr", net))
    return setup, apps, fake


def ours(tasks) -> dict:
    return {key: task for key, task in by_id(tasks).items() if key.startswith("cleanuparr:")}


def test_nothing_about_cleanuparr_when_it_is_not_installed(box) -> None:  # noqa: F811
    setup, *_ = box
    assert ours(setup.tasks()) == {}


def test_a_new_cleanuparr_is_set_up_in_one_go(cleaner) -> None:
    setup, _, fake = cleaner
    before = ours(check_all(setup.tasks()))
    assert {task.status for task in before.values()} == {"todo"}
    assert fake.account == {}  # looking changes nothing
    after = ours(setup.apply())
    assert {key: task.status for key, task in after.items()} == dict.fromkeys(before, "done")
    assert fake.account == {"username": "seed", "password": "a-long-password-123"}
    for role in ("sonarr", "radarr", "lidarr"):
        (entry,) = fake.instances[role]
        assert entry["apiKey"] == KEYS[role] and entry["url"].startswith(f"http://{role}:")
    assert [c["typeName"] for c in fake.clients] == ["qBittorrent", "Sabnzbd"]
    # Again: everything is found, nothing is added twice.
    assert {task.status for task in ours(setup.apply()).values()} == {"done"}
    assert len(fake.rules) == 1 and len(fake.clients) == 2 and len(fake.instances["radarr"]) == 1


def test_only_public_torrents_and_only_while_online(cleaner) -> None:
    setup, _, fake = cleaner
    setup.apply()
    (rule,) = fake.rules
    assert rule["privacyType"] == "Public" and not rule["deletePrivateTorrentsFromClient"]
    # 24 looks, one every five minutes, with no progress in between.
    assert rule["maxStrikes"] == 24 and rule["resetStrikesOnProgress"]
    assert fake.cleaner["enabled"] and fake.cleaner["cronExpression"] == "0 0/5 * * * ?"
    assert fake.general["connectivityCheckEnabled"] and fake.general["connectivityCheckUrls"]
    assert fake.cleaner["failedImport"] == {"maxStrikes": 0}  # not asked for, not turned on


def test_choices_made_in_cleanuparr_are_kept(cleaner) -> None:
    setup, _, fake = cleaner
    fake.finish()
    fake.rules = [{"name": "Mine", "enabled": True, "maxStrikes": 5}]
    fake.instances["sonarr"] = [
        {"id": "s", "name": "TV", "url": "http://sonarr:8989/", "apiKey": "x", "enabled": False}
    ]
    tasks = ours(setup.apply())
    assert tasks["cleanuparr:stuck"].status == "skip"  # their rule, their cleaner turned off
    assert tasks["cleanuparr:sonarr"].status == "skip"
    assert not fake.cleaner["enabled"] and len(fake.rules) == 1
    assert fake.instances["sonarr"][0]["apiKey"] == "x"
    fake.cleaner["enabled"] = True
    task = ours(setup.status())["cleanuparr:stuck"]
    assert task.status == "done" and "Mine" in task.detail


def test_a_key_that_changed_is_updated_in_place(cleaner) -> None:
    setup, _, fake = cleaner
    setup.apply()
    fake.instances["radarr"][0].update(apiKey="old", name="Films")
    task = ours(setup.status())["cleanuparr:radarr"]
    assert task.status == "todo" and "401" in task.detail
    assert ours(setup.apply())["cleanuparr:radarr"].status == "done"
    (entry,) = fake.instances["radarr"]
    assert entry["apiKey"] == KEYS["radarr"] and entry["name"] == "Films"


def test_a_login_someone_else_started_is_left_to_them(cleaner) -> None:
    setup, _, fake = cleaner
    fake.account = {"username": "me"}
    task = ours(setup.apply())["cleanuparr:login"]
    assert task.status == "error" and "open it and finish" in task.detail
    assert not fake.complete


def test_a_login_cleanuparr_would_refuse_is_explained(cleaner, scratch_layout: Layout) -> None:
    setup, _, fake = cleaner
    ConfigService(scratch_layout).set("accounts", "user.name", "me")
    tasks = ours(setup.apply())
    assert tasks["cleanuparr:login"].status == "manual"
    assert tasks["cleanuparr:radarr"].status == "skip"
    assert fake.account == {}


def test_a_wrong_qbittorrent_login_is_not_passed_on(cleaner) -> None:
    """Cleanuparr would keep trying it until qBittorrent banned its address."""
    setup, apps, fake = cleaner
    apps["qbittorrent"].password = "changed-in-the-web-ui"
    assert ours(setup.apply())["cleanuparr:qbittorrent"].status == "error"
    assert [c["typeName"] for c in fake.clients] == ["Sabnzbd"]


def test_the_key_is_read_without_touching_the_folder(tmp_path: Path) -> None:
    folder = tmp_path / "cleanuparr"
    folder.mkdir()
    assert read_api_key(folder, tmp_path) == ""
    fake = FakeCleanuparr(folder, None)
    fake.finish()
    files = {path.name: path.read_bytes() for path in folder.iterdir()}
    assert "users.db-wal" in files  # where a fresh key is
    assert read_api_key(folder, tmp_path) == fake.key
    assert {path.name: path.read_bytes() for path in folder.iterdir()} == files


def test_a_linked_database_is_refused(tmp_path: Path) -> None:
    real, folder = tmp_path / "real", tmp_path / "cleanuparr"
    real.mkdir()
    folder.mkdir()
    fake = FakeCleanuparr(real, None)
    fake.finish()
    (folder / "users.db").symlink_to(real / "users.db")
    assert read_api_key(folder, tmp_path) == ""
