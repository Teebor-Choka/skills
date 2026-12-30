"""Workflow pack compiler (`org assemble` and `org validate-pack`) for organization execution core.

Compiles an `org.yaml` / `org.json` (`org-config/v1`) and one or more versioned workflow packs (`org-pack/v1`)
into a flat, deterministic, immutable org root containing `manifest.json`, `org.lock.json`, core runtime/memory
catalogs and collectors, and all validated pack assets.

Fail-closed guarantees:
- Refuses any schema violation, core version/API mismatch, symlink or path escape, `CORE_BINS` shadow,
  `checks/_lib.py` shadow, unauthorized role `rungs`, workflow/check/bin/metric/craft/asset collision,
  conflicting role definitions, lowered floor, or untyped escalation BEFORE mutating `--out`.
- Zero wall-clock timestamps and deterministic JSON (`sort_keys=True`) so CLI and Nix `mkOrgRoot` produce
  byte-for-byte identical outputs (AF-03 / D16).
- Same-filesystem atomic staging + crash-safe `--replace` / `--link` publication (AF-10).
"""
import hashlib
import json
import os
import secrets
import shutil
import stat
import sys
import tempfile
import unicodedata
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import core_version as cv  # noqa: E402
import crafts  # noqa: E402
import interpreter as it  # noqa: E402
import metric_collectors as mc  # noqa: E402
import org_runtime as ort  # noqa: E402
import validate_catalog as vc  # noqa: E402
import validate_manifest as vman  # noqa: E402

__all__ = (
    "AssemblyError",
    "UsageError",
    "CORE_CATALOGS",
    "CORE_COLLECTOR_DIRS",
    "PACK_ASSET_DIRS",
    "validate_pack",
    "assemble",
)

CORE_CATALOGS = ("metrics.runtime.json", "metrics.memory.json")
CORE_COLLECTOR_DIRS = ("collectors/runtime", "collectors/memory")
PACK_ASSET_DIRS = ("workflows", "briefs", "criteria", "schemas", "collectors", "checks", "bin", "crafts")
_MAX_FILE_BYTES = 16 * 1024 * 1024


class AssemblyError(Exception):
    """Fail-closed validation, collision, privilege, or publish error (CLI exit 1)."""


class UsageError(Exception):
    """Malformed CLI flag or argument syntax (CLI exit 2)."""


class _ValidationHost:
    """Minimal read-only host for `Interpreter.refusals` during assembly validation."""

    def __init__(self, root):
        self.root = os.path.realpath(str(root))

    def change(self):
        return {"head": None, "worktree": self.root}


def _safe_rel_path(rel: str, loc: str) -> str:
    if not isinstance(rel, str) or not rel or rel.startswith("/") or "\\" in rel:
        raise AssemblyError(f"{loc}: invalid relative path {rel!r}")
    parts = rel.split("/")
    if any(p in ("", ".", "..") for p in parts):
        raise AssemblyError(f"{loc}: path escape or empty segment in {rel!r}")
    return rel


def _read_regular_nofollow(path: Path, loc: str) -> tuple[bytes, int]:
    """Read a regular file strictly with O_NOFOLLOW; return `(bytes, normalized_mode)`."""
    flags = os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
    try:
        fd = os.open(str(path), flags)
    except OSError as e:
        if os.path.islink(path):
            raise AssemblyError(f"{loc}: symlink is refused") from None
        raise AssemblyError(f"{loc}: cannot open ({e.strerror})") from None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise AssemblyError(f"{loc}: not a regular file")
        data = b""
        while len(data) <= _MAX_FILE_BYTES:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            data += chunk
        if len(data) > _MAX_FILE_BYTES:
            raise AssemblyError(f"{loc}: file exceeds {_MAX_FILE_BYTES} bytes")
        mode = 0o755 if (st.st_mode & 0o111) else 0o644
        return data, mode
    finally:
        os.close(fd)


