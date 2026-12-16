"""Tests for the metric catalog and manifest validators.

Each error is matched by prefix: the message after the prefix may grow. YAML tests skip when PyYAML is missing;
the test that proves the missing-package path always runs.
"""
import copy
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
SCRIPTS = HERE.parent / "scripts" / "ows"
FIXTURE = HERE / "fixtures" / "catalog_manifest" / "root"
sys.path.insert(0, str(SCRIPTS.parent))

from ows import validate_catalog as vc  # noqa: E402
from ows import validate_manifest as vm  # noqa: E402

METRICS = [
    "escalations", "rework", "coverage", "wrong-failures", "rounds", "review-findings", "escaped-defects",
    "cycle-time", "decision-time", "report-gaps", "proposals", "tests-added", "diff-size",
]


def has(errs, prefix):
    return any(e.startswith(prefix) for e in errs)


def shown(errs, prefix):
    return f"expected prefix {prefix!r} in {errs!r}"


def jload(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def jdump(path, data):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh)


@pytest.fixture
def root(tmp_path):
    dst = tmp_path / "root"
    shutil.copytree(FIXTURE, dst)
    return str(dst)


@pytest.fixture
def catalog(root):
    return jload(os.path.join(root, "metrics.json"))


@pytest.fixture
def manifest(root):
    return jload(os.path.join(root, "manifest.json"))


def check_catalog(root, mutate=None, label="metrics.json"):
    cat = jload(os.path.join(root, "metrics.json"))
    if mutate:
        mutate(cat)
    return vc.validate_catalog([(label, cat)], root)


def check_manifest(root, mutate=None, mutate_catalog=None):
    man = jload(os.path.join(root, "manifest.json"))
    cat = jload(os.path.join(root, "metrics.json"))
    if mutate:
        mutate(man)
    if mutate_catalog:
        mutate_catalog(cat)
    return vm.validate_manifest(man, cat, root)


def set_retro(root, tasks, raw=None):
    """Replace the `retro` workflow file. `raw` is written verbatim (for duplicate keys)."""
    p = os.path.join(root, "workflows", "retro.json")
    if raw is not None:
        Path(p).write_text(raw, encoding="utf-8")
        return
    jdump(p, {"document": {"dsl": "1.1.0", "namespace": "demo", "name": "retro", "version": "0.1.0"}, "do": tasks})


# ---------------------------------------------------------------- catalog


def test_fixture_catalog_has_the_13_example_metrics(root):
    cat = jload(os.path.join(root, "metrics.json"))
    assert sorted(cat) == sorted(METRICS)
    assert len(cat) == 13


def test_fixture_catalog_validates(root):
    errs = vc.validate_catalog([("metrics.json", jload(os.path.join(root, "metrics.json")))], root)
    assert errs == []


@pytest.mark.parametrize("key", ["scope", "unit", "better", "formula", "collector", "reads"])
def test_missing_key_is_named(root, key):
    errs = check_catalog(root, lambda c: c["cycle-time"].pop(key))
    assert has(errs, f"catalog: cycle-time.{key}: required"), shown(errs, key)


def test_c1_better_dropped(root):
    errs = check_catalog(root, lambda c: c["cycle-time"].pop("better"))
    assert has(errs, "catalog: cycle-time.better: required")


@pytest.mark.parametrize("value", ["down", "", None, 1, ["lower"], {"a": 1}, True])
def test_c2_better_outside_the_closed_set(root, value):
    errs = check_catalog(root, lambda c: c["cycle-time"].__setitem__("better", value))
    assert has(errs, f"catalog: cycle-time.better: {value!r} is not one of context, higher, lower")


@pytest.mark.parametrize("value", ["lower", "higher", "context"])
def test_better_accepts_the_closed_set(root, value):
    assert check_catalog(root, lambda c: c["cycle-time"].__setitem__("better", value)) == []


def test_c7_scope_team(root):
    errs = check_catalog(root, lambda c: c["cycle-time"].__setitem__("scope", "team"))
    assert has(errs, "catalog: cycle-time.scope: 'team' is not one of node, process, stage")


@pytest.mark.parametrize("value", ["node", "stage", "process"])
def test_scope_accepts_the_closed_set(root, value):
    assert check_catalog(root, lambda c: c["cycle-time"].__setitem__("scope", value)) == []


def test_c3_missing_collector_file(root):
    errs = check_catalog(root, lambda c: c["cycle-time"].__setitem__("collector", "collectors/nope.py"))
    assert has(errs, "catalog: cycle-time.collector: file not found under root: collectors/nope.py")


def test_collector_that_is_a_directory_is_not_a_file(root):
    os.makedirs(os.path.join(root, "collectors", "dir.py"))
    errs = check_catalog(root, lambda c: c["cycle-time"].__setitem__("collector", "collectors/dir.py"))
    assert has(errs, "catalog: cycle-time.collector: file not found under root: collectors/dir.py")


def test_collector_symlink_leaving_the_root_is_refused(root, tmp_path):
    outside = tmp_path / "outside.py"
    outside.write_text("# outside\n")
    os.symlink(outside, os.path.join(root, "collectors", "link.py"))
    errs = check_catalog(root, lambda c: c["cycle-time"].__setitem__("collector", "collectors/link.py"))
    assert has(errs, "catalog: cycle-time.collector: file not found under root: collectors/link.py")


def test_collector_symlink_inside_the_root_is_allowed(root):
    os.symlink(os.path.join(root, "collectors", "cycle_time.py"), os.path.join(root, "collectors", "alias.py"))
    assert check_catalog(root, lambda c: c["cycle-time"].__setitem__("collector", "collectors/alias.py")) == []


@pytest.mark.parametrize("path", [
    "/etc/x.py", "collectors/../metrics.py", "collectors/./a.py", "collectors//a.py", "collectors\\a.py",
    "collectors/a.txt", "other/a.py", "collectors/.py", "collectors/", "collectors/a.py/", 5, None, ["x"],
    "collectors/a\x00.py", "collectors/a\x1f.py", "collectors/a\x7f.py",
])
def test_collector_path_form(root, path):
    errs = check_catalog(root, lambda c: c["cycle-time"].__setitem__("collector", path))
    assert has(errs, "catalog: cycle-time.collector: must be a relative path under collectors/ ending .py"), errs


def test_c8_nul_in_collector_does_not_raise(root):
    errs = check_catalog(root, lambda c: c["cycle-time"].__setitem__("collector", "collectors/a\x00.py"))
    assert has(errs, "catalog: cycle-time.collector: must be a relative path under collectors/ ending .py")


def test_collector_in_a_subdirectory_is_valid(root):
    os.makedirs(os.path.join(root, "collectors", "sub"))
    shutil.copy(os.path.join(root, "collectors", "cycle_time.py"), os.path.join(root, "collectors", "sub", "x.py"))
    assert check_catalog(root, lambda c: c["cycle-time"].__setitem__("collector", "collectors/sub/x.py")) == []


def test_c5_name_must_be_kebab_case(root):
    errs = check_catalog(root, lambda c: c.__setitem__("Cycle_Time", copy.deepcopy(c["cycle-time"])))
    assert has(errs, "catalog: Cycle_Time: name must be kebab-case")


@pytest.mark.parametrize("name", ["Lead", "lead_time", "-lead", "lead-", "lead--time", "lead time", "", "lead.time"])
def test_names_that_are_not_kebab_case(root, name):
    errs = check_catalog(root, lambda c: c.__setitem__(name, copy.deepcopy(c["cycle-time"])))
    assert has(errs, f"catalog: {name}: name must be kebab-case")


def test_c6_unknown_key(root):
    errs = check_catalog(root, lambda c: c["cycle-time"].__setitem__("owner", "x"))
    assert has(errs, "catalog: cycle-time: unknown key 'owner'")


@pytest.mark.parametrize("key", ["unit", "formula"])
@pytest.mark.parametrize("value", ["", "   ", None, 3, ["x"]])
def test_unit_and_formula_are_non_empty_strings(root, key, value):
    errs = check_catalog(root, lambda c: c["cycle-time"].__setitem__(key, value))
    assert has(errs, f"catalog: cycle-time.{key}: must be a non-empty string")


@pytest.mark.parametrize("value", [[], "run-ledger", None, [1], [""], ["Bad Name"], ["-x"], [["a"]], {"a": 1}])
def test_reads_must_be_a_non_empty_list_of_source_names(root, value):
    errs = check_catalog(root, lambda c: c["cycle-time"].__setitem__("reads", value))
    assert has(errs, "catalog: cycle-time.reads: must be a non-empty list of source names")


def test_reads_rejects_duplicates(root):
    errs = check_catalog(root, lambda c: c["cycle-time"].__setitem__("reads", ["a", "b", "a"]))
    assert has(errs, "catalog: cycle-time.reads: duplicate source")


@pytest.mark.parametrize("source", ["run-ledger", "item.json", "test_ids", "a1", "x.y-z"])
def test_reads_accepts_source_names(root, source):
    assert check_catalog(root, lambda c: c["cycle-time"].__setitem__("reads", [source])) == []


@pytest.mark.parametrize("entry", [None, 1, "x", [], True])
def test_entry_must_be_a_map(root, entry):
    errs = check_catalog(root, lambda c: c.__setitem__("cycle-time", entry))
    assert has(errs, "catalog: cycle-time: entry must be a map")


def test_all_errors_are_returned_not_only_the_first(root):
    def bad(c):
        c["cycle-time"]["better"] = "down"
        c["cycle-time"]["scope"] = "team"
        c["diff-size"].pop("unit")

    errs = check_catalog(root, bad)
    assert has(errs, "catalog: cycle-time.better:") and has(errs, "catalog: cycle-time.scope:")
    assert has(errs, "catalog: diff-size.unit: required")


def test_c4_name_defined_in_two_files(root):
    a = {"cycle-time": jload(os.path.join(root, "metrics.json"))["cycle-time"]}
    b = {"cycle-time": a["cycle-time"]}
    errs = vc.validate_catalog([("metrics.json", a), ("metrics.research.json", b)], root)
    assert has(errs, "catalog: cycle-time: defined in metrics.json and metrics.research.json")


