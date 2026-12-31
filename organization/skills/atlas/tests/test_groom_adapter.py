"""Block 10 tests: the groom snapshot projected as the `backlog` lens (positive and adversarial)."""

from __future__ import annotations

import ast
import copy
import json
import sys
from pathlib import Path
from typing import Any

import pytest

ATLAS_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ATLAS_DIR / "scripts"))
import adapter_protocol as ap  # noqa: E402
import atlas_build  # noqa: E402
import atlas_ir  # noqa: E402
import render_view  # noqa: E402
from adapters import groom_adapter  # noqa: E402
from adapters.groom_adapter import GroomAdapter  # noqa: E402
from adapters.swe_adapter import SWEAdapter  # noqa: E402

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "groom-snapshot.json"
SERVE_PY = ATLAS_DIR.parent / "status" / "scripts" / "serve.py"
SNAPSHOT_REL = ".agents/groom/snapshot.json"
EPIC = "tracker:example/epic-1"

# The status server's route table as read from serve.py when block 10 was written (INV-12).
EXPECTED_SERVE_ROUTES = [
    "/",
    "/api/atlas",
    "/api/atlas/ask",
    "/api/atlas/pins",
    "/api/atlas/promote",
    "/api/events",
    "/api/ingest",
    "/api/live",
    "/api/refresh",
    "/index.html",
]
EXPECTED_SERVE_HANDLERS = ["do_GET", "do_HEAD", "do_POST"]


def _fixture() -> dict[str, Any]:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def _write_snapshot(workspace: Path, snap: Any) -> Path:
    path = workspace / SNAPSHOT_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(snap if isinstance(snap, str) else json.dumps(snap), encoding="utf-8")
    return path


def _node(node_id: str, kind: str, parent: str | None, **extra: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "id": node_id, "kind": kind, "editable": False, "parent": parent, "source": "tracker",
        "mirror_of": None, "flags": [], "activity": None, "refs": {"verified": [], "unverified": []},
        "title": node_id, "description": None,
    }
    base.update(extra)
    return base


def _project(workspace: Path, config: dict[str, Any] | None = None) -> dict[str, Any]:
    return GroomAdapter().project(workspace, None, config or {})


def _merged(frag: dict[str, Any]) -> dict[str, Any]:
    merged = atlas_ir.merge_fragments([frag], workspace_name="demo")
    assert atlas_ir.validate_ir(merged) == []
    return merged


def _swe_workspace(workspace: Path) -> None:
    (workspace / "Cargo.toml").write_text('[package]\nname = "tool"\nversion = "0.1.0"\n', encoding="utf-8")


def _ows_workspace(workspace: Path) -> None:
    wf = workspace / ".agents" / "workflows"
    wf.mkdir(parents=True)
    doc = {
        "document": {"dsl": "1.1.0", "namespace": "acme", "name": "flow", "version": "1.0.0"},
        "do": [{"step": {"run": {"shell": {"command": "echo hi"}}, "metadata": {"org": {"by": "agent", "role": "r", "bucket": "create"}}}}],
    }
    (wf / "flow.json").write_text(json.dumps(doc), encoding="utf-8")


# ---------------------------------------------------------------- positive


def test_ir_validity_every_node_in_backlog_lens(tmp_path: Path) -> None:
    snap = _fixture()
    _write_snapshot(tmp_path, snap)
    adapter = GroomAdapter()
    disc = adapter.discover(tmp_path, {})
    assert disc.available is True
    assert disc.sources == [SNAPSHOT_REL]

    frag = _project(tmp_path)
    assert frag["lenses"] == ["backlog"]
    merged = _merged(frag)
    assert merged["lenses"] == ["backlog"]
    assert len(merged["nodes"]) == len(snap["nodes"])
    assert {n["lens"] for n in merged["nodes"]} == {"backlog"}
    assert {n["id"] for n in merged["nodes"]} == {n["id"] for n in snap["nodes"]}
    assert {n["kind"] for n in merged["nodes"]} == {"org", "segment", "project", "epic", "item", "doc"}


def test_deep_tree_parent_chain_intact_and_layer_clamped(tmp_path: Path) -> None:
    chain = ["org", "segment", "project", "epic", "item"]
    ids = [f"tracker:deep/{k}" for k in chain]
    nodes = [_node(i, k, ids[idx - 1] if idx else None) for idx, (i, k) in enumerate(zip(ids, chain))]
    _write_snapshot(tmp_path, {"schema": "groom-snapshot/v1", "nodes": nodes, "edges": []})

    merged = _merged(_project(tmp_path))
    by_id = {n["id"]: n for n in merged["nodes"]}
    assert len(by_id) == 5
    for idx, nid in enumerate(ids):
        assert by_id[nid].get("parent") == (ids[idx - 1] if idx else None)
        assert 0 <= by_id[nid]["layer"] <= 3
    assert [by_id[i]["layer"] for i in ids] == [0, 1, 2, 3, 3]
    assert [by_id[i]["attributes"]["depth"] for i in ids] == [0, 1, 2, 3, 4]


