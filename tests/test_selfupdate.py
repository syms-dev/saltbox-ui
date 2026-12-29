"""Updating the app itself: what it reports, what the update job does, and the restart."""

import subprocess
import urllib.error
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from saltbox_ui import __version__, selfupdate
from saltbox_ui.daemon import Services, create_app
from saltbox_ui.layout import Layout
from saltbox_ui.state.repos import RepoStatus

WHEEL = (
    "https://github.com/syms-dev/saltbox-ui/releases/download/v9.9.9/"
    "saltbox_ui-9.9.9-py3-none-any.whl"
)
SHA = "ab" * 32


def release(version: str = "9.9.9", url: str | None = None, digest: str = f"sha256:{SHA}") -> dict:
    return {
        "tag_name": f"v{version}",
        "assets": [
            {"name": "notes.txt", "browser_download_url": "https://example.invalid/notes.txt"},
            {
                "name": f"saltbox_ui-{version}-py3-none-any.whl",
                "browser_download_url": url or selfupdate.wheel_url(version),
                "digest": digest,
            },
        ],
    }


def git(folder: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
        cwd=folder,
        capture_output=True,
        text=True,
        check=True,
    )
    return done.stdout.strip()


@pytest.fixture
def checkout(tmp_path: Path) -> tuple[Path, Path]:
    """A checkout with the app's source in ``ui/`` (as in the Saltbox fork) and its upstream."""
    upstream = tmp_path / "upstream.git"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(upstream))
    work = tmp_path / "work"
    git(tmp_path, "clone", "-q", str(upstream), str(work))
    ui = work / "ui"
    (ui / "saltbox_ui").mkdir(parents=True)
    (ui / "web").mkdir()
    (ui / "pyproject.toml").write_text("[project]\nname = 'saltbox-ui'\n")
    (ui / "web" / "package.json").write_text("{}\n")
    git(work, "add", "-A")
    git(work, "commit", "-qm", "first")
    git(work, "push", "-q", "-u", "origin", "HEAD:main")
    clone = tmp_path / "server"
    git(tmp_path, "clone", "-q", str(upstream), str(clone))
    return clone, work


def push_change(work: Path, name: str, text: str) -> None:
    (work / "ui" / name).write_text(text)
    git(work, "add", "-A")
    git(work, "commit", "-qm", f"change {name}")
    git(work, "push", "-q", "origin", "HEAD:main")


def test_versions_compare_as_numbers() -> None:
    assert selfupdate.parse_version("v0.1.10") > selfupdate.parse_version("0.1.9")
    assert selfupdate.parse_version("1.0.0") > selfupdate.parse_version("v0.9.12")
    assert selfupdate.parse_version("nightly") == ()


def test_latest_release_is_the_wheel_of_the_newest_tag() -> None:
    assert selfupdate.latest_release(lambda url: release()) == {
        "version": "9.9.9",
        "url": WHEEL,
        "sha256": SHA,
    }
    with pytest.raises(RuntimeError, match="has no wheel"):
        selfupdate.latest_release(lambda url: {"tag_name": "v1.0.0", "assets": []})

    def private(url: str):
        raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)

    with pytest.raises(RuntimeError, match="is it public"):
        selfupdate.latest_release(private)

    def offline(url: str):
        raise OSError("no route to host")

    with pytest.raises(RuntimeError, match="could not reach GitHub"):
        selfupdate.latest_release(offline)


def test_status_of_an_install_from_a_release_wheel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(selfupdate, "_has_pip", lambda: True)
    package = tmp_path / "site-packages" / "saltbox_ui"
    package.mkdir(parents=True)
    newer = selfupdate.status(package=package, fetch=lambda url: release())
    assert newer["mode"] == "wheel" and newer["version"] == __version__
    assert newer["update_available"] is True and newer["can_update"] is True
    assert newer["latest"] == {"version": "9.9.9", "url": WHEEL, "sha256": SHA}
    same = selfupdate.status(package=package, fetch=lambda url: release(__version__))
    assert same["update_available"] is False

    def private(url: str):
        raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)

    unknown = selfupdate.status(package=package, fetch=private)
    assert unknown["can_update"] is False and "is it public" in unknown["detail"]


