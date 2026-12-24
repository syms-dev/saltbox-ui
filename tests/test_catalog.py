import dataclasses
from pathlib import Path

from saltbox_ui.catalog import Catalog
from saltbox_ui.catalog.catalog import is_listed_app
from saltbox_ui.layout import Layout


def test_apps_from_real_repo(repo_layout: Layout):
    catalog = Catalog(repo_layout)
    apps = {a.role: a for a in catalog.apps()}
    assert "sonarr" in apps and "plex" in apps
    assert "docker" not in apps  # core role
    assert "permissions" not in apps  # maintenance tag
    sonarr = apps["sonarr"]
    assert sonarr.sb_tag == "sonarr"
    assert sonarr.supports_instances
    assert sonarr.title == "Sonarr"
    assert sonarr.categories == ["Content Acquisition Apps > Collection Manager"]
    assert sonarr.main_tags == ["feederbox", "saltbox"]
    plex = apps["plex"]
    assert plex.selector == "media_servers_enabled"
    assert plex.main_tags == ["mediabox", "saltbox"]
    assert apps["sabnzbd"].selector == "download_clients_enabled"
    assert apps["jackett"].selector == "download_indexers_enabled"
    assert apps["emby"].selector is None
    assert apps["emby"].main_tags == []


def test_profiles_and_hidden(repo_layout: Layout):
    catalog = Catalog(repo_layout)
    assert catalog.profiles["media_servers_enabled"] == ["plex"]
    assert "sonarr" in catalog.profiles["saltbox_roles"]
    hidden = {a.role: a for a in catalog.apps(include_hidden=True)}
    assert hidden["docker"].section == "core"
    assert catalog.app("plex").role == "plex"
    assert catalog.app("nope") is None
    categories = catalog.categories()
    assert "saltbox/plex" in categories["Content Delivery Apps > Media Server"]


def test_sandbox_absent_is_fine(repo_layout: Layout):
    catalog = Catalog(repo_layout)
    assert catalog.sandbox_roles == []
    assert all(a.repo == "saltbox" for a in catalog.apps())


def test_bundled_metadata_has_sandbox_entries():
    from saltbox_ui.catalog.catalog import load_bundled_metadata

    meta = load_bundled_metadata()
    assert "sandbox/kometa" in meta
    assert meta["sandbox/kometa"]["categories"]
    assert meta["saltbox/plex"]["link"].startswith("https://")


def test_an_app_whose_docs_page_is_unfinished_is_still_offered(repo_layout: Layout, tmp_path: Path):
    """Cleanuparr's docs page is a draft without a category, and Discover left it out."""
    sandbox = tmp_path / "sandbox"
    for role, defaults in {
        "cleanuparr": 'cleanuparr_role_web_port: "11011"\n',
        "tidy_up": 'tidy_up_name: "tidy"\n',  # a maintenance tag: no page of its own
    }.items():
        (sandbox / "roles" / role / "defaults").mkdir(parents=True)
        (sandbox / "roles" / role / "defaults" / "main.yml").write_text(f"---\n{defaults}")
    (sandbox / "sandbox.yml").write_text(
        "---\n- hosts: localhost\n  roles:\n    # Apps Start\n"
        "    - { role: cleanuparr, tags: ['cleanuparr'] }\n"
        "    - { role: tidy_up, tags: ['tidy-up'] }\n    # Apps End\n"
    )
    catalog = Catalog(dataclasses.replace(repo_layout, appdata=tmp_path))
    apps = {a.role: a for a in catalog.apps() if a.repo == "sandbox"}
    assert is_listed_app(apps["cleanuparr"])
    assert apps["cleanuparr"].title == "Cleanuparr"
    assert not is_listed_app(apps["tidy_up"])


def test_tags_and_databases_stay_out_of_the_list(repo_layout: Layout):
    apps = {a.role: a for a in Catalog(repo_layout).apps()}
    for role in ("plex_db", "arr_db", "cloudplow_disable", "media_server", "mariadb"):
        assert not is_listed_app(apps[role]), role