def test_names_unique_across_files_merge_cleanly(root):
    cat = jload(os.path.join(root, "metrics.json"))
    a = {"cycle-time": cat["cycle-time"]}
    b = {"diff-size": cat["diff-size"]}
    errs = vc.validate_catalog([("a.json", a), ("b.json", b)], root)
    assert errs == []
    merged, merr = vc.merge_catalogs([("a.json", a), ("b.json", b)])
    assert sorted(merged) == ["cycle-time", "diff-size"] and merr == []


def test_merge_catalogs_reports_labels_in_argument_order(root):
    merged, errs = vc.merge_catalogs([("z.json", {"x": {}}), ("a.json", {"x": {}})])
    assert errs == ["catalog: x: defined in z.json and a.json"]
    assert merged == {"x": {}}


@pytest.mark.parametrize("value", [[], "x", 3, None])
def test_file_that_is_not_a_map(root, value):
    errs = vc.validate_catalog([("bad.json", value)], root)
    assert errs == ["catalog bad.json: must be a map of metric names"]
    _, merr = vc.merge_catalogs([("bad.json", value)])
    assert merr == ["catalog bad.json: must be a map of metric names"]


def test_non_string_key_is_reported_and_stops_other_checks(root):
    errs = vc.validate_catalog([("m.json", {True: {"scope": "x"}})], root)
    assert errs, "expected a shape error"
    assert "is not a string" in errs[0] and "quote it" in errs[0]
    assert not has(errs, "catalog: True")


def test_non_json_value_is_reported(root):
    errs = vc.validate_catalog([("m.json", {"a": {"unit": {1, 2}}})], root)
    assert any("value of type set is not JSON" in e for e in errs)


def test_non_finite_number_is_reported(root):
    errs = vc.validate_catalog([("m.json", {"a": {"unit": float("inf")}})], root)
    assert any("non-finite number" in e for e in errs)


def test_nesting_deeper_than_128_levels_is_reported_once_without_recursion(root):
    deep = []
    cur = deep
    for _ in range(300):
        nxt = []
        cur.append(nxt)
        cur = nxt
    errs = vc.validate_catalog([("m.json", {"a": {"unit": deep}})], root)
    assert sum("nested deeper than 128 levels" in e for e in errs) == 1


@pytest.mark.parametrize("entry", [
    {"scope": [], "better": {}, "reads": [[]], "collector": 5, "unit": None, "formula": []},
    {"scope": {"a": 1}, "better": [1], "reads": [{}], "collector": {}, "unit": {}, "formula": {}},
    {"reads": "x" * 10, "collector": "collectors/\x00"},
])
def test_catalog_never_raises_on_odd_values(root, entry):
    assert isinstance(vc.validate_catalog([("m.json", {"a": entry})], root), list)


# ---------------------------------------------------------------- manifest: fixture and top level


def test_fixture_manifest_validates(root):
    assert check_manifest(root) == []


@pytest.mark.parametrize("value", [[], "x", 3, None])
def test_manifest_that_is_not_a_map_stops_at_once(root, value, catalog):
    assert vm.validate_manifest(value, catalog, root) == ["manifest: must be a map"]


@pytest.mark.parametrize("key", ["owner", "namespace", "roles", "workflows", "vetoes"])
def test_missing_required_top_level_key(root, key):
    errs = check_manifest(root, lambda m: m.pop(key))
    assert has(errs, f"manifest: {key}: required")


def test_targets_may_be_absent(root):
    assert check_manifest(root, lambda m: m.pop("targets")) == []


def test_m9_stack_key_is_unknown(root):
    errs = check_manifest(root, lambda m: m.__setitem__("stack", {}))
    assert has(errs, "manifest: unknown key 'stack'")


@pytest.mark.parametrize("value", ["", "   ", None, 3, ["x"]])
def test_owner_must_be_a_non_empty_string(root, value):
    errs = check_manifest(root, lambda m: m.__setitem__("owner", value))
    assert has(errs, "manifest: owner: must be a non-empty string")


@pytest.mark.parametrize("value", ["", "-a", "a-", "a b", "a_b", 3, None, "a" * 64])
def test_namespace_pattern(root, value):
    errs = check_manifest(root, lambda m: m.__setitem__("namespace", value))
    assert has(errs, "manifest: namespace: must match the OWS namespace pattern")


@pytest.mark.parametrize("key", ["roles", "workflows"])
@pytest.mark.parametrize("value", [{}, [], "x", None])
def test_roles_and_workflows_must_be_non_empty_maps(root, key, value):
    errs = check_manifest(root, lambda m: m.__setitem__(key, value))
    assert has(errs, f"manifest: {key}: must be a non-empty map")


# ---------------------------------------------------------------- manifest: vetoes


def test_m4_empty_vetoes(root):
    errs = check_manifest(root, lambda m: m.__setitem__("vetoes", []))
    assert has(errs, "manifest: vetoes: must be a non-empty list of strings")


@pytest.mark.parametrize("value", [[""], ["  "], [1], ["ok", ""], "x", None, {"a": "b"}])
def test_vetoes_must_hold_non_empty_strings(root, value):
    errs = check_manifest(root, lambda m: m.__setitem__("vetoes", value))
    assert has(errs, "manifest: vetoes: must be a non-empty list of strings")


# ---------------------------------------------------------------- manifest: role ladder


def test_m1_escalation_cycle(root):
    errs = check_manifest(root, lambda m: m["roles"]["lead"].__setitem__("escalates-to", "worker"))
    assert has(errs, "manifest: roles.lead: escalation chain never reaches owner")
    assert has(errs, "manifest: roles.worker: escalation chain never reaches owner")


def test_self_escalation_never_reaches_owner(root):
    errs = check_manifest(root, lambda m: m["roles"]["pm"].__setitem__("escalates-to", "pm"))
    assert has(errs, "manifest: roles.pm: escalation chain never reaches owner")


def test_m2_spawn_upward_is_refused(root):
    errs = check_manifest(root, lambda m: m["roles"]["worker"].__setitem__("may-spawn", ["lead"]))
    assert has(errs, "manifest: roles.worker.may-spawn: 'lead' is not below worker on the ladder")


def test_spawn_of_a_sibling_is_refused(root):
    errs = check_manifest(root, lambda m: m["roles"]["pm"].__setitem__("may-spawn", ["tester"]))
    assert has(errs, "manifest: roles.pm.may-spawn: 'tester' is not below pm on the ladder")


def test_spawn_of_a_role_that_escalates_through_you_is_allowed(root):
    def grow(m):
        m["roles"]["junior"] = {"escalates-to": "worker"}
        m["roles"]["worker"]["may-spawn"] = ["junior"]
        m["roles"]["lead"]["may-spawn"].append("junior")

    assert check_manifest(root, grow) == []


def test_spawning_yourself_is_allowed(root):
    assert check_manifest(root, lambda m: m["roles"]["worker"].__setitem__("may-spawn", ["worker"])) == []


def test_m5_declaring_owner_is_refused(root):
    errs = check_manifest(root, lambda m: m["roles"].__setitem__("owner", {"escalates-to": "lead"}))
    assert has(errs, "manifest: roles.owner: 'owner' is reserved for the top rung; do not declare it")


def test_m10_owner_cannot_be_spawned(root):
    errs = check_manifest(root, lambda m: m["roles"]["pm"].__setitem__("may-spawn", ["owner"]))
    assert has(errs, "manifest: roles.pm.may-spawn: 'owner' cannot be spawned")


def test_role_name_must_be_kebab_case(root):
    errs = check_manifest(root, lambda m: m["roles"].__setitem__("Bad_Role", {"escalates-to": "lead"}))
    assert has(errs, "manifest: roles.Bad_Role: name must be kebab-case")


def test_escalates_to_is_required(root):
    errs = check_manifest(root, lambda m: m["roles"]["pm"].pop("escalates-to"))
    assert has(errs, "manifest: roles.pm.escalates-to: required")


def test_escalates_to_unknown_role(root):
    errs = check_manifest(root, lambda m: m["roles"]["pm"].__setitem__("escalates-to", "boss"))
    assert has(errs, "manifest: roles.pm.escalates-to: unknown role 'boss'")


def test_may_spawn_must_be_a_list(root):
    errs = check_manifest(root, lambda m: m["roles"]["lead"].__setitem__("may-spawn", "worker"))
    assert has(errs, "manifest: roles.lead.may-spawn: must be a list of roles")


def test_may_spawn_unknown_role(root):
    errs = check_manifest(root, lambda m: m["roles"]["lead"]["may-spawn"].append("ghost"))
    assert has(errs, "manifest: roles.lead.may-spawn: unknown role 'ghost'")


def test_role_entry_unknown_key_and_non_map(root):
    errs = check_manifest(root, lambda m: m["roles"]["pm"].__setitem__("rank", 1))
    assert has(errs, "manifest: roles.pm: unknown key 'rank'")
    errs = check_manifest(root, lambda m: m["roles"].__setitem__("pm", "lead"))
    assert has(errs, "manifest: roles.pm: must be a map")


def test_chain_and_spawn_checks_wait_for_the_shape_checks(root):
    def bad(m):
        m["roles"]["lead"]["escalates-to"] = "worker"  # cycle
        m["roles"]["pm"]["may-spawn"] = ["ghost"]  # shape error

    errs = check_manifest(root, bad)
    assert has(errs, "manifest: roles.pm.may-spawn: unknown role 'ghost'")
    assert not has(errs, "manifest: roles.lead: escalation chain never reaches owner")


def test_spawn_check_waits_for_the_chain_check(root):
    def bad(m):
        m["roles"]["lead"]["escalates-to"] = "worker"
        m["roles"]["worker"]["may-spawn"] = ["lead"]

    errs = check_manifest(root, bad)
    assert has(errs, "manifest: roles.lead: escalation chain never reaches owner")
    assert not any("is not below" in e for e in errs)


def test_a_role_may_spawn_all_its_subordinates_through_two_rungs(root):
    # lead -> pm -> worker2: lead may spawn worker2, two rungs down.
    def grow(m):
        m["roles"]["worker2"] = {"escalates-to": "pm"}
        m["roles"]["lead"]["may-spawn"].append("worker2")

    assert check_manifest(root, grow) == []


