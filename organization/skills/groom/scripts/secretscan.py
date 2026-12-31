"""Shared secret-shape detector for the manifest loader and the snapshot builder (INV-9).

`scan_text(text)` returns the pattern kinds found in a string, `scan_value(value, path)` and
`scan_mapping(obj, path)` return `Finding(kind, path)` tuples. A finding never holds the matched
text, and a key that is itself secret-shaped appears in a path as `<redacted key>`. Stdlib only.

Detected: token prefixes in any case (`ghp_`, `gho_`, `ghu_`, `ghs_`, `ghr_`, `github_pat_`, `sk-`,
`xox?-`, `lin_api_`, `lin_oauth_`, `AKIA`, `ASIA`), bearer tokens, JWTs, private key headers, any URL
userinfo, a value right after a credential word and `:` or `=` (quoted, with escaped quotes, or
bare), hex runs of 48 or more without a
digest context, and opaque runs of 32 or more characters that mix upper, lower and digits with high
entropy or frequent class changes. Allowed: `sha1`/`sha256`/`sha384`/`sha512` digests with their
`:` or `-` prefix (docker digests, nix SRI hashes), hex after a checksum or digest word, 40-character
git SHAs, paths (`/` and `.` split runs), and kebab, snake or camel case words.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from typing import Any, Iterator, Mapping, NamedTuple

REDACTED_KEY = "<redacted key>"

_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("private-key", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY[A-Z ]*-----", re.I)),
    ("github-token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})", re.I)),
    ("api-key", re.compile(r"\bsk-[A-Za-z0-9_-]{16,}", re.I)),
    ("slack-token", re.compile(r"\bxox[abeoprs]-[A-Za-z0-9-]{10,}", re.I)),
    ("linear-token", re.compile(r"\blin_(?:api|oauth)_[A-Za-z0-9]{20,}", re.I)),
    # An embedded key is still a leak, so no word boundary before the prefix; the body stays upper case.
    ("aws-access-key", re.compile(r"(?<![A-Z0-9])(?i:AKIA|ASIA)[A-Z0-9]{16}(?![A-Za-z0-9])")),
    ("bearer-token", re.compile(r"\bbearer\s+[A-Za-z0-9._~+/=-]{20,}", re.I)),
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]*")),
    ("url-userinfo", re.compile(r"://[^/\s@]+@")),
)
KINDS: tuple[str, ...] = tuple(k for k, _ in _PATTERNS) + ("assigned-secret", "hex-run", "opaque-run", "credential-key")

_CREDENTIAL_WORD = r"(?:api[_-]?key|secret|passw(?:or)?d|token|credential|private[_-]?key|access[_-]?key|authorization)"
_KEY_NAME = re.compile(_CREDENTIAL_WORD + r"|bearer", re.I)
# A quote may be escaped (`secret=\"...\"`, text quoted inside JSON). A quoted value runs to its closing
# quote, so punctuation inside it (`"Tr0ub4dor&3..."`) does not split it; an unquoted one keeps the token set.
_ASSIGNED = re.compile(_CREDENTIAL_WORD + r"\w*(?:\\?[\"'])?\s*[:=]\s*"
                       r"(?:\\?[\"']([^\"'\\\s]{12,})|([A-Za-z0-9+/_.~=-]{12,}))", re.I)
# Digests with their algorithm prefix are checksums, not secrets: removed before the run checks.
_DIGEST = re.compile(r"\bsha(?:1|224|256|384|512)[:-][A-Za-z0-9+/]+=*", re.I)
_DIGEST_WORD = re.compile(r"(?:sha(?:1|224|256|384|512)|md5|blake2b?|checksum|digest|hash)\W{0,3}$", re.I)
_HEX_RUN = re.compile(r"(?<![0-9A-Za-z])[0-9a-fA-F]{48,}(?![0-9A-Za-z])")
_OPAQUE_RUN = re.compile(r"[A-Za-z0-9+_=-]{32,}")  # no `/` or `.`: paths and URLs split into short runs


class Finding(NamedTuple):
    kind: str
    path: str


def _entropy(run: str) -> float:
    counts, n = Counter(run), len(run)
    return -sum(c / n * math.log2(c / n) for c in counts.values())


def _class_change_rate(run: str) -> float:
    classes = ["u" if c.isupper() else "l" if c.islower() else "d" for c in run if c.isalnum()]
    return sum(a != b for a, b in zip(classes, classes[1:])) / max(1, len(classes) - 1)


def _opaque(run: str) -> bool:
    if not (re.search(r"[A-Z]", run) and re.search(r"[a-z]", run) and re.search(r"\d", run)):
        return False
    # Random base64url of 32+ chars scores above one of these; camel and kebab case words score below both.
    return _entropy(run) >= 4.4 or _class_change_rate(run) >= 0.4


def _non_trivial(value: str) -> bool:
    return bool(re.search(r"\d", value) or (re.search(r"[A-Z]", value) and re.search(r"[a-z]", value)))


# Not credentials: `scheme://user:placeholder@host` documents a URL shape, and a short bare name
# (`ssh://builder@host`, `ssh://<user>@host`) is a login, not a secret. Exempt: a known placeholder
# password, and a bare login of at most 15 characters that is not key-shaped: no mixed case and fewer
# than 3 digits (`git`, `deploy1`, `user_01`). A 12-character key such as `k3Yx9Zq2mP71` or `k3yx9zq2mp71`
# is key-shaped and stays flagged, like any other password and any longer bare name (a token in the user
# slot is also caught by the prefix and opaque-run rules).
_PLACEHOLDER_USERINFO = re.compile(
    r"://(?:[^/\s@:]+:(?:pw|pass|passwd|password|secret|token|changeme|redacted|x{3,}|\*{3,}|<[^>@/\s]*>)"
    r"|<[^>@/\s]*>)@", re.I)
_BARE_LOGIN = re.compile(r"://([A-Za-z0-9_.-]{1,15})@")


def _login_shaped(match: re.Match[str]) -> str:
    login = match.group(1)
    key_shaped = (re.search(r"[A-Z]", login) and re.search(r"[a-z]", login)) or len(re.findall(r"\d", login)) >= 3
    return match.group(0) if key_shaped else "://"


def scan_text(text: str) -> list[str]:
    """Kinds of the secret shapes in `text`, in pattern order; never the matched text."""
    bare = _BARE_LOGIN.sub(_login_shaped, _PLACEHOLDER_USERINFO.sub("://", text))
    kinds = [kind for kind, rx in _PATTERNS if rx.search(bare if kind == "url-userinfo" else text)]
    if any(_non_trivial(m.group(1) or m.group(2)) for m in _ASSIGNED.finditer(text)):
        kinds.append("assigned-secret")
    rest = _DIGEST.sub(" ", text)
    for m in _HEX_RUN.finditer(rest):
        if not _DIGEST_WORD.search(rest[max(0, m.start() - 24):m.start()]):
            kinds.append("hex-run")
            break
    if any(_opaque(run) for run in _OPAQUE_RUN.findall(rest) if not re.fullmatch(r"[0-9a-fA-F]+", run)):
        kinds.append("opaque-run")
    return kinds


def key_label(key: Any) -> str:
    """A key as it may appear in a message: a secret-shaped key is never echoed."""
    return REDACTED_KEY if isinstance(key, str) and scan_text(key) else str(key)


def _join(path: str, key: Any) -> str:
    label = key_label(key)
    return f"{path}.{label}" if path else label


def scan_value(value: Any, path: str = "") -> list[Finding]:
    """Findings for one scalar; non-strings never match."""
    return [Finding(kind, path) for kind in scan_text(value)] if isinstance(value, str) else []


def _walk(obj: Any, path: str, strict_keys: bool) -> Iterator[Finding]:
    if isinstance(obj, Mapping):
        for key, val in obj.items():
            here = _join(path, key)
            if not isinstance(key, str):
                yield from _walk(val, here, strict_keys)
                continue
            key_kinds = scan_text(key)
            if key_kinds:
                yield Finding(key_kinds[0], here)
            if _KEY_NAME.search(key) and (
                strict_keys
                or (isinstance(val, (str, int, float)) and not isinstance(val, bool) and len(str(val).strip()) >= 8
                    and _non_trivial(str(val)))
            ):
                yield Finding("credential-key", here)
            elif not key_kinds:
                yield from _walk(val, here, strict_keys)
    elif isinstance(obj, (list, tuple)):
        for i, val in enumerate(obj):
            yield from _walk(val, f"{path}[{i}]", strict_keys)
    else:
        yield from scan_value(obj, path)


def scan_mapping(obj: Any, path: str = "", *, strict_keys: bool = False) -> list[Finding]:
    """Findings for every key and value under `obj`, one per pattern kind and place.

    A key named like a credential (`password`, `token`, `api_key`, ...) is a finding when its value is
    a non-trivial scalar, or always with `strict_keys` (the manifest has no such fields).
    """
    return list(_walk(obj, path, strict_keys))