def test_zoom_into_epic_shows_exactly_its_children(tmp_path: Path) -> None:
    snap = _fixture()
    _write_snapshot(tmp_path, snap)
    merged = _merged(_project(tmp_path))

    graph = render_view.ir_to_graph(merged, parent_id=EPIC)
    expected = sorted(n["id"] for n in snap["nodes"] if n["parent"] == EPIC)
    assert expected
    assert sorted(n["id"] for n in graph["nodes"]) == expected

    top = render_view.ir_to_graph(merged)
    assert [n["id"] for n in top["nodes"]] == ["tracker:example/org-1"]


def test_coexistence_with_ows_and_swe_adds_nothing_to_their_lenses(tmp_path: Path) -> None:
    _swe_workspace(tmp_path)
    _ows_workspace(tmp_path)
    baseline = atlas_build.default_registry().project_all(tmp_path)
    assert {"ows", "swe"} <= set(baseline["lenses"])

    _write_snapshot(tmp_path, _fixture())
    merged = atlas_build.default_registry().project_all(tmp_path)
    assert atlas_ir.validate_ir(merged) == []
    assert merged["lenses"] == sorted(set(baseline["lenses"]) | {"backlog"})
    assert not [w for w in merged["warnings"] if w["code"] == "node-lens-overlap"]
    assert merged["warnings"] == baseline["warnings"]

    others = [n for n in merged["nodes"] if n["lens"] != "backlog"]
    assert others == [n for n in baseline["nodes"]]
    snap_ids = {n["id"] for n in _fixture()["nodes"]}
    assert {n["id"] for n in merged["nodes"] if n["lens"] == "backlog"} == snap_ids
    assert not snap_ids & {n["id"] for n in others}


def test_default_registry_registers_the_adapter_under_the_backlog_lens() -> None:
    assert "backlog" in atlas_build.default_registry().names()


def test_atlas_build_cli_writes_a_valid_ir_with_the_backlog_lens(tmp_path: Path) -> None:
    _write_snapshot(tmp_path, _fixture())
    out = tmp_path / "out" / "ir.json"
    assert atlas_build.main(["--workspace", str(tmp_path), "--out", str(out)]) == 0
    doc = json.loads(out.read_text(encoding="utf-8"))
    assert atlas_ir.validate_ir(doc) == []
    assert "backlog" in doc["lenses"]


def test_mapping_edges_attributes_and_provenance(tmp_path: Path) -> None:
    _write_snapshot(tmp_path, _fixture())
    frag = _project(tmp_path)
    by_id = {n["id"]: n for n in frag["nodes"]}

    # serves -> governs, doc is the source
    pairs = sorted((e["source"], e["target"], e["relation"]) for e in frag["edges"])
    assert pairs == [
        ("doc:repo/docs/design.md", "tracker:example/epic-1", "governs"),
        ("doc:repo/docs/design.md", "tracker:example/item-2", "governs"),
    ]
    assert len({e["id"] for e in frag["edges"]}) == 2 and all(len(e["id"]) <= 160 for e in frag["edges"])

    # flags become attributes; structured fields only, never data-derived keys
    flagged = by_id["tracker:example/item-2"]["attributes"]
    assert flagged["flags"] == ["no-acceptance", "no-owner"]
    assert "no-owner: no assignee set" in flagged["flag_evidence"]
    assert flagged["editable"] is True
    assert set(flagged) <= {
        "flags", "flag_evidence", "editable", "source", "depth", "mirror_of", "activity", "refs_verified", "refs_unverified",
        "closed",
    }
    mirror = by_id["tracker:example/item-4"]["attributes"]
    assert mirror["mirror_of"] == "tracker:example/item-1" and mirror["editable"] is False
    item1 = by_id["tracker:example/item-1"]["attributes"]
    assert item1["activity"] == "2026-12-01T10:00:00Z"
    assert item1["refs_verified"] == ["repo/src/sync.rs"] and item1["refs_unverified"] == ["repo/docs/old.md"]
    assert "mirror_of" not in item1 and "flags" not in item1

    # label and summary fall back when title and description are null
    bare = by_id["tracker:example/item-3"]
    assert bare["label"].strip() and bare["summary"].strip()

    # provenance is repo-relative: the snapshot, plus the doc path for a doc node
    assert by_id["tracker:example/epic-1"]["provenance"] == [{"path": SNAPSHOT_REL}]
    assert {"path": "docs/design.md"} in by_id["doc:repo/docs/design.md"]["provenance"]
    for node in frag["nodes"]:
        for ref in node["provenance"]:
            assert atlas_ir.is_safe_relpath(ref["path"])