@pytest.mark.parametrize("bad", [["x"], {"a": 1}, 3])
def test_unhashable_role_names_do_not_raise(root, bad):
    def go(m):
        m["roles"]["pm"]["escalates-to"] = bad
        m["roles"]["lead"]["may-spawn"] = [bad]

    errs = check_manifest(root, go)
    assert has(errs, "manifest: roles.pm.escalates-to: unknown role")
    assert has(errs, "manifest: roles.lead.may-spawn: unknown role")


# ---------------------------------------------------------------- manifest: targets


def test_m3_target_on_an_unknown_metric(root):
    errs = check_manifest(root, lambda m: m["targets"].__setitem__("speed", {"at-most": 1}))
    assert has(errs, "manifest: targets.speed: unknown metric 'speed'")


def test_target_on_every_catalog_metric_is_accepted(root):
    def all_targets(m):
        m["targets"] = {n: {"at-most": 3} for n in METRICS}

    assert check_manifest(root, all_targets) == []


def test_target_unknown_metric_is_judged_against_the_catalog_given(root):
    errs = check_manifest(root, mutate_catalog=lambda c: c.pop("rework"))
    assert has(errs, "manifest: targets.rework: unknown metric 'rework'")


@pytest.mark.parametrize("catalog_arg", [None, [], "x", 3])
def test_catalog_that_is_not_a_map_reads_as_empty(root, manifest, catalog_arg):
    errs = vm.validate_manifest(manifest, catalog_arg, root)
    assert has(errs, "manifest: targets.rework: unknown metric 'rework'")


def test_m6_both_bounds(root):
    errs = check_manifest(root, lambda m: m["targets"]["rework"].__setitem__("at-least", 0))
    assert has(errs, "manifest: targets.rework: exactly one of at-least, at-most")


def test_target_with_no_bound(root):
    errs = check_manifest(root, lambda m: m["targets"].__setitem__("rework", {"per": "item"}))
    assert has(errs, "manifest: targets.rework: exactly one of at-least, at-most")


@pytest.mark.parametrize("value", ["1", True, False, None, [1]])
def test_target_bound_must_be_a_finite_number(root, value):
    errs = check_manifest(root, lambda m: m["targets"].__setitem__("rework", {"at-most": value}))
    assert has(errs, "manifest: targets.rework.at-most: must be a finite number")


@pytest.mark.parametrize("value", [float("inf"), float("nan"), float("-inf")])
def test_non_finite_target_bound_is_a_shape_error(root, value):
    errs = check_manifest(root, lambda m: m["targets"].__setitem__("rework", {"at-most": value}))
    assert has(errs, "manifest: targets.rework.at-most: non-finite number")


@pytest.mark.parametrize("value", [0, 1, 1.5, -2, 0.0])
def test_target_bound_accepts_numbers(root, value):
    assert check_manifest(root, lambda m: m["targets"].__setitem__("rework", {"at-least": value})) == []


@pytest.mark.parametrize("value", ["day", "", None, 1, ["item"]])
def test_target_per_outside_the_closed_set(root, value):
    errs = check_manifest(root, lambda m: m["targets"]["rework"].__setitem__("per", value))
    assert has(errs, f"manifest: targets.rework.per: {value!r} is not one of item, run, unit")


@pytest.mark.parametrize("per", ["item", "run", "unit"])
def test_target_per_accepts_the_closed_set(root, per):
    assert check_manifest(root, lambda m: m["targets"]["rework"].__setitem__("per", per)) == []


def test_target_unknown_key_and_non_map(root):
    errs = check_manifest(root, lambda m: m["targets"]["rework"].__setitem__("by", 1))
    assert has(errs, "manifest: targets.rework: unknown key 'by'")
    errs = check_manifest(root, lambda m: m["targets"].__setitem__("rework", 1))
    assert has(errs, "manifest: targets.rework: must be a map")


@pytest.mark.parametrize("value", [[], "x", 1, None])
def test_targets_must_be_a_map(root, value):
    errs = check_manifest(root, lambda m: m.__setitem__("targets", value))
    assert has(errs, "manifest: targets: must be a map")


# ---------------------------------------------------------------- manifest: workflow entries


def test_m7_workflow_file_missing(root):
    errs = check_manifest(root, lambda m: m["workflows"]["retro"].__setitem__("path", "workflows/gone.yaml"))
    assert has(errs, "manifest: workflows.retro.path: file not found under root: workflows/gone.yaml")


def test_missing_file_adds_no_load_or_cycle_noise(root):
    errs = check_manifest(root, lambda m: m["workflows"]["retro"].__setitem__("path", "workflows/gone.json"))
    assert [e for e in errs if "retro" in e] == [
        "manifest: workflows.retro.path: file not found under root: workflows/gone.json"
    ]


def test_m8_floors_required_even_when_empty(root):
    errs = check_manifest(root, lambda m: m["workflows"]["unit-loop"].pop("floors"))
    assert has(errs, "manifest: workflows.unit-loop.floors: required")


def test_path_required(root):
    errs = check_manifest(root, lambda m: m["workflows"]["unit-loop"].pop("path"))
    assert has(errs, "manifest: workflows.unit-loop.path: required")


@pytest.mark.parametrize("path", [
    "/abs/x.yaml", "workflows/../x.yaml", "other/x.yaml", "workflows/x.txt", "workflows/.yaml", "workflows\\x.yaml",
    "workflows/x\x00.yaml", 5, None,
])
def test_path_form(root, path):
    errs = check_manifest(root, lambda m: m["workflows"]["retro"].__setitem__("path", path))
    assert has(errs, "manifest: workflows.retro.path: must be a relative path under workflows/ ending .yaml, .yml or .json")


@pytest.mark.parametrize("value", ["x", [1], [""], ["Bad_Name"], None, {"a": 1}])
def test_floors_must_be_a_list_of_task_names(root, value):
    errs = check_manifest(root, lambda m: m["workflows"]["retro"].__setitem__("floors", value))
    assert has(errs, "manifest: workflows.retro.floors: must be a list of task names")


def test_floors_duplicate(root):
    errs = check_manifest(root, lambda m: m["workflows"]["ship"].__setitem__("floors", ["a", "a"]))
    assert has(errs, "manifest: workflows.ship.floors: duplicate task name")


def test_m16_workflow_name_must_be_kebab_case(root):
    def add(m):
        m["workflows"]["Retro_X"] = {"path": "workflows/retro.json", "floors": []}

    errs = check_manifest(root, add)
    assert has(errs, "manifest: workflows.Retro_X: name must be kebab-case")


def test_workflow_entry_unknown_key_and_non_map(root):
    errs = check_manifest(root, lambda m: m["workflows"]["retro"].__setitem__("stack", {}))
    assert has(errs, "manifest: workflows.retro: unknown key 'stack'")
    errs = check_manifest(root, lambda m: m["workflows"].__setitem__("retro", "x"))
    assert has(errs, "manifest: workflows.retro: must be a map")


# ---------------------------------------------------------------- manifest: workflow policy


def with_policy(value, name="retro"):
    return lambda m: m["workflows"][name].__setitem__("policy", value)


@pytest.mark.parametrize("policy", [
    {},
    {"mode": "team", "gate": "tests", "interaction": "batch"},
    {"practices": {"scope": "ATDD", "task": "TDD"}, "work": {"tracker": "github"}},
    {"vcs": {"remote": "origin", "default-branch": "main"}, "strict": True, "relaxed": False},
    {"toolchain": ["code-index", "pytest"], "none": []},
    {"report": {"sink": "an issue; search first # then comment: once"}, "empty": ""},
    {"a": {"b": {"c": {"d": "four maps deep"}}}},
    {"k%d" % i: "v" for i in range(64)},
    {"long": "x" * 1000, "items": ["i"] * 64, "odd": "it's [not] a list"},
])
def test_policy_accepts_what_the_policy_loader_reads_back(root, policy):
    assert check_manifest(root, with_policy(policy)) == []


@pytest.mark.parametrize("value", [["mode"], "team", 1, None, True])
def test_policy_must_be_a_map(root, value):
    errs = check_manifest(root, with_policy(value))
    assert has(errs, "manifest: workflows.retro.policy: must be a map"), shown(errs, "must be a map")


@pytest.mark.parametrize("policy,prefix", [
    ({"Mode": "team"}, "manifest: workflows.retro.policy: key 'Mode' must be kebab-case"),
    ({"_provenance": "x"}, "manifest: workflows.retro.policy: key '_provenance' must be kebab-case"),
    ({"work": {"Tracker": "x"}}, "manifest: workflows.retro.policy.work: key 'Tracker' must be kebab-case"),
    ({"a b": "x"}, "manifest: workflows.retro.policy: key 'a b' must be kebab-case"),
    ({"*.md": {"gate": "rubric"}}, "manifest: workflows.retro.policy: key '*.md' must be kebab-case"),
])
def test_policy_keys_are_kebab_case_at_every_depth(root, policy, prefix):
    errs = check_manifest(root, with_policy(policy))
    assert has(errs, prefix), shown(errs, prefix)


@pytest.mark.parametrize("key", ["locked", "files", "paths"])
def test_policy_reserves_locked_files_and_paths(root, key):
    errs = check_manifest(root, with_policy({key: ["mode"]}))
    assert has(errs, f"manifest: workflows.retro.policy.{key}: is reserved"), errs
    # only at the top level: a section may hold a key of that name
    assert check_manifest(root, with_policy({"implement": {key: "x"}})) == []


@pytest.mark.parametrize("value", [3, 2.5, None, {"x": 1}, [1], ["a", True], [["a"]], [{"a": "b"}]])
def test_policy_values_are_strings_booleans_lists_of_strings_or_maps(root, value):
    errs = check_manifest(root, with_policy({"gate": value}))
    prefix = "manifest: workflows.retro.policy.gate"
    assert has(errs, prefix) and any("must be a string, a boolean, a list of strings or a map" in e for e in errs), errs


def test_policy_maps_nest_at_most_four_deep(root):
    errs = check_manifest(root, with_policy({"a": {"b": {"c": {"d": {"e": "x"}}}}}))
    assert has(errs, "manifest: workflows.retro.policy.a.b.c.d: nests deeper than 4 maps"), errs