def test_status_of_an_install_from_a_source_checkout(checkout) -> None:
    clone, _ = checkout
    package = clone / "ui" / "saltbox_ui"
    behind = RepoStatus("server", str(clone), "main", "1111111", "2222222", status="update")
    found = selfupdate.status(
        package=package, repo_status=lambda path: behind, which=lambda name: "/usr/bin/npm"
    )
    assert found["mode"] == "source" and found["update_available"] is True
    assert found["source"] == {
        "path": str(clone),
        "branch": "main",
        "commit": "1111111",
        "remote_commit": "2222222",
    }
    no_npm = selfupdate.status(
        package=package, repo_status=lambda path: behind, which=lambda name: None
    )
    assert no_npm["can_update"] is False and "npm is not installed" in no_npm["detail"]
    # The real thing, against the real checkout: nothing new upstream yet.
    real = selfupdate.status(package=package, which=lambda name: "/usr/bin/npm")
    assert real["update_available"] is False and real["source"]["branch"] == "main"


@pytest.fixture
def fake_npm(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    log = tmp_path / "npm.log"
    bin_dir = tmp_path / "fakebin"
    bin_dir.mkdir()
    npm = bin_dir / "npm"
    npm.write_text(f'#!/bin/sh\necho "$PWD: npm $*" >> {log}\nexit "${{FAKE_NPM_EXIT:-0}}"\n')
    npm.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}:/usr/bin:/bin")
    return log


def test_updating_a_source_checkout_pulls_and_rebuilds(
    checkout, fake_npm: Path, monkeypatch, capfd
) -> None:
    monkeypatch.setattr(selfupdate, "starts", lambda version=None: True)
    clone, work = checkout
    source = clone / "ui"
    loaded = selfupdate.head_commit(source)
    assert selfupdate.update_source(source) == 0
    assert "Already up to date." in capfd.readouterr().out
    assert not fake_npm.exists()  # nothing changed: nothing rebuilt
    assert selfupdate.needs_restart(loaded, package=source / "saltbox_ui") is False

    push_change(work, "saltbox_ui/new.py", "x = 1\n")
    assert selfupdate.update_source(source) == 0
    assert (source / "saltbox_ui" / "new.py").exists()
    assert fake_npm.read_text().splitlines() == [
        f"{source}/web: npm ci --no-audit --no-fund",
        f"{source}/web: npm run build",
    ]
    out = capfd.readouterr().out
    assert "pip" not in out  # dependencies did not change
    assert "The daemon restarts now." in out
    assert selfupdate.needs_restart(loaded, package=source / "saltbox_ui") is True


def test_a_failing_build_or_a_diverged_checkout_fails_the_update(
    checkout, fake_npm: Path, monkeypatch: pytest.MonkeyPatch, capfd
) -> None:
    clone, work = checkout
    source = clone / "ui"
    push_change(work, "saltbox_ui/new.py", "x = 1\n")
    monkeypatch.setenv("FAKE_NPM_EXIT", "1")
    assert selfupdate.update_source(source) == 1

    # A commit of the server's own that the branch lacks: git will not fast-forward over it.
    (source / "local.txt").write_text("mine\n")
    git(clone, "add", "-A")
    git(clone, "commit", "-qm", "local change")
    push_change(work, "saltbox_ui/other.py", "y = 2\n")
    assert selfupdate.update_source(source) == 1
    assert "could not fast-forward" in capfd.readouterr().out


