"""Skill crafts in briefs (spec 8.8, P67). Standard library only.

A source skill marks a section for governed use between two whole lines, `<!-- org:begin <name> -->` and
`<!-- org:end <name> -->`. `vendor-crafts.py` copies each marked section to `crafts/<skill>/<name>.md` and locks its
sha256 in `crafts/crafts.lock.json`. A brief under `briefs/` takes one with a whole line
`<!-- craft: <skill>/<name> -->`, which `expand` replaces with the locked bytes. A name only selects a lock entry: no
path comes from a brief.
"""
import hashlib
import json
import re
from pathlib import Path

CRAFTS_DIR = Path(__file__).resolve().parent.parent / "crafts"
LOCK_NAME = "crafts.lock.json"
KEBAB = r"[a-z0-9]+(?:-[a-z0-9]+)*"
MARKER = re.compile(r"<!-- org:(begin|end) (\S+) -->")
NAME = re.compile(KEBAB)
DIRECTIVE = re.compile(rf"<!-- craft: ({KEBAB}/{KEBAB}) -->")
DIRECTIVE_START = "<!-- craft:"


class CraftError(ValueError):
    """A refusal; the message is the spec 8.8 text without the `run refused: ` prefix."""


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def extract_sections(text):
    """Marked sections of one skill file: name to bytes (the lines between the markers, blank edges removed)."""
    out, open_name, open_line, body = {}, None, 0, []
    for n, line in enumerate(text.split("\n"), 1):
        if not line.startswith("<!-- org:"):
            if open_name is not None:
                body.append(line)
            continue
        m = MARKER.fullmatch(line)
        if not m or not NAME.fullmatch(m.group(2)):
            raise CraftError(f"line {n}: malformed marker")
        kind, name = m.groups()
        if kind == "begin":
            if open_name is not None:
                raise CraftError(f"line {n}: '{name}' nests")
            if name in out:
                raise CraftError(f"line {n}: '{name}' is marked twice")
            open_name, open_line, body = name, n, []
            continue
        if name != open_name:
            raise CraftError(f"line {n}: '{name}' ends but never began")
        section = "\n".join(body).strip("\n")
        if not section.strip():
            raise CraftError(f"line {open_line}: '{name}' is empty")
        out[name] = (section + "\n").encode()
        open_name = None
    if open_name is not None:
        raise CraftError(f"line {open_line}: '{open_name}' is never ended")
    return out


def _has_in_memory_crafts(files):
    return files is not None and any(k.startswith("crafts/") for k in files)


def load_lock(crafts_dir=None, files=None):
    """Craft name to its lock entry `{name, source, sha256, dest}`."""
    lock_path = f"crafts/{LOCK_NAME}"
    if _has_in_memory_crafts(files):
        if lock_path not in files:
            raise CraftError(f"crafts/{LOCK_NAME}: missing")
        try:
            entries = json.loads(files[lock_path].decode("utf-8"))["crafts"]
        except (UnicodeDecodeError, ValueError, KeyError, TypeError) as e:
            raise CraftError(f"crafts/{LOCK_NAME}: cannot be read: {e}") from None
    else:
        path = Path(crafts_dir or CRAFTS_DIR) / LOCK_NAME
        try:
            entries = json.loads(path.read_text())["crafts"]
        except (OSError, ValueError, KeyError, TypeError) as e:
            raise CraftError(f"crafts/{LOCK_NAME}: cannot be read: {e}") from None
    if not isinstance(entries, list):
        raise CraftError(f"crafts/{LOCK_NAME}: crafts must be a list")
    out = {}
    for e in entries:
        name = e.get("name") if isinstance(e, dict) else None
        if not (isinstance(name, str) and DIRECTIVE.fullmatch(f"<!-- craft: {name} -->")):
            raise CraftError(f"crafts/{LOCK_NAME}: bad craft name {name!r}")
        if e.get("dest") != f"crafts/{name}.md":
            raise CraftError(f"crafts/{LOCK_NAME}: {name}: dest must be crafts/<name>.md")
        if not (isinstance(e.get("sha256"), str) and re.fullmatch(r"[0-9a-f]{64}", e["sha256"])):
            raise CraftError(f"crafts/{LOCK_NAME}: {name}: sha256 must be 64 hex digits")
        if name in out:
            raise CraftError(f"crafts/{LOCK_NAME}: {name}: listed twice")
        out[name] = e
    return out


def directives(rel, text):
    """The craft names a brief takes, in order. Refuses a malformed, duplicate or misplaced directive."""
    names = []
    for n, line in enumerate(text.split("\n"), 1):
        if not line.lstrip().startswith(DIRECTIVE_START):
            continue
        m = DIRECTIVE.fullmatch(line)
        if not m:
            raise CraftError(f"{rel}: line {n}: malformed craft directive")
        if not rel.startswith("briefs/"):
            raise CraftError(f"{rel}: line {n}: a craft directive is allowed only under briefs/")
        if m.group(1) in names:
            raise CraftError(f"{rel}: line {n}: craft '{m.group(1)}' is included twice")
        names.append(m.group(1))
    return names


def _craft_bytes(name, entry, crafts_dir=None, files=None):
    rel = f"crafts/{name}.md"
    if _has_in_memory_crafts(files):
        if rel not in files:
            raise CraftError(f"crafts/{name}.md: missing")
        data = files[rel]
    else:
        path = Path(crafts_dir or CRAFTS_DIR) / f"{name}.md"
        try:
            data = path.read_bytes()
        except OSError:
            raise CraftError(f"crafts/{name}.md: missing") from None
    got = _sha(data)
    if got != entry["sha256"]:
        raise CraftError(f"crafts/{name}.md: sha256 {got} is not the locked {entry['sha256']}")
    return data


def expand(rel, text, crafts_dir=None, files=None):
    """(the brief with each directive line replaced by its locked bytes, {name: sha256 of the injected bytes})."""
    names = directives(rel, text)
    if not names:
        return text, {}
    lock = load_lock(crafts_dir, files=files)
    lines, used = text.split("\n"), {}
    for n, line in enumerate(lines, 1):
        m = DIRECTIVE.fullmatch(line)
        if not m:
            continue
        name = m.group(1)
        if name not in lock:
            raise CraftError(f"{rel}: line {n}: craft '{name}' is not in the crafts lock")
        data = _craft_bytes(name, lock[name], crafts_dir, files=files)
        used[name] = _sha(data)
        lines[n - 1] = data.decode().removesuffix("\n")
    return "\n".join(lines), used


def check_files(files, crafts_dir=None):
    """Every refusal for the brief and criteria files of a file map (path to bytes), in path order."""
    errors = []
    for rel in sorted(files):
        if not rel.startswith(("briefs/", "criteria/")) or not rel.endswith(".md"):
            continue
        try:
            expand(rel, files[rel].decode("utf-8"), crafts_dir, files=files)
        except UnicodeDecodeError:
            continue  # agent-run refuses a brief that is not UTF-8 on its own
        except CraftError as e:
            errors.append(str(e))
    return errors