def _walk_dir_nofollow(root: Path, rel_dir: str, loc_prefix: str) -> tuple[dict[str, bytes], dict[str, int]]:
    """Collect regular files under `root / rel_dir`, refusing any symlink anywhere in the subtree."""
    target = root / rel_dir
    if not os.path.lexists(target):
        return {}, {}
    if os.path.islink(target):
        raise AssemblyError(f"{loc_prefix}{rel_dir}: directory symlink is refused")
    if not target.is_dir():
        raise AssemblyError(f"{loc_prefix}{rel_dir}: expected a directory")
    files: dict[str, bytes] = {}
    modes: dict[str, int] = {}
    for dirpath, dirnames, filenames in os.walk(str(target), followlinks=False):
        dirnames[:] = sorted(d for d in dirnames if d != "__pycache__" or os.path.islink(os.path.join(dirpath, d)))
        for d in dirnames:
            dp = Path(dirpath) / d
            if dp.is_symlink():
                rel = dp.relative_to(root).as_posix()
                raise AssemblyError(f"{loc_prefix}{rel}: directory symlink is refused")
        for fn in sorted(filenames):
            if fn.endswith(".pyc"):
                continue
            fp = Path(dirpath) / fn
            rel = fp.relative_to(root).as_posix()
            data, mode = _read_regular_nofollow(fp, f"{loc_prefix}{rel}")
            files[rel] = data
            modes[rel] = mode
    return files, modes


def _validate_pack_role_extras(roles: dict, pack_name: str) -> None:
    """Validate `roles.<r>.extra` keys and types standalone (even before cross-pack shared role merge)."""
    if not isinstance(roles, dict):
        return
    for rname, rdef in sorted(roles.items()):
        if not isinstance(rdef, dict) or "extra" not in rdef:
            continue
        extra = rdef["extra"]
        loc = f"pack '{pack_name}': roles.{rname}.extra"
        if not isinstance(extra, dict):
            raise AssemblyError(f"{loc}: must be an object")
        for k in sorted(extra):
            if k not in ("sees", "isolated-context"):
                raise AssemblyError(f"{loc}.{k}: unknown key {k!r}")
        if "isolated-context" in extra and not isinstance(extra["isolated-context"], bool):
            raise AssemblyError(f"{loc}.isolated-context: must be a boolean")
        if "sees" in extra:
            sees = extra["sees"]
            if not isinstance(sees, list) or not all(isinstance(s, str) and s for s in sees):
                raise AssemblyError(f"{loc}.sees: must be a list of non-empty role names")
            if "owner" in sees:
                raise AssemblyError(f"{loc}.sees: 'owner' is not allowed")
            if len(set(sees)) != len(sees):
                raise AssemblyError(f"{loc}.sees: duplicate role name")


def _core_assets(engine_dir=None) -> tuple[dict[str, bytes], dict[str, int]]:
    """Load core's built-in runtime/memory catalogs and collectors from `engine_dir`."""
    base = Path(engine_dir).resolve() if engine_dir is not None else cv._WORKFLOW_DIR
    files: dict[str, bytes] = {}
    modes: dict[str, int] = {}
    for cat in CORE_CATALOGS:
        cp = base / cat
        if cp.is_file():
            data, mode = _read_regular_nofollow(cp, f"<core>/{cat}")
            files[cat] = data
            modes[cat] = mode
    for cdir in CORE_COLLECTOR_DIRS:
        sub_f, sub_m = _walk_dir_nofollow(base, cdir, "<core>/")
        files.update(sub_f)
        modes.update(sub_m)
    return files, modes


def _pack_digest(pack_json_bytes: bytes, files: dict[str, bytes], modes: dict[str, int]) -> str:
    h = hashlib.sha256()
    h.update(b"pack.json\0" + b"0644\0" + hashlib.sha256(pack_json_bytes).digest())
    for rel in sorted(files):
        m = f"{modes.get(rel, 0o644):04o}".encode("ascii")
        h.update(rel.encode("utf-8") + b"\0" + m + b"\0" + hashlib.sha256(files[rel]).digest())
    return h.hexdigest()


