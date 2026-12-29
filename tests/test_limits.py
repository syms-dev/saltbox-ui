"""Nothing the daemon waits for, or reads from an app, may hold it up or fill its memory."""

from __future__ import annotations

import inspect
import os
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from saltbox_ui import proc, yamlio
from saltbox_ui.appsetup import cleanuparr
from saltbox_ui.appsetup.tasks import autoscan_triggers, read_bazarr_settings
from saltbox_ui.daemon import Services, create_app, routes
from saltbox_ui.shared import Busy, Shared
from saltbox_ui.state import containers, host


# -- commands --------------------------------------------------------------------------------
def printing(code: str) -> list[str]:
    return [sys.executable, "-c", code]


def test_a_log_keeps_its_latest_lines_within_the_limit() -> None:
    code = "for i in range(20000): print(f'line {i} ' + 'x' * 100)"
    done = proc.run(printing(code), timeout=30, limit=10_000, merge=True, tail=True)
    lines = done.stdout.splitlines()
    assert done.returncode == 0
    assert len(done.stdout) <= 10_000
    assert lines[-1].startswith("line 19999 ")
    assert all(line.startswith("line ") for line in lines)  # no half line at the start


def test_an_answer_past_the_limit_is_refused_not_cut() -> None:
    with pytest.raises(OSError, match="more than 1000 bytes"):
        proc.run(printing("print('x' * 5_000_000)"), timeout=30, limit=1000)


def test_a_command_that_never_ends_is_given_up_on() -> None:
    start = time.monotonic()
    with pytest.raises(subprocess.TimeoutExpired):
        proc.run(["sleep", "30"], timeout=0.3)
    assert time.monotonic() - start < 5


def test_output_and_errors_stay_apart_unless_merged() -> None:
    code = "import sys; print('out'); print('err', file=sys.stderr); sys.exit(3)"
    done = proc.run(printing(code), timeout=30)
    assert (done.returncode, done.stdout, done.stderr) == (3, "out\n", "err\n")
    merged = proc.run(printing(code), timeout=30, merge=True)
    assert sorted(merged.stdout.split()) == ["err", "out"]


# -- one reading for everyone ------------------------------------------------------------------
def test_requests_at_the_same_time_share_one_reading() -> None:
    shared, reads, release = Shared(60, wait=5), [], threading.Event()

    def read() -> str:
        reads.append(1)
        release.wait(5)
        return "answer"

    got: list[str] = []
    threads = [threading.Thread(target=lambda: got.append(shared.get(read))) for _ in range(8)]
    for thread in threads:
        thread.start()
    time.sleep(0.1)
    release.set()
    for thread in threads:
        thread.join(5)
    assert got == ["answer"] * 8
    assert len(reads) == 1


def test_a_reading_that_hangs_holds_up_only_who_started_it() -> None:
    now = [0.0]
    shared, release = Shared(10, wait=0.2, clock=lambda: now[0]), threading.Event()
    assert shared.get(lambda: "old") == "old"
    now[0] = 10.05
    stuck = threading.Thread(target=lambda: shared.get(lambda: release.wait(10)))
    stuck.start()
    time.sleep(0.05)
    assert shared.get(lambda: "never read") == "old"  # the last answer, while it is recent
    now[0] = 100.0
    start = time.monotonic()
    with pytest.raises(Busy):
        shared.get(lambda: "never read")
    assert time.monotonic() - start < 0.2  # known to be stuck: not even a wait
    release.set()
    stuck.join(5)


def test_a_reading_begun_before_a_change_is_not_kept() -> None:
    shared, started, release = Shared(60), threading.Event(), threading.Event()

    def read() -> str:
        started.set()
        release.wait(5)
        return "before"

    slow = threading.Thread(target=lambda: shared.get(read))
    slow.start()
    started.wait(5)
    shared.drop()
    assert shared.get(lambda: "after") == "after"
    release.set()
    slow.join(5)
    assert shared.get(lambda: "read again") == "after"


def test_an_answer_belongs_to_what_it_was_read_from() -> None:
    shared = Shared(60)
    assert shared.get(lambda: 1, key="a") == 1
    assert shared.get(lambda: 2, key="a") == 1
    assert shared.get(lambda: 3, key="b") == 3
    assert shared.get(lambda: 4, fresh=True, key="b") == 4


def test_a_failed_reading_is_not_kept() -> None:
    shared = Shared(60)
    with pytest.raises(ValueError):
        shared.get(lambda: int("x"))
    assert shared.get(lambda: 5) == 5


