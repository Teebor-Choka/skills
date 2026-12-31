"""Template and content lint, plus the agent-neutral rule for the core files.

Run: python3 -m pytest engineering/design/skills/interactive-plan/tests
"""
import copy
import importlib.util
import json
import pathlib
import re

import pytest

HERE = pathlib.Path(__file__).resolve().parent
SKILL = HERE.parent


def _load(name):
    spec = importlib.util.spec_from_file_location(name, SKILL / "scripts" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


lint = _load("lint")
TEMPLATE = (SKILL / "assets" / "template.html").read_text(encoding="utf-8")
SAMPLE = json.loads((SKILL / "assets" / "content.sample.json").read_text(encoding="utf-8"))

NEUTRAL = re.compile(r"claude|anthropic|codex|opencode|openai", re.I)


# ---- template ---------------------------------------------------------------

def test_shipped_template_is_clean():
    assert lint.lint_template(TEMPLATE) == []


@pytest.mark.parametrize("snippet,needle", [
    ('<script src="https://evil.example/x.js"></script>', "evil.example"),
    ('<link rel="stylesheet" href="https://cdn.example.com/a.css">', "cdn.example.com"),
    ('<img src="http://tracker.example/p.gif">', "tracker.example"),
    ("<script>fetch('https://api.example.org/x')</script>", "api.example.org"),
    ("<script>document.body.innerHTML = x</script>", "innerHTML"),
    ("<script>eval('1')</script>", "eval"),
    ("<p>sk-abcdefghijklmnopqrstuvwxyz123456</p>", "secret"),
    ("<p>-----BEGIN PRIVATE KEY-----</p>", "secret"),
    ("<p>Ask Claude about this</p>", "agent-neutral"),
    ("<p>works with Codex</p>", "agent-neutral"),
])
def test_template_lint_flags(snippet, needle):
    errs = lint.lint_template(TEMPLATE.replace("</body>", snippet + "</body>"))
    assert any(needle.lower() in e.lower() for e in errs), errs


def test_google_fonts_hosts_are_allowed():
    assert "fonts.googleapis.com" in TEMPLATE
    assert lint.lint_template(TEMPLATE) == []


def test_missing_dark_token_is_flagged():
    mutated = TEMPLATE.replace("--on-accent: #0f1820;", "", 1)
    errs = lint.lint_template(mutated)
    assert any("--on-accent" in e for e in errs), errs


def test_dark_token_without_light_definition_is_flagged():
    mutated = TEMPLATE.replace(":root {", ":root {\n  --only-dark-x: #000;", 0)
    mutated = mutated.replace('--on-accent: #0f1820; color-scheme: dark;',
                              '--on-accent: #0f1820; --ghost: #123456; color-scheme: dark;', 1)
    errs = lint.lint_template(mutated)
    assert any("--ghost" in e for e in errs), errs


def test_body_background_must_use_a_token():
    mutated = re.sub(r"body \{ background: var\(--bg\)", "body { background: #fff", TEMPLATE, count=1)
    assert any("background" in e for e in lint.lint_template(mutated))


def test_template_has_viewport_title_and_reduced_motion():
    assert "<title>" in TEMPLATE
    assert 'name="viewport"' in TEMPLATE
    assert "prefers-reduced-motion" in TEMPLATE


# ---- agent neutrality of core files --------------------------------------------

@pytest.mark.parametrize("rel", [
    "SKILL.md", "assets/template.html", "assets/content.sample.json",
    "assets/event.schema.json", "scripts/bridge.py",
    "references/protocol.md", "references/content.md", "references/workflow.md",
])
def test_core_files_name_no_specific_harness(rel):
    text = (SKILL / rel).read_text(encoding="utf-8")
    assert not NEUTRAL.search(text), f"{rel} names a specific harness"


def test_adapters_reference_may_name_harnesses():
    text = (SKILL / "references" / "adapters.md").read_text(encoding="utf-8")
    assert NEUTRAL.search(text)


# ---- content ----------------------------------------------------------------------

def mutated(fn):
    c = copy.deepcopy(SAMPLE)
    fn(c)
    return lint.lint_content(c)


def test_sample_content_is_clean():
    assert lint.lint_content(SAMPLE) == []


def test_missing_schema_or_title_flagged():
    assert mutated(lambda c: c.pop("schema"))
    assert mutated(lambda c: c.pop("title"))
    assert mutated(lambda c: c.update(sections=[]))


def test_duplicate_and_malformed_section_ids_flagged():
    assert mutated(lambda c: c["sections"][1].update(id=c["sections"][0]["id"]))
    assert mutated(lambda c: c["sections"][0].update(id="has space"))


def test_unknown_block_type_flagged():
    errs = mutated(lambda c: c["sections"][0]["blocks"].append({"type": "html", "html": "<b>x</b>"}))
    assert any("html" in e for e in errs)


def test_unknown_block_key_flagged():
    assert mutated(lambda c: c["sections"][0]["blocks"][0].update(onclick="x"))


def test_non_https_link_flagged():
    assert mutated(lambda c: c["sections"][0]["blocks"][0].update(
        text="see [here](javascript:alert(1))"))
    assert mutated(lambda c: c["sections"][0]["blocks"][0].update(
        text="see [here](http://example.com)"))
    assert not mutated(lambda c: c["sections"][0]["blocks"][0].update(
        text="see [here](https://example.com/docs)"))


@pytest.mark.parametrize("svg", [
    "<svg><script>1</script></svg>",
    '<svg><rect onload="x()"/></svg>',
    '<svg><a href="https://x.example"><rect/></a></svg>',
    "<svg><foreignObject/></svg>",
    "<svg><style>*{}</style></svg>",
    '<svg><image href="data:x"/></svg>',
    '<svg><use href="#a"/></svg>',
])
def test_unsafe_svg_flagged(svg):
    def mut(c):
        for s in c["sections"]:
            for b in s["blocks"]:
                if b["type"] == "diagram":
                    b["svg"] = svg
    assert mutated(mut)


def test_table_row_width_must_match_columns():
    def mut(c):
        for s in c["sections"]:
            for b in s["blocks"]:
                if b["type"] == "table":
                    b["rows"][0]["cells"] = b["rows"][0]["cells"][:-1]
                    return
    assert mutated(mut)


def test_table_group_must_be_declared():
    def mut(c):
        for s in c["sections"]:
            for b in s["blocks"]:
                if b["type"] == "table" and "groups" in b:
                    b["rows"][0]["group"] = "ZZ"
                    return
    assert mutated(mut)


def test_unknown_tone_flagged():
    def mut(c):
        for s in c["sections"]:
            for b in s["blocks"]:
                if b["type"] == "cards":
                    b["items"][0]["tone"] = "purple"
                    return
    assert mutated(mut)


# ---- threads sidecar ---------------------------------------------------------------------

def good_threads():
    return {
        "schema": "interactive-plan/threads/1",
        "threads": [
            {"id": "e3", "type": "comment", "status": "open", "created": "2026-01-01T00:00:00Z",
             "anchor": {"section": "overview"},
             "messages": [{"id": "e3", "author": "user", "ts": "2026-01-01T00:00:00Z", "text": "hi"}]},
            {"id": "e4", "type": "suggestion", "status": "open", "created": "2026-01-01T00:00:01Z",
             "anchor": {"section": "overview", "pid": "/sections/0/blocks/0/text",
                        "quote": "State", "start": 0, "end": 5},
             "suggestion": {"del": "State", "ins": "Write", "state": "pending"},
             "messages": [{"id": "e4", "author": "agent", "ts": "2026-01-01T00:00:01Z", "text": "verb"}]},
        ],
    }


def threads_errs(fn):
    t = good_threads()
    fn(t)
    return lint.lint_threads(t)


def test_good_threads_are_clean():
    assert lint.lint_threads(good_threads()) == []


@pytest.mark.parametrize("fn", [
    lambda t: t.update(schema="interactive-plan/threads/2"),
    lambda t: t["threads"][0].update(type="question"),
    lambda t: t["threads"][0].update(status="done"),
    lambda t: t["threads"][0]["messages"][0].update(author="bot"),
    lambda t: t["threads"][1].update(id="e3"),
    lambda t: t["threads"][1]["suggestion"].update(state="weird"),
    lambda t: t["threads"][1].pop("suggestion"),
    lambda t: t["threads"][0].update(suggestion={"del": "", "ins": "x", "state": "pending"}),
    lambda t: t["threads"][0].update(messages=[]),
    lambda t: t["threads"][0].update(extra=1),
])
def test_bad_threads_flagged(fn):
    assert threads_errs(fn)


def test_diagram_without_a_viewbox_is_flagged():
    def mut(c):
        for s in c["sections"]:
            for b in s["blocks"]:
                if b["type"] == "diagram":
                    b["svg"] = "<svg><rect width=\"10\" height=\"10\"/></svg>"
    assert any("viewBox" in e for e in mutated(mut))


def test_sample_content_uses_every_block_type():
    used = {b["type"] for s in SAMPLE["sections"] for b in s["blocks"]}
    assert used == {"p", "list", "callout", "cards", "table", "diagram", "note"}


def test_shipped_files_carry_no_local_paths_addresses_or_tokens():
    """The skill ships to a public repo: no home-directory or temp paths, no non-loopback IPv4 address,
    no long token in a URL. (Names of private hosts are kept out by review, not listed here.)"""
    banned = re.compile(r"/Users/|/home/[a-z]|/private/|/var/folders|/tmp/claude|scratchpad|"
                        r"\b(?!127\.0\.0\.1\b)\d{1,3}(\.\d{1,3}){3}\b|[?&]t=[A-Za-z0-9_-]{20,}", re.I)
    for p in sorted(SKILL.rglob("*")):
        if not p.is_file() or "__pycache__" in p.parts or p.suffix == ".pyc" or p.name == pathlib.Path(__file__).name:
            continue
        hit = banned.search(p.read_text(encoding="utf-8", errors="ignore"))
        assert not hit, f"{p.relative_to(SKILL)} contains {hit.group(0)!r}"
