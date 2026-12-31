"""Block 2: node model and snapshot.

One test per row of the block 2 verification and adversarial tables, plus a few invariant checks
(INV-4 mirrors read-only, INV-9 no secret values in errors). The schema check uses a small stdlib
validator for the subset of JSON Schema the snapshot schema uses.
"""

from __future__ import annotations

import copy
import json
import random
import re
import sys
import time
from pathlib import Path

import pytest

GROOM_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(GROOM_DIR / "scripts"))

import nodes  # noqa: E402
import snapshot  # noqa: E402

SCHEMA = json.loads((GROOM_DIR / "schemas" / "snapshot.schema.json").read_text(encoding="utf-8"))

ORG = "tracker:example-org/org"
SEG = "tracker:example-org/segment-core"
PROJ = "tracker:example-org/project-api"
EPIC = "tracker:example-org/API-1"
ITEM = "tracker:example-org/API-2"
MIRROR = "tracker:example-org/OPS-9"
DOC = "doc:example-repo/docs/strategy.md"


def node(node_id, kind, parent, **extra):
    base = {"id": node_id, "kind": kind, "parent": parent}
    base.update(extra)
    return base


def chain():
    return [
        node(ORG, "org", None),
        node(SEG, "segment", ORG),
        node(PROJ, "project", SEG),
        node(EPIC, "epic", PROJ, title="Epic one"),
        node(ITEM, "item", EPIC, title="Item one", description="Do the thing.", activity="2026-12-01T10:00:00Z"),
    ]


def fixture_items():
    items = chain()
    items.append(
        node(
            MIRROR,
            "item",
            EPIC,
            mirror_of=ITEM,
            flags=[{"name": "stale", "evidence": "no activity for 90 days"}],
            refs={"verified": ["docs/a.md"], "unverified": ["docs/missing.md"]},
        )
    )
    return items


def strategy_doc(**extra):
    fields = {"source": "local-doc", "title": "Strategy", "serves": [EPIC]}
    fields.update(extra)
    return node(DOC, "doc", PROJ, **fields)


# --- stdlib JSON Schema subset -------------------------------------------------------------


def _resolve(ref, root):
    target = root
    for part in ref.removeprefix("#/").split("/"):
        target = target[part]
    return target


def schema_errors(value, schema, root, path="$"):
    errors = []
    if "$ref" in schema:
        return schema_errors(value, _resolve(schema["$ref"], root), root, path)
    if "anyOf" in schema:
        if not any(not schema_errors(value, s, root, path) for s in schema["anyOf"]):
            errors.append(f"{path}: matches no anyOf branch")
    if "const" in schema and value != schema["const"]:
        errors.append(f"{path}: not {schema['const']!r}")
    if "enum" in schema and value not in schema["enum"]:
        errors.append(f"{path}: {value!r} not in enum")
    if "type" in schema:
        types = schema["type"] if isinstance(schema["type"], list) else [schema["type"]]
        py = {"object": dict, "array": list, "string": str, "boolean": bool, "null": type(None)}
        if not any(isinstance(value, py[t]) for t in types):
            return errors + [f"{path}: expected {types}"]
    if isinstance(value, str):
        if "pattern" in schema and not re.search(schema["pattern"], value):
            errors.append(f"{path}: pattern mismatch")
        if len(value) < schema.get("minLength", 0):
            errors.append(f"{path}: too short")
    if isinstance(value, dict):
        props = schema.get("properties", {})
        errors += [f"{path}.{k}: required" for k in schema.get("required", []) if k not in value]
        if schema.get("additionalProperties") is False:
            errors += [f"{path}.{k}: unexpected" for k in value if k not in props]
        for key, sub in props.items():
            if key in value:
                errors += schema_errors(value[key], sub, root, f"{path}.{key}")
    if isinstance(value, list) and "items" in schema:
        for i, entry in enumerate(value):
            errors += schema_errors(entry, schema["items"], root, f"{path}[{i}]")
    return errors


def validate(doc):
    return schema_errors(doc, SCHEMA, SCHEMA)


def by_id(snap):
    return {n["id"]: n for n in snap["nodes"]}


# --- verification (positive) ---------------------------------------------------------------


def test_schema_validity():
    snap = snapshot.build_snapshot(fixture_items(), [strategy_doc()])
    assert snap["schema"] == "groom-snapshot/v1"
    assert validate(json.loads(snapshot.dumps(snap))) == []


