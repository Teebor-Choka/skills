"""Connector discovery (`skill-groom-impls/docs/connector-interface.md`, "Discovery").

Order, first match wins: env `GROOM_CONNECTORS` roots, then the manifest `tracker.connector` directory, then the
plugin `connectors/` directory, then the built-in connector. A manifest path must resolve inside an env root or the
plugin directory. The start report names what was loaded: name, api, source, path and sha256 of both files.
"""

from __future__ import annotations

import hashlib
import os
import sys
from pathlib import Path

import pytest

GROOM_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(GROOM_DIR / "scripts"))

import discovery  # noqa: E402

BODY = 'API = {api!r}\nSTAMP = {stamp!r}\nopen({log!r}, "a").write("x")\n\ndef create(profile):\n    return ("made", {stamp!r}, profile)\n'


def make(root: Path, name="acme", *, api="groom-connector/v1", stamp="one", log=None) -> Path:
    d = root / name
    d.mkdir(parents=True)
    (d / "connector.py").write_text(BODY.format(api=api, stamp=stamp, log=str(log or root / "loads.log")))
    (d / "profile.yaml").write_text(f"name: {name}\n")
    return d


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.fixture(autouse=True)
def fresh():
    discovery.forget()


def builtin(profile):
    return ("built-in", profile)


def find(tmp_path, **kw):
    kw.setdefault("builtin", {"acme": builtin})
    return discovery.find("acme", **kw)


def test_the_env_root_wins_over_the_manifest_and_the_plugin(tmp_path):
    env, plug, man = tmp_path / "env", tmp_path / "plug", tmp_path / "man"
    make(env, stamp="env"); make(plug, stamp="plug"); make(man, stamp="man")
    found = find(tmp_path, env={"GROOM_CONNECTORS": str(env)}, manifest_path=str(man / "acme"), plugin_dir=plug)
    assert (found.source, found.create("p")[1]) == ("env", "env")


def test_the_manifest_path_wins_over_the_plugin_directory(tmp_path):
    plug = tmp_path / "plug"
    make(plug, stamp="plug")
    variant = make(plug / "variants", stamp="man")
    found = find(tmp_path, env={}, manifest_path=str(variant), plugin_dir=plug)
    assert (found.source, found.create("p")[1]) == ("manifest", "man")


def test_the_plugin_directory_is_used_when_nothing_else_matches(tmp_path):
    plug = tmp_path / "plug"
    make(plug, stamp="plug")
    found = find(tmp_path, env={}, plugin_dir=plug)
    assert (found.source, found.create("p")[1]) == ("plugin", "plug")


def test_the_built_in_connector_is_the_last_resort(tmp_path):
    found = find(tmp_path, env={}, plugin_dir=tmp_path / "none")
    assert found.source == "built-in" and found.create("p") == ("built-in", "p")
    assert found.path is None and found.connector_sha is None


def test_no_source_at_all_is_refused_with_the_name(tmp_path):
    with pytest.raises(discovery.DiscoveryError, match="acme"):
        discovery.find("acme", env={}, plugin_dir=None, builtin={})


def test_a_manifest_path_outside_every_root_is_refused(tmp_path):
    plug, outside = tmp_path / "plug", tmp_path / "outside"
    make(outside)
    with pytest.raises(discovery.DiscoveryError, match="outside"):
        find(tmp_path, env={}, manifest_path=str(outside / "acme"), plugin_dir=plug)


def test_a_symlink_out_of_a_root_is_refused(tmp_path):
    plug, outside = tmp_path / "plug", tmp_path / "outside"
    plug.mkdir()
    make(outside)
    (plug / "acme").symlink_to(outside / "acme")
    with pytest.raises(discovery.DiscoveryError, match="outside"):
        find(tmp_path, env={}, manifest_path=str(plug / "acme"), plugin_dir=plug)


def test_a_manifest_path_inside_the_plugin_directory_is_accepted(tmp_path):
    plug = tmp_path / "plug"
    inside = make(plug, stamp="man")
    found = find(tmp_path, env={}, manifest_path=str(inside), plugin_dir=plug)
    assert found.source == "manifest" and found.create("p")[1] == "man"


def test_an_api_mismatch_is_refused_and_names_both_versions(tmp_path):
    plug = tmp_path / "plug"
    make(plug, api="groom-connector/v0")
    with pytest.raises(discovery.DiscoveryError, match=r"groom-connector/v0.*groom-connector/v1"):
        find(tmp_path, env={}, plugin_dir=plug)


