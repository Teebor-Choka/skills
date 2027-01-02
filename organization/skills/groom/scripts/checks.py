"""Block 6: quality checks against the clean-item definition (D6).

`check_items(items, manifest, now)` evaluates plain item dicts and returns `{item id: [flag, ...]}`, where a
flag is `{"name", "evidence"}` (the node model's flag shape) and an empty list means no defect was found.
Checks: no-problem-statement, no-acceptance, no-owner, no-parent, duplicate-candidate, stale,
unverified-ref, and unmatched-mirror (from `mirrors.pair_mirrors`). The full rules are in
`references/clean-criteria.md`.

Rules that hold everywhere (INV-10, INV-13, INV-15): item text is data and is only parsed for structure,
never obeyed; anything that cannot be resolved is `unverified-ref`, never ok, and nothing is guessed; labels
and other fields written by other automation are not read into the output, so no flag proposes touching
them. Duplicate output is a scored candidate list for the agent to judge, not a verdict.

Pure and deterministic: `now` is passed in, the only I/O is `os.path` lookups under the manifest's repo
roots, there is no network and no tracker call. Stdlib only.
"""

from __future__ import annotations

import os
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping, Sequence

import mirrors

FLAG_NAMES = (
    "no-problem-statement",
    "no-acceptance",
    "no-owner",
    "no-parent",
    "duplicate-candidate",
    "stale",
    "unverified-ref",
    "unmatched-mirror",
)
CHECKED_KINDS = ("item", "epic")
DEFAULT_STALE_DAYS = 90
DEFAULT_THRESHOLD = 0.5  # similarity at or above which a pair is listed; precision target is open until the pilot
MIN_PROSE_WORDS = 5  # prose outside the labelled sections that counts as a problem statement
MAX_LISTED = 5

Flag = dict[str, str]

# ---- description structure -------------------------------------------------------------------------

_PROBLEM = {
    "problem", "problem statement", "background", "context", "motivation", "why", "issue",
    "current behavior", "current behaviour",
}
_ACCEPT = {"acceptance", "acceptance criteria", "done when", "definition of done", "success criteria"}
_OWNER = {"owner", "owners", "assignee", "assignees"}
_HEADING = re.compile(r"^\s{0,3}#{1,6}\s+(?P<label>.*?)\s*#*\s*$")
_LABELLED = re.compile(r"^(?P<label>[A-Za-z][A-Za-z ]{0,40}?)\s*:\s*(?P<rest>.*)$")
_CHECKBOX = re.compile(r"^\s*[-*]\s*\[[ xX]\]\s*\S")
_UNOWNED = re.compile(r"^\W*unowned\W*$", re.I)


def _plain(line: str) -> str:
    return re.sub(r"^[-*]\s+", "", line.replace("**", "").replace("__", "").strip())


def _norm_label(label: str) -> str:
    return re.sub(r"\s+", " ", label.strip().rstrip(":").strip().lower())


def _sections(text: str) -> list[tuple[str, list[str]]]:
    sections: list[tuple[str, list[str]]] = [("", [])]
    for line in text.splitlines():
        heading = _HEADING.match(line)
        if heading:
            sections.append((_norm_label(heading["label"]), []))
            continue
        labelled = _LABELLED.match(_plain(line))
        if labelled and _norm_label(labelled["label"]) in _PROBLEM | _ACCEPT | _OWNER:
            sections.append((_norm_label(labelled["label"]), [labelled["rest"]] if labelled["rest"] else []))
            continue
        sections[-1][1].append(line)
    return sections


def _filled(lines: Sequence[str]) -> bool:
    return any(line.strip() for line in lines)


def _words(lines: Sequence[str]) -> int:
    return sum(len(re.findall(r"\w+", line)) for line in lines if not _CHECKBOX.match(line))


def _text(item: Mapping[str, Any], name: str) -> str:
    value = item.get(name)
    return value if isinstance(value, str) else ""


def _has_problem(sections: Sequence[tuple[str, list[str]]]) -> bool:
    if any(label in _PROBLEM and _filled(body) for label, body in sections):
        return True
    prose = [line for label, body in sections if label not in _ACCEPT | _OWNER for line in body]
    return _words(prose) >= MIN_PROSE_WORDS