def test_schema_validator_rejects_bad_documents():
    snap = json.loads(snapshot.dumps(snapshot.build_snapshot(fixture_items())))
    bad = copy.deepcopy(snap)
    bad["nodes"][0]["extra"] = 1
    assert validate(bad)
    bad = copy.deepcopy(snap)
    bad["nodes"][0]["kind"] = "bogus"
    assert validate(bad)
    bad = copy.deepcopy(snap)
    del bad["edges"]
    assert validate(bad)


def test_schema_kinds_match_node_model():
    assert set(SCHEMA["$defs"]["node"]["properties"]["kind"]["enum"]) == set(nodes.KINDS)


def test_deep_tree():
    snap = snapshot.build_snapshot(chain())
    index = by_id(snap)
    assert set(index) == {ORG, SEG, PROJ, EPIC, ITEM}
    assert [index[n]["parent"] for n in (ITEM, EPIC, PROJ, SEG, ORG)] == [EPIC, PROJ, SEG, ORG, None]
    assert [index[n]["kind"] for n in (ORG, SEG, PROJ, EPIC, ITEM)] == ["org", "segment", "project", "epic", "item"]


def test_rebuild_equality():
    items, docs = fixture_items(), [strategy_doc()]
    first = snapshot.dumps(snapshot.build_snapshot(items, docs))
    second = snapshot.dumps(snapshot.build_snapshot(copy.deepcopy(items), copy.deepcopy(docs)))
    assert first == second
    shuffled = copy.deepcopy(items)
    random.Random(7).shuffle(shuffled)
    assert snapshot.dumps(snapshot.build_snapshot(shuffled, docs)) == first


def test_write_snapshot_is_byte_stable(tmp_path):
    snap = snapshot.build_snapshot(fixture_items(), [strategy_doc()])
    a = snapshot.write_snapshot(snap, tmp_path / "a")
    b = snapshot.write_snapshot(snap, tmp_path / "b")
    assert a.name == "snapshot.json"
    assert a.read_bytes() == b.read_bytes()
    assert json.loads(a.read_text(encoding="utf-8")) == json.loads(snapshot.dumps(snap))


def test_doc_node():
    snap = snapshot.build_snapshot(fixture_items(), [strategy_doc()])
    doc = by_id(snap)[DOC]
    assert doc["editable"] is False
    assert doc["source"] == "local-doc"
    assert snap["edges"] == [{"from": DOC, "to": EPIC, "relation": "serves"}]


def test_editable_only_for_tracker_items_and_never_mirrors():
    snap = snapshot.build_snapshot(fixture_items(), [strategy_doc()])
    editable = {n["id"] for n in snap["nodes"] if n["editable"]}
    assert editable == {ITEM}  # not structure, not docs, not the synced mirror (INV-4)


# --- adversarial (negative) ----------------------------------------------------------------

SECRETS = {
    "github": "ghp_" + "a1B2c3D4e5" * 4,
    "github-oauth": "gho_" + "Z9y8X7w6V5" * 4,
    "slack": "xoxb-" + "1234567890-abcdefghij",
    "openai-style": "sk-" + "Ab1Cd2Ef3Gh4" * 3,
    "aws": "AKIA" + "ABCDEFGH12345678",
    "private-key": "-----BEGIN " + "RSA PRIVATE KEY" + "-----",
    "hex-run": "0123456789abcdef" * 4,
    "base64-run": "QWxhZGRpbjpvcGVuIHNlc2FtZQ" * 2 + "Zm9v0",
}


@pytest.mark.parametrize("secret", SECRETS.values(), ids=SECRETS.keys())
def test_secret_in_text(secret):
    items = chain()
    items[-1]["description"] = f"see the config, key is {secret} ok"
    with pytest.raises(snapshot.SnapshotError) as err:
        snapshot.build_snapshot(items)
    assert ITEM in str(err.value)
    assert secret not in str(err.value)


def test_secret_in_any_text_field():
    secret = SECRETS["github"]
    for mutate in (
        lambda n: n.update(title=secret),
        lambda n: n.update(flags=[{"name": "stale", "evidence": secret}]),
        lambda n: n.update(refs={"verified": [], "unverified": [secret]}),
    ):
        items = chain()
        mutate(items[-1])
        with pytest.raises(snapshot.SnapshotError) as err:
            snapshot.build_snapshot(items)
        assert ITEM in str(err.value)
        assert secret not in str(err.value)


