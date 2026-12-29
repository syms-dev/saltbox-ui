"""The Doctor in the daemon: runs the checks, keeps the answer briefly, alerts once, fixes."""

from __future__ import annotations

import json
import logging
import threading
import time
from collections.abc import Callable
from typing import Any

from .. import safefs
from ..doctor.checks import CHECKS, Check, run_checks
from ..doctor.fixes import FixError, make_mounts_optional
from ..doctor.model import Finding
from ..doctor.probe import Probe
from ..shared import Busy

log = logging.getLogger("saltbox_ui.doctor")

# The Health page re-reads within this; "Check again" always reads afresh.
CACHE_SECONDS = 60.0
BUSY_SECONDS = 30.0
# How often the monitor runs the checks on its own.
SCHEDULE_SECONDS = 900.0
# A finding that went away and came back within this is not alerted again.
REALERT_SECONDS = 24 * 3600.0
PLEX_TAGS = ["plex"]


class DoctorError(Exception):
    """A fix that could not be made; ``status`` is the HTTP status to answer with."""

    def __init__(self, message: str, status: int = 422):
        super().__init__(message)
        self.status = status


class DoctorService:
    def __init__(
        self,
        svc: Any,
        probe: Callable[[], Probe] | None = None,
        checks: list[Check] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.svc = svc
        self._probe_factory = probe
        self.checks = checks if checks is not None else CHECKS
        self.clock = clock
        self.state_path = svc.layout.state_dir / "doctor.json"
        self._lock = threading.Lock()
        self._cached: tuple[float, list[Finding], list[str], float] | None = None
        self._last_scheduled: float | None = None
        self._changes = 0  # counts ``forget``: a check begun before one is not kept

    # -- reading ---------------------------------------------------------------------------
    def probe(self) -> Probe:
        if self._probe_factory is not None:
            return self._probe_factory()
        return default_probe(self.svc)

    def _scan(self, refresh: bool) -> tuple[list[Finding], list[str], float]:
        # Another request may be running the checks. Waiting for it is worth a while, not for
        # ever: a check held up by a drive that stopped answering would hold up every page.
        if not self._lock.acquire(timeout=BUSY_SECONDS):
            raise Busy("the checks are still running; try again in a moment")
        try:
            cached = self._cached
            if not refresh and cached and self.clock() - cached[0] < CACHE_SECONDS:
                return cached[1], cached[2], cached[3]
            changes = self._changes
            findings, errors = run_checks(self.probe(), self.checks)
            checked_at = time.time()
            if changes == self._changes:  # else something changed while it looked
                self._cached = (self.clock(), findings, errors, checked_at)
            return findings, errors, checked_at
        finally:
            self._lock.release()

    def forget(self) -> None:
        """Drop the kept answer: the next read checks again (after a job changed things)."""
        self._changes += 1
        self._cached = None

    def results(self, refresh: bool = False) -> dict[str, Any]:
        findings, errors, checked_at = self._scan(refresh)
        dismissed = {k for k, v in self.svc.dismissals.all().items() if v.get("kind") != "fixed"}
        return {
            "checked_at": checked_at,
            "checks": [{"id": c.id, "title": c.title} for c in self.checks],
            "errors": errors,
            "findings": [{**f.as_dict(), "dismissed": f.key in dismissed} for f in findings],
        }

    def open_count(self) -> int:
        """Findings not dismissed, from the kept answer only (never runs the checks)."""
        cached = self._cached
        if cached is None:
            return 0
        dismissed = {k for k, v in self.svc.dismissals.all().items() if v.get("kind") != "fixed"}
        return sum(1 for f in cached[1] if f.key not in dismissed)

    # -- the schedule ------------------------------------------------------------------------
    def tick(self) -> None:
        """Run the checks when due, and alert once for each finding that is new."""
        now = self.clock()
        if self._last_scheduled is not None and now - self._last_scheduled < SCHEDULE_SECONDS:
            return
        self._last_scheduled = now
        findings, _, _ = self._scan(refresh=True)
        self._alert_new(findings)

    def _alert_new(self, findings: list[Finding]) -> None:
        seen = self._read_state()
        now = time.time()
        current = {f.key for f in findings}
        # Forget what has been gone for a day; a short absence (a stream that ended, a
        # drive that took a while to wake) is not news when it comes back.
        seen = {k: at for k, at in seen.items() if k in current or now - at < REALERT_SECONDS}
        dismissed = self.svc.dismissals.all()
        automation = getattr(self.svc, "automation", None)
        for finding in findings:
            new = finding.key not in seen
            seen[finding.key] = now  # when it was last seen
            if new and finding.key not in dismissed and automation is not None:
                automation.alert("doctor", finding.title, finding.detail, key=finding.key)
        self._write_state(seen)

    def _read_state(self) -> dict[str, float]:
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        seen = data.get("seen") if isinstance(data, dict) else None
        if not isinstance(seen, dict):
            return {}
        return {str(k): float(v) for k, v in seen.items() if isinstance(v, int | float)}

    def _write_state(self, seen: dict[str, float]) -> None:
        try:
            safefs.write_private(self.state_path, json.dumps({"seen": seen}))
        except OSError:
            log.exception("cannot record the Doctor's alerts")

    # -- fixing ------------------------------------------------------------------------------
    def fix(self, key: str) -> dict[str, Any]:
        """Make the fix the latest check offers for ``key``; checks afresh first."""
        findings, _, _ = self._scan(refresh=True)
        finding = next((f for f in findings if f.key == key), None)
        if finding is None:
            raise DoctorError("this is no longer found; nothing to fix", 409)
        if finding.fix is None:
            raise DoctorError("there is no automatic fix for this", 409)
        fix = finding.fix
        job = None
        changed: list[str] = []
        if fix.id == "plex-advertise":
            ip = str(fix.args["ip"])
            self.svc.inventory.update({"plex_role_open_main_ports": True, "plex_role_lan_ip": ip})
            job = self._start_plex()
        elif fix.id == "rebuild-plex":
            job = self._start_plex()
        elif fix.id == "plex-dns-only":
            key = str(fix.args["key"])
            if key not in {"plex_role_dns_proxy", "plex_dns_proxy"}:
                raise DoctorError(f"not a setting this fix changes: {key}")
            self.svc.inventory.update({key: False})
            job = self._start_plex()
        elif fix.id == "transcodes-to-ssd":
            path = str(fix.args["path"])
            self.svc.inventory.update({"plex_role_paths_transcodes_location": path})
            job = self._start_plex()
        elif fix.id == "fstab-nofail":
            try:
                changed = make_mounts_optional(list(fix.args["targets"]), self.probe().run)
            except (FixError, OSError) as error:
                raise DoctorError(str(error)) from error
        elif fix.id == "protect-folders":
            targets = list(fix.args["targets"])
            done = self.probe().underneath("chattr +i", targets)
            failed = [path for path in targets if done.get(path) is None]
            if failed:
                raise DoctorError(f"could not protect {', '.join(failed)}")
            changed = targets
        else:
            raise DoctorError(f"unknown fix {fix.id}")
        self.forget()
        return {"fixed": fix.id, "changed": changed, "job": job}

    def _start_plex(self) -> Any:
        from ..runner import JobRunning

        try:
            return self.svc.jobs.start("install", tags=PLEX_TAGS)
        except JobRunning as error:
            raise DoctorError(str(error), 409) from error


def default_probe(svc: Any) -> Probe:
    """A probe reading this server: its containers, Plex, inventory and settings."""
    from ..state.containers import list_containers

    def plex_sessions() -> list[dict[str, Any]]:
        from ..appsetup import AppSetup
        from ..media import plex_sessions as read_sessions

        try:
            setup = (getattr(svc, "app_setup_factory", None) or AppSetup)(svc.layout)
            found = setup.discover()
            plex = found.first("plex")
            if plex is None or not found.plex_token:
                return []
            transport = getattr(setup, "transport", None)
            return read_sessions(plex, found.plex_token, transport)["sessions"]
        except Exception:  # Plex stopped, or not set up: nothing playing to check
            return []

    def containers() -> list[dict[str, Any]]:
        try:
            return list_containers()
        except Exception:
            return []

    def settings(name: str) -> dict[str, Any]:
        try:
            return svc.config.load_plain(name) or {}
        except Exception:
            return {}

    return Probe(
        containers=containers,
        plex_sessions=plex_sessions,
        inventory=lambda: svc.inventory.as_dict(),
        settings=settings,
    )
