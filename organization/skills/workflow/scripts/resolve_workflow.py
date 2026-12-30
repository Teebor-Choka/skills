#!/usr/bin/env python3
"""Find the winning file for a named workflow across layers, local last.

Usage: resolve_workflow.py <name> --baseline DIR [--repo DIR] [--home DIR] [--copy-to DIR [--force]]

Layers, highest priority first:
  local     <repo>/.agents/workflows/<name>.{yaml,yml,json}
  global    <home>/.config/agents/workflows/<name>.{yaml,yml,json}
  baseline  <baseline>/<name>.{yaml,yml,json}   (required: the org root's workflows/ directory)

The first layer that holds the name wins as a whole file. Prints `<layer>\\t<path>` and exits 0; a name no layer
holds is an error, exit 1, never a silent default.

--copy-to DIR copies a local or global winner into DIR (the org root's workflows/) and prints the relative path
to list in the manifest, the file's sha256 and, when it replaces a different file, a unified diff. It refuses to
replace a different file without --force and never writes through a symlink. A baseline winner is left alone.

Authoring-time aid only. The runtime loads workflows from signed manifest entries and never calls this: the
owner lists the printed path in the manifest and signs it, so an unsigned layer file cannot run.
"""
import argparse
import difflib
import hashlib
import os
import sys
from pathlib import Path

EXTS = (".yaml", ".yml", ".json")
LAYERS = ("local", "global", "baseline")


class NotFound(Exception):
    pass


class BadName(Exception):
    pass


def _check_name(name):
    if not name or name.startswith(".") or "/" in name or os.sep in name or name != os.path.basename(name):
        raise BadName(f"workflow name {name!r} must be a plain file stem")


def _dirs(repo, home, baseline):
    return {
        "local": Path(repo) / ".agents" / "workflows",
        "global": Path(home) / ".config" / "agents" / "workflows",
        "baseline": Path(baseline),
    }


def resolve(name, repo, home, baseline):
    """Return `(layer, path)` of the highest layer holding `name`."""
    _check_name(name)
    dirs = _dirs(repo, home, baseline)
    for layer in LAYERS:
        for ext in EXTS:
            p = dirs[layer] / (name + ext)
            if not p.is_file():
                continue
            real, root = p.resolve(), dirs[layer].resolve()
            if root != real.parent:
                raise BadName(f"{p}: resolves outside its layer ({real})")
            return layer, p
    tried = ", ".join(f"{layer} ({dirs[layer]})" for layer in LAYERS)
    raise NotFound(f"workflow {name!r} not found in local, global or baseline: {tried}")


def sha256_text(text):
    return hashlib.sha256(text.encode()).hexdigest()


def copy_into(src, dest_dir, force):
    """Copy `src` into `dest_dir`. Returns (dest, diff_lines); raises BadName when it must not write."""
    dest = Path(dest_dir) / src.name
    text = src.read_text()
    old = None
    if dest.is_symlink():
        raise BadName(f"{dest}: is a symlink; remove it first")
    if dest.exists():
        old = dest.read_text()
    diff = []
    if old is not None and old != text:
        diff = list(difflib.unified_diff(old.splitlines(True), text.splitlines(True), str(dest), str(src)))
        if not force:
            raise NotFound(f"{dest} differs from the winner; review the diff and pass --force to replace it", diff)
    if old != text:
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(text)
    return dest, diff


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("name")
    ap.add_argument("--repo", default=".")
    ap.add_argument("--home", default=str(Path.home()))
    ap.add_argument("--baseline", required=True)
    ap.add_argument("--copy-to")
    ap.add_argument("--force", action="store_true")
    a = ap.parse_args(argv)
    try:
        layer, path = resolve(a.name, a.repo, a.home, a.baseline)
    except (NotFound, BadName) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    print(f"{layer}\t{path}")
    if a.copy_to and layer != "baseline":
        try:
            dest, diff = copy_into(path, a.copy_to, a.force)
        except BadName as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 1
        except NotFound as exc:
            print(f"ERROR: {exc.args[0]}", file=sys.stderr)
            sys.stdout.writelines(exc.args[1])
            return 1
        sys.stdout.writelines(diff)
        print(f"copied\tworkflows/{dest.name}\tsha256:{sha256_text(dest.read_text())}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