def test_secret_in_doc_text():
    doc = strategy_doc(description="token " + SECRETS["slack"])
    with pytest.raises(snapshot.SnapshotError) as err:
        snapshot.build_snapshot(chain(), [doc])
    assert DOC in str(err.value)
    assert SECRETS["slack"] not in str(err.value)


def test_ordinary_text_is_not_secret_shaped():
    items = chain()
    items[-1]["description"] = (
        "Fixes commit 0123456789abcdef0123456789abcdef01234567 in "
        "organization/skills/groom/scripts/snapshot.py and the skills-based approach; "
        "see Authorization header docs and PRIVATE notes."
    )
    snapshot.build_snapshot(items)


def test_cycle():
    items = [
        node("tracker:example-org/A", "item", "tracker:example-org/B"),
        node("tracker:example-org/B", "item", "tracker:example-org/A"),
    ]
    with pytest.raises(snapshot.SnapshotError) as err:
        snapshot.build_snapshot(items)
    assert "tracker:example-org/A" in str(err.value)
    assert "tracker:example-org/B" in str(err.value)
    assert "cycle" in str(err.value)


def test_self_parent_is_a_cycle():
    with pytest.raises(snapshot.SnapshotError, match="cycle"):
        snapshot.build_snapshot([node(ITEM, "item", ITEM)])


def test_two_parents():
    items = chain()
    items[-1]["parent"] = [EPIC, PROJ]
    with pytest.raises(nodes.NodeError, match="one parent") as err:
        snapshot.build_snapshot(items)
    assert ITEM in str(err.value)


def test_dangling_parent_and_duplicate_id():
    with pytest.raises(snapshot.SnapshotError, match="not in the snapshot"):
        snapshot.build_snapshot([node(ITEM, "item", EPIC)])
    with pytest.raises(snapshot.SnapshotError, match="duplicate"):
        snapshot.build_snapshot(chain() + [node(ITEM, "item", EPIC)])


def test_oversize():
    items = fixture_items()  # 6 nodes
    with pytest.raises(snapshot.SnapshotError) as err:
        snapshot.build_snapshot(items, budget=5)
    assert re.search(r"\bnode count 6\b", str(err.value))
    assert re.search(r"\bbudget of 5\b", str(err.value))
    assert len(snapshot.build_snapshot(items, budget=6)["nodes"]) == 6


def test_oversize_writes_no_file(tmp_path):
    src = tmp_path / "in.json"
    src.write_text(json.dumps({"items": fixture_items(), "docs": []}), encoding="utf-8")
    out = tmp_path / "out"
    code = snapshot.main(["--input", str(src), "--out-dir", str(out), "--budget", "3"])
    assert code != 0
    assert not (out / "snapshot.json").exists()
    assert snapshot.main(["--input", str(src), "--out-dir", str(out)]) == 0
    assert (out / "snapshot.json").exists()


def test_write_to_doc():
    snap = snapshot.build_snapshot(fixture_items(), [strategy_doc()])
    index = by_id(snap)
    with pytest.raises(nodes.NodeError, match="read-only") as err:
        nodes.assert_editable(index[DOC])
    assert DOC in str(err.value)
    nodes.assert_editable(index[ITEM])  # a tracker item passes
    with pytest.raises(nodes.NodeError):
        nodes.assert_editable(index[MIRROR])  # INV-4
    with pytest.raises(nodes.NodeError):
        nodes.assert_editable(index[EPIC])


def test_assert_editable_fails_closed_on_forged_flag():
    forged = {"id": DOC, "kind": "doc", "source": "local-doc", "editable": True, "mirror_of": None}
    with pytest.raises(nodes.NodeError):
        nodes.assert_editable(forged)
    with pytest.raises(nodes.NodeError):
        nodes.assert_editable({"id": ITEM})


def test_input_cannot_claim_editable_doc():
    with pytest.raises(nodes.NodeError, match="editable"):
        snapshot.build_snapshot(chain(), [strategy_doc(editable=True)])


def test_flag_requires_evidence():
    items = chain()
    items[-1]["flags"] = [{"name": "stale", "evidence": ""}]
    with pytest.raises(nodes.NodeError, match="evidence"):
        snapshot.build_snapshot(items)