def test_closed_items_carry_the_closed_attribute(tmp_path: Path) -> None:
    snap = _fixture()
    for node in snap["nodes"]:
        if node["id"] == "tracker:example/item-3":
            node["closed"] = True
    _write_snapshot(tmp_path, snap)
    by_id = {n["id"]: n for n in _project(tmp_path)["nodes"]}
    assert by_id["tracker:example/item-3"]["attributes"]["closed"] is True
    assert "closed" not in by_id["tracker:example/item-2"]["attributes"]
    _merged(_project(tmp_path))


def test_slice_returns_scrubbed_context_for_a_known_node_only(tmp_path: Path) -> None:
    _write_snapshot(tmp_path, _fixture())
    adapter = GroomAdapter()
    sl = adapter.slice(tmp_path, "tracker:example/item-2", {})
    assert sl is not None and sl.adapter == "backlog"
    assert "Document retry policy" in sl.summary and "no-owner" in sl.summary
    assert "tracker:example/epic-1" in sl.neighbors and "doc:repo/docs/design.md" in sl.neighbors
    assert adapter.slice(tmp_path, "tracker:example/missing", {}) is None
    assert adapter.slice(tmp_path, "swe:core", {}) is None


def test_explicit_state_dir_in_config(tmp_path: Path) -> None:
    path = tmp_path / "state" / "snapshot.json"
    path.parent.mkdir()
    path.write_text(json.dumps(_fixture()), encoding="utf-8")
    adapter = GroomAdapter()
    cfg = {"groom_state_dir": "state"}
    assert adapter.discover(tmp_path, cfg).sources == ["state/snapshot.json"]
    assert _project(tmp_path, cfg)["nodes"][0]["provenance"][0]["path"] == "state/snapshot.json"
    # an unsafe state dir is never read
    assert adapter.discover(tmp_path, {"groom_state_dir": "../state"}).available is False


# ---------------------------------------------------------------- adversarial


def test_missing_snapshot_is_unavailable_and_other_lenses_still_render(tmp_path: Path) -> None:
    _swe_workspace(tmp_path)
    disc = GroomAdapter().discover(tmp_path, {})
    assert disc.available is False and "snapshot.json" in disc.reason

    merged = atlas_build.default_registry().project_all(tmp_path)
    assert "swe" in merged["lenses"] and "backlog" not in merged["lenses"]
    assert any(n["id"] == "swe:tool" for n in merged["nodes"])
    assert not [w for w in merged["warnings"] if w["source"] == "backlog"]


def test_symlinked_snapshot_is_not_read(tmp_path: Path) -> None:
    real = tmp_path / "elsewhere.json"
    real.write_text(json.dumps(_fixture()), encoding="utf-8")
    link = tmp_path / SNAPSHOT_REL
    link.parent.mkdir(parents=True)
    link.symlink_to(real)
    disc = GroomAdapter().discover(tmp_path, {})
    assert disc.available is False and "symlink" in disc.reason


def _cycle(snap: dict[str, Any]) -> dict[str, Any]:
    for n in snap["nodes"]:
        if n["id"] == "tracker:example/org-1":
            n["parent"] = "tracker:example/item-1"
    return snap


def _two_parents(snap: dict[str, Any]) -> dict[str, Any]:
    dup = copy.deepcopy(next(n for n in snap["nodes"] if n["id"] == "tracker:example/item-1"))
    dup["parent"] = "tracker:example/proj-2"
    snap["nodes"].append(dup)
    return snap


def _list_parent(snap: dict[str, Any]) -> dict[str, Any]:
    next(n for n in snap["nodes"] if n["id"] == "tracker:example/item-1")["parent"] = ["tracker:example/epic-1", "tracker:example/proj-2"]
    return snap


def _dangling_parent(snap: dict[str, Any]) -> dict[str, Any]:
    next(n for n in snap["nodes"] if n["id"] == "tracker:example/item-1")["parent"] = "tracker:example/gone"
    return snap


def _dangling_edge(snap: dict[str, Any]) -> dict[str, Any]:
    snap["edges"][0]["to"] = "tracker:example/gone"
    return snap


def _bad_relation(snap: dict[str, Any]) -> dict[str, Any]:
    snap["edges"][0]["relation"] = "blocks"
    return snap


