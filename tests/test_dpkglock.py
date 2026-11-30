from __future__ import annotations

import subprocess
import sys
import threading
import time
from pathlib import Path

from saltbox_ui import dpkglock
from saltbox_ui.layout import Layout
from saltbox_ui.runner import SbRunner

HOLD = (
    "import fcntl, os, sys, time; fd = os.open(sys.argv[1], os.O_RDWR); "
    "fcntl.lockf(fd, fcntl.LOCK_EX); print('locked', flush=True); time.sleep(30)"
)


def test_the_lock_is_asked_about_and_never_taken(tmp_path: Path, monkeypatch) -> None:
    frontend, lock = tmp_path / "lock-frontend", tmp_path / "lock"
    frontend.touch()
    lock.touch()
    monkeypatch.setattr(dpkglock, "LOCK_FILES", (frontend, lock))
    assert dpkglock.holder() is None
    # Held the way apt holds it: an fcntl write lock, in another process.
    apt = subprocess.Popen(
        [sys.executable, "-c", HOLD, str(lock)], stdout=subprocess.PIPE, text=True
    )
    try:
        assert apt.stdout is not None and apt.stdout.readline().strip() == "locked"
        assert dpkglock.holder() == apt.pid
        assert dpkglock.describe(
            apt.pid
        ) == f"python3 (process {apt.pid})" or "process" in dpkglock.describe(apt.pid)
    finally:
        apt.kill()
        apt.wait()
    assert dpkglock.holder() is None


def test_missing_lock_files_mean_no_installation(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(dpkglock, "LOCK_FILES", (tmp_path / "none",))
    assert dpkglock.holder() is None


def runner_with_lock(layout: Layout, sb: Path, answers: list[int | None]) -> SbRunner:
    runner = SbRunner(layout, sb=sb)
    runner.package_poll_seconds = 0.01
    runner.package_lock = lambda: answers.pop(0) if len(answers) > 1 else answers[0]
    return runner


def test_an_install_waits_for_another_installation_then_runs(
    scratch_layout: Layout, fake_sb: Path
) -> None:
    runner = runner_with_lock(scratch_layout, fake_sb, [4242, 4242, None])
    lines: list[str] = []
    job = runner.install(["plex"], on_line=lines.append)
    assert job.status == "succeeded"
    assert lines[0].startswith("Waiting for another package installation to finish: process 4242")
    assert lines[1] == "The other installation has finished; starting."
    assert "sb args: install plex" in lines


def test_a_wait_past_the_limit_fails_without_running_anything(
    scratch_layout: Layout, fake_sb: Path
) -> None:
    runner = runner_with_lock(scratch_layout, fake_sb, [4242])
    runner.package_wait_seconds = 0.05
    lines: list[str] = []
    job = runner.install(["plex"], on_line=lines.append)
    assert (job.status, job.returncode) == ("failed", 1)
    assert "this job stops here without changing anything" in lines[-1]
    assert not any(line.startswith("sb args") for line in lines)


def test_a_waiting_job_can_be_cancelled(scratch_layout: Layout, fake_sb: Path) -> None:
    runner = runner_with_lock(scratch_layout, fake_sb, [4242])
    runner.package_poll_seconds = 30
    done: list = []
    thread = threading.Thread(target=lambda: done.append(runner.install(["plex"])))
    thread.start()
    for _ in range(200):
        if runner._waiting:
            break
        time.sleep(0.01)
    assert runner.cancel() is True
    thread.join(5)
    assert done[0].status == "interrupted"


def test_only_jobs_that_install_packages_wait(scratch_layout: Layout, fake_sb: Path) -> None:
    runner = runner_with_lock(scratch_layout, fake_sb, [4242])
    job = runner.run(runner.validate_command(), kind="validate")
    assert job.status == "succeeded"


def test_a_free_lock_adds_nothing_to_the_log(scratch_layout: Layout, fake_sb: Path) -> None:
    runner = runner_with_lock(scratch_layout, fake_sb, [None])
    lines: list[str] = []
    runner.install(["plex"], on_line=lines.append)
    assert lines[0] == "sb args: install plex"