def _has_acceptance(sections: Sequence[tuple[str, list[str]]]) -> bool:
    return any(
        (label in _ACCEPT and _filled(body)) or any(_CHECKBOX.match(line) for line in body)
        for label, body in sections
    )


def _has_owner(item: Mapping[str, Any], sections: Sequence[tuple[str, list[str]]]) -> bool:
    owner = item.get("owner")
    if isinstance(owner, str) and owner.strip():
        return True  # includes the explicit "unowned" marker
    if isinstance(owner, (list, tuple)) and any(isinstance(o, str) and o.strip() for o in owner):
        return True
    return any(
        (label in _OWNER and _filled(body)) or any(_UNOWNED.match(_plain(line)) for line in body)
        for label, body in sections
    )


# ---- stale -----------------------------------------------------------------------------------------


def _to_dt(value: Any) -> datetime:
    dt = value if isinstance(value, datetime) else datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)  # naive timestamps are read as UTC


def _stale(item: Mapping[str, Any], now: datetime, stale_days: int) -> str | None:
    activity = item.get("activity")
    if not activity:
        return "no activity timestamp recorded, so freshness cannot be verified"
    try:
        last = _to_dt(activity)
    except ValueError:
        return "activity is not a valid ISO 8601 timestamp, so freshness cannot be verified"
    if now - last > timedelta(days=stale_days):  # strictly older than the threshold
        return f"last activity {activity} is older than the {stale_days}-day threshold"
    return None


# ---- references ------------------------------------------------------------------------------------

_EXTENSIONS = frozenset(
    "py md rs ts tsx js jsx json yaml yml toml nix sh txt go sol c h cpp java rb html css cfg ini lock sql proto".split()
)
_KEY = re.compile(r"^[A-Z][A-Z0-9]+-\d+$")
_BARE_KEY = re.compile(r"(?<![A-Za-z0-9-])([A-Z][A-Z0-9]+-\d+)(?![A-Za-z0-9-])")
_BACKTICKED = re.compile(r"`([^`\n]+)`")
_PATHLIKE = re.compile(r"^[\w@~./+-]+$")
_LOCATION = re.compile(r"(?::\d+(?:-\d+)?|#L\d+(?:-L?\d+)?)$")
_SYMBOL = re.compile(r"^(?:[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+|[\w.:]*\w\(.*\)|\w+(?:::\w+)+)$")


def _is_path(text: str) -> bool:
    return "/" in text or ("." in text and text.rsplit(".", 1)[-1] in _EXTENSIONS)


def _extract_refs(description: str) -> tuple[set[str], set[str], set[str]]:
    """(paths, keys, symbols) cited in `description`; only backticked paths and symbols, any key."""
    paths: set[str] = set()
    keys: set[str] = set()
    symbols: set[str] = set()
    for token in (t.strip() for t in _BACKTICKED.findall(description)):
        bare = _LOCATION.sub("", token)
        if _KEY.match(token):
            keys.add(token)
        elif "(" not in token and _PATHLIKE.match(bare) and _is_path(bare):
            paths.add(bare)
        elif _SYMBOL.match(token):
            symbols.add(token)
    keys.update(_BARE_KEY.findall(description))
    return paths, keys, symbols


def _path_resolves(rel: str, roots: Sequence[str]) -> bool:
    # Item text is data: never probe outside a root, whatever the text says.
    if os.path.isabs(rel) or rel.startswith("~") or ".." in rel.split("/"):
        return False
    for root in roots:
        real_root = os.path.realpath(root)
        candidate = os.path.realpath(os.path.join(real_root, rel))
        if os.path.commonpath([real_root, candidate]) == real_root and os.path.exists(candidate):
            return True
    return False


