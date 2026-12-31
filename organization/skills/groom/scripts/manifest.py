"""Load and validate a groom manifest (`groom-manifest/v1`).

`load_manifest(path)` parses the YAML (or JSON) file, rejects credential-shaped keys and values (the
shared `secretscan` module, over the parsed document and then every raw line, comments included),
checks the document against `schemas/manifest.schema.json` with a small validator, applies the schema
defaults, resolves relative paths against the manifest's directory and returns a `Manifest`.

Errors name the key path or line only, never a value from the file (INV-9). A missing repo root or ref
file is a warning, not an error; a warning may quote such a file path from the manifest, which has
passed the credential scan by then (and a repo root is never URL-shaped). Stdlib plus PyYAML only.
"""

from __future__ import annotations

import copy
import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

import secretscan

SCHEMA_PATH = Path(__file__).resolve().parents[1] / "schemas" / "manifest.schema.json"
UNASSIGNED = "unassigned"
DEFAULT_TRANSPORTS = {"github": ["mcp", "gh"]}  # any other profile: ["mcp"]; `gh` is GitHub only (INV-2)
MAX_BYTES = 1024 * 1024
MAX_NODES = 100_000  # YAML nodes after alias expansion; stops a billion-laughs document before it is walked
_MERGE_TAG = "tag:yaml.org,2002:merge"
_URL_SHAPED = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*://")

# Keywords the validator implements; a test fails when the schema file uses any other.
SUPPORTED_KEYWORDS = frozenset(
    {
        "type", "enum", "const", "required", "properties", "additionalProperties", "items", "minItems",
        "uniqueItems", "minLength", "minimum", "minProperties", "pattern", "anyOf", "$ref", "definitions",
    }
)
ANNOTATION_KEYWORDS = frozenset({"$id", "title", "description", "default", "x-hint"})


class ManifestError(ValueError):
    """The manifest is invalid. `errors` lists every problem; none quotes a value from the file."""

    def __init__(self, path: Any, errors: list[str]):
        self.path = str(path)
        self.errors = errors
        super().__init__(f"invalid manifest {self.path}:\n" + "\n".join(f"  - {e}" for e in errors))


@dataclass
class Manifest:
    path: Path
    data: dict[str, Any]
    warnings: list[str] = field(default_factory=list)
    missing_roots: list[str] = field(default_factory=list)
    vocabulary_candidates: list[dict[str, str]] = field(default_factory=list)


# ---- credential scan -------------------------------------------------------------------------------


def _join(path: str, key: Any) -> str:
    return f"{path}.{key}" if path else str(key)


def _key_label(key: Any) -> str:
    """A key as it may appear in an error: a secret-shaped key is never echoed."""
    return secretscan.key_label(key)


def _scan_credentials(doc: Any, text: str) -> list[str]:
    """Findings over the parsed document (key paths), else over each raw line (comments included)."""
    errors = []
    for finding in secretscan.scan_mapping(doc, strict_keys=True):
        what = "key" if finding.kind == "credential-key" or finding.path.endswith(secretscan.REDACTED_KEY) else "value"
        errors.append(f"{finding.path or '<root>'}: credential-shaped {what} (credentials never belong in a manifest)")
    if not errors:
        for number, line in enumerate(text.splitlines(), 1):
            if secretscan.scan_text(line):
                errors.append(f"line {number}: credential-shaped text (credentials never belong in a manifest)")
    return list(dict.fromkeys(errors))  # one line per place, however many patterns matched


# ---- YAML ------------------------------------------------------------------------------------------


class _DuplicateKey(Exception):
    pass


class _Loader(yaml.SafeLoader):
    """SafeLoader that rejects duplicate mapping keys (PyYAML keeps the last, hiding a second tracker)."""


def _construct_mapping(loader: _Loader, node: yaml.MappingNode, deep: bool = False) -> dict:
    seen: set = set()
    for key_node, _ in node.value:
        line = key_node.start_mark.line + 1
        if key_node.tag == _MERGE_TAG:
            raise _DuplicateKey(f"YAML merge key (<<) at line {line} is not supported")
        key = loader.construct_object(key_node, deep=True)
        try:
            marker = (type(key), key)  # True and 1 are different keys
            if marker in seen:
                raise _DuplicateKey(f"duplicate key '{_key_label(key)}' at line {line}")
            seen.add(marker)
        except TypeError:  # unhashable key: construct_mapping reports it
            pass
    return loader.construct_mapping(node, deep=deep)


