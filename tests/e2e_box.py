"""A disposable Saltbox host for end-to-end tests of the daemon and web app.

``python -m tests.e2e_box --port 8790 --token e2e`` builds a box in a temp
directory and serves the real daemon (real routes, real bearer-token check,
real job runner, the built web app) on it. Only the outside world is faked:

- ``sb``: prints a short Ansible-like log; a tag containing ``e2e-fail``
  fails the way a real playbook does, and ``e2e-slow`` runs for a minute.
  ``sb update`` is ``fake_sb_update.py``: it needs a terminal, shows an
  announcement in a full-screen viewer and asks whether to run a migration.
- ``docker``: ``ps``, ``inspect`` and ``image inspect`` answer from a fixed
  set of containers (healthy, unhealthy, stopped, one inside Gluetun).
- the image registry: Sonarr, Gluetun, Traefik and Authelia's Redis have newer
  images, the rest are current.
- the Saltbox checkout is a git repository one commit behind its upstream.
- Ubuntu wants a restart after a kernel update; restarting only leaves a note.
- Scrutiny reports three drives, one of them failing, and says which attribute.
- media is on local disks only, and Autoscan waits for an anchor file that is missing.
- a newer Saltbox UI is on offer until it has been "updated".
- Claude Code is "installed and signed in", and gives one fixed explanation.
- the last day of logs has one known error (Prowlarr) and one that repeats (Sonarr).
- the Doctor finds Plex advertising an old address (fixed through the inventory
  and a Plex job) and a network port linked at 100 Mb/s where both ends do 1 Gb/s.

The Playwright suite in ``ui/web/e2e`` starts this as its web server.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

from saltbox_ui import __version__, diskswap
from saltbox_ui.appsetup import AppSetup
from saltbox_ui.appsetup.http import Response
from saltbox_ui.daemon import Services, create_app
from saltbox_ui.daemon.updates import UpdateService
from saltbox_ui.disks import DiskError
from saltbox_ui.layout import Layout
from saltbox_ui.releasenotes import ReleaseNotes
from saltbox_ui.state.updates import Registry, check_updates

from .saltbox_checkout import saltbox_checkout

REPO_ROOT = saltbox_checkout()
WEB_DIST = Path(__file__).resolve().parents[1] / "web" / "dist"
DOMAIN = "e2e.example"
UPDATED_IMAGES = {"hotio/sonarr", "qmcgaw/gluetun", "library/traefik", "library/redis"}


def _container(
    name: str,
    image: str,
    *,
    status: str = "running",
    health: str | None = "healthy",
    network: str = "saltbox",
    web: bool = True,
    depends_on: str = "",
) -> dict[str, Any]:
    labels = {"com.github.saltbox.saltbox_managed": "true"}
    if name == "sonarr":  # the running version, to show what its pending update brings
        labels["org.opencontainers.image.version"] = "4.0.10.2544"
    if depends_on:
        labels["com.github.saltbox.depends_on"] = depends_on
    if web:
        host = f"Host(`{name}.{DOMAIN}`)"
        labels[f"traefik.http.routers.{name}.rule"] = host
        labels[f"traefik.http.routers.{name}-http.rule"] = host
        labels[f"traefik.http.routers.{name}-api.rule"] = f"{host} && PathPrefix(`/api`)"
    state: dict[str, Any] = {"Status": status}
    if health is not None:
        state["Health"] = {"Status": health}
    return {
        "Id": f"{name:0>16}"[:16].replace(" ", "0"),
        "Name": f"/{name}",
        "Config": {"Image": image, "Labels": labels},
        "State": state,
        "Image": f"sha256:{name}",
        "HostConfig": {"NetworkMode": network},
    }


CONTAINERS = [
    _container("plex", "ghcr.io/hotio/plex:release"),
    _container("sonarr", "ghcr.io/hotio/sonarr:release"),
    _container("radarr", "ghcr.io/hotio/radarr:release"),
    _container("prowlarr", "ghcr.io/hotio/prowlarr:release", health="unhealthy"),
    _container("gluetun", "qmcgaw/gluetun:latest", web=False),
    _container(
        "qbittorrent", "saltydk/qbittorrent:latest", health=None, network="container:gluetun"
    ),
    _container("dozzle", "amir20/dozzle:latest", status="exited", health=None),
    # Autoheal keeps no config folder; it counts as installed by its container alone.
    _container("autoheal", "willfarrell/autoheal:latest", health=None, web=False),
    _container("recyclarr", "ghcr.io/recyclarr/recyclarr:8", health=None, web=False),
    # Saltbox's own core, not apps anyone picked. Traefik has a newer image, and so
    # has the Redis that the Authelia role creates beside Authelia.
    _container("traefik", "traefik:v3", health=None, web=False),
    _container("authelia", "authelia/authelia:4", depends_on="authelia-redis"),
    _container("authelia-redis", "redis:alpine", health=None, web=False),
    _container("scrutiny", "ghcr.io/analogj/scrutiny:master-omnibus", health=None),
    _container("autoscan", "ghcr.io/saltydk/autoscan:latest", health=None),
    # Installed and not used: the one the uninstall test removes.
    _container("lidarr", "ghcr.io/hotio/lidarr:release"),
]
# Autoscan has no folder here so that Connect apps leaves it alone: only its log matters.
NO_APPDATA = {"autoheal", "authelia-redis", "autoscan"}
SECRET_KEY = "e2e-wireguard-private-key="

FAKE_DOCKER = """#!{python}
import json, os, sys, time
containers = json.load(open({inspect!r}))
args = sys.argv[1:]
if args[:1] == ["ps"]:
    print("\\n".join(c["Id"] for c in containers))
