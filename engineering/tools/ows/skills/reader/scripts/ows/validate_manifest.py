#!/usr/bin/env python3
"""Manifest validator.

Usage: validate_manifest.py --root DIR --catalog FILE [--catalog FILE ...] MANIFEST

Standard library only. It loads every workflow the manifest lists, to check the document name and the
start graph (calls and emits) for cycles. It does not run validate_org on them.
Exit codes: 0 valid, 1 invalid or a load error, 2 usage error.
"""
import argparse
import math
import os
import re
import sys

# One module object either way, so LoadError and UsageError are the same classes for every caller.
if __package__:
    from .validate_catalog import (KEBAB, NAMESPACE, LoadError, UsageError, file_under_root, load_document,
                                   merge_catalogs, relative_path_ok, shape_errors, validate_extra_structure)
else:  # run as a script: python3 validate_manifest.py
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from validate_catalog import (KEBAB, NAMESPACE, LoadError, UsageError, file_under_root,  # noqa: E402
                                  load_document, merge_catalogs, relative_path_ok, shape_errors,
                                  validate_extra_structure)

OWNER = "owner"
TOP_KEYS = ("owner", "namespace", "roles", "workflows", "targets", "vetoes", "checks", "extra")
ROLE_KEYS = ("escalates-to", "may-spawn", "summary", "rungs", "extra")
RUNGS = ("free", "ordinary", "protected")
CHECK_CLASSES = ("fact", "shape")
WORKFLOW_KEYS = ("path", "floors", "policy")
TARGET_KEYS = ("at-most", "at-least", "per")
PER = ("item", "run", "unit")
WORKFLOW_SUFFIXES = (".yaml", ".yml", ".json")
MAX_LISTS = 16
# A workflow policy is rendered into a policy file the harness policy loader reads back: only values that loader
# returns unchanged are allowed. `locked` is written by the renderer; `files` (per-file globs) is not supported; `paths` (global path rules) is read only from the user policy, never from a workflow.
POLICY_RESERVED = ("locked", "files", "paths")
POLICY_DEPTH = 4
POLICY_MAX_ITEMS = 64
POLICY_MAX_CHARS = 1000
POLICY_VALUE = "must be a string, a boolean, a list of strings or a map"
_ODD_CHARS = re.compile("[\x00-\x1f\x7f\x85  ]")


def _map(value):
    return value if isinstance(value, dict) else {}


def _is_name(value, table):
    return isinstance(value, str) and value in table


def _number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _literal(value):
    return isinstance(value, str) and "${" not in value


# ---------------------------------------------------------------- roles


def _chain(roles, role):
    """Roles above `role` up to owner, or None on a cycle."""
    seen, above = {role}, []
    while True:
        nxt = roles[role]["escalates-to"]
        if nxt == OWNER:
            return above
        if nxt in seen:
            return None
        seen.add(nxt)
        above.append(nxt)
        role = nxt


def _rung_errors(loc, rungs):
    if not (isinstance(rungs, list) and rungs):
        return [f"{loc}.rungs: must be a non-empty list of rungs"]
    errs = []
    for rung in rungs:
        if rung == "frozen":
            errs.append(f"{loc}.rungs: 'frozen' cannot be granted")
        elif not (isinstance(rung, str) and rung in RUNGS):
            errs.append(f"{loc}.rungs: {rung!r} is not one of {', '.join(RUNGS)}")
    if len(set(map(repr, rungs))) != len(rungs):
        errs.append(f"{loc}.rungs: duplicate rung")
    return errs