_Loader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _construct_mapping)


def _expanded_size(node: yaml.Node, sizes: dict[int, int], open_nodes: set[int]) -> int:
    """Node count with every alias expanded; memoized, so a billion-laughs document costs its own size."""
    key = id(node)
    if key in sizes:
        return sizes[key]
    if key in open_nodes:
        raise _DuplicateKey(f"recursive YAML alias at line {node.start_mark.line + 1}")
    open_nodes.add(key)
    children: list = []
    if isinstance(node, yaml.SequenceNode):
        children = node.value
    elif isinstance(node, yaml.MappingNode):
        children = [n for pair in node.value for n in pair]
    total = 1
    for child in children:
        total += _expanded_size(child, sizes, open_nodes)
        if total > MAX_NODES:
            break
    open_nodes.discard(key)
    sizes[key] = total
    return total


def _load_yaml(text: str) -> Any:
    loader = _Loader(text)
    try:
        root = loader.get_single_node()
        if root is None:
            return None
        if _expanded_size(root, {}, set()) > MAX_NODES:
            raise _DuplicateKey(f"YAML alias expansion exceeds {MAX_NODES} nodes")
        return loader.construct_document(root)
    finally:
        loader.dispose()


def _parse(path: Path) -> tuple[Any, str]:
    try:
        if path.stat().st_size > MAX_BYTES:
            raise ManifestError(path, ["manifest file is larger than 1 MiB"])
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        raise ManifestError(path, [f"manifest file not readable: {path}"]) from None
    try:
        return _load_yaml(text), text
    except _DuplicateKey as exc:
        raise ManifestError(path, [str(exc)]) from None
    except yaml.YAMLError as exc:
        # PyYAML messages quote the offending line, which may hold a credential: report the position only.
        mark = getattr(exc, "problem_mark", None)
        where = f" at line {mark.line + 1}, column {mark.column + 1}" if mark else ""
        raise ManifestError(path, [f"not valid YAML{where}"]) from None


# ---- schema validation -----------------------------------------------------------------------------


def _type_name(value: Any) -> str:
    for name, ok in (("boolean", bool), ("integer", int), ("number", float), ("string", str), ("array", list),
                     ("object", dict)):
        if isinstance(value, ok):
            return name
    return "null" if value is None else type(value).__name__


def _is_type(value: Any, name: str) -> bool:
    return _type_name(value) == name


def _same(a: Any, b: Any) -> bool:
    return type(a) is type(b) and a == b  # True must not equal 1


def _deref(schema: dict, root: dict) -> dict:
    if "$ref" not in schema:
        return schema
    node: Any = root
    for part in schema["$ref"].removeprefix("#/").split("/"):
        node = node[part]
    return node


def _check(value: Any, schema: dict, path: str, errors: list[str], root: dict) -> None:
    schema = _deref(schema, root)
    where = path or "<root>"
    if "anyOf" in schema:
        branches = schema["anyOf"]
        typed = [b for b in branches if "type" in b and _is_type(value, b["type"])]
        if len(typed) == 1:
            _check(value, typed[0], path, errors, root)
        else:
            wanted = " or ".join(b["type"] for b in branches)
            errors.append(f"{where}: expected {wanted}, got {_type_name(value)}")
        return
    if "const" in schema and not _same(value, schema["const"]):
        errors.append(f"{where}: must be {json.dumps(schema['const'])}")
        return
    if "enum" in schema and not any(_same(value, e) for e in schema["enum"]):
        errors.append(f"{where}: must be one of {schema['enum']}")
        return
    wanted = schema.get("type")
    if wanted and not _is_type(value, wanted):
        hint = f" ({schema['x-hint']})" if "x-hint" in schema else ""
        errors.append(f"{where}: expected {wanted}, got {_type_name(value)}{hint}")
        return
    if isinstance(value, str):
        if len(value) < schema.get("minLength", 0):
            errors.append(f"{where}: must not be empty")
        if "pattern" in schema and not re.fullmatch(schema["pattern"], value):
            errors.append(f"{where}: does not match pattern {schema['pattern']}")
    elif isinstance(value, int) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            errors.append(f"{where}: must be at least {schema['minimum']}")
    elif isinstance(value, dict):
        for name in schema.get("required", []):
            if name not in value:
                errors.append(f"{_join(path, name)}: required field missing")
        if len(value) < schema.get("minProperties", 0):
            errors.append(f"{where}: needs at least {schema['minProperties']} field(s)")
        props = schema.get("properties", {})
        for key, val in value.items():
            if key in props:
                _check(val, props[key], _join(path, key), errors, root)
            elif schema.get("additionalProperties") is False:
                errors.append(f"{_join(path, _key_label(key))}: unknown field")
    elif isinstance(value, list):
        if len(value) < schema.get("minItems", 0):
            errors.append(f"{where}: needs at least {schema['minItems']} item(s)")
        if schema.get("uniqueItems") and len({repr(v) for v in value}) != len(value):
            errors.append(f"{where}: has duplicate entries")
        for i, val in enumerate(value):
            if "items" in schema:
                _check(val, schema["items"], f"{path}[{i}]", errors, root)