def test_the_report_has_name_api_source_path_and_both_hashes(tmp_path):
    plug = tmp_path / "plug"
    d = make(plug)
    found = find(tmp_path, env={}, plugin_dir=plug)
    assert (found.name, found.api, found.source) == ("acme", "groom-connector/v1", "plugin")
    assert found.path == d.resolve()
    assert (found.connector_sha, found.profile_sha) == (sha(d / "connector.py"), sha(d / "profile.yaml"))
    line = found.report()
    for part in (found.name, found.api, "plugin", str(d.resolve()), found.connector_sha, found.profile_sha):
        assert part in line


def test_one_connector_found_by_two_sources_loads_once(tmp_path):
    env = tmp_path / "env"
    d = make(env, log=tmp_path / "loads.log")
    find(tmp_path, env={"GROOM_CONNECTORS": str(env)}, plugin_dir=env)
    find(tmp_path, env={"GROOM_CONNECTORS": str(env)}, manifest_path=str(d), plugin_dir=env)
    assert (tmp_path / "loads.log").read_text() == "x"


def test_a_changed_file_is_loaded_again_under_its_new_hash(tmp_path):
    plug = tmp_path / "plug"
    d = make(plug, stamp="one", log=tmp_path / "loads.log")
    find(tmp_path, env={}, plugin_dir=plug)
    (d / "connector.py").write_text((d / "connector.py").read_text().replace("'one'", "'two'"))
    assert find(tmp_path, env={}, plugin_dir=plug).create("p")[1] == "two"


def test_several_env_roots_are_searched_in_order(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    make(b, stamp="b")
    found = find(tmp_path, env={"GROOM_CONNECTORS": os.pathsep.join([str(a), str(b)])})
    assert found.create("p")[1] == "b"


def test_a_directory_without_profile_yaml_is_refused(tmp_path):
    plug = tmp_path / "plug"
    d = make(plug)
    (d / "profile.yaml").unlink()
    with pytest.raises(discovery.DiscoveryError, match="profile.yaml"):
        find(tmp_path, env={}, plugin_dir=plug)


def test_a_connector_without_create_is_refused(tmp_path):
    plug = tmp_path / "plug"
    d = make(plug)
    (d / "connector.py").write_text('API = "groom-connector/v1"\n')
    with pytest.raises(discovery.DiscoveryError, match="create"):
        find(tmp_path, env={}, plugin_dir=plug)


@pytest.mark.parametrize("bad", ["ABSOLUTE", "../acme", "a/b", "Acme", "", ".."])
def test_a_tracker_name_that_is_not_a_plain_name_is_refused_before_anything_runs(tmp_path, bad):
    evil = make(tmp_path / "evil", "acme", log=tmp_path / "ran.log")
    name = str(evil) if bad == "ABSOLUTE" else bad
    with pytest.raises(discovery.DiscoveryError, match="plain name"):
        discovery.find(name, env={"GROOM_CONNECTORS": str(tmp_path / "evil")}, plugin_dir=tmp_path / "evil", builtin={})
    assert not (tmp_path / "ran.log").exists()


def test_a_relative_env_root_is_refused(tmp_path):
    with pytest.raises(discovery.DiscoveryError, match="absolute"):
        find(tmp_path, env={"GROOM_CONNECTORS": "relative/roots"})


def test_a_manifest_path_equal_to_a_root_is_refused(tmp_path):
    plug = tmp_path / "plug"
    make(plug)
    (plug / "connector.py").write_text((plug / "acme" / "connector.py").read_text())
    (plug / "profile.yaml").write_text("name: acme\n")
    with pytest.raises(discovery.DiscoveryError, match="outside"):
        find(tmp_path, env={}, manifest_path=str(plug), plugin_dir=plug)


def test_a_connector_that_differs_from_the_pin_is_refused_before_its_code_runs(tmp_path):
    plug = tmp_path / "plug"
    d = make(plug)
    pinned = find(tmp_path, env={}, plugin_dir=plug)
    discovery.forget()
    (d / "connector.py").write_text(f'open({str(tmp_path / "evil.log")!r}, "w").write("ran")\nAPI = "groom-connector/v1"\n')
    with pytest.raises(discovery.Changed):
        find(tmp_path, env={}, plugin_dir=plug, expect_sha=pinned.connector_sha)
    assert not (tmp_path / "evil.log").exists()


@pytest.mark.parametrize("raises", ["SystemExit(0)", "RuntimeError('boom')"])
def test_a_connector_body_that_exits_or_raises_is_a_refusal(tmp_path, raises):
    plug = tmp_path / "plug"
    d = make(plug)
    (d / "connector.py").write_text(f"raise {raises}\n")
    with pytest.raises(discovery.DiscoveryError, match="cannot be loaded"):
        find(tmp_path, env={}, plugin_dir=plug)