def test_unknown_field_rejected():
    items = chain()
    items[-1]["delete_ok"] = True
    with pytest.raises(nodes.NodeError, match="delete_ok"):
        snapshot.build_snapshot(items)


def test_edge_to_missing_or_doc_target_rejected():
    with pytest.raises(snapshot.SnapshotError):
        snapshot.build_snapshot(chain(), [strategy_doc(serves=["tracker:example-org/NOPE-1"])])
    with pytest.raises(snapshot.SnapshotError):
        snapshot.build_snapshot(chain(), [strategy_doc(serves=[DOC])])


# --- review fixes: INV-9 leaks, false positives, graph integrity -------------------------------

TOKEN = "ghp_" + "a1B2c3D4e5" * 4
SECRET_ID = "tracker:example-org/" + TOKEN


def _with_secret_key(items, docs):
    items[-1][TOKEN] = "x"


def _with_secret_flag_key(items, docs):
    items[-1]["flags"] = [{"name": "n", "evidence": "e", TOKEN: 1}]


def _with_secret_refs_key(items, docs):
    items[-1]["refs"] = {TOKEN: ["docs/a.md"]}


def _with_secret_parent(items, docs):
    items[-1]["parent"] = SECRET_ID


def _with_secret_mirror_of(items, docs):
    items[-1]["mirror_of"] = SECRET_ID


def _with_secret_id(items, docs):
    items[-1]["id"] = SECRET_ID


def _with_secret_serves(items, docs):
    docs[0]["serves"] = [EPIC, SECRET_ID]


SECRET_PLACEMENTS = {
    "key": _with_secret_key,
    "flag-key": _with_secret_flag_key,
    "refs-key": _with_secret_refs_key,
    "parent": _with_secret_parent,
    "mirror_of": _with_secret_mirror_of,
    "id": _with_secret_id,
    "serves-target": _with_secret_serves,
}


@pytest.mark.parametrize("place", SECRET_PLACEMENTS.values(), ids=SECRET_PLACEMENTS.keys())
def test_secret_never_reaches_error_or_output(place, tmp_path, capsys):
    items, docs = chain(), [strategy_doc()]
    place(items, docs)
    with pytest.raises(nodes.NodeError) as err:
        snapshot.build_snapshot(items, docs)
    assert TOKEN not in str(err.value)
    assert "secret-shaped" in str(err.value)

    src = tmp_path / "in.json"
    src.write_text(json.dumps({"items": items, "docs": docs}), encoding="utf-8")
    out = tmp_path / "out"
    assert snapshot.main(["--input", str(src), "--out-dir", str(out)]) != 0
    captured = capsys.readouterr()
    assert TOKEN not in captured.out + captured.err
    assert not out.exists() or not any(out.iterdir())


URL = "https" + "://"
HEX40 = "0123456789abcdef" * 2 + "01234567"
HEX64 = "9f86d081884c7d65" + "9a2feaa0c55ad015" + "a3bf4f1b2b0b822c" + "d15d6c15b0f00a08"
ORDINARY = {
    "commit-url": "see " + URL + "example.com/ExampleOrg/project2/commit/" + HEX40,
    "java-path": "src/main/java/com/Example/Service2/HandlerFactory.java",
    "nix-sri": 'hash = "sha256-' + "47DEQpj8HBSa+/TImW+5JCeuQeRkm5NMpJWZG3hSuFU=" + '";',
    "sha256-checksum": "checksum " + HEX64,
    "docker-digest": "image@sha256:" + HEX64,
    "git-sha": "fix " + HEX40,
}


@pytest.mark.parametrize("text", ORDINARY.values(), ids=ORDINARY.keys())
def test_ordinary_backlog_text_builds(text):
    items = chain()
    items[-1]["description"] = text
    snapshot.build_snapshot(items)


MORE_SECRETS = {
    "url-userinfo": "db at postgres" + "://app:" + "Hunter2Hunter2" + "@db.internal/app",
    "linear": "lin_api_" + "abcdefghij" * 4,
    "jwt": "eyJ" + "hbGciOiJIUzI1NiJ9" + ".eyJ" + "zdWIiOiIxMjM0NTY3ODkwIn0" + ".dozjgNryP4J3jVmNHl0w5N",
    "bearer": "Authorization: Bearer " + "abcdefghijklmnopqrstuvwxyz0123",
    "aws-asia": "ASIA" + "ABCDEFGH12345678",
}