def test_policy_size_is_capped(root):
    errs = check_manifest(root, with_policy({"k%d" % i: "v" for i in range(65)}))
    assert has(errs, "manifest: workflows.retro.policy: more than 64 keys"), errs
    errs = check_manifest(root, with_policy({"items": ["i"] * 65}))
    assert has(errs, "manifest: workflows.retro.policy.items: more than 64 items"), errs
    errs = check_manifest(root, with_policy({"long": "x" * 1001}))
    assert has(errs, "manifest: workflows.retro.policy.long: "), errs


@pytest.mark.parametrize("value", [
    'say "hi"', "line\nbreak", "tab\there", "nul\x00", "del\x7f", "nel\x85", "ls ", "ps ", "cr\r",
    "true", "False", "TRUE",
])
def test_policy_strings_the_loader_would_change_are_refused(root, value):
    errs = check_manifest(root, with_policy({"mode": value}))
    assert has(errs, "manifest: workflows.retro.policy.mode: "), errs


@pytest.mark.parametrize("item", ["a,b", 'q"', "true", "x\ny"])
def test_policy_list_items_have_no_comma_and_follow_the_string_rules(root, item):
    errs = check_manifest(root, with_policy({"toolchain": ["ok", item]}))
    assert has(errs, "manifest: workflows.retro.policy.toolchain[1]: "), errs


def test_policy_errors_name_every_bad_entry(root):
    errs = check_manifest(root, with_policy({"Bad": "x", "gate": 3, "mode": "ok"}))
    assert has(errs, "manifest: workflows.retro.policy: key 'Bad'") and has(errs, "manifest: workflows.retro.policy.gate")


def test_policy_with_a_non_string_key_does_not_raise(root):
    errs = check_manifest(root, with_policy({1: "x"}))
    assert errs  # the JSON shape check or the key rule refuses it; it never raises


def test_workflow_path_may_point_inside_a_subdirectory(root):
    os.makedirs(os.path.join(root, "workflows", "sub"))
    shutil.copy(os.path.join(root, "workflows", "retro.json"), os.path.join(root, "workflows", "sub", "retro.json"))
    assert check_manifest(root, lambda m: m["workflows"]["retro"].__setitem__("path", "workflows/sub/retro.json")) == []


def test_workflow_symlink_leaving_the_root_is_refused(root, tmp_path):
    outside = tmp_path / "outside.json"
    shutil.copy(os.path.join(root, "workflows", "retro.json"), outside)
    os.symlink(outside, os.path.join(root, "workflows", "link.json"))
    errs = check_manifest(root, lambda m: m["workflows"]["retro"].__setitem__("path", "workflows/link.json"))
    assert has(errs, "manifest: workflows.retro.path: file not found under root: workflows/link.json")


# ---------------------------------------------------------------- manifest: loaded workflows


def test_m11_document_name_must_equal_the_key(root):
    errs = check_manifest(
        root, lambda m: m["workflows"]["unit-loop"].__setitem__("path", "workflows/ship.json"))
    assert has(errs, "manifest: workflows.unit-loop.path: document.name is 'ship', expected 'unit-loop'")


@pytest.mark.parametrize("doc", [{"do": []}, {"document": [], "do": []}, {"document": {"name": None}, "do": []}])
def test_document_name_missing_prints_none(root, doc):
    jdump(os.path.join(root, "workflows", "retro.json"), doc)
    errs = check_manifest(root)
    assert has(errs, "manifest: workflows.retro.path: document.name is None, expected 'retro'")


def test_m15_duplicate_key_in_a_workflow_is_a_located_load_error(root):
    set_retro(root, None, raw='{"document": {"name": "retro"}, "do": [], "a": 1, "a": 2}')
    errs = check_manifest(root)
    assert has(errs, "manifest: workflows.retro.path: duplicate key 'a'")
    assert not any(root in e for e in errs), "the file label must be stripped"


def test_workflow_parse_error(root):
    set_retro(root, None, raw="{not json")
    errs = check_manifest(root)
    assert has(errs, "manifest: workflows.retro.path: parse error: ")


def test_workflow_non_finite_number(root):
    set_retro(root, None, raw='{"document": {"name": "retro"}, "do": [], "x": NaN}')
    assert has(check_manifest(root), "manifest: workflows.retro.path: non-finite number NaN")


@pytest.mark.parametrize("raw", ["[]", '"x"', "3", "null"])
def test_workflow_that_is_not_a_map(root, raw):
    set_retro(root, None, raw=raw)
    assert has(check_manifest(root), "manifest: workflows.retro.path: workflow must be a map")


def test_m17_task_item_must_be_a_map_with_one_name(root):
    set_retro(root, ["x", {"ok": {"set": {"a": 1}}}])
    assert has(check_manifest(root), "manifest: workflows.retro.path: [0]: task item must be a map with one name")


def test_task_item_with_two_names(root):
    set_retro(root, [{"a": {"set": {}}, "b": {"set": {}}}])
    assert has(check_manifest(root), "manifest: workflows.retro.path: [0]: task item must be a map with one name")


def test_nested_task_item_error_names_the_parent_path(root):
    set_retro(root, [{"outer": {"do": [1]}}])
    assert has(check_manifest(root), "manifest: workflows.retro.path: outer/[0]: task item must be a map with one name")


def test_task_that_is_not_a_map(root):
    set_retro(root, [{"x": 5}])
    assert has(check_manifest(root), "manifest: workflows.retro.path: x: task must be a map")


@pytest.mark.parametrize("task", [
    {"do": "x"}, {"do": {"a": 1}}, {"fork": {"branches": "x"}}, {"try": "x"}, {"try": [], "catch": {"do": "x"}},
])
def test_task_list_that_is_not_a_list(root, task):
    set_retro(root, [{"x": task}])
    assert has(check_manifest(root), "manifest: workflows.retro.path: x: task list must be a list"), task


def test_top_level_do_that_is_not_a_list(root):
    jdump(os.path.join(root, "workflows", "retro.json"),
          {"document": {"name": "retro"}, "do": {"a": 1}})
    assert has(check_manifest(root), "manifest: workflows.retro.path: do: task list must be a list")


def test_walk_goes_on_after_a_bad_item(root):
    set_retro(root, ["x", {"b": {"run": {"workflow": {"namespace": "demo", "name": "ship"}}}}])
    errs = check_manifest(root)
    assert has(errs, "manifest: workflows.retro.path: [0]")
    assert has(errs, "manifest: workflows: start cycle 'retro' -> 'ship' -> 'retro'")


def _nest(depth, leaf):
    task = leaf
    for i in range(depth, 0, -1):
        task = {"do": [{f"n{i}": task}]}
    return task


def test_list_16_is_valid_and_list_17_is_refused(root):
    # The top-level do is list 1. Each _nest level adds one list, so the leaf of _nest(15) is in list 16.
    ok = [{"n1": _nest(15, {"set": {"a": 1}})}]
    set_retro(root, ok)
    assert not any("nesting" in e for e in check_manifest(root))
    too_deep = [{"n1": _nest(16, {"set": {"a": 1}})}]
    set_retro(root, too_deep)
    assert any("nesting deeper than 16 task lists" in e for e in check_manifest(root))


def test_walk_reads_catch_do_try_and_fork_branches(root):
    call = {"run": {"workflow": {"namespace": "demo", "name": "ship"}}}
    for task in (
        {"try": [{"c": call}]},
        {"try": [], "catch": {"do": [{"c": call}]}},
        {"fork": {"branches": [{"c": call}]}},
        {"for": {"each": "i", "in": [1]}, "do": [{"c": call}]},
    ):
        set_retro(root, [{"outer": task}])
        assert has(check_manifest(root), "manifest: workflows: start cycle 'retro' -> 'ship' -> 'retro'"), task


# ---------------------------------------------------------------- manifest: start cycles


CALL_SW = {"run": {"workflow": {"namespace": "demo", "name": "ship", "version": "latest"}}}


def test_m12_call_cycle(root):
    set_retro(root, [{"back": CALL_SW}])
    errs = check_manifest(root)
    assert "manifest: workflows: start cycle 'retro' -> 'ship' -> 'retro'" in errs


def test_m13_emit_that_starts_another_workflow_closes_a_cycle(root):
    set_retro(root, [{"again": {"emit": {"event": {"with": {"type": "demo.change-requested"}}}}}])
    errs = check_manifest(root)
    assert "manifest: workflows: start cycle 'retro' -> 'ship' -> 'retro'" in errs


def test_m14_emit_of_a_type_a_decision_gate_listens_on(root):
    set_retro(root, [{"e": {"emit": {"event": {"with": {"type": "org.owner-decided"}}}}}])
    errs = check_manifest(root)
    assert "manifest: workflows.retro: emit 'e' type 'org.owner-decided' is listened on by gate 'ship:release-gate'" in errs


def test_m18_self_call(root):
    set_retro(root, [{"again": {"run": {"workflow": {"namespace": "demo", "name": "retro"}}}}])
    errs = check_manifest(root)
    assert "manifest: workflows: start cycle 'retro' -> 'retro'" in errs


def test_acyclic_calls_and_emits_are_valid(root):
    # ship already calls retro and unit-loop; add a non-cyclic emit of an unrelated type.
    set_retro(root, [{"e": {"emit": {"event": {"with": {"type": "demo.something-else"}}}}}])
    assert check_manifest(root) == []


def test_non_literal_emit_type_adds_no_edge_and_no_entry(root):
    set_retro(root, [{"e": {"emit": {"event": {"with": {"type": "${ .t }"}}}}}])
    assert check_manifest(root) == []


def test_non_literal_gate_type_is_not_indexed(root):
    sw = jload(os.path.join(root, "workflows", "ship.json"))
    gate = next(t["release-gate"] for t in sw["do"] if "release-gate" in t)
    gate["listen"]["to"]["one"]["with"]["type"] = "${ .t }"
    jdump(os.path.join(root, "workflows", "ship.json"), sw)
    set_retro(root, [{"e": {"emit": {"event": {"with": {"type": "org.owner-decided"}}}}}])
    assert check_manifest(root) == []