elif args[:2] == ["inspect", "-f"]:
    print("")  # no network addresses: the daemon reaches apps by name
elif args[:1] == ["inspect"]:
    print(json.dumps([c for c in containers if c["Id"] in args[1:]]))
elif args[:2] == ["image", "inspect"]:
    out = []
    for c in containers:
        if c["Image"] in args[2:]:
            repo = c["Config"]["Image"].rsplit(":", 1)[0]
            out.append({{"Id": c["Image"], "RepoDigests": [repo + "@sha256:" + c["Image"][7:]]}})
    print(json.dumps(out))
elif args[:1] in (["start"], ["stop"], ["restart"]):
    name = args[-1]
    for c in containers:
        if c["Name"] == "/" + name:
            c["State"]["Status"] = "exited" if args[0] == "stop" else "running"
            if args[0] != "stop" and "Health" in c["State"]:
                c["State"]["Health"]["Status"] = "healthy"
    json.dump(containers, open({inspect!r}, "w"))
    print(name)
elif args[:2] == ["rm", "--force"]:
    json.dump([c for c in containers if c["Name"] != "/" + args[-1]], open({inspect!r}, "w"))
    print(args[-1])
elif args[:1] == ["logs"] and "--since" in args:
    # The last day of a log, for the problem finder: one error Prowlarr is known for,
    # one that Sonarr keeps repeating, and nothing wrong anywhere else.
    # A minute ago: recent, so the issues are open rather than quiet.
    stamp = time.strftime("%Y-%m-%dT%H:%M:%S.000000000Z ", time.gmtime(time.time() - 60))
    if args[-1] == "autoscan" and not os.path.exists({anchor!r}):
        # Autoscan waits for a file that only cloud storage would bring; this box has none.
        missing = 'missing_anchors=["' + {merged!r} + '"]'
        held = "Nov 13 07:06:22 ERR Anchor files unavailable, retaining queued scans "
        for _ in range(3):
            print(stamp + held + missing)
    elif args[-1] == "prowlarr":
        blocked = "Unable to access example.invalid, blocked by CloudFlare Protection."
        print(stamp + "[Warn] Torznab: " + blocked)
    elif args[-1] == "sonarr":
        for n in range(4):
            failed = "[Error] ImportService: Import failed for /downloads/Some.Show.S01E0"
            print(stamp + failed + str(n))
    else:
        print(stamp + "[Info] Nothing to report")
elif args[:1] == ["stats"]:
    for i, c in enumerate(c for c in containers if c["State"]["Status"] == "running"):
        cpu = 31.5 if c["Name"] == "/plex" else 0.4 * (i + 1)
        mem = 1500 if c["Name"] == "/plex" else 120 + 40 * i
        print(json.dumps({{"Name": c["Name"][1:], "CPUPerc": f"{{cpu:.2f}}%",
                          "MemUsage": f"{{mem}}MiB / 15.5GiB", "MemPerc": f"{{mem / 158.72:.2f}}%",
                          "PIDs": "20"}}))
