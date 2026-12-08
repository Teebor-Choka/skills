#!/usr/bin/env python3
"""Resolve a development policy for a repo — stdlib only, open and layered.

A skill reads its configuration from here instead of hardcoding a process constant. The
policy lives in `.agents/policy.md` (frontmatter = machine keys; body = prose pointers).
It is OPTIONAL and LAYERED: a small built-in baseline, overlaid by a global policy, overlaid
by a local per-repo policy (local wins per key). Nothing requires the files to exist; their
absence resolves to the baseline — a reasonable, almost-basic default.

Open schema: any key is allowed. The loader does not police a fixed set, so a new skill can
read a new key with no change here. "Malformed" means a structural error (no frontmatter, a
bad list, an indented line with no parent) — never an unknown key.

Per-skill overrides: a frontmatter key whose value is a nested map is a section. A section
named after a skill overrides the global key for that skill only. Resolution for a skill
reading key K:  local <skill>.K  ->  local K  ->  global <skill>.K  ->  global K  ->
baseline[K]  ->  the skill's own fallback (the `default` passed to get()).

Path scoping: the global policy may carry `paths:` (glob -> overrides). A repo whose real path
matches gets the override between global and local; the most specific glob wins.

Usage:
    policy_loader.py <repo> [--global FILE] [--json]          # print the resolved policy
    policy_loader.py <repo> --get KEY [--skill NAME]          # print one resolved value
    policy_loader.py --selfcheck                              # run the acceptance checks
"""
import argparse
import copy
import fnmatch
import json
import os
import re
import sys

# The reasonable, almost-basic default when no policy is present. Single actor, no fleet
# (the parallel path is opt-in via mode: team); the grilling rhythm is batch; grounding uses
# whatever index/tool is present ("auto"); acceptance is a plain checklist unless a practice
# says otherwise. Any of these is overridable by a policy file; skills may read other keys
# not listed here and supply their own fallback.
BASELINE = {
    "mode": "single",        # single | team
    "interaction": "batch",  # batch | dialog
    "grounding": "auto",     # auto | none | <tool name>
    "gate": "plain",         # plain | tests | rubric
    "practices": {},         # e.g. {scope: ATDD, task: TDD}; empty = none forced
}


class PolicyError(ValueError):
    """A policy file is structurally malformed; the message names where."""


# ---------------------------------------------------------------- parsing

# A separator git and a reviewer do not see as a line break would hide a key or the closing fence.
_ODD_SEPARATOR = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\x85\u2028\u2029]")


def _split_frontmatter(text, src):
    odd = _ODD_SEPARATOR.search(text)
    if odd:
        raise PolicyError(f"{src}: contains {odd.group()!r}, a line separator or control character git does not treat as a line break")
    lines = [line.rstrip("\r") for line in text.split("\n")]
    i = 0
    while i < len(lines) and lines[i].strip() == "":
        i += 1
    if i >= len(lines) or lines[i].strip() != "---":
        raise PolicyError(f"{src}: no frontmatter block (expected a leading '---' fence)")
    body = []
    for line in lines[i + 1:]:
        if line.strip() == "---":
            return "\n".join(body)
        body.append(line)
    raise PolicyError(f"{src}: unterminated frontmatter (missing closing '---')")


def _strip_inline_comment(v):
    """Drop a trailing ` # ...` comment that sits outside quotes and brackets."""
    depth, quote = 0, None
    for i, c in enumerate(v):
        if quote:
            if c == quote:
                quote = None
        elif c in "\"'":
            quote = c
        elif c in "[({":
            depth += 1
        elif c in "])}":
            depth = max(0, depth - 1)
        elif c == "#" and depth == 0 and (i == 0 or v[i - 1].isspace()):
            return v[:i].strip()
    return v.strip()


def _scalar(raw):
    v = raw.strip()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
        v = v[1:-1]
    low = v.lower()
    if low in ("true", "false"):
        return low == "true"
    return v


def _inline_list(raw, key, src, lineno):
    v = raw.strip()
    if not (v.startswith("[") and v.endswith("]")):
        raise PolicyError(f"{src}:{lineno}: key '{key}' list must look like [a, b], got {v!r}")
    inner = v[1:-1].strip()
    return [_scalar(x) for x in inner.split(",") if x.strip()] if inner else []


def _unquote_key(k):
    k = k.strip()
    if len(k) >= 2 and k[0] == k[-1] and k[0] in "\"'":
        k = k[1:-1]
    return k