def test_plain_gate_may_listen_on_an_emitted_type(root):
    sw = jload(os.path.join(root, "workflows", "ship.json"))
    gate = next(t["release-gate"] for t in sw["do"] if "release-gate" in t)
    gate["metadata"]["org"]["role"] = "lead"  # no longer a decision gate: no human item, role not owner
    jdump(os.path.join(root, "workflows", "ship.json"), sw)
    set_retro(root, [{"e": {"emit": {"event": {"with": {"type": "org.owner-decided"}}}}}])
    assert not any("is listened on by gate" in e for e in check_manifest(root))


def test_decision_gate_by_human_acceptance_item(root):
    sw = jload(os.path.join(root, "workflows", "ship.json"))
    gate = next(t["release-gate"] for t in sw["do"] if "release-gate" in t)
    gate["metadata"]["org"] = {"role": "lead", "acceptance": [{"human": "owner decides"}]}
    jdump(os.path.join(root, "workflows", "ship.json"), sw)
    set_retro(root, [{"e": {"emit": {"event": {"with": {"type": "org.owner-decided"}}}}}])
    assert any("is listened on by gate 'ship:release-gate'" in e for e in check_manifest(root))


def test_decision_gate_listening_through_to_any(root):
    sw = jload(os.path.join(root, "workflows", "ship.json"))
    gate = next(t["release-gate"] for t in sw["do"] if "release-gate" in t)
    gate["listen"]["to"] = {"any": [{"with": {"type": "org.a"}}, {"with": {"type": "org.b"}}]}
    jdump(os.path.join(root, "workflows", "ship.json"), sw)
    set_retro(root, [{"e": {"emit": {"event": {"with": {"type": "org.b"}}}}}])
    assert any("emit 'e' type 'org.b' is listened on by gate" in e for e in check_manifest(root))


def test_emit_in_the_gates_own_workflow_is_left_to_validate_org(root):
    sw = jload(os.path.join(root, "workflows", "ship.json"))
    sw["do"].append({"forge": {"emit": {"event": {"with": {"type": "org.owner-decided"}}}}})
    jdump(os.path.join(root, "workflows", "ship.json"), sw)
    assert not any("is listened on by gate" in e for e in check_manifest(root))
    # The same emit in another workflow is refused, so the rule is live and only the same-workflow case is skipped.
    set_retro(root, [{"forge": {"emit": {"event": {"with": {"type": "org.owner-decided"}}}}}])
    assert any("emit 'forge' type 'org.owner-decided' is listened on by gate" in e for e in check_manifest(root))


def test_non_literal_gate_type_is_not_indexed(root):
    sw = jload(os.path.join(root, "workflows", "ship.json"))
    gate = next(t["release-gate"] for t in sw["do"] if "release-gate" in t)
    gate["listen"]["to"]["one"]["with"]["type"] = "${ .t }"
    jdump(os.path.join(root, "workflows", "ship.json"), sw)
    set_retro(root, [{"e": {"emit": {"event": {"with": {"type": "org.owner-decided"}}}}}])
    assert check_manifest(root) == []
    # Control: with a literal gate type the same emit is refused.
    gate["listen"]["to"]["one"]["with"]["type"] = "org.owner-decided"
    jdump(os.path.join(root, "workflows", "ship.json"), sw)
    assert any("is listened on by gate" in e for e in check_manifest(root))


def test_plain_gate_may_listen_on_an_emitted_type(root):
    sw = jload(os.path.join(root, "workflows", "ship.json"))
    gate = next(t["release-gate"] for t in sw["do"] if "release-gate" in t)
    set_retro(root, [{"e": {"emit": {"event": {"with": {"type": "org.owner-decided"}}}}}])
    # Control: as a decision gate (role owner) the emit is refused.
    assert any("is listened on by gate" in e for e in check_manifest(root))
    gate["metadata"]["org"]["role"] = "lead"  # no human item and role not owner: a plain gate
    jdump(os.path.join(root, "workflows", "ship.json"), sw)
    assert not any("is listened on by gate" in e for e in check_manifest(root))


def _three_workflow_root(root, edges):
    """Rewrite the workflows as the names in `edges`, with `edges` = {name: [called names]}."""
    for f in os.listdir(os.path.join(root, "workflows")):
        os.remove(os.path.join(root, "workflows", f))
    man = jload(os.path.join(root, "manifest.json"))
    man["workflows"] = {}
    for name, calls in edges.items():
        tasks = [{f"c{i}": {"run": {"workflow": {"namespace": "demo", "name": t}}}} for i, t in enumerate(calls)]
        jdump(os.path.join(root, "workflows", f"{name}.json"),
              {"document": {"dsl": "1.1.0", "namespace": "demo", "name": name, "version": "0.1.0"}, "do": tasks})
        man["workflows"][name] = {"path": f"workflows/{name}.json", "floors": []}
    cat = jload(os.path.join(root, "metrics.json"))
    return vm.validate_manifest(man, cat, root)


def test_cycle_error_names_the_shortest_path_from_the_back_edge_target(root):
    # DFS from a goes a -> b -> c, and c -> a is the first back edge. The shortest path from a to c is a -> c.
    errs = _three_workflow_root(root, {"a": ["b", "c"], "b": ["c"], "c": ["a"]})
    assert [e for e in errs if "start cycle" in e] == ["manifest: workflows: start cycle 'a' -> 'c' -> 'a'"]


def test_only_one_cycle_error_is_reported(root):
    errs = _three_workflow_root(root, {"a": ["b"], "b": ["a"], "c": ["c"]})
    assert len([e for e in errs if "start cycle" in e]) == 1
    assert "manifest: workflows: start cycle 'a' -> 'b' -> 'a'" in errs


def test_a_dag_has_no_cycle(root):
    errs = _three_workflow_root(root, {"a": ["b", "c"], "b": ["c"], "c": []})
    assert not any("start cycle" in e for e in errs)


def test_call_to_an_unlisted_workflow_adds_no_edge_and_no_error_here(root):
    errs = _three_workflow_root(root, {"a": ["ghost"]})
    assert errs == []


def test_unhashable_call_name_does_not_raise(root):
    set_retro(root, [{"c": {"run": {"workflow": {"namespace": "demo", "name": ["x"]}}}}])
    assert isinstance(check_manifest(root), list)


# ---------------------------------------------------------------- loader


def write(tmp_path, name, text):
    p = tmp_path / name
    p.write_text(text, encoding="utf-8")
    return str(p)


def load_msg(path):
    with pytest.raises(vc.LoadError) as ei:
        vc.load_document(path)
    return str(ei.value)


def test_l1_json_duplicate_key(tmp_path):
    p = write(tmp_path, "a.json", '{"a": 1, "a": 2}')
    assert load_msg(p) == f"{p}: duplicate key 'a'"


def test_l1_nested_json_duplicate_key(tmp_path):
    p = write(tmp_path, "a.json", '{"x": [{"b": 1, "b": 2}]}')
    assert load_msg(p).endswith("duplicate key 'b'")


def test_l3_json_nan(tmp_path):
    p = write(tmp_path, "a.json", '{"a": NaN}')
    assert load_msg(p) == f"{p}: non-finite number NaN"


@pytest.mark.parametrize("text,word", [("Infinity", "Infinity"), ("-Infinity", "-Infinity")])
def test_json_infinity_constants(tmp_path, text, word):
    p = write(tmp_path, "a.json", '{"a": %s}' % text)
    assert load_msg(p) == f"{p}: non-finite number {word}"


def test_l6_json_overflowing_float(tmp_path):
    p = write(tmp_path, "a.json", '{"a": 1e999}')
    assert load_msg(p) == f"{p}: non-finite number 1e999"


def test_l7_json_nesting_too_deep(tmp_path):
    p = write(tmp_path, "a.json", "[" * 100000)
    assert load_msg(p) == f"{p}: nesting too deep to load"


def test_l9_json_integer_longer_than_4300_digits(tmp_path):
    p = write(tmp_path, "a.json", '{"a": %s}' % ("9" * 5000))
    assert load_msg(p) == f"{p}: integer longer than 4300 digits"


def test_json_parse_error_names_the_first_line_only(tmp_path):
    p = write(tmp_path, "a.json", "{not json\n")
    msg = load_msg(p)
    assert msg.startswith(f"{p}: parse error: ") and "\n" not in msg


def test_unreadable_file_is_a_load_error(tmp_path):
    p = str(tmp_path / "missing.json")
    assert load_msg(p).startswith(f"{p}: ")


def test_valid_json_loads(tmp_path):
    p = write(tmp_path, "a.json", '{"a": [1, 2.5, "x", null, true]}')
    assert vc.load_document(p) == {"a": [1, 2.5, "x", None, True]}


def test_unknown_extension_is_a_usage_error(tmp_path):
    p = write(tmp_path, "a.toml", "a = 1")
    with pytest.raises(vc.UsageError):
        vc.load_document(p)


def _need_yaml():
    return pytest.importorskip("yaml", reason="PyYAML is needed to test the YAML loader")


def test_l2_yaml_duplicate_key(tmp_path):
    _need_yaml()
    p = write(tmp_path, "a.yaml", "a: 1\na: 2\n")
    assert load_msg(p) == f"{p}: duplicate key 'a'"


def test_l5_yaml_alias(tmp_path):
    _need_yaml()
    p = write(tmp_path, "a.yaml", "a: &x [1]\nb: *x\n")
    assert load_msg(p) == f"{p}: alias '*x' is not accepted; write the value out"


def test_yaml_anchor_without_alias_loads(tmp_path):
    _need_yaml()
    p = write(tmp_path, "a.yaml", "a: &x [1]\nb: [2]\n")
    assert vc.load_document(p) == {"a": [1], "b": [2]}


def test_l8_yaml_merge_key(tmp_path):
    _need_yaml()
    p = write(tmp_path, "a.yaml", "a: &x {a: 1}\nb:\n  <<: {a: 1}\n  c: 2\n")
    assert load_msg(p) == f"{p}: merge key '<<' is not accepted; write the keys out"


def test_l10_yaml_integer_longer_than_4300_digits(tmp_path):
    _need_yaml()
    p = write(tmp_path, "a.yaml", "a: %s\n" % ("9" * 5000))
    assert load_msg(p) == f"{p}: integer longer than 4300 digits"


def test_l11_yaml_unclosed_flow(tmp_path):
    _need_yaml()
    p = write(tmp_path, "a.yaml", "a: [\n")
    msg = load_msg(p)
    assert msg.startswith(f"{p}: parse error: ") and "\n" not in msg


