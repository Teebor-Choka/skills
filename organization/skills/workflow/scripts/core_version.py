"""Execution core identity, SemVer 2.0.0 constraint matcher, and org-core schema validators.

Standard library only (INV-2). Defines the canonical core identity (`CORE_VERSION`, `CORE_API`,
`CORE_BINS`, `ENGINE_PATHS`), shebang-normalized `engine_digest()` so host checkouts and Nix store
closures agree (AF-03 / D16), and stdlib validators matching `schemas/org-core/*.schema.json`.
"""
import dataclasses
import hashlib
import json
import os
import re
import unicodedata
from pathlib import Path

__all__ = (
    "CORE_VERSION",
    "CORE_API",
    "CORE_BINS",
    "ENGINE_PATHS",
    "FileMapError",
    "EngineIdentity",
    "SemVer",
    "parse_semver",
    "parse_constraint",
    "satisfies",
    "engine_file_map",
    "engine_digest",
    "identity",
    "validate_pack_schema",
    "validate_org_config_schema",
    "validate_org_lock_schema",
)

CORE_VERSION = "8.11.0"
CORE_API = 1
CORE_BINS = ("org-memory",)
ENGINE_PATHS = (
    "scripts",
    "contracts",
    "harness",
    "bindings",
    "bin/org-memory",
    "metrics.runtime.json",
    "metrics.memory.json",
    "collectors/runtime",
    "collectors/memory",
    "schemas/ows",
    "schemas/session",
    "schemas/org-core",
)

_WORKFLOW_DIR = Path(__file__).resolve().parent.parent

# SemVer 2.0.0 grammar (https://semver.org/spec/v2.0.0.html)
_NUM_ID = r"(?:0|[1-9][0-9]*)"
_PRE_ID = r"(?:0|[1-9][0-9]*|[0-9]*[A-Za-z-][0-9A-Za-z-]*)"
_BUILD_ID = r"[0-9A-Za-z-]+"
_SEMVER_RE = re.compile(
    rf"^(?P<major>{_NUM_ID})\.(?P<minor>{_NUM_ID})\.(?P<patch>{_NUM_ID})"
    rf"(?:-(?P<pre>{_PRE_ID}(?:\.{_PRE_ID})*))?"
    rf"(?:\+(?P<build>{_BUILD_ID}(?:\.{_BUILD_ID})*))?$"
)
_CLAUSE_RE = re.compile(r"^(>=|<=|==|!=|>|<)\s*(\S+)$")
_KEBAB_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_NS_RE = re.compile(r"^[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?$")
_SHA64_RE = re.compile(r"^[0-9a-f]{64}$")
_NIX_SHEBANG_RE = re.compile(rb"^#!\s*/nix/store/[a-z0-9]{32}-[^/\s]+/bin/([^\s]+)(.*)$")
_ENV_SHEBANG_RE = re.compile(rb"^#!\s*/usr/bin/env\s+(?:-S\s+)?([^\s]+)(.*)$")


class FileMapError(Exception):
    """An engine file map cannot be built safely."""


@dataclasses.dataclass(frozen=True)
class EngineIdentity:
    version: str
    api: int
    digest: str
    files: dict[str, bytes]


# ---------------------------------------------------------------- SemVer 2.0.0


def _pre_key(ident: str):
    if ident.isdigit():
        return (0, int(ident))
    return (1, ident)


@dataclasses.dataclass(frozen=True)
class SemVer:
    major: int
    minor: int
    patch: int
    prerelease: tuple[str, ...] = ()
    build: tuple[str, ...] = ()

    def _cmp_key(self):
        # Per SemVer 2.0.0 §11: a normal version has higher precedence than a prerelease.
        if not self.prerelease:
            return (self.major, self.minor, self.patch, 1, ())
        return (self.major, self.minor, self.patch, 0, tuple(_pre_key(p) for p in self.prerelease))

    def __eq__(self, other):
        if not isinstance(other, SemVer):
            return NotImplemented
        return self._cmp_key() == other._cmp_key()

    def __lt__(self, other):
        if not isinstance(other, SemVer):
            return NotImplemented
        return self._cmp_key() < other._cmp_key()

    def __le__(self, other):
        if not isinstance(other, SemVer):
            return NotImplemented
        return self._cmp_key() <= other._cmp_key()

    def __gt__(self, other):
        if not isinstance(other, SemVer):
            return NotImplemented
        return self._cmp_key() > other._cmp_key()

    def __ge__(self, other):
        if not isinstance(other, SemVer):
            return NotImplemented
        return self._cmp_key() >= other._cmp_key()

    def __hash__(self):
        return hash(self._cmp_key())

    def __str__(self):
        base = f"{self.major}.{self.minor}.{self.patch}"
        if self.prerelease:
            base += "-" + ".".join(self.prerelease)
        if self.build:
            base += "+" + ".".join(self.build)
        return base