elif args[:4] == ["exec", "recyclarr", "recyclarr", "sync"]:
    preview = "--preview" in args
    print("[INF] Processing Sonarr Server: [sonarr]")
    print("[INF] Created 42 New Custom Formats" + (" (preview)" if preview else ""))
    print("[INF] Updated Quality Profile: WEB-1080p")
    print("[INF] Completed at " + ("preview" if preview else "sync"))
elif args[:1] == ["logs"]:
    name = args[-1]
    for i in range(1, 41):
        level = "WARN" if i % 13 == 0 else "INFO"
        print(f"2026-11-10T06:{{i:02d}}:00.000000000Z [{{level}}] {{name}}: e2e log line {{i}}")
else:
    sys.exit("fake docker: unsupported " + " ".join(args))
"""

FAKE_TAILSCALE = """#!{python}
import json, sys
if sys.argv[1:3] == ["status", "--json"]:
    print(json.dumps({{
        "BackendState": "Running", "Version": "1.90.0",
        "Self": {{"HostName": "saltbox", "DNSName": "saltbox.tail-e2e.ts.net.",
                  "TailscaleIPs": ["100.64.0.5", "fd7a:115c:a1e0::5"],
                  "Online": True, "UserID": 1}},
        "User": {{"1": {{"LoginName": "owner@example.com"}}}},
        "Peer": {{"phone": {{"Online": True}}, "laptop": {{"Online": False}}}},
        "CurrentTailnet": {{"MagicDNSEnabled": True}},
    }}))
elif sys.argv[1:4] == ["serve", "status", "--json"]:
    try:
        target = open({serve!r}).read().strip()
    except OSError:
        target = ""
    web = {{"saltbox.tail-e2e.ts.net:8443": {{"Handlers": {{"/": {{"Proxy": target}}}}}}}}
    print(json.dumps({{"Web": web}} if target else {{}}))
elif sys.argv[1:2] == ["serve"] and sys.argv[-1] == "off":
    import os
    if os.path.exists({serve!r}):
        os.remove({serve!r})
elif sys.argv[1:2] == ["serve"]:
    open({serve!r}, "w").write(sys.argv[-1])
else:
    sys.exit("fake tailscale: unsupported " + " ".join(sys.argv[1:]))
"""

FAKE_APPRISE = """#!{python}
import sys
args = sys.argv[1:]
url = open(args[args.index("--config") + 1]).read().strip()
with open({log!r}, "a") as log:
    log.write(url + " | " + args[args.index("-t") + 1] + "\\n")
"""

FAKE_SB = """#!/bin/sh
if [ "$1" = update ]; then exec @PYTHON@ @FAKE_UPDATE@ "$@"; fi
echo "Executing Ansible playbook with command: ansible-playbook saltbox.yml --tags $2"
echo
echo "PLAY [localhost] ***"
sleep 1
case "$*" in
  *e2e-slow*)
    echo "TASK [e2e-slow : wait] ***"
    sleep 60;;
  *e2e-fail*)
    echo 'fatal: [localhost]: FAILED! => {"msg": "e2e failure"}'
    echo "PLAY RECAP ***"
    echo "localhost : ok=3 changed=0 unreachable=0 failed=1"
    exit 2;;