def _role_errors(roles):
    errs = []
    if OWNER in roles:
        errs.append(f"manifest: roles.{OWNER}: 'owner' is reserved for the top rung; do not declare it")
    for name, role in roles.items():
        loc = f"manifest: roles.{name}"
        if not KEBAB.fullmatch(name):
            errs.append(f"{loc}: name must be kebab-case")
        if not isinstance(role, dict):
            errs.append(f"{loc}: must be a map")
            continue
        for key in role:
            if key not in ROLE_KEYS:
                errs.append(f"{loc}: unknown key '{key}'")
        if "summary" in role and not isinstance(role["summary"], str):
            errs.append(f"{loc}.summary: must be a string")
        if "rungs" in role:
            errs += _rung_errors(loc, role["rungs"])
        if "extra" in role:
            errs += validate_extra_structure(role["extra"], f"{loc}.extra")
        up = role.get("escalates-to")
        if up is None:
            errs.append(f"{loc}.escalates-to: required")
        elif up != OWNER and not _is_name(up, roles):
            errs.append(f"{loc}.escalates-to: unknown role {up!r}")
        spawn = role.get("may-spawn", [])
        if not isinstance(spawn, list):
            errs.append(f"{loc}.may-spawn: must be a list of roles")
            continue
        for target in spawn:
            if target == OWNER:
                errs.append(f"{loc}.may-spawn: 'owner' cannot be spawned")
            elif not _is_name(target, roles):
                errs.append(f"{loc}.may-spawn: unknown role {target!r}")
    if errs or not roles:
        return errs
    chains = {name: _chain(roles, name) for name in roles}
    loops = [f"manifest: roles.{n}: escalation chain never reaches owner" for n, c in chains.items() if c is None]
    if loops:
        return loops
    for name, role in roles.items():
        for target in role.get("may-spawn", []):
            if target != name and name not in chains[target]:
                errs.append(f"manifest: roles.{name}.may-spawn: {target!r} is not below {name} on the ladder")
    return errs


# ---------------------------------------------------------------- workflow entries


def _entry_errors(workflows, root):
    errs = []
    for name, entry in workflows.items():
        loc = f"manifest: workflows.{name}"
        if not KEBAB.fullmatch(name):
            errs.append(f"{loc}: name must be kebab-case")
        if not isinstance(entry, dict):
            errs.append(f"{loc}: must be a map")
            continue
        for key in entry:
            if key not in WORKFLOW_KEYS:
                errs.append(f"{loc}: unknown key '{key}'")
        if "path" not in entry:
            errs.append(f"{loc}.path: required")
        elif not relative_path_ok(entry["path"], "workflows/", WORKFLOW_SUFFIXES):
            errs.append(f"{loc}.path: must be a relative path under workflows/ ending .yaml, .yml or .json")
        elif not file_under_root(root, entry["path"]):
            errs.append(f"{loc}.path: file not found under root: {entry['path']}")
        if "floors" not in entry:
            errs.append(f"{loc}.floors: required")
        else:
            floors = entry["floors"]
            if not (isinstance(floors, list) and all(isinstance(f, str) and KEBAB.fullmatch(f) for f in floors)):
                errs.append(f"{loc}.floors: must be a list of task names")
            elif len(set(floors)) != len(floors):
                errs.append(f"{loc}.floors: duplicate task name")
        if "policy" in entry:
            if isinstance(entry["policy"], dict):
                errs += _policy_errors(entry["policy"], f"{loc}.policy", 1)
            else:
                errs.append(f"{loc}.policy: must be a map")
    return errs


def _string_error(value, comma=False):
    if len(value) > POLICY_MAX_CHARS:
        return f"must be at most {POLICY_MAX_CHARS} characters"
    if '"' in value:
        return "must not contain '\"'"
    if _ODD_CHARS.search(value):
        return "must not contain a control character or a line separator"
    if value.lower() in ("true", "false"):
        return "must not be the string 'true' or 'false'; use a boolean"
    if comma and "," in value:
        return "must not contain ',' in a list item"
    return None