def test_yaml_nesting_too_deep(tmp_path):
    _need_yaml()
    p = write(tmp_path, "a.yaml", "a: " + "[" * 20000 + "]" * 20000 + "\n")
    assert load_msg(p) == f"{p}: nesting too deep to load"


def test_yaml_positive_control_keeps_strings(tmp_path):
    _need_yaml()
    p = write(tmp_path, "a.yaml", "a: 2026-11-19\nb: on\nc: yes\nd: true\ne: False\nf: no\n")
    assert vc.load_document(p) == {"a": "2026-11-19", "b": "on", "c": "yes", "d": True, "e": False, "f": "no"}


def test_yaml_loader_does_not_change_plain_safe_load(tmp_path):
    yaml_mod = _need_yaml()
    p = write(tmp_path, "a.yaml", "b: on\n")
    vc.load_document(p)
    assert yaml_mod.safe_load("b: on\n") == {"b": True}


def test_yaml_nested_sequences_inside_maps_build_fully(tmp_path):
    _need_yaml()
    p = write(tmp_path, "a.yaml", "a:\n  - b: [1, 2]\n    c: {d: [3]}\n")
    assert vc.load_document(p) == {"a": [{"b": [1, 2], "c": {"d": [3]}}]}


def test_yaml_manifest_example_validates(root, tmp_path):
    yaml_mod = _need_yaml()
    man = jload(os.path.join(root, "manifest.json"))
    for w in man["workflows"].values():
        w["path"] = w["path"].replace(".json", ".yaml")
    for name in ("ship", "unit-loop", "retro"):
        doc = jload(os.path.join(root, "workflows", f"{name}.json"))
        (Path(root) / "workflows" / f"{name}.yaml").write_text(yaml_mod.safe_dump(doc), encoding="utf-8")
    p = Path(root) / "manifest.yaml"
    p.write_text(yaml_mod.safe_dump(man), encoding="utf-8")
    cat = jload(os.path.join(root, "metrics.json"))
    assert vm.validate_manifest(vc.load_document(str(p)), cat, root) == []


# ---------------------------------------------------------------- command lines


def run_cli(script, *args):
    return subprocess.run([sys.executable, str(SCRIPTS / script), *args], capture_output=True, text=True)


def test_catalog_cli_valid_prints_nothing_and_exits_0(root):
    r = run_cli("validate_catalog.py", "--root", root, os.path.join(root, "metrics.json"))
    assert (r.returncode, r.stdout, r.stderr) == (0, "", "")


def test_catalog_cli_invalid_prints_error_lines_and_exits_1(root):
    cat = jload(os.path.join(root, "metrics.json"))
    cat["cycle-time"]["better"] = "down"
    bad = os.path.join(root, "bad.json")
    jdump(bad, cat)
    r = run_cli("validate_catalog.py", "--root", root, bad)
    assert r.returncode == 1
    assert "ERROR: catalog: cycle-time.better: 'down' is not one of context, higher, lower" in r.stderr.splitlines()


def test_catalog_cli_merges_several_files(root):
    cat = jload(os.path.join(root, "metrics.json"))
    a, b = os.path.join(root, "a.json"), os.path.join(root, "b.json")
    jdump(a, {"cycle-time": cat["cycle-time"]})
    jdump(b, {"cycle-time": cat["cycle-time"]})
    r = run_cli("validate_catalog.py", "--root", root, a, b)
    assert r.returncode == 1
    assert f"ERROR: catalog: cycle-time: defined in {a} and {b}" in r.stderr


def test_catalog_cli_load_error_exits_1_with_file_label(root):
    bad = os.path.join(root, "bad.json")
    Path(bad).write_text('{"a": 1, "a": 2}')
    r = run_cli("validate_catalog.py", "--root", root, bad)
    assert r.returncode == 1 and f"ERROR: {bad}: duplicate key 'a'" in r.stderr


def test_catalog_cli_unknown_extension_exits_2(root):
    bad = os.path.join(root, "m.toml")
    Path(bad).write_text("a = 1")
    r = run_cli("validate_catalog.py", "--root", root, bad)
    assert r.returncode == 2


def test_catalog_cli_without_files_is_a_usage_error(root):
    assert run_cli("validate_catalog.py", "--root", root).returncode == 2


def test_catalog_cli_missing_root_flag_is_a_usage_error(root):
    assert run_cli("validate_catalog.py", os.path.join(root, "metrics.json")).returncode == 2


def test_manifest_cli_valid(root):
    r = run_cli("validate_manifest.py", "--root", root, "--catalog", os.path.join(root, "metrics.json"),
                os.path.join(root, "manifest.json"))
    assert (r.returncode, r.stdout, r.stderr) == (0, "", "")


def test_manifest_cli_invalid(root):
    man = jload(os.path.join(root, "manifest.json"))
    man["targets"]["speed"] = {"at-most": 1}
    p = os.path.join(root, "bad-manifest.json")
    jdump(p, man)
    r = run_cli("validate_manifest.py", "--root", root, "--catalog", os.path.join(root, "metrics.json"), p)
    assert r.returncode == 1
    assert "ERROR: manifest: targets.speed: unknown metric 'speed'" in r.stderr.splitlines()


def test_manifest_cli_catalog_merge_error_is_printed_without_a_file_prefix(root):
    cat = jload(os.path.join(root, "metrics.json"))
    a, b = os.path.join(root, "a.json"), os.path.join(root, "b.json")
    jdump(a, cat)
    jdump(b, {"cycle-time": cat["cycle-time"]})
    r = run_cli("validate_manifest.py", "--root", root, "--catalog", a, "--catalog", b,
                os.path.join(root, "manifest.json"))
    assert r.returncode == 1
    assert f"ERROR: catalog: cycle-time: defined in {a} and {b}" in r.stderr.splitlines()


def test_manifest_cli_manifest_load_error(root):
    p = os.path.join(root, "bad-manifest.json")
    Path(p).write_text('{"owner": 1, "owner": 2}')
    r = run_cli("validate_manifest.py", "--root", root, "--catalog", os.path.join(root, "metrics.json"), p)
    assert r.returncode == 1 and f"ERROR: {p}: duplicate key 'owner'" in r.stderr


def test_manifest_cli_requires_a_catalog(root):
    r = run_cli("validate_manifest.py", "--root", root, os.path.join(root, "manifest.json"))
    assert r.returncode == 2


def test_manifest_cli_manifest_that_is_not_a_map(root):
    p = os.path.join(root, "list.json")
    Path(p).write_text("[]")
    r = run_cli("validate_manifest.py", "--root", root, "--catalog", os.path.join(root, "metrics.json"), p)
    assert r.returncode == 1 and "ERROR: manifest: must be a map" in r.stderr


NO_YAML = (
    "import sys, runpy\n"
    "sys.modules['yaml'] = None\n"  # makes `import yaml` raise ImportError
    "sys.argv = sys.argv[1:]\n"
    "runpy.run_path(sys.argv[0], run_name='__main__')\n"
)


def run_without_yaml(script, *args):
    return subprocess.run([sys.executable, "-c", NO_YAML, str(SCRIPTS / script), *args], capture_output=True, text=True)


def test_l4_yaml_without_pyyaml_exits_2_with_the_install_hint(root):
    m = os.path.join(root, "m.yaml")
    Path(m).write_text("a: {}\n")
    r = run_without_yaml("validate_catalog.py", "--root", root, m)
    assert r.returncode == 2
    assert f"ERROR: {m}: reading YAML needs PyYAML; run with uv run --with pyyaml, or convert the file to JSON" in r.stderr


def test_yaml_manifest_without_pyyaml_exits_2(root):
    m = os.path.join(root, "manifest.yaml")
    Path(m).write_text("a: {}\n")
    r = run_without_yaml("validate_manifest.py", "--root", root, "--catalog", os.path.join(root, "metrics.json"), m)
    assert r.returncode == 2 and "reading YAML needs PyYAML" in r.stderr


def test_yaml_workflow_without_pyyaml_exits_2(root):
    man = jload(os.path.join(root, "manifest.json"))
    man["workflows"]["retro"]["path"] = "workflows/retro.yaml"
    Path(os.path.join(root, "workflows", "retro.yaml")).write_text("do: []\n")
    p = os.path.join(root, "m2.json")
    jdump(p, man)
    r = run_without_yaml("validate_manifest.py", "--root", root, "--catalog", os.path.join(root, "metrics.json"), p)
    assert r.returncode == 2 and "reading YAML needs PyYAML" in r.stderr


def test_json_only_runs_do_not_need_pyyaml(root):
    r = run_without_yaml("validate_manifest.py", "--root", root, "--catalog", os.path.join(root, "metrics.json"),
                         os.path.join(root, "manifest.json"))
    assert (r.returncode, r.stderr) == (0, "")


# ---------------------------------------------------------------- the two modules stay stdlib-only