def _parse_frontmatter(block, src):
    """Open YAML subset: scalars, inline lists, and nested maps by indentation (any depth).

    Nesting carries the per-skill sections and the `files:` glob-override map (glob -> overrides)."""
    root = {}
    stack = [(-1, root)]  # (indent of the key that opened this container, container dict)
    for lineno, line in enumerate(block.split("\n"), 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if ":" not in line:
            raise PolicyError(f"{src}:{lineno}: not a 'key: value' line: {line.strip()!r}")
        indent = len(line) - len(line.lstrip())
        rawkey, _, val = line.lstrip().partition(":")
        key = _unquote_key(rawkey)
        val = _strip_inline_comment(val)
        while len(stack) > 1 and indent <= stack[-1][0]:
            stack.pop()
        parent = stack[-1][1]
        if not isinstance(parent, dict):
            raise PolicyError(f"{src}:{lineno}: '{key}' is nested under a non-map value")
        if key in parent:
            raise PolicyError(f"{src}:{lineno}: key '{key}' is repeated at the same level")
        if val == "":                     # `key:` alone opens a nested map
            m = {}
            parent[key] = m
            stack.append((indent, m))
        elif val.startswith("["):
            parent[key] = _inline_list(val, key, src, lineno)
        else:
            parent[key] = _scalar(val)
    return root


def _load_file(path):
    if not path or not os.path.isfile(path):
        return None
    with open(path, encoding="utf-8") as f:
        return _parse_frontmatter(_split_frontmatter(f.read(), path), path)


# ---------------------------------------------------------------- resolution

def _overlay(base, overlay, provenance, label):
    """Per-key overlay; a dict value merges one level, anything else replaces."""
    for key, val in overlay.items():
        if isinstance(val, dict) and isinstance(base.get(key), dict):
            for sk, sv in val.items():
                base[key][sk] = sv
                provenance[f"{key}.{sk}"] = label
        else:
            base[key] = val
            provenance[key] = label


_MISSING = object()


def _dig(node, parts):
    for part in parts:
        if not isinstance(node, dict) or part not in node:
            return _MISSING
        node = node[part]
    return node


def _restore(resolved, alone, parts):
    """Put `alone`'s value (or its absence) back at a dotted path in `resolved`."""
    want = _dig(alone, parts)
    node = resolved
    for part in parts[:-1]:
        if not isinstance(node.get(part), dict):
            if want is _MISSING:
                return
            node[part] = {}
        node = node[part]
    if want is _MISSING:
        node.pop(parts[-1], None)
    else:
        node[parts[-1]] = copy.deepcopy(want)


def _enforce_locks(resolved, alone, keys, provenance):
    """A key the user's policy locked keeps the user's value, whatever a project layer sets, for the
    key itself and for any per-skill or per-file shadow of it."""
    for key in keys:
        parts = key.split(".")
        head = parts[0]
        _restore(resolved, alone, parts)
        provenance[key] = "locked"
        for name, section in list(resolved.items()):
            if name.startswith("_") or name == head or not isinstance(section, dict):
                continue
            if name == "files":
                for glob, over in section.items():
                    if isinstance(over, dict) and head in over and _dig(alone, ["files", glob, head]) is _MISSING:
                        del over[head]
            elif head in section and _dig(alone, [name, head]) is _MISSING:
                del section[head]


def _glob_forms(glob):
    """A path glob as written (~ expanded), and with its literal leading directories resolved."""
    g = os.path.expanduser(glob)
    cut = min((g.index(c) for c in "*?[" if c in g), default=len(g))
    head = g[:cut].rpartition("/")[0]  # the directories before the first wildcard
    if not head:
        return {g}
    return {g, os.path.realpath(head) + g[len(head):]}


def _find_git(path):
    """Find the repo of `path` without running git: (checkout root, main checkout root) or (None, None).

    Walks up to the first `.git`. A linked worktree's `.git` is a file naming its gitdir, whose `commondir`
    leads to the main repository, so every worktree of a repo shares one identity for `paths:` rules."""
    d = os.path.realpath(path)
    while True:
        g = os.path.join(d, ".git")
        if os.path.isdir(g):
            return d, d
        if os.path.isfile(g):
            try:
                with open(g, encoding="utf-8") as f:
                    text = f.read().strip()
                if not text.startswith("gitdir:"):
                    return d, d
                gd = os.path.realpath(os.path.join(d, text[len("gitdir:"):].strip()))
                cfile = os.path.join(gd, "commondir")
                if not os.path.isfile(cfile):
                    return d, d  # a submodule: its gitdir is its own
                with open(cfile, encoding="utf-8") as f:
                    common = os.path.realpath(os.path.join(gd, f.read().strip()))
            except OSError:
                return d, d
            main = os.path.dirname(common) if os.path.basename(common) == ".git" else d
            return d, main
        parent = os.path.dirname(d)
        if parent == d:
            return None, None
        d = parent


def resolve(repo_path, global_path=None, enforce_locks=True):
    """Resolve a policy object for repo_path: baseline < global < local, per key.

    A key the user's (global) policy lists in `locked` keeps the user's value. The agents-dir resolver
    passes `enforce_locks=False` to see the override and report it as an error instead."""
    if not os.path.isdir(repo_path):
        raise PolicyError(f"repo path is not a directory: {repo_path}")
    resolved = copy.deepcopy(BASELINE)
    provenance = {k: "baseline" for k in BASELINE}
    if global_path is None:
        # AGENTS_POLICY_GLOBAL overrides; otherwise the user-level policy is the XDG path
        # ($XDG_CONFIG_HOME, else ~/.config) /agents/policy.md.
        xdg = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
        global_path = os.environ.get("AGENTS_POLICY_GLOBAL") or \
            os.path.join(xdg, "agents", "policy.md")
    g = _load_file(global_path)
    if g is not None:
        _overlay(resolved, g, provenance, "global")
    # The user's own `paths:` rules (glob -> overrides) apply to a repo whose path matches, between
    # global and local. Only the global file is read for them: a project cannot scope itself.
    top, main = _find_git(repo_path)
    rules = resolved.pop("paths", None)
    provenance.pop("paths", None)
    if isinstance(rules, dict):
        # A path rule matches the directory asked about, its checkout root or the main checkout of its worktree.
        where = {os.path.realpath(repo_path), top or os.path.realpath(repo_path), main or os.path.realpath(repo_path)}
        # A glob also matches through its literal prefix resolved: a symlinked ~/Fun must not drop a rule.
        hits = [(g_, over) for g_, over in rules.items()
                if isinstance(over, dict) and any(fnmatch.fnmatch(w, x) for w in where for x in _glob_forms(g_))]
        for g_, over in sorted(hits, key=lambda h: _glob_specificity(os.path.expanduser(h[0]))):
            _overlay(resolved, over, provenance, "global:paths")
    alone = copy.deepcopy(resolved)
    local = _load_file(os.path.join(top or repo_path, ".agents", "policy.md"))
    if local is not None:
        local.pop("paths", None)
        _overlay(resolved, local, provenance, "local")
    locked = (g or {}).get("locked")
    if enforce_locks and isinstance(locked, list) and all(isinstance(k, str) for k in locked):
        _enforce_locks(resolved, alone, locked, provenance)
    resolved["_provenance"] = provenance
    return resolved


def _glob_specificity(g):
    """Rank a glob: more path segments, then more literal (non-wildcard) characters, wins."""
    return (g.count("/"), len(g.replace("*", "").replace("?", "")))


def get(resolved, key, skill=None, target=None, default=None):
    """Read one key. Precedence (most specific first):

      1. a per-file rule — the most specific `files:` glob matching `target` that defines the key
      2. a per-skill section — `<skill>.key`
      3. the global key
      4. `default` — the skill's own fallback for a key the baseline does not define

    A dotted `key` ("work.tracker") reads into a nested map: the head resolves by the precedence
    above, then the remaining path descends by plain key; any missing level yields `default`.

    `target` is the path (relative to the repo) the skill is acting on; omit it for a repo-wide read."""
    if "." in key:
        head, rest = key.split(".", 1)
        container = get(resolved, head, skill=skill, target=target)
        if not isinstance(container, dict):
            return default
        return get(container, rest, default=default)
    if target and isinstance(resolved.get("files"), dict):
        hits = [(g, ov[key]) for g, ov in resolved["files"].items()
                if isinstance(ov, dict) and key in ov and fnmatch.fnmatch(target, g)]
        if hits:
            hits.sort(key=lambda h: _glob_specificity(h[0]))
            return hits[-1][1]
    if skill and isinstance(resolved.get(skill), dict) and key in resolved[skill]:
        return resolved[skill][key]
    if key in resolved:
        return resolved[key]
    return default


# ---------------------------------------------------------------- cli + selfcheck

# Keys whose value a skill acts on: checked by `--get --strict`, so repo text cannot pose as one.
ENUMS = {"mode": {"single", "team"}, "interaction": {"batch", "dialog"}, "gate": {"plain", "tests", "rubric"}}


def _selfcheck():
    import tempfile
    ok = True

    def check(name, cond):
        nonlocal ok
        ok = ok and cond
        print(f"  {'PASS' if cond else 'FAIL'}  {name}")

    with tempfile.TemporaryDirectory() as d:
        empty_global = os.path.join(d, "no-global.md")
        # 1. no policy anywhere -> baseline
        r = resolve(d, global_path=empty_global)
        check("no policy -> baseline (mode=single, interaction=batch)",
              r["mode"] == "single" and r["interaction"] == "batch")
        # 2. global only -> global used
        gpath = os.path.join(d, "global.md")
        with open(gpath, "w") as f:
            f.write("---\ninteraction: dialog\ntoolchain: [code-index, pytest]\n---\n")
        r = resolve(d, global_path=gpath)
        check("global only -> global used", r["interaction"] == "dialog"
              and r["toolchain"] == ["code-index", "pytest"])
        # 3. local overrides global, per key
        os.makedirs(os.path.join(d, ".agents"))
        with open(os.path.join(d, ".agents", "policy.md"), "w") as f:
            f.write('---\ninteraction: batch\nramble:\n  interaction: dialog\n'
                    'work:\n  tracker: github\n'
                    'files:\n  "*.md":\n    gate: rubric\n  "docs/*.md":\n    gate: plain\n---\n')
        r = resolve(d, global_path=gpath)
        check("local overrides global per key", r["interaction"] == "batch")
        check("global key kept where local is silent", r["toolchain"] == ["code-index", "pytest"])
        # 4. per-skill section overrides the global key for that skill
        check("per-skill section: ramble.interaction=dialog",
              get(r, "interaction", skill="ramble") == "dialog")
        check("per-skill falls through to global for other skills",
              get(r, "interaction", skill="architect") == "batch")
        # 4b. per-file glob override (most specific wins); no match -> baseline
        check("per-file: *.md -> gate rubric", get(r, "gate", target="notes.md") == "rubric")
        check("per-file: more specific docs/*.md wins",
              get(r, "gate", target="docs/readme.md") == "plain")
        check("per-file: no glob match -> baseline gate=plain",
              get(r, "gate", target="main.py") == "plain")
        # 4c. dotted key reads into a nested map; absent path -> default
        check("dotted: work.tracker -> github", get(r, "work.tracker") == "github")
        check("dotted: absent leaf -> default", get(r, "work.missing", default="none") == "none")
        check("dotted: absent root -> default", get(r, "absent.key", default="x") == "x")
        # 5. unknown key passes through (open schema), skill default for absent key
        check("unknown key absent -> skill's own default",
              get(r, "verbosity", default="normal") == "normal")
        # 6. malformed -> loud error, no silent fallback
        bad = os.path.join(d, "bad.md")
        with open(bad, "w") as f:
            f.write("no frontmatter here\n")
        try:
            _load_file(bad)
            check("malformed -> PolicyError", False)
        except PolicyError:
            check("malformed -> PolicyError (named)", True)
    return 0 if ok else 1


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("repo_path", nargs="?")
    ap.add_argument("--global", dest="global_path", default=None)
    ap.add_argument("--get", dest="key", default=None)
    ap.add_argument("--skill", default=None)
    ap.add_argument("--target", default=None, help="the file a skill acts on (for per-file rules)")
    ap.add_argument("--default", default=None, help="printed when --get finds no such key")
    ap.add_argument("--strict", action="store_true",
                    help="--get: an absent key prints nothing and exits 1 (no 'None'); enum keys are checked")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--selfcheck", action="store_true")
    args = ap.parse_args(argv)
    if args.selfcheck:
        return _selfcheck()
    if not args.repo_path:
        ap.error("repo_path is required (or use --selfcheck)")
    try:
        resolved = resolve(args.repo_path, args.global_path)
    except PolicyError as e:
        print(f"POLICY ERROR: {e}", file=sys.stderr)
        return 2
    if args.key:
        val = get(resolved, args.key, skill=args.skill, target=args.target, default=_MISSING)
        if val is _MISSING:
            if args.default is not None:
                print(args.default)
            elif args.strict:
                print(f"POLICY: no value for {args.key}", file=sys.stderr)
                return 1
            else:
                print(None)
            return 0
        allowed = ENUMS.get(args.key)
        if args.strict and allowed is not None and val not in allowed:
            print(f"POLICY ERROR: {args.key}: {str(val)[:40]!r} is not one of {', '.join(sorted(allowed))}",
                  file=sys.stderr)
            return 2
        print(val)
    elif args.json:
        print(json.dumps(resolved, indent=2, sort_keys=True))
    else:
        for k, v in resolved.items():
            if k != "_provenance":
                print(f"{k}: {v}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
