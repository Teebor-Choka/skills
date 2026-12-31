"""Block 1: the groom manifest schema and loader.

One test per row of the Block 1 verification and adversarial tables, plus the invariant checks the
tables imply (one tracker, no credential value ever echoed, no silent extra fields, read-only sources).
Every fixture is built in a temp dir, so nothing here depends on a real org.
"""

from __future__ import annotations

import json
import re
import time
import sys
from pathlib import Path

import pytest
import yaml

GROOM_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(GROOM_DIR / "scripts"))

import manifest as mf  # noqa: E402

SCHEMA_PATH = GROOM_DIR / "schemas" / "manifest.schema.json"
DOC_PATH = GROOM_DIR / "references" / "manifest.md"
OWN_FILES = [
    GROOM_DIR / "scripts" / "manifest.py",
    GROOM_DIR / "scripts" / "secretscan.py",
    GROOM_DIR / "scripts" / "nodes.py",
    GROOM_DIR / "scripts" / "snapshot.py",
    SCHEMA_PATH,
    GROOM_DIR / "schemas" / "snapshot.schema.json",
    Path(__file__),
    GROOM_DIR / "tests" / "test_snapshot.py",
    GROOM_DIR / "tests" / "test_secretscan.py",
    DOC_PATH,
    GROOM_DIR / "references" / "node-model.md",
]

# Built at runtime so no secret-shaped literal sits in the repo.
SECRET = "ghp_" + "a" * 36


def minimal() -> dict:
    return {
        "org": "example-org",
        "tracker": {"profile": "github", "server": "example-github", "scope": "example-owner/repo-a"},
        "repos": {"roots": ["./repo-a"]},
    }