# -- a drive that stopped answering --------------------------------------------------------------
@pytest.fixture
def hanging(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """A folder whose drive can be made to stop answering, and to come back."""
    drive, answers = tmp_path / "drive", threading.Event()
    drive.mkdir()
    answers.set()
    real = host.shutil.disk_usage

    def usage(path):
        if str(path) == str(drive):
            answers.wait(20)
        return real(path)

    monkeypatch.setattr(host.shutil, "disk_usage", usage)
    monkeypatch.setattr(host, "_DRIVES", host._Drives())
    yield drive, answers
    answers.set()


def test_a_drive_that_hangs_is_named_and_costs_one_short_wait(hanging) -> None:
    drive, answers = hanging
    before = host.disk_usage((str(drive),), mount_root=None)
    assert before[0]["stalled"] is False
    answers.clear()
    host.disk_usage((str(drive),), mount_root=None, wait=0.2)
    start = time.monotonic()
    threads = threading.active_count()
    for _ in range(50):
        now = host.disk_usage((str(drive),), mount_root=None, wait=0.2)
    assert time.monotonic() - start < 0.2  # it is known to hang: no more waiting
    assert threading.active_count() == threads  # and no more questions piling up
    assert now[0]["stalled"] is True
    assert now[0]["total"] == before[0]["total"]  # the last figures known
    answers.set()
    time.sleep(0.1)
    assert host.disk_usage((str(drive),), mount_root=None)[0]["stalled"] is False


def test_mounts_are_found_without_touching_them(tmp_path: Path) -> None:
    listed = tmp_path / "mounts"
    listed.write_text(
        "/dev/sda1 / ext4 rw 0 0\n/dev/sdb1 /mnt/disk\\040one ext4 rw 0 0\n"
        "remote: /mnt/remote/google fuse.rclone rw 0 0\n1:2 /mnt/unionfs fuse.mergerfs rw 0 0\n"
    )
    assert host._mounted_under("/mnt", listed) == ["/mnt/disk one", "/mnt/unionfs"]


def make_client(layout, tmp_path: Path) -> tuple[TestClient, Services]:
    web = tmp_path / "web"
    (web / "assets").mkdir(parents=True)
    (web / "index.html").write_text("<p>the page</p>" * 50)
    (web / "assets" / "index-abc.js").write_text("console.log('hello');" * 200)
    services = Services(layout, web_dir=web)
    return TestClient(create_app(services=services)), services


def test_home_answers_while_a_drive_hangs(
    scratch_layout, tmp_path: Path, hanging, monkeypatch
) -> None:
    drive, answers = hanging
    paths = ("/", str(drive))
    look = host.disk_usage
    monkeypatch.setattr(routes, "disk_usage", lambda: look(paths, mount_root=None, wait=0.2))
    client, _ = make_client(scratch_layout, tmp_path)
    answers.clear()
    disks = {d["path"]: d for d in client.get("/api/overview").json()["host"]["disks"]}
    assert disks[str(drive)]["stalled"] is True
    assert disks["/"]["stalled"] is False


# -- what apps leave for the daemon to read --------------------------------------------------------
def users_db(folder: Path, *statements: str) -> None:
    folder.mkdir(parents=True)
    database = sqlite3.connect(folder / "users.db")
    for statement in statements:
        database.execute(statement)
    database.commit()
    database.close()


ENDLESS = "WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM c) SELECT x FROM c"


@pytest.mark.parametrize(
    "statement",
    [
        f"CREATE VIEW users AS SELECT 'k' AS api_key, x = -1 AS setup_completed FROM ({ENDLESS})",
        f"CREATE TABLE users AS SELECT 'k' AS api_key, x AS setup_completed FROM ({ENDLESS}"
        " LIMIT 10)",
    ],
)
def test_a_hostile_cleanuparr_database_cannot_hold_the_daemon(tmp_path: Path, statement) -> None:
    users_db(tmp_path / "cleanuparr", statement)
    start = time.monotonic()
    assert cleanuparr.read_api_key(tmp_path / "cleanuparr", tmp_path) == ""
    assert time.monotonic() - start < 3


def test_a_real_cleanuparr_database_is_still_read(tmp_path: Path) -> None:
    key = "ab" * 32
    users_db(
        tmp_path / "cleanuparr",
        'CREATE TABLE "users" ("id" TEXT PRIMARY KEY, "api_key" TEXT, "setup_completed" INTEGER)',
        f"INSERT INTO users VALUES ('1', '{key}', 1)",
    )
    assert cleanuparr.read_api_key(tmp_path / "cleanuparr", tmp_path) == key


def bombs() -> dict[str, str]:
    block = "a: &a\n" + "".join(f"  k{i}: 1\n" for i in range(1000))
    doubling = "a0: &a0 [x, x]\n" + "".join(
        f"a{i}: &a{i} [*a{i - 1}, *a{i - 1}]\n" for i in range(1, 40)
    )
    return {
        "merged a thousand times": block + "l:\n" + "  - {<<: *a}\n" * 1000,
        "doubled forty times": doubling,
        "contains itself": "a: &a [*a]\n",
        "nested without end": "[" * 20_000,
        "too large": "a: 1\n" * 100_000,
    }


@pytest.mark.parametrize("name", list(bombs()))
def test_settings_that_grow_when_loaded_are_refused(tmp_path: Path, name: str) -> None:
    text, start = bombs()[name], time.monotonic()
    with pytest.raises(ValueError):
        autoscan_triggers(text, "radarr")
    (tmp_path / "bazarr" / "config").mkdir(parents=True)
    (tmp_path / "bazarr" / "config" / "config.yaml").write_text(text)
    assert read_bazarr_settings(tmp_path / "bazarr", tmp_path) is None
    assert time.monotonic() - start < 10


def test_ordinary_settings_with_references_still_load() -> None:
    text = "base: &base {priority: 2}\ntriggers:\n  radarr:\n    - {<<: *base, name: radarr}\n"
    yamlio.check_app_text(text)
    assert autoscan_triggers(text, "radarr") == ["radarr"]


def test_container_labels_are_not_handed_out(scratch_layout, tmp_path: Path, monkeypatch) -> None:
    record = {"name": "app", "status": "running", "labels": {"auth.password": "hunter2"}}
    monkeypatch.setattr(containers, "_list_containers", lambda **_: [record])
    containers.invalidate_containers()
    client, _ = make_client(scratch_layout, tmp_path)
    answer = client.get("/api/state/containers")
    assert answer.json() == [{"name": "app", "status": "running"}]


# -- the page itself -------------------------------------------------------------------------------
def test_the_page_does_not_need_a_worker_thread(scratch_layout, tmp_path: Path) -> None:
    client, _ = make_client(scratch_layout, tmp_path)
    page = next(r for r in client.app.routes if getattr(r, "path", "") == "/{path:path}")
    assert inspect.iscoroutinefunction(page.endpoint)


def test_the_web_app_is_compressed_and_kept_by_the_browser(scratch_layout, tmp_path: Path) -> None:
    client, services = make_client(scratch_layout, tmp_path)
    script = services.web_dir / "assets" / "index-abc.js"
    packed = client.get("/assets/index-abc.js", headers={"accept-encoding": "gzip"})
    assert packed.headers["content-encoding"] == "gzip"
    assert int(packed.headers["content-length"]) < script.stat().st_size / 10
    assert packed.text == script.read_text()
    assert packed.headers["cache-control"] == "public, max-age=31536000, immutable"
    assert packed.headers["x-content-type-options"] == "nosniff"
    plain = client.get("/assets/index-abc.js", headers={"accept-encoding": "identity"})
    assert "content-encoding" not in plain.headers
    assert plain.content == script.read_bytes()

    again = {"accept-encoding": "gzip", "if-none-match": packed.headers["etag"]}
    assert client.get("/assets/index-abc.js", headers=again).status_code == 304
    # A name from a build that is gone gets the page, which must not be kept under that name.
    gone = client.get("/assets/index-old.js")
    assert "the page" in gone.text
    assert gone.headers["cache-control"] == "no-cache"


def test_a_new_build_is_served_without_a_restart(scratch_layout, tmp_path: Path) -> None:
    client, services = make_client(scratch_layout, tmp_path)
    assert "the page" in client.get("/").text
    new = services.web_dir / "new.html"
    new.write_text("<p>the new build</p>")
    os.replace(new, services.web_dir / "index.html")
    assert client.get("/activity").text == "<p>the new build</p>"


def test_config_files_are_checked_again_only_when_they_change(
    scratch_layout, tmp_path: Path
) -> None:
    client, services = make_client(scratch_layout, tmp_path)
    checks = []
    real = services.config.validate_all
    services.config.validate_all = lambda: checks.append(1) or real()
    for _ in range(3):
        assert client.get("/api/overview").json()["config_issues"].get("inventory") is None
    assert len(checks) == 1
    scratch_layout.inventory.parent.mkdir(parents=True, exist_ok=True)
    scratch_layout.inventory.write_text("---\na: 1\na: 2\n")
    assert client.get("/api/overview").json()["config_issues"]["inventory"]
    assert len(checks) == 2