def test_modules_import_only_the_standard_library_at_module_level():
    import ast

    stdlib = set(sys.stdlib_module_names)
    for name in ("validate_catalog.py", "validate_manifest.py"):
        tree = ast.parse((SCRIPTS / name).read_text(encoding="utf-8"))
        for node in tree.body:
            mods = []
            if isinstance(node, ast.Import):
                mods = [a.name.split(".")[0] for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                mods = [node.module.split(".")[0]]
            for m in mods:
                assert m in stdlib or m == "validate_catalog", f"{name} imports {m} at module level"


# ---------------------------------------------------------------- hardening


def test_catalog_name_pattern_refuses_a_trailing_newline(root):
    errs = check_catalog(root, lambda c: c.__setitem__("cycle-time\n", copy.deepcopy(c["cycle-time"])))
    assert has(errs, "catalog: cycle-time\n: name must be kebab-case")


def test_reads_source_refuses_a_trailing_newline(root):
    errs = check_catalog(root, lambda c: c["cycle-time"].__setitem__("reads", ["a\n"]))
    assert has(errs, "catalog: cycle-time.reads: must be a non-empty list of source names")


@pytest.mark.parametrize("path", ["collectors/a.py\n", "collectors/a\n.py"])
def test_collector_path_refuses_a_newline(root, path):
    errs = check_catalog(root, lambda c: c["cycle-time"].__setitem__("collector", path))
    assert has(errs, "catalog: cycle-time.collector: must be a relative path under collectors/ ending .py")


def test_namespace_refuses_a_trailing_newline(root):
    errs = check_manifest(root, lambda m: m.__setitem__("namespace", "demo\n"))
    assert has(errs, "manifest: namespace: must match the OWS namespace pattern")


def test_role_name_refuses_a_trailing_newline(root):
    errs = check_manifest(root, lambda m: m["roles"].__setitem__("worker2\n", {"escalates-to": "lead"}))
    assert has(errs, "manifest: roles.worker2\n: name must be kebab-case")


def test_workflow_name_refuses_a_trailing_newline(root):
    def add(m):
        m["workflows"]["retro\n"] = {"path": "workflows/retro.json", "floors": []}

    assert has(check_manifest(root, add), "manifest: workflows.retro\n: name must be kebab-case")


def test_floor_name_refuses_a_trailing_newline(root):
    errs = check_manifest(root, lambda m: m["workflows"]["retro"].__setitem__("floors", ["a\n"]))
    assert has(errs, "manifest: workflows.retro.floors: must be a list of task names")


def test_json_syntax_error_at_char_4300_is_a_parse_error_not_a_digit_error(tmp_path):
    p = write(tmp_path, "a.json", '{"a": "' + "x" * 4290 + '" ,, }')
    msg = load_msg(p)
    assert "(char 4300)" in msg or "char 43" in msg
    assert msg.startswith(f"{p}: parse error: ")


def test_parse_error_offset_containing_4300_exactly(tmp_path):
    # Find a prefix length whose JSON error message mentions 4300, then check it is not misreported.
    for n in range(4280, 4320):
        p = write(tmp_path, "a.json", '{"a": ' + " " * n + "}x")
        try:
            vc.load_document(p)
        except vc.LoadError as exc:
            if "4300" in exc.msg:
                assert exc.msg.startswith("parse error: "), exc.msg
                return
    pytest.fail("no JSON error message contained 4300")


def test_cycle_search_survives_a_very_long_chain():
    names = [f"w{i:05d}" for i in range(5000)]
    edges = {n: set() for n in names}
    for a, b in zip(names, names[1:]):
        edges[a].add(b)
    assert vm._cycle_error(edges) is None
    edges[names[-1]].add(names[0])
    err = vm._cycle_error(edges)
    assert err.startswith("manifest: workflows: start cycle 'w00000' -> 'w00001'")
    assert err.endswith("'w04999' -> 'w00000'")


def test_long_chain_of_listed_workflows_is_located_not_a_crash(root):
    n = 1200
    edges = {f"w{i:04d}": ([f"w{i + 1:04d}"] if i + 1 < n else []) for i in range(n)}
    assert _three_workflow_root(root, edges) == []
    edges[f"w{n - 1:04d}"] = ["w0000"]
    errs = _three_workflow_root(root, edges)
    assert len([e for e in errs if "start cycle" in e]) == 1


def test_lone_surrogate_in_a_name_does_not_crash_the_command_line(root):
    cat = jload(os.path.join(root, "metrics.json"))
    bad = os.path.join(root, "bad.json")
    Path(bad).write_text(json.dumps({"a\ud800": cat["cycle-time"]}), encoding="utf-8")
    r = run_cli("validate_catalog.py", "--root", root, bad)
    assert r.returncode == 1 and "Traceback" not in r.stderr and "name must be kebab-case" in r.stderr


def test_lone_surrogate_in_a_collector_path_is_not_found_not_a_crash(root):
    errs = check_catalog(root, lambda c: c["cycle-time"].__setitem__("collector", "collectors/a\ud800.py"))
    assert has(errs, "catalog: cycle-time.collector: file not found under root: ")


@pytest.mark.skipif(os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0), reason="chmod 000 does not stop root")
def test_unreadable_workflow_file_is_a_located_load_error(root):
    p = os.path.join(root, "workflows", "retro.json")
    os.chmod(p, 0)
    try:
        errs = check_manifest(root)
    finally:
        os.chmod(p, 0o644)
    assert has(errs, "manifest: workflows.retro.path: cannot read: ")


def test_symlink_loop_as_a_workflow_path_is_not_found(root):
    loop = os.path.join(root, "workflows", "loop.json")
    os.symlink(loop, loop)
    errs = check_manifest(root, lambda m: m["workflows"]["retro"].__setitem__("path", "workflows/loop.json"))
    assert has(errs, "manifest: workflows.retro.path: file not found under root: workflows/loop.json")


def test_loader_extension_check_is_case_sensitive(tmp_path):
    p = write(tmp_path, "a.JSON", "{}")
    with pytest.raises(vc.UsageError):
        vc.load_document(p)


@pytest.mark.parametrize("value", [1, ["x"], None, {"a": 1}])
def test_role_summary_must_be_a_string(root, value):
    errs = check_manifest(root, lambda m: m["roles"]["pm"].__setitem__("summary", value))
    assert has(errs, "manifest: roles.pm.summary: must be a string")


def test_role_summary_string_is_valid(root):
    assert check_manifest(root, lambda m: m["roles"]["pm"].__setitem__("summary", "owns the backlog")) == []


def test_two_manifest_keys_for_one_file_report_an_emit_error_once(root):
    set_retro(root, [{"e": {"emit": {"event": {"with": {"type": "org.owner-decided"}}}}}])

    def alias(m):
        m["workflows"]["retro-copy"] = {"path": "workflows/retro.json", "floors": []}

    errs = check_manifest(root, alias)
    assert len([e for e in errs if "is listened on by gate" in e]) == 1
    assert has(errs, "manifest: workflows.retro-copy.path: document.name is 'retro', expected 'retro-copy'")


# ---------------------------------------------------------------- JSON depth, independent of the interpreter


@pytest.mark.parametrize("text", ["[" * 100000, '{"a":' * 100000, "[" * 513 + "]" * 513])
def test_json_depth_over_512_is_refused_before_parsing(tmp_path, text):
    p = write(tmp_path, "a.json", text)
    assert load_msg(p) == f"{p}: nesting too deep to load"


def test_json_depth_600_valid_document_is_refused(tmp_path):
    p = write(tmp_path, "a.json", "[" * 600 + "]" * 600)
    assert load_msg(p) == f"{p}: nesting too deep to load"


def test_json_depth_100_valid_document_loads(tmp_path):
    p = write(tmp_path, "a.json", "[" * 100 + "]" * 100)
    assert vc.load_document(p) is not None


def test_json_brackets_inside_strings_do_not_count(tmp_path):
    p = write(tmp_path, "a.json", json.dumps({"a": "[" * 5000, 'b"[': "\\" + "{" * 5000}))
    assert vc.load_document(p)["a"] == "[" * 5000


# ---------------------------------------------------------------- checks map and role rungs (M19 to M23)


def test_fixture_manifest_lists_every_check_file_and_no_helper(root, manifest):
    files = {f[:-3] for f in os.listdir(os.path.join(root, "checks")) if f.endswith(".py") and not f.startswith("_")}
    assert files == set(manifest["checks"])
    assert os.path.exists(os.path.join(root, "checks", "_lib.py"))


def test_m19_check_class(root):
    errs = check_manifest(root, lambda m: m["checks"].__setitem__("spec-shape", "proof"))
    assert has(errs, "manifest: checks.spec-shape: 'proof' is not one of fact, shape")


def test_m20_listed_check_without_a_file(root):
    errs = check_manifest(root, lambda m: m["checks"].__setitem__("ghost-check", "shape"))
    assert has(errs, "manifest: checks.ghost-check: file not found under root: checks/ghost-check.py")


def test_m21_unlisted_check_file(root):
    Path(root, "checks", "stray.py").write_text("")
    assert has(check_manifest(root), "manifest: checks: checks/stray.py is not listed")


def test_helper_files_and_non_py_files_need_no_listing(root):
    Path(root, "checks", "_other.py").write_text("")
    Path(root, "checks", "notes.txt").write_text("")
    os.makedirs(os.path.join(root, "checks", "sub"))
    Path(root, "checks", "sub", "deep.py").write_text("")
    assert check_manifest(root) == []


def test_m22_checks_required(root):
    assert has(check_manifest(root, lambda m: m.pop("checks")), "manifest: checks: required")


@pytest.mark.parametrize("value", [{}, [], "x", None])
def test_checks_must_be_a_non_empty_map(root, value):
    errs = check_manifest(root, lambda m: m.__setitem__("checks", value))
    assert has(errs, "manifest: checks: must be a non-empty map of check names")


def test_check_name_must_be_kebab_case(root):
    errs = check_manifest(root, lambda m: m["checks"].__setitem__("Bad_Check", "shape"))
    assert has(errs, "manifest: checks.Bad_Check: name must be kebab-case")


@pytest.mark.parametrize("value", [None, 1, ["fact"], "Fact"])
def test_check_class_must_be_a_string_in_the_set(root, value):
    errs = check_manifest(root, lambda m: m["checks"].__setitem__("spec-shape", value))
    assert has(errs, f"manifest: checks.spec-shape: {value!r} is not one of fact, shape")


def test_checks_map_with_a_symlinked_file_leaving_the_root_is_not_found(root, tmp_path):
    outside = tmp_path / "o.py"
    outside.write_text("")
    os.symlink(outside, os.path.join(root, "checks", "linked.py"))
    errs = check_manifest(root, lambda m: m["checks"].__setitem__("linked", "shape"))
    assert has(errs, "manifest: checks.linked: file not found under root: checks/linked.py")


def test_m23_frozen_cannot_be_granted(root):
    errs = check_manifest(root, lambda m: m["roles"]["improver"].__setitem__("rungs", ["free", "frozen"]))
    assert has(errs, "manifest: roles.improver.rungs: 'frozen' cannot be granted")


@pytest.mark.parametrize("value", [[], "free", None, {"a": 1}])
def test_rungs_must_be_a_non_empty_list(root, value):
    errs = check_manifest(root, lambda m: m["roles"]["improver"].__setitem__("rungs", value))
    assert has(errs, "manifest: roles.improver.rungs: must be a non-empty list of rungs")


