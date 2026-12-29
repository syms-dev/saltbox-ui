"""Upgrades a real install of the released version to this one, and undoes a broken update.

Usage: python scripts/upgrade_test.py <released wheel> <this version's wheel>

Installs the released wheel in a new environment, saves settings through its daemon, installs
this version over it, and checks that it starts and still has them. Then it offers that install
a "99.0.0" that cannot start, and checks that the update puts this version back.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile
from pathlib import Path

PORT = 8796
API = f"http://127.0.0.1:{PORT}/api"

# Runs inside the install: its own updater, with GitHub replaced by two local files.
UPDATE = """
import hashlib, shutil, sys
from saltbox_ui import __version__, selfupdate
files = {"99.0.0": sys.argv[1], __version__: sys.argv[2]}
def fetch(url):
    version = "99.0.0" if url.endswith("/latest") else __version__
    digest = "sha256:" + hashlib.sha256(open(files[version], "rb").read()).hexdigest()
    asset = {"browser_download_url": selfupdate.wheel_url(version), "digest": digest}
    return {"tag_name": "v" + version, "assets": [asset]}
def download(url, target):
    shutil.copy(next(f for v, f in files.items() if selfupdate.wheel_url(v) == url), target)
    return hashlib.sha256(target.read_bytes()).hexdigest()
selfupdate.download = download
sys.exit(selfupdate.update_wheel(fetch))
"""


def call(path: str, body: object = None, method: str | None = None) -> object:
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(
        API + path, data=data, method=method, headers={"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(request, timeout=20) as response:
        return json.load(response)


class Daemon:
    def __init__(self, folder: Path, env: dict[str, str]):
        self.command = [folder / "bin" / "saltbox-uid", "--host", "127.0.0.1", "--port", str(PORT)]
        self.env = env

    def __enter__(self) -> dict:
        self.process = subprocess.Popen([*self.command, "--no-uds", "--no-token"], env=self.env)
        for _ in range(60):
            if self.process.poll() is not None:
                raise SystemExit("the daemon stopped")
            try:
                return call("/meta")
            except OSError:
                time.sleep(0.5)
        raise SystemExit("the daemon did not answer")

    def __exit__(self, *_: object) -> None:
        self.process.terminate()
        self.process.wait(20)


def broken_wheel(wheel: Path, version: str, folder: Path) -> Path:
    """This version's wheel calling itself 99.0.0, with a daemon that cannot be loaded."""
    target = folder / "saltbox_ui-99.0.0-py3-none-any.whl"
    with zipfile.ZipFile(wheel) as source, zipfile.ZipFile(target, "w") as out:
        for name in source.namelist():
            data = source.read(name)
            if name.endswith("/METADATA"):
                data = data.replace(f"Version: {version}".encode(), b"Version: 99.0.0", 1)
            elif name == "saltbox_ui/__init__.py":
                data = data.replace(version.encode(), b"99.0.0")
            elif name == "saltbox_ui/daemon/app.py":
                data = b"raise RuntimeError('this release is broken')\n"
            elif name.endswith("/RECORD"):  # without hashes: pip only asks that files are listed
                lines = data.decode().replace(f"-{version}.", "-99.0.0.").splitlines()
                data = "".join(line.rsplit(",", 2)[0] + ",,\n" for line in lines).encode()
            out.writestr(name.replace(f"-{version}.", "-99.0.0."), data)
    return target


def main() -> int:
    released, current = (Path(p).resolve() for p in sys.argv[1:3])
    version = current.name.split("-")[1]
    with tempfile.TemporaryDirectory(prefix="upgrade-") as name:
        root = Path(name)
        for part in ("repo", "opt", "state"):
            (root / part).mkdir()
        env = {
            **os.environ,
            "SALTBOX_REPO": str(root / "repo"),
            "SALTBOX_APPDATA": str(root / "opt"),
            "SALTBOX_UI_STATE": str(root / "state"),
        }
        venv, python = root / "venv", root / "venv" / "bin" / "python"
        subprocess.run([sys.executable, "-m", "venv", venv], check=True)
        pip = [python, "-I", "-m", "pip", "install", "--quiet", "--upgrade"]

        subprocess.run([*pip, released], check=True)
        with Daemon(venv, env) as meta:
            print("released:", meta["version"])
            settings = call("/automation")["settings"]
            settings["maintenance"].update(enabled=True, time="03:21")
            settings["alerts"]["events"]["disk"] = False
            call("/automation", settings, "PUT")
            call("/dismissals", {"key": "test:kept", "label": "kept"}, "POST")
            saved = call("/automation")["settings"]
        kept = {p.name: p.read_bytes() for p in (root / "state").glob("dismissed.json")}

        same = f"-{version}-" in released.name  # between releases pip would see nothing to do
        subprocess.run([*pip, *(["--force-reinstall"] if same else []), current], check=True)
        check = [python, "-I", "-m", "saltbox_ui.selfcheck", version]
        subprocess.run(check, env=env, check=True)
        with Daemon(venv, env) as meta:
            print("upgraded:", meta["version"])
            assert meta["version"] == version, meta
            now = call("/automation")["settings"]
            lost = {k: v for k, v in saved.items() if now.get(k) != v}
            assert not lost, f"settings lost in the upgrade: {lost}"
        assert kept, "the released version kept no dismissals"
        for file, content in kept.items():
            assert (root / "state" / file).read_bytes() == content, file

        (root / "wheels").mkdir()
        bad = broken_wheel(current, version, root / "wheels")
        done = subprocess.run([python, "-I", "-c", UPDATE, bad, current], env=env, check=False)
        assert done.returncode == 1, f"a broken update ended with {done.returncode}"
        subprocess.run(check, env=env, check=True)
        with Daemon(venv, env) as meta:
            assert meta["version"] == version, meta
        print("a broken update was undone:", version, "is back and serving")
        shutil.rmtree(venv)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
