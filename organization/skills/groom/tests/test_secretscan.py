"""The shared secret-shape detector used by the manifest loader and the snapshot builder (INV-9).

Every secret here is built at runtime, so no secret-shaped literal sits in the repo. Each must-pass
case is real backlog or config text that an earlier detector rejected.
"""

from __future__ import annotations

import random
import string
import sys
from pathlib import Path

import pytest

GROOM_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(GROOM_DIR / "scripts"))

import secretscan as ss  # noqa: E402

URL = "https" + "://"
HEX40 = "0123456789abcdef" * 2 + "01234567"
HEX64 = "9f86d081884c7d65" + "9a2feaa0c55ad015" + "a3bf4f1b2b0b822c" + "d15d6c15b0f00a08"
PEM = "-----BEGIN " + "RSA PRIVATE KEY" + "-----"
OPAQUE = "Zq8Xv2Lm9Pt4Rk7W" + "n3Yb6Hc1Jd5Fg0Qs" + "8Tu2Va77"

MUST_FLAG = {
    "ghp": "ghp_" + "a" * 36,
    "gho": "gho_" + "Z9y8X7w6V5" * 4,
    "ghu": "ghu_" + "b" * 36,
    "ghs": "ghs_" + "c" * 36,
    "ghr": "ghr_" + "d" * 36,
    "ghp-upper": "GHP_" + "a" * 36,
    "github-pat": "github_pat_" + "e" * 30,
    "sk-17": "sk-" + "a" * 17,
    "sk-upper": "SK-" + "Ab1Cd2Ef3Gh4" * 2,
    "slack": "xoxb-" + "1234567890-abcdefghij",
    "slack-upper": "XOXP-" + "1234567890-abcdefghij",
    "aws-akia": "AKIA" + "ABCDEFGH12345678",
    "aws-asia": "ASIA" + "ABCDEFGH12345678",
    "aws-embedded": "x" * 12 + "AKIA" + "Q" * 16,
    "linear": "lin_api_" + "abcdefghij" * 4,
    "linear-upper": "LIN_API_" + "abcdefghij" * 4,
    "bearer": "Authorization: Bearer " + "abcdefghijklmnopqrstuvwxyz0123",
    "bearer-lower": "bearer " + "a" * 30,
    "jwt": "eyJ" + "hbGciOiJIUzI1NiJ9" + ".eyJ" + "zdWIiOiIxMjM0NTY3ODkwIn0" + ".dozjgNryP4J3jVmNHl0w5N",
    "pem": PEM,
    "pem-openssh": "-----BEGIN " + "OPENSSH PRIVATE KEY" + "-----",
    "userinfo-password": "postgres" + "://app:" + "Hunter2Hunter2" + "@db.internal/app",
    "userinfo-token-only": URL + OPAQUE[:30] + "@example.com/r",
    "userinfo-user-only": URL + "someone-with-a-long-login@example.com/r",
    "userinfo-weak-password": "https" + "://admin:hunter@host/x",
    "userinfo-placeholder-plus-real": "https" + "://user:pw@host and " + "postgres" + "://app:" + "Hunter2Hunter2" + "@db/x",
    "userinfo-short-mixed-key": URL + "k3Yx9Zq2mP71" + "@git.example.com/r.git",
    "userinfo-short-mixed-upper-start": URL + "AbCdEf123456789" + "@host/x",
    "userinfo-short-lower-digits": URL + "k3yx9zq2mp71" + "@host/x",
    "opaque": OPAQUE,
    "opaque-in-text": f"the value is {OPAQUE} ok",
    "base64-run": "QWxhZGRpbjpvcGVuIHNlc2FtZQ" * 2 + "Zm9v0",
    "hex-no-context": "key is " + "0123456789abcdef" * 4,
    "assignment-context": "api_key=" + "hunter2hunter2",
    "multi-line": "notes\nmore notes\n" + OPAQUE + "\n",
}

MUST_PASS = {
    "commit-url": URL + "example.com/ExampleOrg/project2/commit/" + HEX40,
    "java-path": "src/main/java/com/Example/Service2/HandlerFactory.java",
    "nix-sri": 'hash = "sha256-' + "47DEQpj8HBSa+/TImW+5JCeuQeRkm5NMpJWZG3hSuFU=" + '";',
    "nix-sri-no-slash": "sha256-" + "47DEQpj8HBSa1xTImW9x5" + "JCeuQeRkm5NMpJWZG3hSuFU=",
    "sha256-checksum": "checksum " + HEX64,
    "sha256-prefixed": "sha256:" + HEX64,
    "sha512-prefixed": "sha512-" + HEX64 * 2,
    "docker-digest": "image@sha256:" + HEX64,
    "git-sha": "fix " + HEX40,
    "git-sha-alone": HEX40,
    "kebab-label": "good-first-issue-for-new-contributors-only",
    "long-branch": "release-candidate-branch-for-version-two-x",
    "camel-case": "AbstractSingletonProxyFactoryBean2Handler",
    "camel-digits": "ISO8601DateTimeFormatter2024Helper",
    "kebab-mixed": "Release-2024-Q3-PlanningDoc-Version2-Final",
    "camel-long": "ConfigureKubernetesClusterAutoscaler2Nodes3Zones",
    "prose": "see Authorization header docs and PRIVATE notes; the skills-based approach",
    "password-prose": "password: required for login",
    "token-prose": "token: see the docs",
    "bearer-prose": "Bearer auth is described below",
    "userinfo-placeholder-pw": "https" + "://user:pw@host/path",
    "userinfo-placeholder-password": "clone with https" + "://user:password@host/repo.git",
    "userinfo-placeholder-angle": "https" + "://user:<password>@host",
    "userinfo-placeholder-x": "https" + "://user:xxxx@host",
    "userinfo-short-login": "clone over ssh" + "://builder@linux-builder.example/repo",
    "userinfo-angle-login": "ssh" + "://<user>@host",
    "userinfo-git-login": URL + "git@host/x",
    "userinfo-login-one-digit": URL + "deploy1@host/x",
    "userinfo-login-two-digits": URL + "user_01@host/x",
    "userinfo-angle-login-bare": "<user>@host",
    "task-word": "task-management-system-overview",
    "asia-word": "asiapacificregionalnetwork",
}