def test_rungs_unknown_rung(root):
    errs = check_manifest(root, lambda m: m["roles"]["improver"].__setitem__("rungs", ["free", "super"]))
    assert has(errs, "manifest: roles.improver.rungs: 'super' is not one of free, ordinary, protected")


def test_rungs_duplicate(root):
    errs = check_manifest(root, lambda m: m["roles"]["improver"].__setitem__("rungs", ["free", "free"]))
    assert has(errs, "manifest: roles.improver.rungs: duplicate rung")


@pytest.mark.parametrize("rungs", [["free"], ["free", "ordinary", "protected"], ["protected"]])
def test_rungs_valid_sets(root, rungs):
    assert check_manifest(root, lambda m: m["roles"]["improver"].__setitem__("rungs", rungs)) == []


def test_rungs_is_optional(root):
    assert check_manifest(root, lambda m: m["roles"]["improver"].pop("rungs")) == []


# ---------------------------------------------------------------- extra (Unit 0b / AT-0b-01..AT-0b-04)


def test_at_0b_01_extra_positive_boundary(root):
    # Existing manifests and catalogs (no extra) return [] and CLI exits 0
    assert check_manifest(root) == []
    assert check_catalog(root) == []
    r_man = run_cli("validate_manifest.py", "--root", root, "--catalog", os.path.join(root, "metrics.json"),
                    os.path.join(root, "manifest.json"))
    assert (r_man.returncode, r_man.stdout, r_man.stderr) == (0, "", "")
    r_cat = run_cli("validate_catalog.py", "--root", root, os.path.join(root, "metrics.json"))
    assert (r_cat.returncode, r_cat.stdout, r_cat.stderr) == (0, "", "")

    # Manifest with roles.<r>.extra: {} (empty dict)
    man_path = os.path.join(root, "manifest.json")
    man = jload(man_path)
    first_role = sorted(man["roles"].keys())[0]
    man["roles"][first_role]["extra"] = {}
    jdump(man_path, man)
    assert check_manifest(root) == []
    r = run_cli("validate_manifest.py", "--root", root, "--catalog", os.path.join(root, "metrics.json"), man_path)
    assert r.returncode == 0

    # Manifest with roles.<r>.extra: {"a": ["b"], "flag": True} and top-level extra: {"k": "v"}
    second_role = sorted(man["roles"].keys())[1]
    man["roles"][second_role]["extra"] = {"a": ["b"], "flag": True}
    man["extra"] = {"k": "v"}
    jdump(man_path, man)
    assert check_manifest(root) == []
    r = run_cli("validate_manifest.py", "--root", root, "--catalog", os.path.join(root, "metrics.json"), man_path)
    assert r.returncode == 0

    # Catalog with <m>.extra: {} and <m>.extra: {"nested": {"k": "v"}}
    cat_path = os.path.join(root, "metrics.json")
    cat = jload(cat_path)
    metric_keys = sorted(cat.keys())
    cat[metric_keys[0]]["extra"] = {}
    cat[metric_keys[1]]["extra"] = {"nested": {"k": "v"}}
    jdump(cat_path, cat)
    assert check_catalog(root) == []
    r = run_cli("validate_catalog.py", "--root", root, cat_path)
    assert r.returncode == 0


def test_at_0b_02_spy_extra_validator(root):
    man = jload(os.path.join(root, "manifest.json"))
    cat = jload(os.path.join(root, "metrics.json"))

    # Manifest spy
    man["extra"] = {"top": 1}
    roles = sorted(man["roles"].keys())
    man["roles"][roles[0]]["extra"] = {"role_0": True}
    man["roles"][roles[1]]["extra"] = {"role_1": "val"}

    spy_calls_man = []

    def spy_manifest(location, extra_dict, context):
        spy_calls_man.append((location, extra_dict, context))
        if location == f"manifest: roles.{roles[0]}.extra":
            return [f"{location}: custom error from spy"]
        return []

    errs_man = vm.validate_manifest(man, cat, root, extra_validator=spy_manifest)
    assert errs_man == [f"manifest: roles.{roles[0]}.extra: custom error from spy"]

    expected_man_locations = [
        "manifest: extra",
        f"manifest: roles.{roles[0]}.extra",
        f"manifest: roles.{roles[1]}.extra",
    ]
    assert [call[0] for call in spy_calls_man] == expected_man_locations
    assert spy_calls_man[0][1] == {"top": 1}
    assert spy_calls_man[0][2] == {"kind": "manifest", "manifest": man, "catalog": cat}
    assert spy_calls_man[1][1] == {"role_0": True}
    assert spy_calls_man[1][2] == {"kind": "role", "role": roles[0], "manifest": man, "catalog": cat}
    assert spy_calls_man[2][1] == {"role_1": "val"}
    assert spy_calls_man[2][2] == {"kind": "role", "role": roles[1], "manifest": man, "catalog": cat}

    # Catalog spy
    metrics = sorted(cat.keys())
    cat[metrics[0]]["extra"] = {"m0": 10}
    cat[metrics[1]]["extra"] = {"m1": [1, 2]}

    spy_calls_cat = []

    def spy_catalog(location, extra_dict, context):
        spy_calls_cat.append((location, extra_dict, context))
        if location == f"catalog: {metrics[1]}.extra":
            return [f"{location}: catalog spy error"]
        return []

    errs_cat = vc.validate_catalog([("metrics.json", cat)], root, extra_validator=spy_catalog)
    assert errs_cat == [f"catalog: {metrics[1]}.extra: catalog spy error"]

    expected_cat_locations = [
        f"catalog: {metrics[0]}.extra",
        f"catalog: {metrics[1]}.extra",
    ]
    assert [call[0] for call in spy_calls_cat] == expected_cat_locations
    assert spy_calls_cat[0][1] == {"m0": 10}
    assert spy_calls_cat[0][2] == {"kind": "metric", "metric": metrics[0], "entry": cat[metrics[0]], "catalog": cat}
    assert spy_calls_cat[1][1] == {"m1": [1, 2]}
    assert spy_calls_cat[1][2] == {"kind": "metric", "metric": metrics[1], "entry": cat[metrics[1]], "catalog": cat}


BAD_EXTRAS = [
    None,
    "str",
    [1],
    123,
    True,
    {"": 1},
    {"bad\x00key": 1},
    # depth 7 nested dict
    {"a": {"b": {"c": {"d": {"e": {"f": {"g": 1}}}}}}},
    # dict with 65 keys
    {f"k_{i}": i for i in range(65)},
]


@pytest.mark.parametrize("bad_extra", BAD_EXTRAS)
def test_at_0b_03_adversarial_manifest_top_level_extra(root, bad_extra):
    man = jload(os.path.join(root, "manifest.json"))
    cat = jload(os.path.join(root, "metrics.json"))
    man["extra"] = bad_extra
    errs = vm.validate_manifest(man, cat, root)
    assert has(errs, "manifest: extra"), f"Expected manifest: extra error, got: {errs}"

    # Also check CLI exits 1
    p = os.path.join(root, "test-bad-manifest.json")
    jdump(p, man)
    r = run_cli("validate_manifest.py", "--root", root, "--catalog", os.path.join(root, "metrics.json"), p)
    assert r.returncode == 1
    assert any("manifest: extra" in line for line in r.stderr.splitlines())


@pytest.mark.parametrize("bad_extra", BAD_EXTRAS)
def test_at_0b_03_adversarial_manifest_role_extra(root, bad_extra):
    man = jload(os.path.join(root, "manifest.json"))
    cat = jload(os.path.join(root, "metrics.json"))
    role_name = sorted(man["roles"].keys())[0]
    man["roles"][role_name]["extra"] = bad_extra
    errs = vm.validate_manifest(man, cat, root)
    assert has(errs, f"manifest: roles.{role_name}.extra"), f"Expected role extra error, got: {errs}"

    p = os.path.join(root, "test-bad-manifest.json")
    jdump(p, man)
    r = run_cli("validate_manifest.py", "--root", root, "--catalog", os.path.join(root, "metrics.json"), p)
    assert r.returncode == 1
    assert any(f"manifest: roles.{role_name}.extra" in line for line in r.stderr.splitlines())


@pytest.mark.parametrize("bad_extra", BAD_EXTRAS)
def test_at_0b_03_adversarial_catalog_metric_extra(root, bad_extra):
    cat = jload(os.path.join(root, "metrics.json"))
    metric_name = sorted(cat.keys())[0]
    cat[metric_name]["extra"] = bad_extra
    errs = vc.validate_catalog([("metrics.json", cat)], root)
    assert has(errs, f"catalog: {metric_name}.extra"), f"Expected catalog extra error, got: {errs}"

    p = os.path.join(root, "test-bad-catalog.json")
    jdump(p, cat)
    r = run_cli("validate_catalog.py", "--root", root, p)
    assert r.returncode == 1
    assert any(f"catalog: {metric_name}.extra" in line for line in r.stderr.splitlines())


def test_at_0b_04_fail_closed_extra_validator_and_zero_org_core_references(root):
    man = jload(os.path.join(root, "manifest.json"))
    cat = jload(os.path.join(root, "metrics.json"))

    def strict_validator(location, extra_dict, context):
        allowed = {"valid-key"}
        errors = []
        for k in extra_dict:
            if k not in allowed:
                errors.append(f"{location}: unknown key '{k}'")
        return errors

    # Manifest with rogue key
    man["extra"] = {"rogue": True}
    errs_man = vm.validate_manifest(man, cat, root, extra_validator=strict_validator)
    assert "manifest: extra: unknown key 'rogue'" in errs_man

    # Catalog with rogue key
    metric_name = sorted(cat.keys())[0]
    cat[metric_name]["extra"] = {"rogue": True}
    errs_cat = vc.validate_catalog([("metrics.json", cat)], root, extra_validator=strict_validator)
    assert f"catalog: {metric_name}.extra: unknown key 'rogue'" in errs_cat

    # Static check: confirms 0 occurrences of org-core keys in validate_manifest.py and validate_catalog.py
    for filename in ("validate_manifest.py", "validate_catalog.py"):
        content = (SCRIPTS / filename).read_text(encoding="utf-8")
        for forbidden in ("isolated-context", "hours-to-pass", "rounds-until-pass", "failed-accepts", "sees", "compute"):
            assert forbidden not in content, f"Forbidden key {forbidden!r} found in {filename}"