def _policy_errors(policy, loc, depth):
    """Errors of one policy map at `depth` (the top-level map is 1)."""
    errs = []
    if len(policy) > POLICY_MAX_ITEMS:
        errs.append(f"{loc}: more than {POLICY_MAX_ITEMS} keys")
    for key, value in policy.items():
        if not (isinstance(key, str) and KEBAB.fullmatch(key)):
            errs.append(f"{loc}: key '{key}' must be kebab-case")
            continue
        at = f"{loc}.{key}"
        if depth == 1 and key in POLICY_RESERVED:
            errs.append(f"{at}: is reserved")
        elif isinstance(value, bool):
            pass
        elif isinstance(value, str):
            bad = _string_error(value)
            if bad:
                errs.append(f"{at}: {bad}")
        elif isinstance(value, list):
            if not all(isinstance(v, str) for v in value):
                errs.append(f"{at}: {POLICY_VALUE}")
            elif len(value) > POLICY_MAX_ITEMS:
                errs.append(f"{at}: more than {POLICY_MAX_ITEMS} items")
            else:
                errs += [f"{at}[{i}]: {bad}" for i, v in enumerate(value) if (bad := _string_error(v, comma=True))]
        elif isinstance(value, dict):
            if depth >= POLICY_DEPTH:
                errs.append(f"{at}: nests deeper than {POLICY_DEPTH} maps")
            else:
                errs += _policy_errors(value, at, depth + 1)
        else:
            errs.append(f"{at}: {POLICY_VALUE}")
    return errs


def _load_workflows(workflows, root, errs):
    """Load each listed workflow that exists. Returns {name: document}."""
    docs = {}
    for name, entry in workflows.items():
        if not (
            isinstance(entry, dict)
            and relative_path_ok(entry.get("path"), "workflows/", WORKFLOW_SUFFIXES)
            and file_under_root(root, entry["path"])
        ):
            continue
        loc = f"manifest: workflows.{name}.path"
        try:
            doc = load_document(os.path.join(root, entry["path"]))
        except LoadError as exc:
            errs.append(f"{loc}: {exc.msg}")
            continue
        if not isinstance(doc, dict):
            errs.append(f"{loc}: workflow must be a map")
            continue
        found = _map(doc.get("document")).get("name")
        if found != name:
            errs.append(f"{loc}: document.name is {found!r}, expected '{name}'")
        if found == name:  # a mismatched file is already an error; it stays out of the start graph
            docs[name] = doc
    return docs


def _walk(name, doc, errs):
    """Every task of a workflow as (path, task). Shape problems become located errors."""
    loc = f"manifest: workflows.{name}.path"
    out = []

    def lst(items, prefix, depth):
        if not isinstance(items, list):
            errs.append(f"{loc}: {prefix or 'do'}: task list must be a list")
            return
        for i, item in enumerate(items):
            if not (isinstance(item, dict) and len(item) == 1):
                errs.append(f"{loc}: {prefix + '/' if prefix else ''}[{i}]: task item must be a map with one name")
                continue
            ((task_name, task),) = item.items()
            path = f"{prefix}/{task_name}" if prefix else str(task_name)
            if depth > MAX_LISTS:
                errs.append(f"{loc}: {path}: nesting deeper than {MAX_LISTS} task lists")
                return
            if not isinstance(task, dict):
                errs.append(f"{loc}: {path}: task must be a map")
                continue
            out.append((path, task))
            for sub in (task.get("do"), task.get("try"), _map(task.get("catch")).get("do"),
                        _map(task.get("fork")).get("branches")):
                if sub is not None:
                    lst(sub, path, depth + 1)

    if "do" in doc:
        lst(doc["do"], "", 1)
    return out


def _event_types(to):
    """Event types named in a listen.to or schedule.on map."""
    to = _map(to)
    found = []
    if "one" in to:
        found.append(_map(_map(to["one"]).get("with")).get("type"))
    for key in ("any", "all"):
        if isinstance(to.get(key), list):
            found += [_map(_map(e).get("with")).get("type") for e in to[key]]
    return [t for t in found if isinstance(t, str)]


def _is_decision_gate(task):
    org = _map(_map(task.get("metadata")).get("org"))
    acceptance = org.get("acceptance")
    items = acceptance if isinstance(acceptance, list) else []
    return org.get("role") == OWNER or any(isinstance(i, dict) and "human" in i for i in items)