def parse_semver(text: str) -> SemVer:
    """Parse a strict SemVer 2.0.0 string, raising ValueError on any malformed input."""
    if not isinstance(text, str):
        raise ValueError(f"SemVer must be a string, got {type(text).__name__}")
    m = _SEMVER_RE.fullmatch(text)
    if not m:
        raise ValueError(f"invalid SemVer 2.0.0 version: {text!r}")
    pre = tuple(m.group("pre").split(".")) if m.group("pre") else ()
    build = tuple(m.group("build").split(".")) if m.group("build") else ()
    return SemVer(int(m.group("major")), int(m.group("minor")), int(m.group("patch")), pre, build)


def parse_constraint(expr: str) -> list[tuple[str, SemVer]]:
    """Parse comma-separated SemVer constraint clauses (`>=`, `>`, `<=`, `<`, `==`, `!=`)."""
    if not isinstance(expr, str) or not expr.strip():
        raise ValueError(f"SemVer constraint must be a non-empty string, got {expr!r}")
    parts = expr.split(",")
    if len(parts) > 8:
        raise ValueError("SemVer constraint may have at most 8 comma-separated clauses")
    out: list[tuple[str, SemVer]] = []
    for raw in parts:
        clause = raw.strip()
        if not clause:
            raise ValueError(f"empty clause in SemVer constraint: {expr!r}")
        m = _CLAUSE_RE.fullmatch(clause)
        if not m:
            raise ValueError(f"invalid SemVer constraint clause {clause!r} in {expr!r}")
        op, ver_text = m.groups()
        out.append((op, parse_semver(ver_text)))
    return out


_OPS = {
    ">=": lambda a, b: a >= b,
    ">": lambda a, b: a > b,
    "<=": lambda a, b: a <= b,
    "<": lambda a, b: a < b,
    "==": lambda a, b: a == b,
    "!=": lambda a, b: a != b,
}


def satisfies(version: str, constraint: str) -> bool:
    """Return True iff `version` satisfies every clause of `constraint`. Raises ValueError on bad input."""
    v = parse_semver(version)
    clauses = parse_constraint(constraint)
    return all(_OPS[op](v, bound) for op, bound in clauses)


# ---------------------------------------------------------------- engine file map & digest


def _check_collisions(paths: list[str]) -> None:
    seen: dict[str, str] = {}
    for p in paths:
        k = unicodedata.normalize("NFC", p).casefold()
        if k in seen and seen[k] != p:
            raise FileMapError(f"{p}: paths collide case-insensitively: {seen[k]!r} and {p!r}")
        seen[k] = p


def _read_regular(full: str, rel: str, real_root: str) -> bytes:
    if os.path.islink(full):
        target = os.path.realpath(full)
        if not os.path.exists(target):
            raise FileMapError(f"{rel}: dangling symlink")
        if not (target == real_root or target.startswith(real_root + os.sep)):
            raise FileMapError(f"{rel}: symlink resolves outside engine root")
        full = target
    if not os.path.isfile(full):
        raise FileMapError(f"{rel}: not a regular file")
    with open(full, "rb") as fh:
        return fh.read()


def _collect_entry(base: str, entry: str, real_root: str, out: dict[str, bytes]) -> None:
    full = os.path.join(base, entry)
    if not os.path.lexists(full):
        return
    if os.path.islink(full) and os.path.isdir(full):
        raise FileMapError(f"{entry}: directory symlink")
    if os.path.isdir(full):
        for dirpath, dirnames, filenames in os.walk(full, followlinks=False):
            dirnames[:] = sorted(
                d for d in dirnames if d != "__pycache__" or os.path.islink(os.path.join(dirpath, d))
            )
            for d in dirnames:
                dp = os.path.join(dirpath, d)
                if os.path.islink(dp):
                    rel = os.path.relpath(dp, base).replace(os.sep, "/")
                    raise FileMapError(f"{rel}: directory symlink")
            for fn in sorted(filenames):
                if fn.endswith(".pyc"):
                    continue
                fp = os.path.join(dirpath, fn)
                rel = os.path.relpath(fp, base).replace(os.sep, "/")
                out[rel] = _read_regular(fp, rel, real_root)
    elif not entry.endswith(".pyc"):
        out[entry] = _read_regular(full, entry, real_root)


