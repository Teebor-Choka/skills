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
    "private-key": "-----BEGIN RSA PRIVATE KEY-----",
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
    assert "6" in str(err.value) and "5" in str(err.value)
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