def _fill_defaults(value: Any, schema: dict, root: dict) -> None:
    schema = _deref(schema, root)
    if isinstance(value, dict):
        for name, sub in schema.get("properties", {}).items():
            if name in value:
                _fill_defaults(value[name], sub, root)
            elif "default" in sub:
                value[name] = copy.deepcopy(sub["default"])
    elif isinstance(value, list) and "items" in schema:
        for val in value:
            _fill_defaults(val, schema["items"], root)


def validate(doc: Any, schema: dict | None = None) -> list[str]:
    """Return the schema errors for `doc` (empty when valid)."""
    schema = schema or json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    errors: list[str] = []
    _check(doc, schema, "", errors, schema)
    return errors


# ---- semantic checks, normalisation ----------------------------------------------------------------


def _effective_transports(tracker: dict) -> list[str]:
    return list(tracker.get("transports") or DEFAULT_TRANSPORTS.get(tracker["profile"], ["mcp"]))


def _scope_owners(tracker: dict) -> set[str]:
    scopes = tracker["scope"] if isinstance(tracker["scope"], list) else [tracker["scope"]]
    return {s.split("/", 1)[0].lower() for s in scopes}


def _scope_errors(tracker: dict) -> list[str]:
    """A scope is one workspace or owner (INV-3): a string, or for github `owner/repo` entries of one owner."""
    scope = tracker["scope"]
    if not isinstance(scope, list):
        return []
    if tracker["profile"] != "github":
        return ["tracker.scope: must be one string for this profile; a list names several scopes (INV-3)"]
    if not all(re.fullmatch(r"[^/\s]+/[^/\s]+", s) for s in scope):
        return ["tracker.scope: a github scope list holds owner/repo entries only"]
    if len(_scope_owners(tracker)) > 1:
        return ["tracker.scope: the repos belong to more than one owner; a run addresses one scope (INV-3)"]
    return []


def _semantic_errors(doc: dict) -> list[str]:
    errors: list[str] = []
    tracker = doc["tracker"]
    errors += _scope_errors(tracker)
    for i, root in enumerate(doc["repos"]["roots"]):
        if _URL_SHAPED.match(root):
            errors.append(f"repos.roots[{i}]: must be a local path, not a URL")
    transports = _effective_transports(tracker)
    if "gh" in transports and tracker["profile"] != "github":
        errors.append("tracker.transports: 'gh' is only valid for the github profile")
    if "mcp" in transports and "server" not in tracker:
        errors.append("tracker.server: required when transports include mcp")
    seen: dict[str, int] = {}
    for i, seg in enumerate(doc.get("segments", [])):
        if seg["id"] == UNASSIGNED:
            errors.append(f"segments[{i}].id: '{UNASSIGNED}' is reserved for items matching no segment")
        elif seg["id"] in seen:
            errors.append(f"segments[{i}].id: duplicates segments[{seen[seg['id']]}].id")
        seen.setdefault(seg["id"], i)
    return errors


def _resolve(base: Path, raw: str) -> str:
    return os.path.normpath(os.path.join(base, os.path.expanduser(raw)))