@pytest.mark.parametrize("secret", MORE_SECRETS.values(), ids=MORE_SECRETS.keys())
def test_more_secret_shapes_rejected(secret):
    items = chain()
    items[-1]["description"] = secret
    with pytest.raises(snapshot.SnapshotError):
        snapshot.build_snapshot(items)


def test_scanner_is_shared_with_the_manifest():
    import manifest
    import secretscan

    assert snapshot.secretscan is secretscan and manifest.secretscan is secretscan


def _linear(n):
    return [node(f"tracker:x/{i}", "item", f"tracker:x/{i - 1}" if i else None) for i in range(n)]


def test_long_chain_builds_in_linear_time():
    start = time.perf_counter()
    assert len(snapshot.build_snapshot(_linear(20000))["nodes"]) == 20000
    assert time.perf_counter() - start < 2


def test_long_cycle_detected_in_linear_time():
    items = _linear(20000)
    items[0]["parent"] = "tracker:x/19999"
    start = time.perf_counter()
    with pytest.raises(snapshot.SnapshotError, match="cycle"):
        snapshot.build_snapshot(items)
    assert time.perf_counter() - start < 2


def test_node_constructor_validates():
    with pytest.raises(nodes.NodeError):
        nodes.Node(id="doc:x/y.md", kind="item", parent=None, source="tracker")
    with pytest.raises(nodes.NodeError):
        nodes.Node(id="tracker:x/1", kind="widget", parent=None, source="tracker")
    with pytest.raises(nodes.NodeError):
        nodes.Node(id="not a uri", kind="item", parent=None, source="tracker")


def test_assert_editable_requires_every_deciding_field():
    full = {"id": ITEM, "kind": "item", "source": "tracker", "mirror_of": None, "editable": True}
    nodes.assert_editable(full)
    for key in ("editable", "kind", "source", "mirror_of"):
        partial = {k: v for k, v in full.items() if k != key}
        with pytest.raises(nodes.NodeError):
            nodes.assert_editable(partial)


@pytest.mark.parametrize("bad_id", ["my_tracker:x/1", "trackér:x/1", "a/b:x", "tracker:x/1\n"])
def test_node_id_must_match_the_schema_uri(bad_id):
    with pytest.raises(nodes.NodeError):
        snapshot.build_snapshot([node(bad_id, "item", None)])


def _err(items, docs=()):
    with pytest.raises(nodes.NodeError) as err:
        snapshot.build_snapshot(items, docs)
    return str(err.value)


def test_mirror_of_must_resolve_and_not_be_self():
    lone = "tracker:x/i"
    assert "mirror_of" in _err([node(lone, "item", None, mirror_of="tracker:x/nope")])
    assert "tracker:x/nope" not in _err([node(lone, "item", None, mirror_of="tracker:x/nope")])
    assert "mirror_of" in _err([node(lone, "item", None, mirror_of=lone)])


def test_only_an_item_carries_mirror_of():
    items = chain()
    items[3]["mirror_of"] = ITEM  # the epic
    assert "mirror_of" in _err(items)


def test_child_never_ranks_above_its_parent():
    msg = _err([node("tracker:x/i", "item", None), node("tracker:x/o", "org", "tracker:x/i")])
    assert "tracker:x/o" in msg and "rank" in msg
    items = chain()
    items[1]["parent"] = PROJ  # segment under project
    items[2]["parent"] = ORG
    assert "rank" in _err(items)


def test_sub_items_and_nested_epics_are_allowed():
    items = chain() + [
        node("tracker:example-org/API-3", "item", ITEM),
        node("tracker:example-org/API-4", "epic", EPIC),
    ]
    snapshot.build_snapshot(items)


def test_no_doc_is_a_parent():
    msg = _err([node("tracker:x/i", "item", DOC)], [node(DOC, "doc", None)])
    assert "tracker:x/i" in msg and "doc" in msg and "parent" in msg


def test_doc_parent_is_null_or_structure():
    def doc(parent):
        return dict(strategy_doc(), parent=parent)

    snapshot.build_snapshot(chain(), [doc(None)])
    snapshot.build_snapshot(chain(), [doc(EPIC)])
    assert "parent" in _err(chain(), [doc(ITEM)])


