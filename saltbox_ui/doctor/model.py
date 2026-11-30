"""What a Doctor check reports: a finding, and the fix it offers when there is a safe one."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Literal

Severity = Literal["danger", "warn", "info"]


@dataclass
class Fix:
    """A change the daemon can make for a finding, after the person confirms it.

    ``confirm`` says, in plain words, exactly what will change; the web app shows
    it before anything runs. ``job`` is true when the fix starts a Saltbox job
    (its log then shows on the Activity page).
    """

    id: str
    label: str
    confirm: str
    args: dict[str, Any] = field(default_factory=dict)
    job: bool = False


@dataclass
class Finding:
    """One thing wrong on the server.

    ``key`` names the problem and what it is about (the check, the disk, the
    addresses involved). It is what a dismissal stores, so a changed problem gets
    a new key and is shown again.
    """

    check: str
    key: str
    severity: Severity
    title: str
    detail: str
    evidence: list[str] = field(default_factory=list)
    fix: Fix | None = None

    def as_dict(self) -> dict[str, Any]:
        data = asdict(self)
        if self.fix is not None:
            # The arguments are the daemon's business: the fix is looked up again by key.
            data["fix"] = {k: v for k, v in data["fix"].items() if k != "args"}
        return data