def engine_file_map(workflow_dir=None) -> dict[str, bytes]:
    """Read live bytes of every engine file under `ENGINE_PATHS`. Never cached across calls (INV-7)."""
    base = str(Path(workflow_dir).resolve() if workflow_dir is not None else _WORKFLOW_DIR)
    real_root = os.path.realpath(base)
    out: dict[str, bytes] = {}
    for entry in ENGINE_PATHS:
        _collect_entry(base, entry, real_root, out)
    _check_collisions(list(out))
    return out


def _normalize_shebang(data: bytes) -> bytes:
    """Normalize Nix-patched and portable shebangs on line 1 so host and Nix store digests match (AF-03)."""
    if not data.startswith(b"#!"):
        return data
    nl = data.find(b"\n")
    first, rest = (data, b"") if nl == -1 else (data[:nl], data[nl:])
    m = _NIX_SHEBANG_RE.match(first) or _ENV_SHEBANG_RE.match(first)
    if not m:
        return data
    prog, args = m.groups()
    return b"#!/usr/bin/env " + prog + args + rest


def engine_digest(workflow_dir=None, files: dict[str, bytes] | None = None) -> str:
    """Deterministic 64-hex SHA-256 over the sorted engine file map with shebang normalization."""
    fmap = engine_file_map(workflow_dir) if files is None else files
    h = hashlib.sha256()
    for rel in sorted(fmap):
        h.update(rel.encode("utf-8") + b"\0" + hashlib.sha256(_normalize_shebang(fmap[rel])).digest())
    return h.hexdigest()


def _read_plugin_version(workflow_dir: Path) -> str:
    plugin_json = workflow_dir.parents[1] / ".claude-plugin" / "plugin.json"
    if plugin_json.is_file():
        data = json.loads(plugin_json.read_text(encoding="utf-8"))
        ver = data.get("version")
        if isinstance(ver, str):
            parse_semver(ver)
            return ver
    return CORE_VERSION


def identity(workflow_dir=None) -> EngineIdentity:
    """Return the live `EngineIdentity` (version, api, digest, raw files) for `workflow_dir`."""
    wdir = Path(workflow_dir).resolve() if workflow_dir is not None else _WORKFLOW_DIR
    fmap = engine_file_map(wdir)
    ver = _read_plugin_version(wdir)
    return EngineIdentity(version=ver, api=CORE_API, digest=engine_digest(files=fmap), files=fmap)


# ---------------------------------------------------------------- stdlib schema validators