def _cycle_error(edges):
    """First back edge of a sorted DFS, then the shortest path back. At most one error."""
    state, back = {}, []
    for root_node in sorted(edges):
        if back:
            break
        if root_node in state:
            continue
        state[root_node] = 1
        stack = [(root_node, iter(sorted(edges[root_node])))]
        while stack and not back:
            v, targets = stack[-1]
            for x in targets:
                if state.get(x) == 1:
                    back.append((v, x))
                    break
                if x not in state:
                    state[x] = 1
                    stack.append((x, iter(sorted(edges[x]))))
                    break
            else:
                state[v] = 2
                stack.pop()
    if not back:
        return None
    u, v = back[0]
    prev, level = {v: None}, [v]
    while level and u not in prev:
        nxt = []
        for a in level:
            for b in sorted(edges[a]):
                if b not in prev:
                    prev[b] = a
                    nxt.append(b)
        level = nxt
    path, x = [], u
    while x is not None:
        path.append(x)
        x = prev[x]
    cycle = list(reversed(path)) + [v]
    return "manifest: workflows: start cycle " + " -> ".join(f"'{n}'" for n in cycle)


def _graph_errors(docs, errs):
    starts, edges, emits, gates = {}, {n: set() for n in docs}, {}, {}
    for name, doc in docs.items():
        starts[name] = {t for t in _event_types(_map(doc.get("schedule")).get("on")) if _literal(t)}
        for path, task in _walk(name, doc, errs):
            target = _map(_map(task.get("run")).get("workflow")).get("name")
            if isinstance(target, str) and target in docs:
                edges[name].add(target)
            if "emit" in task:
                etype = _map(_map(_map(task["emit"]).get("event")).get("with")).get("type")
                if _literal(etype):
                    emits.setdefault(name, []).append((path, etype))
            if "listen" in task and _is_decision_gate(task):
                for etype in _event_types(_map(task["listen"]).get("to")):
                    if _literal(etype):
                        gates.setdefault(etype, []).append((name, path))
    for name, found in emits.items():
        for path, etype in found:
            for other in docs:
                if etype in starts[other]:
                    edges[name].add(other)
            for other, gate_path in gates.get(etype, []):
                if other != name:
                    errs.append(
                        f"manifest: workflows.{name}: emit '{path}' type '{etype}' "
                        f"is listened on by gate '{other}:{gate_path}'"
                    )
    cycle = _cycle_error(edges)
    if cycle:
        errs.append(cycle)


# ---------------------------------------------------------------- checks


def _check_errors(checks, root):
    errs = []
    for name, cls in checks.items():
        loc = f"manifest: checks.{name}"
        if not KEBAB.fullmatch(name):
            errs.append(f"{loc}: name must be kebab-case")
        if not (isinstance(cls, str) and cls in CHECK_CLASSES):
            errs.append(f"{loc}: {cls!r} is not one of {', '.join(CHECK_CLASSES)}")
        if KEBAB.fullmatch(name) and not file_under_root(root, f"checks/{name}.py"):
            errs.append(f"{loc}: file not found under root: checks/{name}.py")
    try:
        found = sorted(os.listdir(os.path.join(root, "checks")))
    except OSError:
        found = []
    for fname in found:
        if fname.endswith(".py") and not fname.startswith("_") and fname[:-3] not in checks:
            if os.path.isfile(os.path.join(root, "checks", fname)):
                errs.append(f"manifest: checks: checks/{fname} is not listed")
    return errs


# ---------------------------------------------------------------- targets


def _target_errors(targets, catalog):
    errs = []
    for name, target in targets.items():
        loc = f"manifest: targets.{name}"
        if name not in catalog:
            errs.append(f"{loc}: unknown metric '{name}'")
        if not isinstance(target, dict):
            errs.append(f"{loc}: must be a map")
            continue
        for key in target:
            if key not in TARGET_KEYS:
                errs.append(f"{loc}: unknown key '{key}'")
        bounds = [k for k in ("at-least", "at-most") if k in target]
        if len(bounds) != 1:
            errs.append(f"{loc}: exactly one of at-least, at-most")
        elif not _number(target[bounds[0]]):
            errs.append(f"{loc}.{bounds[0]}: must be a finite number")
        if "per" in target and not (isinstance(target["per"], str) and target["per"] in PER):
            errs.append(f"{loc}.per: {target['per']!r} is not one of {', '.join(PER)}")
    return errs


# ---------------------------------------------------------------- entry point