def _normalise(doc: dict, base: Path) -> None:
    doc["tracker"]["transports"] = _effective_transports(doc["tracker"])
    doc["repos"]["roots"] = [_resolve(base, r) for r in doc["repos"]["roots"]]
    doc["sources"] = [
        {"front_matter": False, **({"glob": s} if isinstance(s, str) else s)} | {"read_only": True}
        for s in doc.get("sources", [])
    ]
    for src in doc["sources"]:
        src["glob"] = _resolve(base, src["glob"])
    doc["mirrors"] = [dict(m, read_only=True) for m in doc.get("mirrors", [])]
    for key, raw in doc.get("refs", {}).items():
        doc["refs"][key] = _resolve(base, raw)


def _layout_candidates(path: str, warnings: list[str]) -> list[dict[str, str]]:
    try:
        layout = json.loads(Path(path).read_text(encoding="utf-8"))
        segments = layout["segments"]
        return [
            {"id": s["id"], "name": s.get("name", s["id"])}
            for s in segments
            if isinstance(s, dict) and isinstance(s.get("id"), str)
        ]
    except (OSError, ValueError, KeyError, TypeError):
        warnings.append(f"org_layout ref could not be read as a layout with segments: {path}")
        return []


def load_manifest(path: str | os.PathLike) -> Manifest:
    path = Path(path)
    doc, text = _parse(path)
    if not isinstance(doc, dict):
        raise ManifestError(path, ["manifest must be a mapping at the top level"])
    errors = _scan_credentials(doc, text)
    if errors:  # before anything else, so the credential error is the one the user sees
        raise ManifestError(path, errors)
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    _check(doc, schema, "", errors, schema)
    if not errors:
        errors = _semantic_errors(doc)
    if errors:
        raise ManifestError(path, errors)

    _fill_defaults(doc, schema, schema)
    _normalise(doc, path.absolute().parent)

    manifest = Manifest(path=path, data=doc)
    for root in doc["repos"]["roots"]:
        if not os.path.isdir(root):
            manifest.missing_roots.append(root)
            manifest.warnings.append(f"repo root not found or not a directory: {root} (read-only for this run)")
    for key, ref in doc.get("refs", {}).items():
        if not os.path.exists(ref):
            manifest.warnings.append(f"{key} ref not found: {ref}")
        elif key == "org_layout":
            manifest.vocabulary_candidates = _layout_candidates(ref, manifest.warnings)
    return manifest


# ---- segments --------------------------------------------------------------------------------------


def _tail(repo: str) -> str:
    return repo.rsplit("/", 1)[-1]


def _segment_for(segments: list[dict], item: dict, owners: set[str]) -> str:
    repo, project, labels = item.get("repo"), item.get("project"), set(item.get("labels") or ())
    # The tail of `owner/name` counts only for an owner inside the tracker scope.
    tail = _tail(repo) if isinstance(repo, str) and "/" in repo and repo.split("/", 1)[0].lower() in owners else None
    for seg in segments:
        match = seg["match"]
        if (
            (isinstance(repo, str) and any(repo == r or tail == r for r in match.get("repos", ())))
            or (project in match.get("projects", ()) and project is not None)
            or labels & set(match.get("labels", ()))
        ):
            return seg["id"]
    return UNASSIGNED


def assign_segments(manifest: Manifest, items: list[dict]) -> tuple[dict[str, str], list[str]]:
    """Map item id to segment id. Items are dicts with `id` and optional `repo`, `project`, `labels`.

    A segment matches when any of its repos, projects or labels matches; the first declared segment
    wins. A repo entry matches the item's repo exactly or, for an `owner/name` item repo whose owner is
    in `tracker.scope`, by `name`. `labels` must be a list. Items matching no segment go to
    `unassigned`, and each one is reported in the warnings.
    """
    segments = manifest.data.get("segments", [])
    owners = _scope_owners(manifest.data["tracker"])
    assignment: dict[str, str] = {}
    warnings: list[str] = []
    for index, item in enumerate(items):
        labels = item.get("labels")
        if labels is not None and not (isinstance(labels, (list, tuple)) and all(isinstance(x, str) for x in labels)):
            raise ValueError(f"item #{index}: labels must be a list of strings")
        assignment[item["id"]] = _segment_for(segments, item, owners)
        if assignment[item["id"]] == UNASSIGNED:
            warnings.append(f"item {item['id']} matches no segment, assigned to {UNASSIGNED}")
    return assignment, warnings