def _is_pos_int(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and v >= 1


def _is_nonempty_str(v) -> bool:
    return isinstance(v, str) and bool(v.strip())


def _check_extra_keys(doc: dict, allowed: set[str], loc: str, errs: list[str]) -> None:
    for k in sorted(doc):
        if k not in allowed:
            errs.append(f"{loc}: unknown key {k!r}")


def _check_required_keys(doc: dict, required: tuple[str, ...], loc: str, errs: list[str]) -> None:
    for k in required:
        if k not in doc:
            errs.append(f"{loc}: missing required key {k!r}")


def validate_pack_schema(doc) -> list[str]:
    """Validate a `pack.json` document against `org-pack/v1` (stdlib-only mirror of pack.schema.json)."""
    if not isinstance(doc, dict):
        return ["pack: must be an object"]
    errs: list[str] = []
    req = ("schema", "name", "version", "requires_core", "requires_core_api")
    opt = ("roles", "workflows", "checks", "targets", "vetoes", "catalogs", "description")
    _check_required_keys(doc, req, "pack", errs)
    _check_extra_keys(doc, set(req) | set(opt), "pack", errs)

    if "schema" in doc and doc["schema"] != "org-pack/v1":
        errs.append(f"pack.schema: must be 'org-pack/v1', got {doc['schema']!r}")
    if "name" in doc and not (isinstance(doc["name"], str) and _KEBAB_RE.fullmatch(doc["name"])):
        errs.append(f"pack.name: must be kebab-case, got {doc['name']!r}")
    if "version" in doc:
        try:
            parse_semver(doc["version"])
        except ValueError as e:
            errs.append(f"pack.version: {e}")
    if "requires_core" in doc:
        try:
            parse_constraint(doc["requires_core"])
        except ValueError as e:
            errs.append(f"pack.requires_core: {e}")
    if "requires_core_api" in doc and not _is_pos_int(doc["requires_core_api"]):
        errs.append(f"pack.requires_core_api: must be a positive integer, got {doc['requires_core_api']!r}")
    for map_key in ("roles", "workflows", "checks", "targets"):
        if map_key in doc and not isinstance(doc[map_key], dict):
            errs.append(f"pack.{map_key}: must be an object")
    for list_key in ("vetoes", "catalogs"):
        if list_key in doc:
            val = doc[list_key]
            if not isinstance(val, list) or not all(_is_nonempty_str(x) for x in val):
                errs.append(f"pack.{list_key}: must be a list of non-empty strings")
    if "description" in doc and not isinstance(doc["description"], str):
        errs.append("pack.description: must be a string")
    return errs


def validate_org_config_schema(doc) -> list[str]:
    """Validate an `org.yaml` / `org.json` document against `org-config/v1`."""
    if not isinstance(doc, dict):
        return ["org-config: must be an object"]
    errs: list[str] = []
    req = ("schema", "owner", "namespace", "packs")
    opt = ("shared_roles", "proposer_roles", "vetoes", "targets", "policies")
    _check_required_keys(doc, req, "org-config", errs)
    _check_extra_keys(doc, set(req) | set(opt), "org-config", errs)

    if "schema" in doc and doc["schema"] != "org-config/v1":
        errs.append(f"org-config.schema: must be 'org-config/v1', got {doc['schema']!r}")
    if "owner" in doc and not _is_nonempty_str(doc["owner"]):
        errs.append("org-config.owner: must be a non-empty string")
    if "namespace" in doc and not (isinstance(doc["namespace"], str) and _NS_RE.fullmatch(doc["namespace"])):
        errs.append(f"org-config.namespace: invalid namespace {doc['namespace']!r}")
    if "packs" in doc:
        packs = doc["packs"]
        if not isinstance(packs, list) or not packs:
            errs.append("org-config.packs: must be a non-empty list")
        else:
            seen_names: set[str] = set()
            for i, p in enumerate(packs):
                loc = f"org-config.packs[{i}]"
                if not isinstance(p, dict):
                    errs.append(f"{loc}: must be an object")
                    continue
                _check_required_keys(p, ("name",), loc, errs)
                _check_extra_keys(p, {"name", "path", "flake_ref", "rev"}, loc, errs)
                pname = p.get("name")
                if not (isinstance(pname, str) and _KEBAB_RE.fullmatch(pname)):
                    errs.append(f"{loc}.name: must be kebab-case")
                elif pname in seen_names:
                    errs.append(f"{loc}.name: duplicate pack {pname!r}")
                else:
                    seen_names.add(pname)
                if "path" not in p and "flake_ref" not in p:
                    errs.append(f"{loc}: must specify 'path' or 'flake_ref'")
                for k in ("path", "flake_ref", "rev"):
                    if k in p and not _is_nonempty_str(p[k]):
                        errs.append(f"{loc}.{k}: must be a non-empty string")
    if "shared_roles" in doc:
        sr = doc["shared_roles"]
        if not isinstance(sr, list) or not all(isinstance(r, str) and _KEBAB_RE.fullmatch(r) for r in sr):
            errs.append("org-config.shared_roles: must be a list of kebab-case role names")
    if "proposer_roles" in doc:
        pr = doc["proposer_roles"]
        if not isinstance(pr, dict):
            errs.append("org-config.proposer_roles: must be an object mapping role to allowed rungs")
        else:
            for r, rungs in pr.items():
                if not _KEBAB_RE.fullmatch(r):
                    errs.append(f"org-config.proposer_roles.{r}: role name must be kebab-case")
                if not (isinstance(rungs, list) and rungs and all(x in ("free", "ordinary", "protected") for x in rungs)):
                    errs.append(f"org-config.proposer_roles.{r}: rungs must be non-empty list from free|ordinary|protected")
    if "vetoes" in doc:
        v = doc["vetoes"]
        if not isinstance(v, list) or not all(_is_nonempty_str(x) for x in v):
            errs.append("org-config.vetoes: must be a list of non-empty strings")
    for k in ("targets", "policies"):
        if k in doc and not isinstance(doc[k], dict):
            errs.append(f"org-config.{k}: must be an object")
    return errs


def validate_org_lock_schema(doc) -> list[str]:
    """Validate an `org.lock.json` document against `org-lock/v1`."""
    if not isinstance(doc, dict):
        return ["org-lock: must be an object"]
    errs: list[str] = []
    req = ("schema", "core", "org", "packs")
    _check_required_keys(doc, req, "org-lock", errs)
    _check_extra_keys(doc, set(req), "org-lock", errs)

    if "schema" in doc and doc["schema"] != "org-lock/v1":
        errs.append(f"org-lock.schema: must be 'org-lock/v1', got {doc['schema']!r}")
    core = doc.get("core")
    if "core" in doc:
        if not isinstance(core, dict):
            errs.append("org-lock.core: must be an object")
        else:
            _check_required_keys(core, ("version", "api", "engine_digest"), "org-lock.core", errs)
            _check_extra_keys(core, {"version", "api", "engine_digest"}, "org-lock.core", errs)
            if "version" in core:
                try:
                    parse_semver(core["version"])
                except ValueError as e:
                    errs.append(f"org-lock.core.version: {e}")
            if "api" in core and not _is_pos_int(core["api"]):
                errs.append("org-lock.core.api: must be a positive integer")
            if "engine_digest" in core and not (isinstance(core["engine_digest"], str) and _SHA64_RE.fullmatch(core["engine_digest"])):
                errs.append("org-lock.core.engine_digest: must be 64 lowercase hex chars")
    org = doc.get("org")
    if "org" in doc:
        if not isinstance(org, dict):
            errs.append("org-lock.org: must be an object")
        else:
            _check_required_keys(org, ("owner", "namespace"), "org-lock.org", errs)
            _check_extra_keys(org, {"owner", "namespace"}, "org-lock.org", errs)
            if "owner" in org and not _is_nonempty_str(org["owner"]):
                errs.append("org-lock.org.owner: must be a non-empty string")
            if "namespace" in org and not (isinstance(org["namespace"], str) and _NS_RE.fullmatch(org["namespace"])):
                errs.append("org-lock.org.namespace: invalid namespace")
    packs = doc.get("packs")
    if "packs" in doc:
        if not isinstance(packs, dict) or not packs:
            errs.append("org-lock.packs: must be a non-empty object")
        else:
            p_req = ("version", "requires_core", "requires_core_api", "source", "rev", "sha256", "workflows")
            for pname, p in sorted(packs.items()):
                loc = f"org-lock.packs.{pname}"
                if not _KEBAB_RE.fullmatch(pname):
                    errs.append(f"{loc}: pack name must be kebab-case")
                if not isinstance(p, dict):
                    errs.append(f"{loc}: must be an object")
                    continue
                _check_required_keys(p, p_req, loc, errs)
                _check_extra_keys(p, set(p_req), loc, errs)
                if "version" in p:
                    try:
                        parse_semver(p["version"])
                    except ValueError as e:
                        errs.append(f"{loc}.version: {e}")
                if "requires_core" in p:
                    try:
                        parse_constraint(p["requires_core"])
                    except ValueError as e:
                        errs.append(f"{loc}.requires_core: {e}")
                if "requires_core_api" in p and not _is_pos_int(p["requires_core_api"]):
                    errs.append(f"{loc}.requires_core_api: must be a positive integer")
                for sk in ("source", "rev"):
                    if sk in p and not _is_nonempty_str(p[sk]):
                        errs.append(f"{loc}.{sk}: must be a non-empty string")
                if "sha256" in p and not (isinstance(p["sha256"], str) and _SHA64_RE.fullmatch(p["sha256"])):
                    errs.append(f"{loc}.sha256: must be 64 lowercase hex chars")
                if "workflows" in p:
                    wfs = p["workflows"]
                    if not isinstance(wfs, dict) or not all(
                        isinstance(k, str) and _KEBAB_RE.fullmatch(k) and _is_nonempty_str(v)
                        for k, v in wfs.items()
                    ):
                        errs.append(f"{loc}.workflows: must map kebab-case workflow names to non-empty version strings")
    return errs
