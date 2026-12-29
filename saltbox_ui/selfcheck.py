"""Whether the installed code would serve, asked before the daemon restarts on it.

``python -I -m saltbox_ui.selfcheck [version]`` loads the daemon the way ``saltbox-uid``
does, against this server's own files, and asks it for the web page and a few answers,
in this process: nothing listens, no schedule starts, nothing is written. The update job
runs it on the version it just installed, and puts the previous one back when it fails.
Later versions must keep this command: the version before them runs it.
"""

from __future__ import annotations

import asyncio
import sys
import traceback
from typing import Any

PAGES = ("/api/meta", "/api/config", "/api/jobs", "/api/automation", "/")
TOKEN = "selfcheck"
SECONDS = 60.0


async def _get(app: Any, path: str) -> tuple[int, bytes]:
    """One request, handed to the app directly."""
    sent: list[dict[str, Any]] = []
    asked = False

    async def receive() -> dict[str, Any]:
        nonlocal asked
        if asked:
            await asyncio.sleep(SECONDS)
        asked = True
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "root_path": "",
        "query_string": b"",
        "headers": [(b"host", b"127.0.0.1"), (b"authorization", f"Bearer {TOKEN}".encode())],
        "client": ("127.0.0.1", 1),
        "server": ("127.0.0.1", 8701),
    }
    await asyncio.wait_for(app(scope, receive, send), SECONDS)
    status = next(m["status"] for m in sent if m["type"] == "http.response.start")
    return status, b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")


def check(expected: str | None = None) -> None:
    """Raise when the code here would not serve, or is not version ``expected``."""
    from . import __version__

    if expected is not None and __version__ != expected:
        raise RuntimeError(f"this is version {__version__}, not {expected}")
    import uvicorn  # noqa: F401  (what the daemon serves with has to be there too)

    from .daemon.app import create_app, default_web_dir
    from .daemon.main import build_parser
    from .layout import Layout

    build_parser().parse_args([])
    layout = Layout.from_env()
    app = create_app(layout, token=TOKEN, web_dir=default_web_dir(layout))

    async def ask() -> None:
        for path in PAGES:
            status, body = await _get(app, path)
            if status != 200:
                raise RuntimeError(f"{path} answered {status}: {body[:200]!r}")
            if path == "/" and b'<div id="root">' not in body:
                raise RuntimeError("the web app is not in this version")

    asyncio.run(ask())


def main(argv: list[str] | None = None) -> int:
    arguments = sys.argv[1:] if argv is None else argv
    try:
        check(arguments[0] if arguments else None)
    except Exception:
        traceback.print_exc(limit=-3)
        return 1
    print("The new code starts and serves.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