class RefIndex:
    """What `verify_refs` looks up, built once per run: the item keys, their prefixes, and a memo of the
    path lookups. A path answer is kept for the life of the index, so a run reads each cited path once."""

    def __init__(self, manifest: Any, items: Sequence[Mapping[str, Any]]) -> None:
        data = getattr(manifest, "data", manifest) or {}
        self.roots = list((data.get("repos") or {}).get("roots") or [])
        self.known = {mirrors.item_key(i["id"]) for i in items}
        self.prefixes = {k.rsplit("-", 1)[0] for k in self.known if _KEY.match(k)}
        self._paths: dict[str, bool] = {}

    def path_resolves(self, rel: str) -> bool:
        if rel not in self._paths:
            self._paths[rel] = _path_resolves(rel, self.roots)
        return self._paths[rel]


def ref_index(manifest: Any, items: Sequence[Mapping[str, Any]]) -> RefIndex:
    """The index `verify_refs` reuses across items; build it once for one set of items."""
    return RefIndex(manifest, items)


def verify_refs(
    item: Mapping[str, Any], manifest: Any, items: Sequence[Mapping[str, Any]], index: RefIndex | None = None
) -> tuple[list[str], list[str]]:
    """Return `(verified, unverified)` reference strings cited in the item's description, each sorted.

    A path is verified when it exists under a manifest repo root, a key when an item with that key is in
    `items`. A bare key such as `ENG-12` counts only when its prefix is the prefix of a key in `items`.
    A symbol is never resolvable here, so it is always unverified. Pass the `ref_index(manifest, items)` of
    the same set to check many items in linear time; without one, the index is built for this call.
    """
    index = index or RefIndex(manifest, items)
    own = mirrors.item_key(item["id"])

    description = _text(item, "description")
    backticked = {t.strip() for t in _BACKTICKED.findall(description)}
    paths, keys, symbols = _extract_refs(description)
    keys = {k for k in keys if k != own and (k in backticked or k.rsplit("-", 1)[0] in index.prefixes)}

    verified = [p for p in paths if index.path_resolves(p)] + [k for k in keys if k in index.known]
    unverified = ([p for p in paths if not index.path_resolves(p)] + [k for k in keys if k not in index.known]
                  + list(symbols))
    return sorted(verified), sorted(unverified)


# ---- duplicates ------------------------------------------------------------------------------------


def _tokens(title: Any) -> list[str]:
    return re.findall(r"[^\W_]+", title.lower()) if isinstance(title, str) else []


def _shingles(tokens: list[str]) -> set[tuple[str, ...]]:
    return set(zip(tokens, tokens[1:])) if len(tokens) > 1 else {tuple(tokens)}


def _jaccard(a: set, b: set) -> float:
    return len(a & b) / len(a | b)


def duplicate_candidates(items: Sequence[Mapping[str, Any]], threshold: float = DEFAULT_THRESHOLD) -> list[dict[str, Any]]:
    """Scored title pairs for the agent to judge, never a verdict.

    Titles are lower-cased and split into alphanumeric words. The score is the mean of the word-set
    Jaccard and the two-word-shingle Jaccard, so titles that share most words but differ in the component
    they name score lower than identical ones. Pairs at or above `threshold` come back as
    `{"a", "b", "score"}` with `a < b`, sorted by score (descending), then ids.
    """
    entries = []
    for item in items:
        tokens = _tokens(item.get("title"))
        if tokens:
            entries.append((item["id"], set(tokens), _shingles(tokens)))
    by_word: dict[str, list[int]] = {}
    for index, (_, words, _) in enumerate(entries):
        for word in words:
            by_word.setdefault(word, []).append(index)

    pairs = []
    seen: set[tuple[int, int]] = set()
    for members in by_word.values():
        for i, first in enumerate(members):
            for second in members[i + 1 :]:
                if (first, second) in seen:
                    continue
                seen.add((first, second))
                (id_a, words_a, shingles_a), (id_b, words_b, shingles_b) = entries[first], entries[second]
                score = (_jaccard(words_a, words_b) + _jaccard(shingles_a, shingles_b)) / 2
                if score >= threshold:
                    a, b = sorted((id_a, id_b))
                    pairs.append({"a": a, "b": b, "score": round(score, 2)})
    return sorted(pairs, key=lambda p: (-p["score"], p["a"], p["b"]))