def validate_pack(pack_dir, *, engine_dir=None, core_version=None, core_api=None) -> dict:
    """Validate one standalone workflow pack directory (`org-pack/v1`). Raises `AssemblyError` on failure."""
    pdir = Path(pack_dir)
    if not pdir.exists() or not pdir.is_dir():
        raise AssemblyError(f"{pack_dir}: pack path is not a directory")
    if pdir.is_symlink():
        pdir = pdir.resolve()

    pack_json_path = pdir / "pack.json"
    pack_bytes, _ = _read_regular_nofollow(pack_json_path, f"{pdir.name}/pack.json")
    try:
        doc = json.loads(pack_bytes.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as e:
        raise AssemblyError(f"{pack_json_path}: invalid UTF-8 JSON ({e})") from None

    schema_errs = cv.validate_pack_schema(doc)
    if schema_errs:
        raise AssemblyError(f"{pack_json_path}: {schema_errs[0]}")

    pname = doc["name"]
    ident = cv.identity(engine_dir)
    live_ver = core_version if core_version is not None else ident.version
    live_api = core_api if core_api is not None else ident.api

    if doc["requires_core_api"] != live_api:
        raise AssemblyError(
            f"pack '{pname}': requires_core_api {doc['requires_core_api']} does not match running core_api {live_api}"
        )
    if not cv.satisfies(live_ver, doc["requires_core"]):
        raise AssemblyError(
            f"pack '{pname}': requires_core '{doc['requires_core']}' is not satisfied by core version '{live_ver}'"
        )

    _validate_pack_role_extras(doc.get("roles") or {}, pname)

    files: dict[str, bytes] = {}
    modes: dict[str, int] = {}
    for asset_dir in PACK_ASSET_DIRS:
        sub_f, sub_m = _walk_dir_nofollow(pdir, asset_dir, f"pack '{pname}': ")
        files.update(sub_f)
        modes.update(sub_m)

    # Refuse forbidden shadows inside packs (`AF-04`, `INV-8`), case-insensitively for APFS/macOS safety.
    core_bins_cf = {unicodedata.normalize("NFC", b).casefold() for b in cv.CORE_BINS}
    for rel in sorted(files):
        rel_cf = unicodedata.normalize("NFC", rel).casefold()
        if rel_cf.startswith("bin/"):
            cmd = rel[len("bin/"):]
            if "/" in cmd:
                raise AssemblyError(f"pack '{pname}': {rel}: nested paths under bin/ are not allowed")
            if unicodedata.normalize("NFC", cmd).casefold() in core_bins_cf:
                raise AssemblyError(f"pack '{pname}': {rel}: cannot shadow core binary '{cmd}'")
        elif rel_cf == "checks/_lib.py":
            raise AssemblyError(f"pack '{pname}': {rel}: cannot shadow engine check SDK '_lib.py'")

    # Load declared catalogs (or any metrics*.{json,yaml,yml} at pack root).
    declared_cats = list(doc.get("catalogs") or [])
    for c in declared_cats:
        _safe_rel_path(c, f"pack '{pname}': catalogs")
    catalog_names = declared_cats
    if not catalog_names:
        catalog_names = sorted(
            p.name for p in pdir.iterdir()
            if p.name.startswith("metrics") and p.suffix in (".json", ".yaml", ".yml")
        )
    catalog_files: dict[str, bytes] = {}
    for cname in catalog_names:
        data, mode = _read_regular_nofollow(pdir / cname, f"pack '{pname}': {cname}")
        catalog_files[cname] = data
        files[cname] = data
        modes[cname] = mode

    # Validate catalogs and workflows inside an isolated temp dir with core collectors available.
    core_f, _ = _core_assets(engine_dir)
    wf_versions: dict[str, str] = {}
    parsed_catalogs: list[tuple[str, dict]] = []
    with tempfile.TemporaryDirectory(prefix="org-vpack-") as tmp:
        tmp_path = Path(tmp)
        for rel, data in {**core_f, **files}.items():
            dst = tmp_path / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(data)

        if catalog_files:
            try:
                cat_docs = [(n, vc.load_document(str(tmp_path / n))) for n in sorted(catalog_files)]
            except (vc.LoadError, vc.UsageError) as e:
                raise AssemblyError(f"pack '{pname}': catalog load failed: {getattr(e, 'msg', e)}") from None
            _, cerrs = vc.merge_catalogs(cat_docs)
            cerrs = cerrs or vc.validate_catalog(cat_docs, tmp, extra_validator=mc.catalog_extra_validator)
            if cerrs:
                raise AssemblyError(f"pack '{pname}': catalog: {cerrs[0]}")
            parsed_catalogs = cat_docs

        # Validate every declared workflow file exists, loads cleanly, satisfies subset/escalation/floor checks.
        workflows_decl = doc.get("workflows") or {}
        if not isinstance(workflows_decl, dict):
            raise AssemblyError(f"pack '{pname}': workflows must be an object")
        for wname, wentry in sorted(workflows_decl.items()):
            if not isinstance(wentry, dict) or not isinstance(wentry.get("path"), str):
                raise AssemblyError(f"pack '{pname}': workflows.{wname}: missing string 'path'")
            wrel = _safe_rel_path(wentry["path"], f"pack '{pname}': workflows.{wname}.path")
            if wrel not in files:
                raise AssemblyError(f"pack '{pname}': workflows.{wname}: file '{wrel}' not found in pack")
            try:
                wdoc = vc.load_document(str(tmp_path / wrel))
            except (vc.LoadError, vc.UsageError) as e:
                raise AssemblyError(f"pack '{pname}': {wrel}: {getattr(e, 'msg', e)}") from None
            sub_errs = it._subset_errors(wdoc)
            if sub_errs:
                raise AssemblyError(f"pack '{pname}': {wrel}: {sub_errs[0]}")
            esc_errs = it._escalation_errors(wdoc, manifest={"roles": doc.get("roles") or {}})
            if esc_errs:
                raise AssemblyError(f"pack '{pname}': {wrel}: {esc_errs[0]}")
            walked = list(it._walk(wdoc.get("do", [])))
            task_by_path = {p: t for p, t in walked}
            task_by_name = {}
            for p, t in walked:
                task_by_name.setdefault(p.rsplit("/", 1)[-1], t)
            for fl in wentry.get("floors") or []:
                fl_task = task_by_name.get(fl) or task_by_path.get(fl)
                if fl_task is None:
                    raise AssemblyError(f"pack '{pname}': workflows.{wname}: declared floor '{fl}' not found in workflow")
                if not (((fl_task.get("metadata") or {}).get("org") or {}).get("floor") is True):
                    raise AssemblyError(f"pack '{pname}': workflows.{wname}: declared floor '{fl}' does not set floor: true")
            ver = ((wdoc.get("document") or {}).get("version")) if isinstance(wdoc, dict) else None
            wf_versions[wname] = str(ver) if ver else doc["version"]

    # Validate crafts inside pack if crafts/ is present.
    pack_crafts_lock = None
    if any(k.startswith("crafts/") for k in files):
        try:
            pack_crafts_lock = crafts.load_lock(files=files)
            for cname, entry in sorted(pack_crafts_lock.items()):
                crafts._craft_bytes(cname, entry, files=files)
        except crafts.CraftError as e:
            raise AssemblyError(f"pack '{pname}': {e}") from None

    # Asset files excluding root catalogs (catalogs are merged into metrics.<pack>.json).
    asset_files = {k: v for k, v in files.items() if k not in catalog_files}
    asset_modes = {k: modes[k] for k in asset_files}

    return {
        "name": pname,
        "version": doc["version"],
        "requires_core": doc["requires_core"],
        "requires_core_api": doc["requires_core_api"],
        "sha256": _pack_digest(pack_bytes, files, modes),
        "doc": doc,
        "workflows": wf_versions,
        "catalogs": parsed_catalogs,
        "files": asset_files,
        "modes": asset_modes,
        "crafts_lock": pack_crafts_lock,
    }


def _materialize_tree(stage: Path, files: dict[str, bytes], modes: dict[str, int]) -> None:
    for rel in sorted(files):
        dst = stage / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(files[rel])
        os.chmod(dst, modes.get(rel, 0o644))


def assemble(
    config_path,
    out_dir,
    *,
    pack_overrides=None,
    rev_overrides=None,
    replace=False,
    link=False,
    engine_dir=None,
    core_version=None,
    core_api=None,
    _before_swap=None,
) -> dict:
    """Compile `config_path` (`org-config/v1`) and its packs into `out_dir` atomically. Returns `org.lock.json` dict."""
    if replace and link:
        raise UsageError("--replace and --link are mutually exclusive")

    cfg_path = Path(config_path)
    if not cfg_path.is_file():
        raise AssemblyError(f"{config_path}: config file not found")
    try:
        cfg = vc.load_document(str(cfg_path))
    except (vc.LoadError, vc.UsageError) as e:
        raise AssemblyError(f"{config_path}: {getattr(e, 'msg', e)}") from None

    cfg_errs = cv.validate_org_config_schema(cfg)
    if cfg_errs:
        raise AssemblyError(f"{config_path}: {cfg_errs[0]}")

    pack_overrides = dict(pack_overrides or {})
    rev_overrides = dict(rev_overrides or {})
    declared_names = {p["name"] for p in cfg["packs"]}
    for k in sorted(pack_overrides):
        if k not in declared_names:
            raise AssemblyError(f"--pack '{k}': pack is not listed in {config_path}")
    for k in sorted(rev_overrides):
        if k not in declared_names:
            raise AssemblyError(f"--rev '{k}': pack is not listed in {config_path}")

    ident = cv.identity(engine_dir)
    live_ver = core_version if core_version is not None else ident.version
    live_api = core_api if core_api is not None else ident.api

    # 1. Validate every pack before merging.
    validated_packs: list[tuple[dict, dict]] = []
    for pentry in cfg["packs"]:
        pname = pentry["name"]
        if pname in pack_overrides:
            pdir = Path(pack_overrides[pname])
        elif "path" in pentry:
            raw_p = Path(pentry["path"])
            pdir = raw_p if raw_p.is_absolute() else (cfg_path.parent / raw_p)
        else:
            raise AssemblyError(
                f"pack '{pname}': flake_ref '{pentry.get('flake_ref')}' requires --pack {pname}=DIR"
            )
        vpack = validate_pack(pdir, engine_dir=engine_dir, core_version=live_ver, core_api=live_api)
        if vpack["name"] != pname:
            raise AssemblyError(
                f"pack '{pname}': pack.json declares name '{vpack['name']}' (expected '{pname}')"
            )
        validated_packs.append((pentry, vpack))

    # 2. Seed merged tree with core catalogs and collectors.
    merged_files, merged_modes = _core_assets(engine_dir)
    path_owner: dict[str, str] = {rel: "<core>" for rel in merged_files}
    metric_owner: dict[str, str] = {}
    for cat_name in CORE_CATALOGS:
        if cat_name in merged_files:
            cat_data = json.loads(merged_files[cat_name].decode("utf-8"))
            for mname in cat_data:
                metric_owner[mname] = "<core>"

    # 3. Merge roles, workflows, checks, targets, vetoes, catalogs, crafts, and assets fail-closed.
    shared_roles = set(cfg.get("shared_roles") or ())
    proposer_roles = cfg.get("proposer_roles") or {}
    cfg_policies = cfg.get("policies") or {}

    merged_roles: dict[str, dict] = {}
    role_owner: dict[str, str] = {}
    merged_workflows: dict[str, dict] = {}
    wf_owner: dict[str, str] = {}
    merged_checks: dict[str, str] = {}
    chk_owner: dict[str, str] = {}
    merged_targets: dict[str, dict] = {}
    target_owner: dict[str, str] = {}
    merged_vetoes: list[str] = list(cfg.get("vetoes") or [])
    merged_crafts: dict[str, dict] = {}
    craft_owner: dict[str, str] = {}

    for pentry, vpack in validated_packs:
        pname = vpack["name"]
        pdoc = vpack["doc"]

        # Roles (with proposer_roles privilege boundary, AF-11)
        for rname, rdef in sorted((pdoc.get("roles") or {}).items()):
            if not isinstance(rdef, dict):
                raise AssemblyError(f"pack '{pname}': roles.{rname}: must be an object")
            if "rungs" in rdef:
                if rname not in proposer_roles:
                    raise AssemblyError(
                        f"pack '{pname}': role '{rname}' declares rungs {rdef['rungs']!r} but is not in org.yaml proposer_roles"
                    )
                allowed_rungs = set(proposer_roles[rname])
                if not isinstance(rdef["rungs"], list) or "frozen" in rdef["rungs"] or not (set(rdef["rungs"]) <= allowed_rungs):
                    raise AssemblyError(
                        f"pack '{pname}': role '{rname}' rungs {rdef['rungs']!r} exceed org.yaml proposer_roles {sorted(allowed_rungs)!r}"
                    )
            if rname in merged_roles:
                if merged_roles[rname] != rdef:
                    raise AssemblyError(
                        f"role '{rname}' conflict between packs '{role_owner[rname]}' and '{pname}'"
                    )
                if rname not in shared_roles:
                    raise AssemblyError(
                        f"role '{rname}' collision between packs '{role_owner[rname]}' and '{pname}' "
                        "(add to org.yaml shared_roles to share an identical definition)"
                    )
            else:
                merged_roles[rname] = dict(rdef)
                role_owner[rname] = pname

        # Workflows
        for wname, wentry in sorted((pdoc.get("workflows") or {}).items()):
            if wname in merged_workflows:
                raise AssemblyError(
                    f"workflow '{wname}' collision between packs '{wf_owner[wname]}' and '{pname}'"
                )
            entry = dict(wentry)
            if wname in cfg_policies:
                entry["policy"] = cfg_policies[wname]
            merged_workflows[wname] = entry
            wf_owner[wname] = pname

        # Checks
        for cname, ckind in sorted((pdoc.get("checks") or {}).items()):
            if cname in merged_checks:
                raise AssemblyError(
                    f"check '{cname}' collision between packs '{chk_owner[cname]}' and '{pname}'"
                )
            merged_checks[cname] = ckind
            chk_owner[cname] = pname

        # Targets
        for tname, tdef in sorted((pdoc.get("targets") or {}).items()):
            if tname in merged_targets:
                raise AssemblyError(
                    f"target '{tname}' collision between packs '{target_owner[tname]}' and '{pname}'"
                )
            merged_targets[tname] = tdef
            target_owner[tname] = pname

        # Vetoes
        for v in pdoc.get("vetoes") or []:
            if v not in merged_vetoes:
                merged_vetoes.append(v)

        # Catalogs -> emit deterministically as metrics.<pack>.json while checking metric collisions across all packs+core
        pack_metrics: dict[str, dict] = {}
        for _, cdoc in vpack["catalogs"]:
            for mname, mdef in sorted(cdoc.items()):
                if mname in metric_owner:
                    raise AssemblyError(
                        f"metric '{mname}' collision between '{metric_owner[mname]}' and '{pname}'"
                    )
                if mname in pack_metrics:
                    raise AssemblyError(f"pack '{pname}': duplicate metric '{mname}'")
                metric_owner[mname] = pname
                pack_metrics[mname] = mdef
        if pack_metrics:
            cat_rel = f"metrics.{pname}.json"
            if cat_rel in path_owner:
                raise AssemblyError(
                    f"path '{cat_rel}' collision between '{path_owner[cat_rel]}' and '{pname}'"
                )
            merged_files[cat_rel] = (json.dumps(pack_metrics, sort_keys=True, indent=2) + "\n").encode("utf-8")
            merged_modes[cat_rel] = 0o644
            path_owner[cat_rel] = pname

        # Crafts lock entries
        if vpack["crafts_lock"]:
            for cr_name, cr_entry in sorted(vpack["crafts_lock"].items()):
                if cr_name in merged_crafts:
                    raise AssemblyError(
                        f"craft '{cr_name}' collision between packs '{craft_owner[cr_name]}' and '{pname}'"
                    )
                merged_crafts[cr_name] = cr_entry
                craft_owner[cr_name] = pname

        # Asset files (excluding individual pack crafts.lock.json, which is merged below)
        for rel, data in sorted(vpack["files"].items()):
            if rel == f"crafts/{crafts.LOCK_NAME}":
                continue
            if rel in path_owner:
                raise AssemblyError(
                    f"path '{rel}' collision between '{path_owner[rel]}' and '{pname}'"
                )
            merged_files[rel] = data
            merged_modes[rel] = vpack["modes"].get(rel, 0o644)
            path_owner[rel] = pname

    # Apply org.yaml proposer_roles rungs & targets overrides
    for rname, rungs in sorted(proposer_roles.items()):
        if rname in merged_roles and "rungs" not in merged_roles[rname]:
            merged_roles[rname]["rungs"] = list(rungs)
    for tname, tdef in sorted((cfg.get("targets") or {}).items()):
        merged_targets[tname] = tdef

    if merged_crafts:
        lock_rel = f"crafts/{crafts.LOCK_NAME}"
        lock_payload = {"crafts": [merged_crafts[k] for k in sorted(merged_crafts)]}
        merged_files[lock_rel] = (json.dumps(lock_payload, sort_keys=True, indent=2) + "\n").encode("utf-8")
        merged_modes[lock_rel] = 0o644

    # Build deterministic manifest.json
    manifest_doc: dict = {
        "owner": cfg["owner"],
        "namespace": cfg["namespace"],
        "roles": merged_roles,
        "workflows": merged_workflows,
        "vetoes": merged_vetoes,
    }
    if merged_checks:
        manifest_doc["checks"] = merged_checks
    if merged_targets:
        manifest_doc["targets"] = merged_targets
    merged_files["manifest.json"] = (json.dumps(manifest_doc, sort_keys=True, indent=2) + "\n").encode("utf-8")
    merged_modes["manifest.json"] = 0o644

    # Build deterministic org.lock.json (ZERO timestamps, sort_keys=True)
    lock_packs = {}
    for pentry, vpack in validated_packs:
        pname = vpack["name"]
        rev = rev_overrides.get(pname) or pentry.get("rev") or "local"
        source = pentry.get("flake_ref") or pentry.get("path") or "local"
        lock_packs[pname] = {
            "requires_core": vpack["requires_core"],
            "requires_core_api": vpack["requires_core_api"],
            "rev": rev,
            "sha256": vpack["sha256"],
            "source": source,
            "version": vpack["version"],
            "workflows": dict(sorted(vpack["workflows"].items())),
        }
    lock_doc = {
        "core": {
            "api": live_api,
            "engine_digest": ident.digest,
            "version": live_ver,
        },
        "org": {
            "namespace": cfg["namespace"],
            "owner": cfg["owner"],
        },
        "packs": lock_packs,
        "schema": "org-lock/v1",
    }
    lock_schema_errs = cv.validate_org_lock_schema(lock_doc)
    if lock_schema_errs:
        raise AssemblyError(f"org.lock.json: {lock_schema_errs[0]}")
    lock_bytes = (json.dumps(lock_doc, sort_keys=True, indent=2) + "\n").encode("utf-8")
    merged_files["org.lock.json"] = lock_bytes
    merged_modes["org.lock.json"] = 0o644

    try:
        ort.check_collisions(list(merged_files))
    except ort.FileMapError as e:
        raise AssemblyError(str(e)) from None

    # 4. Stage on the SAME filesystem as out_dir and validate end-to-end before publish (AF-10).
    out_path = Path(os.path.abspath(str(out_dir)))
    if not replace and not link and os.path.lexists(out_path):
        raise AssemblyError(f"{out_path}: output already exists (pass --replace or --link)")
    if link and os.path.lexists(out_path) and not os.path.islink(out_path):
        raise AssemblyError(f"{out_path}: --link target exists and is not a symlink")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    cross_fs = False
    try:
        stage = Path(tempfile.mkdtemp(prefix=".assemble-", dir=str(out_path.parent)))
    except PermissionError:
        if replace or link:
            raise AssemblyError(f"{out_path.parent}: parent directory is not writable for atomic staging") from None
        stage = Path(tempfile.mkdtemp(prefix=".assemble-"))
        cross_fs = True
    os.chmod(stage, 0o755)
    try:
        _materialize_tree(stage, merged_files, merged_modes)

        # Full runtime-parity validation over staged root.
        staged_map = ort.build_file_map(stage)
        cat_files = sorted(n for n in staged_map if n.startswith("metrics") and ort.ROOT_FILE.fullmatch(n))
        cat_docs = [(n, vc.load_document(str(stage / n))) for n in cat_files]
        catalog, cerrs = vc.merge_catalogs(cat_docs)
        cerrs = cerrs or vc.validate_catalog(cat_docs, str(stage), extra_validator=mc.catalog_extra_validator)
        if cerrs:
            raise AssemblyError(f"assembled catalog: {cerrs[0]}")
        merrs = vman.validate_manifest(manifest_doc, catalog, str(stage), extra_validator=ort.manifest_extra_validator)
        if merrs:
            raise AssemblyError(f"assembled manifest: {merrs[0]}")
        craft_errs = crafts.check_files(staged_map)
        if craft_errs:
            raise AssemblyError(f"assembled crafts: {craft_errs[0]}")
        workflows = {}
        for wname, wentry in sorted(manifest_doc["workflows"].items()):
            workflows[wname] = vc.load_document(str(stage / wentry["path"]))
        interp = it.Interpreter(workflows, _ValidationHost(stage), catalog=catalog, manifest=manifest_doc)
        for wname in sorted(workflows):
            refs = interp.refusals(wname)
            if refs:
                raise AssemblyError(refs[0])

        # 5. Atomic publish.
        if _before_swap is not None:
            _before_swap()

        if link:
            tree_digest = hashlib.sha256(lock_bytes).hexdigest()[:16]
            target = out_path.parent / f".{out_path.name}-{tree_digest}"
            created_target = False
            if target.exists():
                shutil.rmtree(stage)
            else:
                os.rename(stage, target)
                created_target = True
            tmp_link = out_path.parent / f".assemble-link-{os.getpid()}-{secrets.token_hex(4)}"
            os.symlink(target.name, tmp_link)
            try:
                os.replace(tmp_link, out_path)
            except BaseException:
                if os.path.lexists(tmp_link):
                    os.unlink(tmp_link)
                if created_target and os.path.lexists(target):
                    shutil.rmtree(target, ignore_errors=True)
                raise
        elif replace and os.path.lexists(out_path):
            backup = out_path.parent / f".assemble-old-{os.getpid()}-{secrets.token_hex(4)}"
            os.rename(out_path, backup)
            try:
                os.rename(stage, out_path)
            except BaseException:
                os.rename(backup, out_path)
                raise
            if os.path.islink(backup) or os.path.isfile(backup):
                os.unlink(backup)
            else:
                shutil.rmtree(backup)
        elif cross_fs:
            shutil.copytree(stage, out_path)
        else:
            os.rename(stage, out_path)
    finally:
        if os.path.lexists(stage):
            shutil.rmtree(stage, ignore_errors=True)

    return lock_doc
