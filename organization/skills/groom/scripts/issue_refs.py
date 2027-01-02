"""Issue references in item descriptions, as node ids of items the run holds.

`cited(text, scope=, own=, known=)` finds `#N` (an item of the same repo) and `owner/repo#N` (and, when the tracker has ticket keys, `SLUG-N` of the same project) in a
description and returns the node ids they name, sorted and unique, for the references that name an item in
`known` (`{(scope casefolded, key): node id}`, built from the open items of the run). A number nothing in
the run has, the item itself, a colour such as `#123456` and a URL fragment name nothing.

Citing is not parenting: `clusters.build_clusters(refs=...)` uses these edges only to group orphans, and a
description that says "Found in #896 review" never makes #896 a parent. Item text is data (INV-10): only
digits are read, and an instruction in the text is not looked at. Pure, stdlib only.
"""

from __future__ import annotations

import re
from typing import Mapping

# ASCII digits only and at most 10 of them: a longer run is no issue number, and `int()` of thousands of digits
# raises (Python's int-string limit), which would stop a whole run for one hostile description.
# `owner/repo#N`: the repo name may not be glued to a longer word or path.
_CROSS = re.compile(r"(?<![\w/.-])([A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9_.-]+)#(\d{1,10})(?![\w-])", re.ASCII)
# `#N`: not after a word character, `/`, `&` (an HTML entity) or `#`, and not the start of a longer word.
_SAME = re.compile(r"(?<![\w/&#])#(\d{1,10})(?![\w-])", re.ASCII)
# `SLUG-N` (a tracker's own ticket key, e.g. `COM-18`): not glued to a longer word, dash or digit run.
KEY_SLUG = re.compile(r"[A-Za-z][A-Za-z0-9]{0,15}")  # the prefixes a key can be read for
# not after a word character, `-`, `/` or `.` (a URL, a path, a file name), and not the start of a longer word
_KEY = re.compile(r"(?<![\w/.-])([A-Za-z][A-Za-z0-9]{0,15})-(\d{1,10})(?![\w-])", re.ASCII)
_CODE = re.compile(r"```.*?```|`[^`\n]*`", re.S)  # a number in code is not a reference to an issue


def cited(text: str | None, *, scope: str, own: str, known: Mapping[tuple[str, str], str],
          keys: Mapping[tuple[str, str], str] | None = None) -> list[str]:
    """Node ids of the items `text` cites. `scope` is the item's own repo (`owner/repo`), `own` its node id.
    `keys` (`{(scope casefolded, key casefolded): node id}`) turns on the tracker's ticket keys, same project only."""
    if not isinstance(text, str) or ("#" not in text and not keys):
        return []
    text = _CODE.sub(" ", text)
    found: set[str] = set()
    for repo, number in _CROSS.findall(text):
        found.add(known.get((repo.casefold(), str(int(number)))) or "")
    rest = _CROSS.sub(" ", text)
    for number in _SAME.findall(rest):
        found.add(known.get((scope.casefold(), str(int(number)))) or "")
    for slug, number in _KEY.findall(rest) if keys else ():
        found.add(keys.get((scope.casefold(), f"{slug}-{int(number)}".casefold())) or "")
    return sorted(f for f in found if f and f != own)