esac
echo "TASK [$2 : Create Docker container] ***"
echo "changed: [localhost]"
echo "PLAY RECAP ***"
echo "localhost : ok=12 changed=1 unreachable=0 failed=0"
"""


def registry_transport(method: str, url: str, headers: dict[str, str], body: Any) -> Response:
    """A registry with no auth: every image is current except UPDATED_IMAGES."""
    path = url.split("/v2/", 1)[1]
    config = "sha256:" + "c" * 64
    if path.endswith(f"/blobs/{config}"):  # the published image's labels: its version
        labels = {"org.opencontainers.image.version": "4.0.11.2680"}
        return Response(200, json.dumps({"config": {"Labels": labels}}).encode())
    if method == "GET" and path.split("/manifests/", 1)[0] == "hotio/sonarr":  # it says its version
        return Response(200, json.dumps({"config": {"digest": config}}).encode())
    repository = path.split("/manifests/", 1)[0]
    name = repository.rsplit("/", 1)[-1]
    digest = "sha256:newer" if repository in UPDATED_IMAGES else f"sha256:{name}"
    return Response(200, b"", {"docker-content-digest": digest})


def _json(data: Any) -> Response:
    return Response(200, json.dumps(data).encode())


def _drive(name: str, model: str, capacity: float, **extra: Any) -> dict[str, Any]:
    device = {
        "wwn": f"0x5000c500{name}",
        "device_name": name,
        "model_name": model,
        "serial_number": f"E2E{name.upper()}",
        "capacity": int(capacity * 1e12),
        "rotational_speed": 7200,
        "device_protocol": "ATA",
        "device_status": 0,
        "scrutiny_uuid": f"uuid-{name}",
        **extra,
    }
    smart = {"collector_date": "2026-11-13T05:00:00Z", "temp": 34, "power_on_hours": 26280}
    return {"device": device, "smart": smart}


# Three drives as Scrutiny reports them: one is past Scrutiny's failure thresholds.
SCRUTINY_DRIVES = {
    "a": _drive("sda", "ST8000VN004-2M2101", 8),
    "b": _drive("sdb", "WDC WD80EFAX-68KNBN0", 8, device_status=2),
    "c": _drive("nvme0", "Samsung SSD 980 PRO", 1, device_protocol="NVMe", rotational_speed=0),
}

SCRUTINY_FAILING = {
    "success": True,
    "data": {
        "smart_results": [
            {
                "date": "2026-11-13T05:00:00Z",
                "attrs": {
                    "5": {
                        "attribute_id": 5,
                        "raw_value": 24,
                        "status": 4,
                        "status_reason": "Observed Failure Rate for Critical Attribute is "
                        "greater than 10%",
                        "failure_rate": 0.14,
                    },
                    "9": {"attribute_id": 9, "raw_value": 26280, "status": 0},
                },
            }
        ]
    },
    "metadata": {
        "5": {
            "display_name": "Reallocated Sectors Count",
            "critical": True,
            "description": "Count of reallocated sectors.",
        }
    },
}

# What Sonarr and Radarr hold. Sonarr has the profile a Recyclarr sync creates, with nothing
# on it yet; Radarr has not been synced, so the profiles asked for are missing there.
ARR_LIBRARY: dict[str, dict[str, list[dict[str, Any]]]] = {
    "sonarr": {
        "profiles": [
            {"id": 1, "name": "Any"},
            {"id": 4, "name": "HD-1080p"},
            {"id": 9, "name": "WEB-1080p"},
        ],
        "items": [{"id": n, "qualityProfileId": 4 if n <= 3 else 1} for n in range(1, 6)],
    },
    "radarr": {
        "profiles": [{"id": 1, "name": "Any"}],
        "items": [{"id": n, "qualityProfileId": 1} for n in range(1, 4)],
    },
}

# qBittorrent as it ships: no seeding limit, so finished torrents never stop.
QBIT_PREFERENCES: dict[str, Any] = {
    "max_ratio_enabled": False,
    "max_ratio": -1,
    "max_seeding_time_enabled": False,
    "max_seeding_time": -1,
    "max_ratio_act": 0,
}
FINISHED_TORRENTS = [
    {"state": "uploading", "size": 4 * 1024**3, "category": "sonarr", "seeding_time": 86400 * 3},
    {"state": "stalledUP", "size": 10 * 1024**3, "category": "radarr", "seeding_time": 86400 * 40},
    {"state": "stalledUP", "size": 2 * 1024**3, "category": "sonarr", "seeding_time": 86400},
    {"state": "stoppedUP", "size": 6 * 1024**3, "category": "", "seeding_time": 86400 * 9},
]


def apps_transport(method: str, url: str, headers: dict[str, str], body: Any) -> Response:
    """Just enough of qBittorrent, Plex, Sonarr and Radarr for the media cards."""
    import datetime as dt
    from urllib.parse import parse_qsl, urlsplit

    parts = urlsplit(url)
    host, path = parts.hostname or "", parts.path
    if path == "/api/v2/auth/login":
        ok = b"password12345678" in (body or b"")
        return Response(204 if ok else 200, b"" if ok else b"Fails.", {"set-cookie": "SID=e2e"})
    if path == "/api/v2/transfer/info":
        return _json({"dl_info_speed": 12_582_912, "up_info_speed": 524_288})
    if path == "/api/v2/torrents/info":
        if "filter=completed" in parts.query:
            return _json(FINISHED_TORRENTS)
        return _json(
            [{"name": "Some.Show.S03E04.1080p.WEB", "progress": 0.62, "eta": 300, "dlspeed": 8e6}]
        )
    if path == "/api/device/uuid-sdb/details":  # Scrutiny, about the failing drive
        return _json(SCRUTINY_FAILING)
    if path == "/api/summary":  # Scrutiny's dashboard
        return _json({"success": True, "data": {"summary": SCRUTINY_DRIVES}})
    if path == "/api/v2/app/preferences":
        return _json(QBIT_PREFERENCES)
    if path == "/api/v2/app/setPreferences":
        form = dict(parse_qsl((body or b"").decode()))
        QBIT_PREFERENCES.update(json.loads(form["json"]))
        return Response(200, b"")
    if path == "/status/sessions":
        return _json(
            {
                "MediaContainer": {
                    "Metadata": [
                        {
                            "type": "episode",
                            "grandparentTitle": "Some Show",
                            "parentIndex": 3,
                            "index": 2,
                            "title": "The One Before",
                            "duration": 2_700_000,
                            "viewOffset": 1_350_000,
                            "User": {"title": "seed"},
                            "Player": {"title": "Living Room TV", "state": "playing"},
                        }
                    ]
                }
            }
        )
    if path == "/api/v3/qualityprofile" and host in ARR_LIBRARY:
        return _json(ARR_LIBRARY[host]["profiles"])
    if path in ("/api/v3/series", "/api/v3/movie") and host in ARR_LIBRARY:
        return _json(ARR_LIBRARY[host]["items"])
    if path in ("/api/v3/series/editor", "/api/v3/movie/editor") and method == "PUT":
        edit = json.loads(body or b"{}")
        ids = edit.get("seriesIds") or edit.get("movieIds") or []
        for item in ARR_LIBRARY[host]["items"]:
            if item["id"] in ids:
                item["qualityProfileId"] = edit["qualityProfileId"]
        return _json([])
    if path == "/api/v3/calendar":
        soon = (dt.datetime.now(dt.UTC) + dt.timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
        if host == "sonarr":
            return _json(
                [
                    {
                        "series": {"title": "Some Show"},
                        "seasonNumber": 3,
                        "episodeNumber": 5,
                        "title": "The Next One",
                        "airDateUtc": soon,
                        "hasFile": False,
                    }
                ]
            )
        return _json([{"title": "A Film", "year": 2026, "digitalRelease": soon, "hasFile": False}])
    return Response(404, b"not part of the e2e box")


# Sonarr's releases on GitHub, as the API lists them: the update the box has waiting
# (4.0.10.2544 to 4.0.11.2680) brings one release; a beta after it is not part of it.
SONARR_RELEASES = [
    {
        "tag_name": "v4.0.12.2700",
        "name": "4.0.12.2700",
        "prerelease": True,
        "draft": False,
        "published_at": "2026-11-14T09:00:00Z",
        "html_url": "https://github.com/Sonarr/Sonarr/releases/tag/v4.0.12.2700",
        "body": "Beta: not part of this update",
    },
    {
        "tag_name": "v4.0.11.2680",
        "name": "4.0.11.2680",
        "prerelease": False,
        "draft": False,
        "published_at": "2026-11-10T09:00:00Z",
        "html_url": "https://github.com/Sonarr/Sonarr/releases/tag/v4.0.11.2680",
        "body": "Changes:\r\n- Fixed: Season pack imports\r\n- New: Faster RSS sync",
    },
]


def github_transport(method: str, url: str, headers: dict, body: bytes | None) -> Response:
    if url == "https://api.github.com/repos/Sonarr/Sonarr/releases?per_page=30":
        return Response(200, json.dumps(SONARR_RELEASES).encode())
    return Response(404, b'{"message": "Not Found"}')


def e2e_files(container: str, path: str) -> str:
    return {"/tmp/gluetun/ip": "203.0.113.44", "/tmp/gluetun/forwarded_port": "51413"}.get(path, "")


def _git(cwd: Path, *args: str) -> None:
    env = dict(
        os.environ,
        GIT_AUTHOR_NAME="e2e",
        GIT_AUTHOR_EMAIL="e2e@example.invalid",
        GIT_COMMITTER_NAME="e2e",
        GIT_COMMITTER_EMAIL="e2e@example.invalid",
    )
    subprocess.run(["git", *args], cwd=cwd, env=env, check=True, capture_output=True)


def build_box(root: Path) -> Layout:
    repo = root / "saltbox"
    repo.mkdir(parents=True)
    for name in ("schema", "defaults"):
        shutil.copytree(REPO_ROOT / name, repo / name)
    shutil.copy(REPO_ROOT / "saltbox.yml", repo / "saltbox.yml")
    for defaults in (REPO_ROOT / "roles").glob("*/defaults/main.yml"):
        target = repo / defaults.relative_to(REPO_ROOT)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(defaults, target)
    (repo / "inventories" / "host_vars").mkdir(parents=True)
    (repo / "inventories" / "host_vars" / "localhost.yml").write_text(
        "---\n"
        "gluetun_role_docker_envs_custom:\n"
        "  VPN_SERVICE_PROVIDER: protonvpn\n"
        f'  WIREGUARD_PRIVATE_KEY: "{SECRET_KEY}"\n'
    )
    for name in ("accounts", "settings"):
        text = (repo / "defaults" / f"{name}.yml.default").read_text()
        # This box keeps its media on its own disks: no cloud remotes.
        text = text.replace("rclone:\n  enabled: yes", "rclone:\n  enabled: no")
        (repo / f"{name}.yml").write_text(text.replace("testsaltbox.ml", DOMAIN))
    backups = root / "backups"
    backups.mkdir()
    (backups / "saltbox_backup.tar").write_bytes(b"0" * 4096)
    (repo / "backup_config.yml").write_text(
        (repo / "defaults" / "backup_config.yml.default")
        .read_text()
        .replace("/home/{{ user.name }}/Backups/Saltbox", str(backups))
    )

    # A checkout one commit behind the branch it tracks.
    upstream = root / "upstream.git"
    _git(root, "init", "-q", "--bare", "-b", "master", str(upstream))
    _git(repo, "init", "-q", "-b", "master")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "box")
    _git(repo, "remote", "add", "origin", str(upstream))
    _git(repo, "push", "-q", "-u", "origin", "master")
    newer = root / "newer"
    _git(root, "clone", "-q", str(upstream), str(newer))
    (newer / "CHANGELOG").write_text("newer\n")
    _git(newer, "add", "CHANGELOG")
    _git(newer, "commit", "-qm", "newer")
    _git(newer, "push", "-q", "origin", "master")

    appdata = root / "opt"
    (appdata / "saltbox").mkdir(parents=True)  # the facts folder an install leaves
    for container in CONTAINERS:
        if container["Name"][1:] not in NO_APPDATA:
            (appdata / container["Name"][1:]).mkdir(parents=True)
    for name in ("sonarr", "radarr"):
        (appdata / name / "config.xml").write_text(
            f"<Config><ApiKey>{name}e2eapikey0123456789abcdef</ApiKey></Config>"
        )
    (appdata / "saltbox" / "plex.ini").write_text(
        "[plex]\nclient_identifier = e2e\ntoken = e2eplextoken12345\n"
    )

    bin_dir = root / "bin"
    bin_dir.mkdir()
    inspect = root / "inspect.json"
    inspect.write_text(json.dumps(CONTAINERS))
    docker = bin_dir / "docker"
    (root / "mnt" / "local").mkdir(parents=True)
    docker.write_text(
        FAKE_DOCKER.format(
            python=sys.executable,
            inspect=str(inspect),
            anchor=str(root / "mnt" / "local" / "mounted.bin"),
            merged=str(root / "mnt" / "unionfs" / "mounted.bin"),
        )
    )
    sb = bin_dir / "sb"
    fake_update = Path(__file__).with_name("fake_sb_update.py")
    sb.write_text(
        FAKE_SB.replace("@PYTHON@", sys.executable).replace("@FAKE_UPDATE@", str(fake_update))
    )
    tailscale = bin_dir / "tailscale"
    tailscale.write_text(
        FAKE_TAILSCALE.format(python=sys.executable, serve=str(root / "tailscale-serve"))
    )
    apprise = bin_dir / "apprise"
    apprise.write_text(FAKE_APPRISE.format(python=sys.executable, log=str(root / "apprise.log")))
    for path in (docker, sb, tailscale, apprise):
        path.chmod(0o755)
    os.environ["PATH"] = f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}"
    return Layout(repo=repo, appdata=appdata, sb_binary=sb, state_dir=root / "state")


def fake_claude(args: list[str], stdin: str | None, timeout: float) -> tuple[int, str, str]:
    """Claude Code, signed in: says so, and answers any question about a log the same way."""
    if args[1:] == ["auth", "status"]:
        return 0, json.dumps({"loggedIn": True, "authMethod": "claude.ai"}), ""
    answer = {
        "summary": "Sonarr cannot import a finished download.",
        "cause": "The folder it was told to import from does not exist inside its container.",
        "steps": ["Check the path under `Settings > Download Clients` in Sonarr."],
        "confidence": "medium",
    }
    assert stdin and "<log>" in stdin and "--tools" in args
    return 0, json.dumps({"type": "result", "result": json.dumps(answer), "is_error": False}), ""


ETHTOOL_SLOW = (
    "Settings for eth0:\n"
    "\tSupported link modes:   100baseT/Full\n"
    "\t                        1000baseT/Full\n"
    "\tAdvertised link modes:  100baseT/Full\n"
    "\t                        1000baseT/Full\n"
    "\tLink partner advertised link modes:  100baseT/Full\n"
    "\t                                     1000baseT/Full\n"
    "\tSpeed: 100Mb/s\n"
)


def doctor_probe(root: Path, layout: Layout):
    """What the Doctor reads: Plex advertises the address in the inventory (an old one
    until the fix sets it), and eth0 runs at 100 Mb/s."""
    from saltbox_ui.config import Inventory
    from saltbox_ui.doctor.probe import Probe

    net = root / "sys-net" / "eth0"
    net.mkdir(parents=True)
    (net / "speed").write_text("100\n")

    def run(args: list[str]) -> tuple[int, str]:
        match args:
            case ["ip", "-j", "route", "show", "default"]:
                return 0, json.dumps([{"dst": "default", "dev": "eth0"}])
            case ["ip", "-j", "-4", "addr", "show", "dev", "eth0"]:
                info = [{"family": "inet", "local": "192.168.1.34", "prefixlen": 24}]
                return 0, json.dumps([{"ifname": "eth0", "addr_info": info}])
            case ["docker", "inspect", "plex"]:
                ip = Inventory(layout.inventory).get("plex_role_lan_ip") or "192.168.1.50"
                env = [f"ADVERTISE_IP=http://{ip}:32400,https://plex.e2e.example:443"]
                return 0, json.dumps([{"Config": {"Env": env}, "HostConfig": {}}])
            case ["ethtool", "eth0"]:
                return 0, ETHTOOL_SLOW
        return 127, f"{args[0]} is not here"

    plex = [{"name": "plex", "status": "running", "image_ref": "plexinc/pms-docker:latest"}]
    nowhere = root / "nowhere"
    return lambda: Probe(
        run=run,
        containers=lambda: plex,
        sys_net=root / "sys-net",
        fstab_path=nowhere,
        nvidia_gpus=nowhere,
        dev_dri=nowhere,
    )


E2E_FSTAB = """UUID=root-1 / ext4 defaults 0 1
LABEL=disk1 /mnt/disk1 ext4 defaults,nofail 0 2
/mnt/disk* /mnt/local fuse.mergerfs allow_other,category.create=mfs 0 0
"""


def e2e_drives(args: list[str]) -> tuple[int, str]:
    """A system drive, one in the pool, a fast one with no job yet, and an old one with a
    filesystem on it that nothing uses."""

    def drive(name: str, model: str, size: float, part: dict, **more: Any) -> dict[str, Any]:
        node = {"name": f"{name}1", "path": f"/dev/{name}1", "type": "part", "size": size, **part}
        base = {"name": name, "path": f"/dev/{name}", "type": "disk", "size": size, "model": model}
        base |= {"serial": f"E2E-{name}77", "rota": True, "tran": "sata", "ro": False, **more}
        return {**base, "mountpoints": [None], "children": [node]}

    if args[0] == "findmnt":
        return 0, "/dev/sdb1\n"
    if args[0] == "blkid" and "UUID" in args:
        return 0, "e2e-uuid\n"
    if args[0] != "lsblk":
        return (0, "") if args[0] == "wipefs" else (2, "")
    ssd = {"rota": False}
    pooled = {"fstype": "ext4", "label": "disk1", "mountpoints": ["/mnt/disk1"]}
    fast = {"fstype": "ext4", "mountpoints": ["/mnt/fast"]}
    devices = [
        drive("sda", "Example SSD 500GB", 500e9, {"mountpoints": ["/"]}, **ssd),
        drive("sdb", "Example Red 8TB", 8e12, pooled),
        drive("sdc", "Example SSD 1TB", 1e12, fast, **ssd),
        drive("sdd", "Example Blue 4TB", 4e12, {"fstype": "ntfs", "label": "Old"}),
    ]
    return 0, json.dumps({"blockdevices": devices})


# What changing over leaves behind, without a drive to change.
E2E_CHANGE_OVER = """
import json, pathlib, sys
path = pathlib.Path(sys.argv[2].split("=", 1)[1]) / "diskswap.json"
state = json.loads(path.read_text())
print("Stopping 3 apps that use your files", "They match", "Starting the apps again", sep="\\n")
path.write_text(json.dumps({**state, "phase": "done"}))
"""


def e2e_swap(services: Services) -> None:
    """Replacing a drive: a copy that is half way for a moment, then ready to change over."""
    swap = services.swap
    diskswap._used = lambda path: int(3.1e12)

    def check(path: str, fingerprint: str, erase: str) -> Any:
        disk = next(d for d in swap.prep._survey(services.fstab.read_text()) if d.path == path)
        if disk.fingerprint != fingerprint or erase != disk.code:
            raise DiskError(f"{path} was not confirmed")
        return disk

    def spawn(command: list[str]) -> None:
        swap._save({**swap.state(), "copied": int(1.7e12), "speed": int(180e6)})

        def ready() -> None:
            state = swap.state()
            if state is not None:
                swap._save({**state, "phase": "copied"})

        threading.Timer(4, ready).start()

    # Made before this box had its own drives and fstab.
    swap.prep.run, swap.prep.etc = e2e_drives, services.fstab.parent
    swap.prep.check = check
    services.swap_spawn = spawn
    services.swap_command = [sys.executable, "-c", E2E_CHANGE_OVER]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--port", type=int, default=8790)
    parser.add_argument("--token", default="e2e-token")
    parser.add_argument("--web", default=str(WEB_DIST))
    args = parser.parse_args(argv)

    import uvicorn

    with tempfile.TemporaryDirectory(prefix="saltbox-e2e-") as tmp:
        layout = build_box(Path(tmp))
        services = Services(
            layout,
            token=args.token,
            web_dir=Path(args.web),
            tailscale_socket=str(Path(tmp) / "tailscale.sock"),
            doctor_probe=doctor_probe(Path(tmp), layout),
        )
        # Ubuntu has updated the kernel and wants a restart; "restarting" leaves a note instead.
        flag = Path(tmp) / "reboot-required"
        flag.write_text("*** System restart required ***\n")
        flag.with_name("reboot-required.pkgs").write_text("linux-image-6.8.0-55-generic\nlibc6\n")
        services.reboot_flag = flag
        services.reboot = lambda: (Path(tmp) / "rebooted").write_text("yes\n")
        services.uptime = lambda: 5 * 86400  # not just booted, whatever the test machine is
        services.storage_roots = (Path(tmp) / "mnt" / "unionfs", Path(tmp) / "mnt" / "local")
        # A newer Saltbox UI is on offer; "updating" prints what it would do and
        # "restarting" leaves a note, after which there is nothing newer.
        updated = Path(tmp) / "self-updated"
        services.self_status = lambda: {
            "version": __version__,
            "mode": "source",
            "source": {
                "path": str(layout.repo),
                "branch": "master",
                "commit": "1111111",
                "remote_commit": "2222222",
            },
            "latest": None,
            "update_available": not updated.exists(),
            "can_update": True,
            "detail": "",
            "checked_at": time.time(),
        }
        services.self_command = [
            "sh",
            "-c",
            "echo '$ git pull --ff-only'; echo '$ npm run build'; "
            "echo 'Updated from 1111111 to 2222222. The daemon restarts now.'",
        ]
        services.restart = lambda: updated.write_text("yes\n")
        # Made-up drives, and a job that only says what it was asked to do.
        services.disk_run = e2e_drives
        services.fstab = Path(tmp) / "fstab"
        services.fstab.write_text(E2E_FSTAB)
        e2e_swap(services)
        services.disk_command = ["sh", "-c", 'echo "Preparing $*"', "sh"]
        services.claude = ("claude", fake_claude)
        services.release_notes = ReleaseNotes(transport=github_transport)
        services.app_setup_factory = lambda layout: AppSetup(
            layout,
            transport=apps_transport,
            resolver=lambda name: name,
            container_reader=e2e_files,
            log_reader=lambda name: "",
        )
        registry = Registry(transport=registry_transport)
        services.updates = UpdateService(
            layout, checker=lambda containers: check_updates(containers, registry=registry)
        )
        app = create_app(services=services)
        uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning", ws="websockets")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