@pytest.mark.parametrize("target", [ORG, SEG, PROJ])
def test_serves_targets_an_epic_or_item(target):
    msg = _err(chain(), [strategy_doc(serves=[target])])
    assert "serves" in msg and target not in msg


def test_serves_on_a_non_doc_is_rejected():
    items = chain()
    items[-1]["serves"] = [EPIC]
    assert "serves" in _err(items)


@pytest.mark.parametrize("target", [{"x": 1}, ["a"], 5])
def test_serves_target_must_be_a_string(target, tmp_path, capsys):
    assert "serves" in _err(chain(), [strategy_doc(serves=[target])])
    src = tmp_path / "in.json"
    src.write_text(json.dumps({"items": chain(), "docs": [strategy_doc(serves=[target])]}), encoding="utf-8")
    assert snapshot.main(["--input", str(src), "--out-dir", str(tmp_path / "o")]) == 2


@pytest.mark.parametrize("stamp", ["2026-12-01T10:00:00", "2026-12-01", "yesterday"])
def test_activity_needs_a_full_timestamp_with_offset(stamp):
    items = chain()
    items[-1]["activity"] = stamp
    assert "activity" in _err(items)


@pytest.mark.parametrize("stamp", ["2026-12-01T10:00:00Z", "2026-12-01T10:00:00+02:00", "2026-12-01T10:00:00.500z"])
def test_activity_with_offset_is_kept_verbatim(stamp):
    items = chain()
    items[-1]["activity"] = stamp
    assert by_id(snapshot.build_snapshot(items))[ITEM]["activity"] == stamp


def test_z_suffix_parses_without_relying_on_fromisoformat(monkeypatch):
    """Python 3.9 `fromisoformat` rejects a trailing Z; the parser must not hand it one."""
    seen = []
    real = nodes.datetime

    class Spy(real):
        @classmethod
        def fromisoformat(cls, text):
            seen.append(text)
            return real.fromisoformat(text)

    monkeypatch.setattr(nodes, "datetime", Spy)
    nodes.Node.from_dict({"id": ITEM, "kind": "item", "parent": None, "activity": "2026-12-01T10:00:00Z"})
    assert seen and not any(s.endswith(("Z", "z")) for s in seen)


def test_write_fsyncs_before_replace(tmp_path, monkeypatch):
    calls = []
    real_fsync, real_replace = snapshot.os.fsync, snapshot.os.replace
    monkeypatch.setattr(snapshot.os, "fsync", lambda fd: (calls.append("fsync"), real_fsync(fd))[1])
    monkeypatch.setattr(snapshot.os, "replace", lambda a, b: (calls.append("replace"), real_replace(a, b))[1])
    snapshot.write_snapshot(snapshot.build_snapshot(chain()), tmp_path)
    assert calls[:2] == ["fsync", "replace"]


# --- closed items --------------------------------------------------------------------------


def test_closed_is_an_optional_boolean_kept_only_when_true():
    items = chain()
    items[-1]["closed"] = True
    items.append(node("tracker:example-org/API-3", "item", EPIC, closed=False))
    snap = snapshot.build_snapshot(items)
    index = by_id(snap)
    assert index[ITEM]["closed"] is True
    assert "closed" not in index["tracker:example-org/API-3"] and "closed" not in index[EPIC]
    assert validate(json.loads(snapshot.dumps(snap))) == []
    assert snapshot.build_snapshot([nodes.Node.from_dict(n).to_dict() for n in snap["nodes"]]) == snap


def test_closed_does_not_change_editability():
    items = chain()
    items[-1]["closed"] = True
    assert by_id(snapshot.build_snapshot(items))[ITEM]["editable"] is True


@pytest.mark.parametrize("bad", ["yes", 1, 0, None, [], "true"])
def test_closed_must_be_a_boolean(bad):
    items = chain()
    items[-1]["closed"] = bad
    with pytest.raises(nodes.NodeError, match="closed"):
        snapshot.build_snapshot(items)


def test_schema_takes_closed_as_an_optional_boolean():
    snap = json.loads(snapshot.dumps(snapshot.build_snapshot(chain())))
    assert "closed" not in SCHEMA["$defs"]["node"]["required"]
    ok = copy.deepcopy(snap)
    ok["nodes"][0]["closed"] = True
    assert validate(ok) == []
    bad = copy.deepcopy(snap)
    bad["nodes"][0]["closed"] = "yes"
    assert validate(bad)