def _duplicate_evidence(own_id: str, pairs: Sequence[Mapping[str, Any]]) -> str | None:
    others = sorted(
        ((p["b"] if p["a"] == own_id else p["a"], p["score"]) for p in pairs if own_id in (p["a"], p["b"])),
        key=lambda o: (-o[1], o[0]),
    )
    if not others:
        return None
    listed = ", ".join(f"{other} (score {score:.2f})" for other, score in others[:MAX_LISTED])
    more = f", and {len(others) - MAX_LISTED} more" if len(others) > MAX_LISTED else ""
    return f"similar title to {listed}{more}; a candidate for the agent to judge, not a verdict"


# ---- entry points ----------------------------------------------------------------------------------


def _short(text: str, limit: int = 80) -> str:
    return text if len(text) <= limit else text[: limit - 3] + "..."


def _item_flags(
    item: Mapping[str, Any], index: RefIndex, data: Any, now: datetime, dup_pairs: Sequence[Mapping[str, Any]]
) -> list[Flag]:
    sections = _sections(_text(item, "description"))
    found: list[tuple[str, str | None]] = [
        ("no-problem-statement", None if _has_problem(sections) else "no problem section and under "
         f"{MIN_PROSE_WORDS} words of prose in the description"),
        ("no-acceptance", None if _has_acceptance(sections) else "no acceptance criteria section or checklist"),
        ("no-owner", None if _has_owner(item, sections) else "no owner and no explicit unowned marker"),
        ("no-parent", None if item.get("parent") or item.get("kind") == "epic" else "no parent item, epic or project"),  # an epic has none above it
        ("duplicate-candidate", _duplicate_evidence(item["id"], dup_pairs)),
        ("stale", _stale(item, now, int(data.get("stale_days") or DEFAULT_STALE_DAYS))),
    ]
    _, unverified = verify_refs(item, data, (), index)
    if unverified:
        listed = ", ".join(_short(u) for u in unverified[:10])
        more = f", and {len(unverified) - 10} more" if len(unverified) > 10 else ""
        found.append(("unverified-ref", f"not resolvable under the repo roots or in the item set: {listed}{more}"))
    return [{"name": name, "evidence": evidence} for name, evidence in found if evidence]


def check_items(items: Sequence[Mapping[str, Any]], manifest: Any, now: Any) -> dict[str, list[Flag]]:
    """Run every check. Returns `{id: flags}` for each item and epic, sorted by id.

    `items` are node-shaped dicts. Beyond the node fields, `owner` (a name or list of names) and `system`
    (the mirror system an item came from) are read when present; `labels` and any other field are ignored.
    `manifest` is a `Manifest` or its `data` mapping and supplies `stale_days`, `repos.roots` and `mirrors`.
    `now` is a timezone-aware `datetime` or an ISO 8601 string; a naive value is read as UTC.

    Mirrors (paired or not) are read-only copies: they get no quality flags and are left out of the
    duplicate comparison. A mirror that found no primary gets `unmatched-mirror`; a paired one gets none.
    """
    data = getattr(manifest, "data", manifest) or {}
    moment = _to_dt(now)
    paired = mirrors.pair_mirrors(items, manifest)
    working = paired.items
    mirror_ids = set(paired.pairs) | set(paired.unmatched) | {i["id"] for i in working if i.get("mirror_of")}
    subjects = [i for i in working if i.get("kind") in CHECKED_KINDS and i["id"] not in mirror_ids]
    dup_pairs = duplicate_candidates(subjects)
    index = RefIndex(data, items)

    result: dict[str, list[Flag]] = {}
    for item in sorted((i for i in working if i.get("kind") in CHECKED_KINDS), key=lambda i: i["id"]):
        if item["id"] in paired.unmatched:
            result[item["id"]] = [{"name": "unmatched-mirror", "evidence": paired.unmatched[item["id"]]}]
        elif item["id"] in mirror_ids:
            result[item["id"]] = []
        else:
            result[item["id"]] = _item_flags(item, index, data, moment, dup_pairs)
    return result


def check_item(item: Mapping[str, Any], items: Sequence[Mapping[str, Any]], manifest: Any, now: Any) -> list[Flag]:
    """The flags for one item; `items` is the whole set it is compared with (duplicates, keys, mirrors)."""
    return check_items(items, manifest, now).get(item["id"], [])