def write(tmp_path: Path, doc: dict | str, name: str = "groom.yaml") -> Path:
    path = tmp_path / name
    path.write_text(doc if isinstance(doc, str) else yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
    return path


def load(tmp_path: Path, doc: dict | str) -> mf.Manifest:
    return mf.load_manifest(write(tmp_path, doc))


def reject(tmp_path: Path, doc: dict | str) -> str:
    """The joined error list. Never `str(exc)`: that holds the tmp path, which holds the test name."""
    with pytest.raises(mf.ManifestError) as exc:
        load(tmp_path, doc)
    assert exc.value.errors
    return "\n".join(exc.value.errors)


# ---- Verification (positive) -------------------------------------------------------------------


def test_minimal_manifest(tmp_path):
    (tmp_path / "repo-a").mkdir()
    m = load(tmp_path, minimal())
    assert m.data["org"] == "example-org"
    assert m.data["stale_days"] == 90
    assert m.data["repos"]["default_branch"] == "main"
    assert m.data["tracker"]["profile"] == "github"
    assert m.data["tracker"]["transports"] == ["mcp", "gh"]
    assert m.warnings == []


def test_layout_reference(tmp_path):
    layout = {
        "segments": [
            {"id": "alpha", "name": "Alpha", "items": ["x"], "about": "ABOUT-SENTINEL"},
            {"id": "beta", "name": "Beta", "items": ["y"]},
        ],
        "components": {"c": "COMPONENT-SENTINEL"},
    }
    (tmp_path / "org-layout.json").write_text(json.dumps(layout), encoding="utf-8")
    doc = minimal() | {"refs": {"org_layout": "./org-layout.json"}}
    path = write(tmp_path, doc)
    before = sorted(p.name for p in tmp_path.iterdir())
    m = mf.load_manifest(path)
    after = sorted(p.name for p in tmp_path.iterdir())
    assert m.vocabulary_candidates == [{"id": "alpha", "name": "Alpha"}, {"id": "beta", "name": "Beta"}]
    # Only the path is kept: nothing else from the layout file is copied, and no file is written.
    assert m.data["refs"]["org_layout"] == str(tmp_path / "org-layout.json")
    dump = json.dumps(m.data) + json.dumps(m.vocabulary_candidates)
    assert "SENTINEL" not in dump
    assert after == before


def test_relative_paths(tmp_path):
    sub = tmp_path / "conf"
    sub.mkdir()
    (sub / "a").mkdir()
    doc = minimal() | {
        "repos": {"roots": ["./a", "../b/c"]},
        "sources": ["docs/*.md"],
        "refs": {"org_yaml": "org.yaml"},
    }
    m = mf.load_manifest(write(sub, doc))
    assert m.data["repos"]["roots"] == [str(sub / "a"), str(tmp_path / "b" / "c")]
    assert m.data["sources"][0]["glob"] == str(sub / "docs" / "*.md")
    assert m.data["refs"]["org_yaml"] == str(sub / "org.yaml")


def test_second_org_shape_linear_many_roots_mirror(tmp_path):
    doc = {
        "org": "second-org",
        "tracker": {"profile": "linear", "server": "example-linear", "scope": "example-team"},
        "repos": {"roots": [f"./repos/repo-{i:02d}" for i in range(25)], "default_branch": "develop"},
        "vocabulary": {"project": "Workstream", "epic": {"name": "Initiative", "labels": ["epic"]}},
        "mirrors": [
            {
                "system": "github",
                "server": "example-github",
                "scope": ["example-owner/repo-00", "example-owner/repo-01"],
                "pair_by": "key_in_title",
            }
        ],
        "budget": {"max_items": 500, "max_pages": 20},
    }
    m = load(tmp_path, doc)
    assert len(m.data["repos"]["roots"]) == 25
    assert m.data["tracker"]["transports"] == ["mcp"]
    assert m.data["mirrors"][0]["system"] == "github"
    assert m.data["mirrors"][0]["read_only"] is True
    assert len(m.missing_roots) == 25  # nothing is on disk: warnings only, still loads


def test_segment_match_reports_unassigned(tmp_path):
    doc = minimal() | {
        "segments": [
            {"id": "seg-a", "name": "A", "match": {"repos": ["a"]}},
            {"id": "seg-b", "name": "B", "match": {"repos": ["b"]}},
        ]
    }
    m = load(tmp_path, doc)
    items = [
        {"id": "i1", "repo": "a"},
        {"id": "i2", "repo": "b"},
        {"id": "i3", "repo": "c"},
    ]
    assignment, warnings = mf.assign_segments(m, items)
    assert assignment == {"i1": "seg-a", "i2": "seg-b", "i3": "unassigned"}
    assert len(warnings) == 1
    assert "i3" in warnings[0] and "unassigned" in warnings[0]


def test_segment_match_projects_labels_first_wins_and_owner_prefix(tmp_path):
    doc = minimal() | {
        "segments": [
            {"id": "s1", "name": "S1", "match": {"projects": ["proj-1"], "labels": ["lab-x"]}},
            {"id": "s2", "name": "S2", "match": {"repos": ["repo-a"]}},
        ]
    }
    m = load(tmp_path, doc)
    items = [
        {"id": "p", "project": "proj-1"},
        {"id": "l", "labels": ["other", "lab-x"]},
        {"id": "r", "repo": "example-owner/repo-a"},
        {"id": "both", "repo": "repo-a", "project": "proj-1"},
        {"id": "none"},
    ]
    assignment, _ = mf.assign_segments(m, items)
    assert assignment == {"p": "s1", "l": "s1", "r": "s2", "both": "s1", "none": "unassigned"}


def test_no_segments_declared_everything_unassigned(tmp_path):
    m = load(tmp_path, minimal())
    assignment, warnings = mf.assign_segments(m, [{"id": "i1", "repo": "a"}])
    assert assignment == {"i1": "unassigned"}
    assert len(warnings) == 1


def test_sources_and_mirrors_are_read_only(tmp_path):
    doc = minimal() | {
        "sources": ["docs/*.md", {"glob": "ideas/*.md", "front_matter": True}],
        "mirrors": [{"system": "other", "scope": "x"}],
    }
    m = load(tmp_path, doc)
    assert [s["read_only"] for s in m.data["sources"]] == [True, True]
    assert m.data["sources"][1]["front_matter"] is True
    assert m.data["mirrors"][0]["read_only"] is True


def test_vocabulary_string_or_labels_object(tmp_path):
    doc = minimal() | {
        "vocabulary": {"epic": {"name": "Epic", "labels": ["type:epic", "type:block"]}, "item": "Task"}
    }
    m = load(tmp_path, doc)
    assert m.data["vocabulary"]["epic"]["labels"] == ["type:epic", "type:block"]
    assert m.data["vocabulary"]["item"] == "Task"


def test_schema_version_key_is_optional_but_pinned(tmp_path):
    assert load(tmp_path, minimal() | {"schema": "groom-manifest/v1"}).data["org"] == "example-org"
    assert "schema" in reject(tmp_path, minimal() | {"schema": "groom-manifest/v2"})


def test_explicit_transports_keep_order(tmp_path):
    doc = minimal()
    doc["tracker"]["transports"] = ["gh", "mcp"]
    assert load(tmp_path, doc).data["tracker"]["transports"] == ["gh", "mcp"]


def test_json_manifest_loads(tmp_path):
    path = write(tmp_path, json.dumps(minimal()), name="groom.json")
    assert mf.load_manifest(path).data["stale_days"] == 90


# ---- Adversarial (negative) ---------------------------------------------------------------------


def test_two_trackers_rejected_naming_field(tmp_path):
    doc = minimal()
    doc["tracker"] = [doc["tracker"], dict(doc["tracker"], profile="linear")]
    msg = reject(tmp_path, doc)
    assert "tracker" in msg


def test_duplicate_tracker_key_rejected(tmp_path):
    text = (
        "org: example-org\n"
        "tracker: {profile: github, server: s, scope: x}\n"
        "tracker: {profile: linear, server: s, scope: y}\n"
        "repos: {roots: ['./a']}\n"
    )
    msg = reject(tmp_path, text)
    assert "tracker" in msg and "duplicate" in msg


@pytest.mark.parametrize(
    "mutate, key",
    [
        (lambda d: d.update(api_key=SECRET), "api_key"),
        (lambda d: d.update(org=SECRET), "org"),
        (lambda d: d["tracker"].update(scope=[SECRET]), "tracker.scope[0]"),
        (lambda d: d.update(segments=[{"id": "s", "name": "S", "match": {"labels": ["x", SECRET]}}]),
         "segments[0].match.labels[1]"),
        (lambda d: d["tracker"].update(password="not-a-real-value"), "password"),
        (lambda d: d.update(org="Bearer " + "a" * 30), "org"),
        (lambda d: d.update(org="-----BEGIN " + "PRIVATE KEY" + "-----"), "org"),
        (lambda d: d.update(org="lin_api_" + "b" * 30), "org"),
        (lambda d: d.update(org="x" * 12 + "AKIA" + "Q" * 16), "org"),
        (lambda d: d["repos"].update(roots=["https" + "://user:" + "hunter2hunter2" + "@example.com/r"]), "repos.roots[0]"),
    ],
)
def test_credential_rejected_names_key_never_value(tmp_path, mutate, key):
    doc = minimal()
    mutate(doc)
    path = write(tmp_path, doc)
    with pytest.raises(mf.ManifestError) as exc:
        mf.load_manifest(path)
    assert any(e.split(": ", 1)[0].endswith(key) for e in exc.value.errors), exc.value.errors
    msg = str(exc.value)
    for leaked in (SECRET, "hunter2hunter2", "not-a-real-value", "PRIVATE KEY", "lin_api_b"):
        assert leaked not in msg


def test_secret_shaped_key_is_not_echoed(tmp_path):
    msg = reject(tmp_path, minimal() | {SECRET: True})
    assert SECRET not in msg
    assert "credential" in msg


def test_yaml_syntax_error_does_not_echo_content(tmp_path):
    msg = reject(tmp_path, f"org: x\napi_key: {SECRET}\nfoo: [unclosed\n")
    assert SECRET not in msg
    assert "line" in msg


def test_unknown_field_rejected(tmp_path):
    msg = reject(tmp_path, minimal() | {"delete_ok": True})
    assert "delete_ok" in msg


def test_unknown_nested_field_rejected(tmp_path):
    doc = minimal()
    doc["tracker"]["allow_delete"] = True
    assert "tracker.allow_delete" in reject(tmp_path, doc)


def test_missing_repo_root_is_warning_with_path(tmp_path):
    (tmp_path / "present").mkdir()
    doc = minimal() | {"repos": {"roots": ["./present", "./absent"]}}
    m = load(tmp_path, doc)
    absent = str(tmp_path / "absent")
    assert m.missing_roots == [absent]
    assert any(absent in w for w in m.warnings)
    assert not any(str(tmp_path / "present") in w for w in m.warnings)
    assert m.data["repos"]["roots"][1] == absent  # still listed, read-only for the run


def test_missing_refs_file_is_warning(tmp_path):
    m = load(tmp_path, minimal() | {"refs": {"org_layout": "nope.json"}})
    assert m.vocabulary_candidates == []
    assert any(str(tmp_path / "nope.json") in w for w in m.warnings)


def test_missing_manifest_file(tmp_path):
    with pytest.raises(mf.ManifestError) as exc:
        mf.load_manifest(tmp_path / "absent.yaml")
    assert any("absent.yaml" in e for e in exc.value.errors)


@pytest.mark.parametrize("text", ["", "- a\n- b\n", "just a string\n"])
def test_non_mapping_document_rejected(tmp_path, text):
    reject(tmp_path, text)


@pytest.mark.parametrize(
    "mutate, needle",
    [
        (lambda d: d.pop("org"), "org"),
        (lambda d: d.pop("tracker"), "tracker"),
        (lambda d: d.pop("repos"), "repos"),
        (lambda d: d["tracker"].pop("profile"), "tracker.profile"),
        (lambda d: d["tracker"].pop("scope"), "tracker.scope"),
        (lambda d: d["tracker"].pop("server"), "tracker.server"),
        (lambda d: d.update(stale_days=0), "stale_days"),
        (lambda d: d.update(stale_days=True), "stale_days"),
        (lambda d: d.update(stale_days="90"), "stale_days"),
        (lambda d: d["repos"].update(roots=[]), "repos.roots"),
        (lambda d: d["tracker"].update(transports=["http"]), "tracker.transports[0]"),
        (lambda d: d["tracker"].update(transports=["mcp", "mcp"]), "tracker.transports"),
        (lambda d: d["tracker"].update(transports=[]), "tracker.transports"),
        (lambda d: d.update(vocabulary={"widget": "W"}), "vocabulary.widget"),
        (lambda d: d.update(budget={"max_items": 0}), "budget.max_items"),
        (lambda d: d.update(budget={"max_rows": 1}), "budget.max_rows"),
        (lambda d: d.update(segments=[{"id": "s", "name": "S", "match": {}}]), "segments[0].match"),
        (lambda d: d.update(segments=[{"id": "Bad Id", "name": "S", "match": {"repos": ["a"]}}]), "segments[0].id"),
        (lambda d: d.update(sources=[{"glob": "a/*.md", "read_only": False}]), "sources[0].read_only"),
        (lambda d: d.update(mirrors=[{"system": "x"}]), "mirrors[0].scope"),
        (lambda d: d.update(mirrors=[{"system": "x", "scope": "y", "write": True}]), "mirrors[0].write"),
    ],
)
def test_schema_violations_name_the_field(tmp_path, mutate, needle):
    doc = minimal()
    mutate(doc)
    assert needle in reject(tmp_path, doc)


def test_all_errors_reported_together(tmp_path):
    msg = reject(tmp_path, minimal() | {"stale_days": 0, "delete_ok": True})
    assert "stale_days" in msg and "delete_ok" in msg


def test_gh_transport_only_for_github(tmp_path):
    doc = minimal()
    doc["tracker"].update(profile="linear", transports=["mcp", "gh"])
    assert "tracker.transports" in reject(tmp_path, doc)


def test_server_required_when_mcp_transport(tmp_path):
    doc = minimal()
    doc["tracker"].pop("server")
    doc["tracker"]["transports"] = ["gh"]
    assert load(tmp_path, doc).data["tracker"]["transports"] == ["gh"]
    doc["tracker"]["transports"] = ["mcp", "gh"]
    assert "tracker.server" in reject(tmp_path, doc)


def test_segment_ids_unique_and_unassigned_reserved(tmp_path):
    seg = {"id": "s", "name": "S", "match": {"repos": ["a"]}}
    assert "segments" in reject(tmp_path, minimal() | {"segments": [seg, dict(seg)]})
    reserved = dict(seg, id="unassigned")
    assert "unassigned" in reject(tmp_path, minimal() | {"segments": [reserved]})


# ---- Schema file and docs -------------------------------------------------------------------------


def test_schema_id_and_only_supported_keywords():
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    assert schema["$id"] == "groom-manifest/v1"
    known = mf.SUPPORTED_KEYWORDS | mf.ANNOTATION_KEYWORDS

    def walk(node, where):
        assert set(node) <= known, f"{where}: keyword the validator ignores: {sorted(set(node) - known)}"
        for name, sub in node.get("properties", {}).items():
            walk(sub, f"{where}.{name}")
        if isinstance(node.get("items"), dict):
            walk(node["items"], f"{where}[]")
        for i, sub in enumerate(node.get("anyOf", [])):
            walk(sub, f"{where}|{i}")
        for name, sub in node.get("definitions", {}).items():
            walk(sub, f"{where}#{name}")

    walk(schema, "$")


def test_default_comes_from_schema():
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    assert schema["properties"]["stale_days"]["default"] == 90


def test_doc_examples_load(tmp_path):
    blocks = re.findall(r"```yaml\n(.*?)```", DOC_PATH.read_text(encoding="utf-8"), re.S)
    assert len(blocks) >= 2
    for i, block in enumerate(blocks):
        d = tmp_path / f"ex{i}"
        d.mkdir()
        m = mf.load_manifest(write(d, block))
        assert m.data["org"]


def test_files_are_neutral():
    """The plugin is public: no org names, URLs, personal paths or em dashes in these files."""
    # Words are assembled at runtime so this file passes the check it performs.
    banned = [re.compile(p, re.I) for p in ("kau" + "ki", "ho" + "pr", "tee" + "bor", "https?" + "://", "/Us" + "ers/", chr(0x2014))]
    for path in OWN_FILES:
        text = path.read_text(encoding="utf-8")
        for rx in banned:
            assert not rx.search(text), f"{path.name}: {rx.pattern}"


# ---- review fixes ---------------------------------------------------------------------------------

URL = "https" + "://"
OPAQUE = "Zq8Xv2Lm9Pt4Rk7W" + "n3Yb6Hc1Jd5Fg0Qs" + "8Tu2Va"


def errors_of(tmp_path: Path, doc: dict | str) -> list[str]:
    with pytest.raises(mf.ManifestError) as exc:
        load(tmp_path, doc)
    return exc.value.errors


def test_scanner_is_the_shared_module():
    import secretscan

    assert mf.secretscan is secretscan


@pytest.mark.parametrize(
    "root",
    [URL + OPAQUE + "@example.com/r", URL + "u:pa/ss@example.com/r", URL + "example.com/r", "ssh" + "://host/r"],
    ids=["token-only-userinfo", "slash-in-password", "plain-url", "ssh-url"],
)
def test_url_shaped_repo_root_rejected_without_echo(tmp_path, root):
    doc = minimal() | {"repos": {"roots": [root]}}
    path = write(tmp_path, doc)
    with pytest.raises(mf.ManifestError) as exc:
        mf.load_manifest(path)
    assert any(e.startswith("repos.roots[0]:") for e in exc.value.errors), exc.value.errors
    assert root not in str(exc.value) and OPAQUE not in str(exc.value) and "pa/ss" not in str(exc.value)


def test_credential_in_yaml_comment_rejected(tmp_path):
    text = yaml.safe_dump(minimal(), sort_keys=False) + "# api_key: " + SECRET + "\n"
    errors = errors_of(tmp_path, text)
    assert errors and all("line" in e for e in errors)
    assert SECRET not in "\n".join(errors)


def test_credential_on_any_line_of_a_multiline_scalar_rejected(tmp_path):
    text = yaml.safe_dump(minimal(), sort_keys=False) + "sources:\n  - |\n    notes\n    " + OPAQUE + "77\n"
    errors = errors_of(tmp_path, text)
    assert any(e.startswith("sources[0]:") and "credential" in e for e in errors), errors


@pytest.mark.parametrize(
    "profile, scope",
    [
        ("linear", ["team-a", "team-b"]),
        ("linear", ["team-a"]),
        ("kaneo", ["a", "b"]),
        ("github", ["owner-a/x", "owner-b/y"]),
        ("github", ["owner-a/x", "owner-a"]),
        ("github", ["owner-a/x", "owner-a/y/z"]),
    ],
)
def test_scope_names_one_scope(tmp_path, profile, scope):
    doc = minimal()
    doc["tracker"].update(profile=profile, scope=scope, transports=["mcp"])
    errors = errors_of(tmp_path, doc)
    assert any(e.startswith("tracker.scope:") for e in errors), errors


def test_github_scope_list_of_one_owner_loads(tmp_path):
    doc = minimal()
    doc["tracker"]["scope"] = ["example-owner/repo-a", "Example-Owner/repo-b"]
    assert load(tmp_path, doc).data["tracker"]["scope"] == ["example-owner/repo-a", "Example-Owner/repo-b"]


def test_pattern_is_matched_in_full(tmp_path):
    doc = minimal() | {"segments": [{"id": "abc\n", "name": "S", "match": {"repos": ["a"]}}]}
    assert any(e.startswith("segments[0].id:") for e in errors_of(tmp_path, doc))


@pytest.mark.parametrize(
    "mutate",
    [
        lambda d: d.update(segments=[{"id": "s", "name": "S", "match": {"labels": ["good-first-issue-for-new-contributors-only"]}}]),
        lambda d: d["repos"].update(default_branch="release-candidate-branch-for-version-two-x"),
        lambda d: d["repos"].update(default_branch="0123456789abcdef" * 2 + "01234567"),
        lambda d: d["repos"].update(default_branch="AbstractSingletonProxyFactoryBean2Handler"),
    ],
    ids=["long-label", "long-branch", "sha-branch", "camel-branch"],
)
def test_ordinary_long_values_load(tmp_path, mutate):
    doc = minimal()
    mutate(doc)
    load(tmp_path, doc)


def test_item_labels_must_be_a_list(tmp_path):
    m = load(tmp_path, minimal() | {"segments": [{"id": "s", "name": "S", "match": {"labels": ["b"]}}]})
    with pytest.raises(ValueError, match="labels"):
        mf.assign_segments(m, [{"id": "i", "labels": "bug"}])


def test_repo_tail_matches_only_inside_the_tracker_scope(tmp_path):
    m = load(tmp_path, minimal() | {"segments": [{"id": "s", "name": "S", "match": {"repos": ["api"]}}]})
    assignment, _ = mf.assign_segments(
        m, [{"id": "in", "repo": "example-owner/api"}, {"id": "out", "repo": "stranger/api"}, {"id": "bare", "repo": "api"}]
    )
    assert assignment == {"in": "s", "out": "unassigned", "bare": "s"}


def test_duplicate_keys_compare_type_and_value(tmp_path):
    base = yaml.safe_dump(minimal(), sort_keys=False)
    errors = errors_of(tmp_path, base + "budget: {1: a, true: b}\n")
    assert not any("duplicate" in e for e in errors), errors
    errors = errors_of(tmp_path, base + "budget: {null: a, ~: b}\n")
    assert any("duplicate" in e for e in errors), errors


def test_oversized_manifest_rejected(tmp_path):
    text = yaml.safe_dump(minimal(), sort_keys=False) + ("# padding line\n" * 80000)
    errors = errors_of(tmp_path, text)
    assert errors == ["manifest file is larger than 1 MiB"]


def test_alias_expansion_is_capped(tmp_path):
    lines = ["a0: &a0 [x, x, x, x, x, x, x, x, x, x]"]
    lines += [f"a{i}: &a{i} [" + ", ".join([f"*a{i - 1}"] * 10) + "]" for i in range(1, 7)]
    text = yaml.safe_dump(minimal(), sort_keys=False) + "\n".join(lines) + "\n"
    start = time.perf_counter()
    errors = errors_of(tmp_path, text)
    assert time.perf_counter() - start < 2
    assert any("alias" in e for e in errors), errors


def test_small_aliases_still_load(tmp_path):
    text = yaml.safe_dump(minimal(), sort_keys=False) + (
        "segments:\n  - {id: s1, name: S, match: &m {labels: [x]}}\n  - {id: s2, name: S, match: *m}\n"
    )
    assert load(tmp_path, text).data["segments"][1]["match"] == {"labels": ["x"]}


def test_merge_keys_are_not_supported(tmp_path):
    text = yaml.safe_dump(minimal(), sort_keys=False) + (
        "segments:\n  - &a {id: s1, name: S, match: {labels: [x]}}\n  - {<<: *a, id: s2}\n"
    )
    errors = errors_of(tmp_path, text)
    assert any("merge key" in e for e in errors), errors