def validate_manifest(manifest, catalog, root, *, extra_validator=None):
    """Validate a parsed manifest against the merged catalog and the org root. Never raises on a JSON value."""
    if not isinstance(manifest, dict):
        return ["manifest: must be a map"]
    bad = shape_errors(manifest)
    if bad:
        return [f"manifest: {e}" for e in bad]
    catalog = _map(catalog)
    errs = []
    for key in manifest:
        if key not in TOP_KEYS:
            errs.append(f"manifest: unknown key '{key}'")
    for key in ("owner", "namespace", "roles", "workflows", "vetoes", "checks"):
        if key not in manifest:
            errs.append(f"manifest: {key}: required")
    if "owner" in manifest and not (isinstance(manifest["owner"], str) and manifest["owner"].strip()):
        errs.append("manifest: owner: must be a non-empty string")
    if "namespace" in manifest and not (
        isinstance(manifest["namespace"], str) and NAMESPACE.fullmatch(manifest["namespace"])
    ):
        errs.append("manifest: namespace: must match the OWS namespace pattern")

    if "extra" in manifest:
        loc = "manifest: extra"
        extra_errs = validate_extra_structure(manifest["extra"], loc)
        errs += extra_errs
        if not extra_errs and extra_validator is not None:
            ctx = {"kind": "manifest", "manifest": manifest, "catalog": catalog}
            res = extra_validator(loc, manifest["extra"], ctx)
            if res:
                errs.extend(res if isinstance(res, (list, tuple)) else [res])

    roles = manifest.get("roles", {})
    if "roles" in manifest and not (isinstance(roles, dict) and roles):
        errs.append("manifest: roles: must be a non-empty map")
    errs += _role_errors(roles) if isinstance(roles, dict) else []
    if isinstance(roles, dict) and extra_validator is not None:
        for name in sorted(roles):
            role = roles[name]
            if isinstance(role, dict) and "extra" in role:
                loc = f"manifest: roles.{name}.extra"
                if not validate_extra_structure(role["extra"], loc):
                    ctx = {"kind": "role", "role": name, "manifest": manifest, "catalog": catalog}
                    res = extra_validator(loc, role["extra"], ctx)
                    if res:
                        errs.extend(res if isinstance(res, (list, tuple)) else [res])

    workflows = manifest.get("workflows", {})
    if "workflows" in manifest and not (isinstance(workflows, dict) and workflows):
        errs.append("manifest: workflows: must be a non-empty map")
    if isinstance(workflows, dict):
        errs += _entry_errors(workflows, root)
        _graph_errors(_load_workflows(workflows, root, errs), errs)

    if "checks" in manifest:
        checks = manifest["checks"]
        if isinstance(checks, dict) and checks:
            errs += _check_errors(checks, root)
        else:
            errs.append("manifest: checks: must be a non-empty map of check names")

    if "targets" in manifest:
        targets = manifest["targets"]
        if isinstance(targets, dict):
            errs += _target_errors(targets, catalog)
        else:
            errs.append("manifest: targets: must be a map")

    vetoes = manifest.get("vetoes")
    if "vetoes" in manifest and not (
        isinstance(vetoes, list) and vetoes and all(isinstance(v, str) and v.strip() for v in vetoes)
    ):
        errs.append("manifest: vetoes: must be a non-empty list of strings")
    return errs


def main(argv=None):
    parser = argparse.ArgumentParser(prog="validate_manifest.py", description="Validate an org manifest.")
    parser.add_argument("--root", required=True, help="the org root that holds workflows/")
    parser.add_argument("--catalog", action="append", required=True, metavar="FILE")
    parser.add_argument("manifest", metavar="MANIFEST")
    args = parser.parse_args(argv)
    try:
        catalog_files = [(path, load_document(path)) for path in args.catalog]
        manifest = load_document(args.manifest)
        catalog, errs = merge_catalogs(catalog_files)
        if not errs:
            errs = validate_manifest(manifest, catalog, args.root)
    except UsageError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    except LoadError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    for err in errs:
        print(f"ERROR: {err}", file=sys.stderr)
    return 1 if errs else 0


if __name__ == "__main__":
    sys.exit(main())