@pytest.mark.parametrize("text", MUST_FLAG.values(), ids=MUST_FLAG.keys())
def test_secret_shapes_are_flagged(text):
    assert ss.scan_text(text), text


@pytest.mark.parametrize("text", MUST_PASS.values(), ids=MUST_PASS.keys())
def test_ordinary_text_passes(text):
    assert ss.scan_text(text) == []


def test_random_tokens_are_flagged():
    """Opaque runs of 40 characters from a base64url alphabet are caught by entropy, any seed."""
    rng = random.Random(7)
    alphabet = string.ascii_letters + string.digits + "-_"
    for _ in range(500):
        token = "".join(rng.choice(alphabet) for _ in range(40))
        if not (any(c.isupper() for c in token) and any(c.islower() for c in token) and any(c.isdigit() for c in token)):
            continue
        assert ss.scan_text(f"value {token} here"), token


def test_kinds_never_contain_the_value():
    for text in MUST_FLAG.values():
        for kind in ss.scan_text(text):
            assert kind in ss.KINDS
            assert kind not in text or len(kind) < 12


def test_scan_mapping_redacts_secret_keys_and_names_paths():
    secret = MUST_FLAG["ghp"]
    findings = ss.scan_mapping({"a": {secret: "x"}, "b": [1, "fine", secret], "c": {"api_key": "Not-a-real-value7"}})
    paths = sorted(f.path for f in findings)
    assert paths == ["a.<redacted key>", "b[2]", "c.api_key"]
    assert all(secret not in f.path for f in findings)
    assert {f.kind for f in findings} <= set(ss.KINDS)


def test_credential_named_key_needs_a_non_trivial_value_in_free_scans():
    assert ss.scan_mapping({"token": ""}) == []
    assert ss.scan_mapping({"password": True}) == []
    assert ss.scan_mapping({"token": "short"}) == []
    assert ss.scan_mapping({"password": "required for login"}) == []
    assert [f.path for f in ss.scan_mapping({"token": "Xy7" * 4})] == ["token"]


def test_strict_keys_reject_any_credential_named_key():
    findings = ss.scan_mapping({"password": True, "x": {"api_key": None}}, strict_keys=True)
    assert sorted(f.path for f in findings) == ["password", "x.api_key"]


def test_scan_value_scalars():
    assert ss.scan_value(PEM, "p") == [ss.Finding("private-key", "p")]
    assert ss.scan_value(5, "p") == []
    assert ss.scan_value(None, "p") == []


def test_key_label():
    assert ss.key_label("title") == "title"
    assert ss.key_label(MUST_FLAG["ghp"]) == ss.REDACTED_KEY
    assert ss.key_label(3) == "3"


# --- quoted and escaped assignments (each fix isolated) --------------------------------------------


QUOTED_VALUE = "Tr0ub4dor" + "&3xyzzy"  # a punctuation character splits the unquoted run


@pytest.mark.parametrize("text", [
    'password = "' + QUOTED_VALUE + '"',
    "password='" + QUOTED_VALUE + "'",
    'db_password: "' + QUOTED_VALUE + '"',
])
def test_a_quoted_value_with_punctuation_is_flagged(text):
    assert "assigned-secret" in ss.scan_text(text)


@pytest.mark.parametrize("text", [
    'secret=\\"' + "Ab12cd34Ef56gh78" + '\\"',
    '{"config": "secret=\\"' + "Ab12cd34Ef56gh78" + '\\""}',
    'token: \\"' + "Zx9" * 5 + '\\"',
])
def test_an_escaped_quote_assignment_is_flagged(text):
    assert "assigned-secret" in ss.scan_text(text)


@pytest.mark.parametrize("text", [
    'password = "see the docs"',
    'password: "required"',
    'token = "TBD"',
    "secret='not set'",
    'password = "' + "x" * 6 + '"',
])
def test_quoted_prose_and_short_or_trivial_values_pass(text):
    assert "assigned-secret" not in ss.scan_text(text)