def _bad_schema(snap: dict[str, Any]) -> dict[str, Any]:
    snap["schema"] = "groom-snapshot/v9"
    return snap


@pytest.mark.parametrize(
    "mutate, needle",
    [
        (_cycle, "cycle"),
        (_two_parents, "duplicate"),
        (_list_parent, "parent"),
        (_dangling_parent, "gone"),
        (_dangling_edge, "gone"),
        (_bad_relation, "blocks"),
        (_bad_schema, "groom-snapshot/v1"),
    ],
)
def test_corrupt_snapshot_fails_alone_and_the_registry_records_it(tmp_path: Path, mutate: Any, needle: str) -> None:
    _swe_workspace(tmp_path)
    _write_snapshot(tmp_path, mutate(_fixture()))

    with pytest.raises(ValueError, match=needle):
        _project(tmp_path)

    merged = atlas_build.default_registry().project_all(tmp_path)
    assert atlas_ir.validate_ir(merged) == []
    assert "swe" in merged["lenses"] and "backlog" not in merged["lenses"]
    warns = [w for w in merged["warnings"] if w["source"] == "backlog"]
    assert [w["code"] for w in warns] == ["project-error"] and needle in warns[0]["message"]


def test_unparseable_snapshot_fails_alone(tmp_path: Path) -> None:
    _swe_workspace(tmp_path)
    _write_snapshot(tmp_path, "{not json")
    merged = atlas_build.default_registry().project_all(tmp_path)
    assert "swe" in merged["lenses"]
    assert [w["code"] for w in merged["warnings"] if w["source"] == "backlog"] == ["project-error"]


def test_secret_in_item_text_never_reaches_the_ir(tmp_path: Path) -> None:
    token = "ghp_" + "A" * 36
    snap = _fixture()
    item = next(n for n in snap["nodes"] if n["id"] == "tracker:example/item-1")
    item["title"] = f"Rotate {token} soon"
    item["description"] = f"The leaked value is {token} and must go."
    item["flags"] = [{"name": "leak", "evidence": f"found {token} in text"}]
    item["refs"]["unverified"] = [f"https://x/?k={token}"]
    _write_snapshot(tmp_path, snap)

    frag = _project(tmp_path)
    assert token not in json.dumps(frag)
    assert "[REDACTED:github-token]" in json.dumps(frag)
    assert atlas_ir.validate_ir(_merged(frag)) == []


def test_status_server_route_set_is_unchanged() -> None:
    tree = ast.parse(SERVE_PY.read_text(encoding="utf-8"))
    routes = sorted({
        n.value for n in ast.walk(tree)
        if isinstance(n, ast.Constant) and isinstance(n.value, str) and n.value.startswith("/")
    })
    handlers = sorted(
        f.name for c in ast.walk(tree) if isinstance(c, ast.ClassDef) for f in c.body
        if isinstance(f, ast.FunctionDef) and f.name.startswith("do_")
    )
    assert routes == EXPECTED_SERVE_ROUTES
    assert handlers == EXPECTED_SERVE_HANDLERS


def test_oversize_ir_fails_naming_the_size_and_writes_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert groom_adapter.MAX_IR_BYTES == 10 * 1024 * 1024
    path = _write_snapshot(tmp_path, _fixture())
    before = path.read_bytes()
    monkeypatch.setattr(groom_adapter, "MAX_IR_BYTES", 2_000)

    with pytest.raises(ValueError, match=r"\d+ bytes.*2000"):
        _project(tmp_path)
    assert path.read_bytes() == before
    assert sorted(p.name for p in path.parent.iterdir()) == ["snapshot.json"]

    merged = atlas_build.default_registry().project_all(tmp_path)
    warns = [w for w in merged["warnings"] if w["source"] == "backlog"]
    assert [w["code"] for w in warns] == ["project-error"] and "bytes" in warns[0]["message"]


def test_a_real_oversize_snapshot_fails_at_the_default_limit(tmp_path: Path) -> None:
    # short titles keep the snapshot just under the 10 MiB input limit while the IR grows past it
    nodes = [_node("tracker:big/root", "org", None, title="root")]
    nodes += [_node(f"tracker:big/n{i}", "item", "tracker:big/root", title=f"n{i}") for i in range(43_000)]
    path = _write_snapshot(tmp_path, json.dumps({"schema": "groom-snapshot/v1", "nodes": nodes, "edges": []}, separators=(",", ":")))
    assert path.stat().st_size < groom_adapter.MAX_IR_BYTES, "fixture must stay under the input limit"
    with pytest.raises(ValueError, match=r"projected IR is \d+ bytes"):
        _project(tmp_path)