def test_changed_dependencies_are_installed_before_the_rebuild(
    checkout, fake_npm: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(selfupdate, "starts", lambda version=None: True)
    clone, work = checkout
    source = clone / "ui"
    push_change(work, "pyproject.toml", "[project]\nname = 'saltbox-ui'\nversion = '2'\n")
    ran: list[list[str]] = []
    real_step = selfupdate.step

    def step(args: list[str], **options):
        ran.append(args)
        return 0 if "pip" in args else real_step(args, **options)

    monkeypatch.setattr(selfupdate, "step", step)
    assert selfupdate.update_source(source) == 0
    pip = next(args for args in ran if "pip" in args)
    assert pip[1:] == ["-I", "-m", "pip", "install", "--quiet", "-e", str(source)]
    assert ran.index(pip) < ran.index(next(args for args in ran if args[-1] == "build"))


def test_updating_a_wheel_install_installs_the_newest_wheel(
    monkeypatch: pytest.MonkeyPatch, capfd
) -> None:
    ran: list[list[str]] = []
    fetched: list[str] = []

    def download(url: str, target: Path) -> str:
        fetched.append(url)
        target.write_bytes(b"wheel")
        return SHA

    monkeypatch.setattr(selfupdate, "step", lambda args, **options: ran.append(args) or 0)
    monkeypatch.setattr(selfupdate, "download", download)
    monkeypatch.setattr(selfupdate, "_has_pip", lambda: True)
    assert selfupdate.update_wheel(lambda url: release()) == 0
    assert fetched == [WHEEL]
    assert ran[0][1:-1] == ["-I", "-m", "pip", "install", "--upgrade", "--"]
    assert ran[0][-1].endswith("/saltbox_ui-9.9.9-py3-none-any.whl") and ran[0][-1][0] == "/"
    out = capfd.readouterr().out
    assert f"Installing saltbox-ui 9.9.9 over {__version__}." in out
    assert "matches the release" in out
    ran.clear()
    assert selfupdate.update_wheel(lambda url: release(__version__)) == 0
    assert ran == [] and "Already on the latest release" in capfd.readouterr().out


def test_the_update_runs_as_a_job_and_the_daemon_restarts_after_it(
    scratch_layout: Layout, fake_sb: Path
) -> None:
    restarts: list[int] = []
    available = {
        "version": "0.1.0",
        "mode": "wheel",
        "source": None,
        "latest": {"version": "9.9.9", "url": WHEEL},
        "update_available": True,
        "can_update": True,
        "detail": "",
        "checked_at": 0,
    }
    services = Services(
        scratch_layout,
        self_status=lambda: dict(available),
        self_command=["sh", "-c", "echo Installing saltbox-ui 9.9.9; echo done"],
        restart=lambda: restarts.append(1),
    )
    client = TestClient(create_app(services=services))
    meta = client.get("/api/meta").json()
    assert meta["started_at"] > 0 and "build" in meta
    assert client.get("/api/self").json()["latest"]["version"] == "9.9.9"

    job = client.post("/api/self/update").json()
    assert job["kind"] == "selfupdate"
    services.jobs.wait(10)
    finished = client.get(f"/api/jobs/{job['id']}").json()
    assert finished["status"] == "succeeded"
    assert "Installing saltbox-ui 9.9.9" in client.get(f"/api/jobs/{job['id']}/log").json()["text"]
    assert restarts == [1]

    # A failed update leaves the daemon as it is.
    services.self_command = ["sh", "-c", "echo pip failed; exit 1"]
    failed = client.post("/api/self/update").json()
    services.jobs.wait(10)
    assert client.get(f"/api/jobs/{failed['id']}").json()["status"] == "failed"
    assert restarts == [1]

    available["update_available"] = False
    assert client.post("/api/self/update").status_code == 409
    available.update(update_available=True, can_update=False, detail="npm is not installed")
    refused = client.post("/api/self/update")
    assert refused.status_code == 409 and refused.json()["detail"] == "npm is not installed"


def test_only_this_projects_wheel_is_ever_installed(monkeypatch: pytest.MonkeyPatch, capfd) -> None:
    """The update runs pip as root. The address comes from GitHub's answer, so an answer
    naming anything but this project's own release asset installs nothing."""
    for url in (
        "http://github.com/syms-dev/saltbox-ui/releases/download/v9.9.9/"
        "saltbox_ui-9.9.9-py3-none-any.whl",
        "https://attacker.example/saltbox_ui-9.9.9-py3-none-any.whl",
        "git+https://attacker.example/repo.git#egg=saltbox_ui-9.9.9-py3-none-any.whl",
        "--index-url=http://attacker.example/simple saltbox_ui-9.9.9-py3-none-any.whl",
        "/tmp/saltbox_ui-9.9.9-py3-none-any.whl",
        "https://github.com/someone-else/saltbox-ui/releases/download/v9.9.9/"
        "saltbox_ui-9.9.9-py3-none-any.whl",
        WHEEL + "?x=1",
        WHEEL.replace("v9.9.9", "v9.9.8"),
    ):
        with pytest.raises(RuntimeError, match="has no wheel"):
            selfupdate.latest_release(lambda _url, url=url: release(url=url))
    for answer in ([], "x", {"tag_name": "v1.0.0", "assets": "x"}, {"tag_name": "../../x"}):
        with pytest.raises(RuntimeError):
            selfupdate.latest_release(lambda _url, answer=answer: answer)
    assert (
        selfupdate.status(package=Path("/nonexistent/pkg"), fetch=lambda url: [])["can_update"]
        is False
    )

    with pytest.raises(ValueError, match="https"):
        selfupdate.download("http://github.com/x.whl", Path("/nonexistent/x"))

    ran: list[list[str]] = []
    monkeypatch.setattr(selfupdate, "step", lambda args, **options: ran.append(args) or 0)
    monkeypatch.setattr(
        selfupdate, "download", lambda url, target: target.write_bytes(b"x") and "cd" * 32
    )
    monkeypatch.setattr(selfupdate, "_has_pip", lambda: True)
    assert selfupdate.update_wheel(lambda url: release()) == 1
    assert ran == [] and "does not match its checksum" in capfd.readouterr().out


def test_a_pipx_install_is_updated_through_pipx(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """pipx gives its apps no pip of their own, so `python -m pip` fails there."""
    venv = tmp_path / "pipx" / "venvs" / "saltbox-ui"
    venv.mkdir(parents=True)
    (venv / "pipx_metadata.json").write_text("{}")
    command, env = selfupdate.installer(venv, which=lambda name: f"/usr/bin/{name}")
    assert command == ["/usr/bin/pipx", "runpip", "saltbox-ui", "install", "--upgrade", "--"]
    assert env is not None and env["PIPX_HOME"] == str(tmp_path / "pipx")
    assert selfupdate.installer(venv, which=lambda name: None) is None  # pipx is gone
    plain = tmp_path / "venv"
    plain.mkdir()
    command, env = selfupdate.installer(plain, has_pip=lambda: True)
    assert command[1:] == ["-I", "-m", "pip", "install", "--upgrade", "--"] and env is None
    assert selfupdate.installer(plain, has_pip=lambda: False) is None

    monkeypatch.setattr(selfupdate, "installer", lambda **kw: None)
    status = selfupdate.status(package=tmp_path / "pkg", fetch=lambda url: release())
    assert status["can_update"] is False and "neither pip nor pipx" in status["detail"]


@pytest.fixture(autouse=True)
def _isolated_state(tmp_path, monkeypatch):
    """Keep the source-update marker out of the real /var/lib/saltbox-ui during tests."""
    monkeypatch.setenv("SALTBOX_UI_STATE", str(tmp_path / "state"))


def test_a_source_update_that_fails_is_finished_by_the_next_run(
    checkout, fake_npm: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A source update that pulled and then failed at pip used to be skipped as 'up to date',
    leaving the daemon to restart without its new dependency. A marker makes the next run
    finish it, and the status reports it as still available meanwhile."""
    monkeypatch.setattr(selfupdate, "starts", lambda version=None: True)
    clone, work = checkout
    source = clone / "ui"
    push_change(work, "pyproject.toml", "[project]\nname = 'saltbox-ui'\nversion = '2'\n")

    real = selfupdate.step
    monkeypatch.setattr(
        selfupdate, "step", lambda args, **o: 1 if "pip" in args else real(args, **o)
    )
    assert selfupdate.update_source(source) == 1
    assert selfupdate.source_update_unfinished() is True
    assert selfupdate.status(package=source / "saltbox_ui", fetch=lambda url: [])[
        "update_available"
    ]

    ran: list[list[str]] = []

    def record(args, **o):
        ran.append(args)
        return 0 if "pip" in args else real(args, **o)

    monkeypatch.setattr(selfupdate, "step", record)
    assert selfupdate.update_source(source) == 0  # no new commit, but the update is finished
    assert any("pip" in args for args in ran)  # pip ran on the resume despite no new commit
    assert selfupdate.source_update_unfinished() is False


def broken_update(monkeypatch: pytest.MonkeyPatch, *, old_wheel: bool, back: int = 0):
    """A release that installs but does not start, and what the update then runs."""
    ran: list[list[str]] = []

    def step(args: list[str], **options) -> int:
        ran.append(args)
        if args[-2:-1] == ["saltbox_ui.selfcheck"]:
            return 1 if args[-1] == "9.9.9" else 0
        return back if __version__ in args[-1] else 0

    def fetch(url: str):
        if url.endswith(f"/tags/v{__version__}"):
            if not old_wheel:
                raise OSError("gone")
            return release(__version__, url=selfupdate.wheel_url(__version__))
        return release()

    monkeypatch.setattr(selfupdate, "step", step)
    monkeypatch.setattr(selfupdate, "download", lambda url, to: to.write_bytes(b"w") and SHA)
    monkeypatch.setattr(selfupdate, "_has_pip", lambda: True)
    return ran, selfupdate.update_wheel(fetch)


def test_a_version_that_does_not_start_is_replaced_by_the_one_before(monkeypatch, capfd) -> None:
    ran, code = broken_update(monkeypatch, old_wheel=True)
    assert code == 1  # a failed job: the daemon is not restarted
    wheels = [args[-1].rsplit("/", 1)[1] for args in ran if "pip" in args]
    assert wheels == [
        "saltbox_ui-9.9.9-py3-none-any.whl",
        f"saltbox_ui-{__version__}-py3-none-any.whl",
    ]
    assert f"{__version__} is back" in capfd.readouterr().out


@pytest.mark.parametrize(("old_wheel", "back"), [(False, 0), (True, 1)])
def test_an_update_that_cannot_undo_itself_says_how(monkeypatch, capfd, old_wheel, back) -> None:
    _, code = broken_update(monkeypatch, old_wheel=old_wheel, back=back)
    assert code == 1
    out = capfd.readouterr().out
    assert f"pipx install --force {selfupdate.wheel_url(__version__)}" in out
    assert "is back" not in out


def test_a_source_update_that_does_not_start_goes_back(
    checkout, fake_npm: Path, monkeypatch: pytest.MonkeyPatch, capfd
) -> None:
    clone, work = checkout
    source = clone / "ui"
    before = selfupdate.head_commit(source)
    push_change(work, "broken.txt", "broken")
    real = selfupdate.step

    def step(args: list[str], **options) -> int:
        if "saltbox_ui.selfcheck" in args:
            return 1
        return 0 if "pip" in args else real(args, **options)

    monkeypatch.setattr(selfupdate, "step", step)
    assert selfupdate.update_source(source) == 1
    assert selfupdate.head_commit(source) == before
    assert not (source / "broken.txt").exists()
    assert selfupdate.source_update_unfinished() is False
    assert "The version before is back" in capfd.readouterr().out


def test_a_check_that_hangs_counts_as_not_starting(capfd) -> None:
    assert selfupdate.step(["sleep", "20"], timeout=0.2) == 124
    assert "did not finish" in capfd.readouterr().out


def test_the_check_loads_the_daemon_and_writes_nothing(
    scratch_layout: Layout, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capfd
) -> None:
    from saltbox_ui import selfcheck

    web = tmp_path / "web"
    web.mkdir()
    (web / "index.html").write_text('<div id="root"></div>')
    monkeypatch.setattr("saltbox_ui.layout.Layout.from_env", lambda: scratch_layout)
    monkeypatch.setattr("saltbox_ui.daemon.app.default_web_dir", lambda layout: web)
    assert selfcheck.main([__version__]) == 0
    assert not scratch_layout.state_dir.exists() or not any(scratch_layout.state_dir.iterdir())
    assert selfcheck.main(["9.9.9"]) == 1
    (web / "index.html").write_text("no web app")
    assert selfcheck.main([]) == 1
    assert "the web app is not in this version" in capfd.readouterr().err


@pytest.mark.parametrize("text", ["[]", "7", "{not json", '{"images": [], "later": 1}'])
def test_saved_files_that_make_no_sense_are_started_over(scratch_layout: Layout, text: str) -> None:
    """After an update that was undone, a file may be a later version's."""
    from saltbox_ui.daemon.automation import DEFAULTS

    services = Services(scratch_layout)
    automation, updates = services.automation, services.updates
    for path in (automation.settings_path, updates.path):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    assert automation.settings()["maintenance"] == DEFAULTS["maintenance"]
    assert updates.cached()["images"] == {}
