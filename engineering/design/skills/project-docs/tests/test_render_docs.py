"""Tests for scripts/render_docs.py (spec AT-11 to AT-25, plus the trigger audit and the --base rules).

AT-18 (prettier) runs only where prettier is installed; the formatter exclude itself is P4.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
from collections.abc import Mapping
from pathlib import Path

import pytest

import render_docs  # noqa: E402  (path wired in conftest.py)
from docs_helpers import cargo_member, cargo_workspace, package_json, policy, write, write_page

SCRIPT = Path(render_docs.__file__)
FIXTURES = Path(__file__).resolve().parent / "fixtures"
ARCH = "docs/generated/architecture.md"
HTML = "docs/generated/index.html"


class _GitEnv(Mapping):
    def __init__(self, d):
        self._d = dict(d)

    def __getitem__(self, key):
        if key == "PATH":
            return os.environ.get("PATH", "")
        return self._d[key]

    def get(self, key, default=None):
        if key == "PATH":
            return os.environ.get("PATH", default)
        return self._d.get(key, default)

    def copy(self):
        d = dict(self._d)
        d["PATH"] = os.environ.get("PATH", "")
        return d

    def items(self):
        for k in self:
            yield (k, self[k])

    def __iter__(self):
        return iter(self._d)

    def __len__(self):
        return len(self._d)


GIT_ENV = _GitEnv({**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.org",
                   "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.org",
                   "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"})


def git(repo: Path, *args: str) -> str:
    r = subprocess.run(["git", "-C", str(repo), *args], env=GIT_ENV, capture_output=True, text=True)
    assert r.returncode == 0, f"git {args}: {r.stderr}"
    return r.stdout.strip()


def commit(repo: Path, message: str) -> str:
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", message)
    return git(repo, "rev-parse", "HEAD")


def run(repo: Path, *args: str, env: dict | None = None) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(SCRIPT), str(repo), *args], capture_output=True,
                          text=True, env=env or GIT_ENV, timeout=120)


def bare_project(tmp_path: Path, components=(("Zeta", ()), ("alpha", ()), ("mid", ("Zeta",)),
                                              ("app", ("mid",)))) -> Path:
    """The conformant docs tree plus component pages, no manifests and no git."""
    dest = tmp_path / "bare"
    shutil.copytree(FIXTURES / "conformant", dest)
    for name, deps in components:
        write_page(dest, name, f"crates/{name}", deps)
    return dest


def git_project(tmp_path: Path) -> tuple[Path, str]:
    """A Cargo workspace (a, b depends on a) with pages and committed generated files."""
    dest = tmp_path / "proj"
    shutil.copytree(FIXTURES / "conformant", dest)
    cargo_workspace(dest)
    cargo_member(dest, "a")
    cargo_member(dest, "b", deps=("a",))
    write_page(dest, "a", "crates/a")
    write_page(dest, "b", "crates/b", ("a",))
    git(dest, "init", "-q", "-b", "main")
    assert run(dest).returncode == 0
    return dest, commit(dest, "base")


def append(path: Path, text: str) -> None:
    path.write_text(path.read_text() + text)


def warnings(r: subprocess.CompletedProcess) -> list[str]:
    return [ln for ln in r.stderr.splitlines() if "component-page-stale" in ln]


# --- AT-11: determinism -------------------------------------------------------


def test_same_input_is_byte_identical(tmp_path):
    repo = bare_project(tmp_path)
    first = render_docs.render(repo)
    assert set(first) == {ARCH, HTML}
    assert render_docs.render(repo) == first


def test_shuffled_filesystem_order_gives_the_same_output(tmp_path, monkeypatch):
    repo = bare_project(tmp_path)
    write(repo, "docs/design/b.md", "# b\n")
    write(repo, "docs/design/a.md", "# a\n")
    expected = render_docs.render(repo)
    real_walk = os.walk

    def reversed_walk(*args, **kwargs):
        for root, dirs, files in real_walk(*args, **kwargs):
            dirs.reverse()
            files.reverse()
            yield root, dirs, files

    monkeypatch.setattr(os, "walk", reversed_walk)
    assert render_docs.render(repo) == expected


def test_locale_does_not_change_the_output(tmp_path):
    repo = bare_project(tmp_path)
    assert run(repo, env={**GIT_ENV, "LC_ALL": "C"}).returncode == 0
    first = [(repo / ARCH).read_bytes(), (repo / HTML).read_bytes()]
    assert run(repo, env={**GIT_ENV, "LC_ALL": "de_DE.UTF-8"}).returncode == 0
    assert [(repo / ARCH).read_bytes(), (repo / HTML).read_bytes()] == first
    assert first[0].decode() == render_docs.render(repo)[ARCH]


def test_output_has_no_absolute_path_clock_or_crlf(tmp_path):
    repo = bare_project(tmp_path)
    overview = repo / "docs/overview.md"
    overview.write_bytes(overview.read_bytes().replace(b"\n", b"\r\n"))
    out = render_docs.render(repo)
    for text in out.values():
        assert str(tmp_path) not in text
        assert "\r" not in text
        assert text.endswith("\n") and not text.endswith("\n\n")
        assert not re.search(r"generated (at|on)\b|\d{2}:\d{2}:\d{2}", text)
    assert out[ARCH].startswith("<!-- generated by render_docs.py; do not edit -->\n")


# --- AT-12: order and layers --------------------------------------------------


def test_project_layer_comes_first_in_contract_order(tmp_path):
    repo = bare_project(tmp_path)
    write(repo, "docs/design/zeta.md", "# zeta\n")
    write(repo, "docs/design/alpha.md", "# alpha\n")
    text = render_docs.render(repo)[ARCH]
    assert text.index("\n## Project\n") < text.index("\n## Components\n")
    order = [text.index(f"(../{rel}") for rel in
             ("overview.md", "spec.md", "process.md", "design/alpha.md", "design/zeta.md",
              "decisions/README.md", "decisions/use-sqlite.md")]
    assert order == sorted(order)
    assert text.index("(../decisions/use-sqlite.md") < text.index("\n## Components\n")


def test_components_follow_the_graph_dependencies_first_ties_by_codepoint(tmp_path):
    text = render_docs.render(bare_project(tmp_path))[ARCH]
    graph = text.index("\n### Dependency graph\n")
    heads = [text.index(f"\n### {n}\n") for n in ("Zeta", "alpha", "mid", "app")]
    assert graph < heads[0] and heads == sorted(heads)
    # Zeta sorts before alpha by codepoint ('Z' is 90, 'a' is 97), which a locale sort would reverse.


def test_component_section_has_purpose_and_derived_used_by(tmp_path):
    text = render_docs.render(bare_project(tmp_path))[ARCH]
    zeta = text[text.index("\n### Zeta\n"):text.index("\n### alpha\n")]
    assert "Does one thing." in zeta
    assert "Used by: mid\n" in zeta
    assert "A -> B" in zeta
    assert "(../components/Zeta.md#flow)" in zeta
    assert "Used by: none\n" in text[text.index("\n### app\n"):]


def test_dependency_graph_is_a_flowchart_of_depends_on(tmp_path):
    text = render_docs.render(bare_project(tmp_path))[ARCH]
    graph = text[text.index("### Dependency graph"):text.index("\n### Zeta\n")]
    assert "```d2\ndirection: right" in graph
    ids = {n: re.search(rf'(n\d+): "{n}"', graph).group(1) for n in ("mid", "Zeta")}
    assert f"{ids['mid']} -> {ids['Zeta']}" in graph


# --- AT-13: nested fences -----------------------------------------------------


def test_mermaid_block_containing_a_fence_gets_a_longer_fence(tmp_path):
    repo = bare_project(tmp_path)
    policy(repo, {"docs": {"diagrams": {"format": "mermaid"}}})
    write(repo, "docs/design/nested.md",
          '# nested\n\n## Flow\n\nHas a fence inside.\n\n~~~mermaid\nflowchart TD\n  A["x ``` y"]\n~~~\n\n'
          '## Deeper\n\n```mermaid\nflowchart TD\n  B["x ```` y"]\n```\n')
    text = render_docs.render(repo)[ARCH]
    assert '````mermaid\nflowchart TD\n  A["x ``` y"]\n````\n' in text
    assert '`````mermaid\nflowchart TD\n  B["x ```` y"]\n`````\n' in text


def test_fence_is_three_backticks_when_the_body_has_none(tmp_path):
    text = render_docs.render(bare_project(tmp_path))[ARCH]
    assert "```d2\ndirection: right\nclient -> widgetd:" in text


# --- diagram sections ---------------------------------------------------------


def test_diagram_carries_heading_first_paragraph_and_source_link(tmp_path):
    repo = bare_project(tmp_path)
    long = "word " * 200
    write(repo, "docs/design/long.md",
          f"# long\n\n## Flow\n\n{long}\n\nsecond paragraph\n\n```mermaid\nflowchart TD\n  A-->B\n```\n")
    text = render_docs.render(repo)[ARCH]
    section = text[text.index("(../design/long.md"):]
    assert "Flow" in section and "(../design/long.md#flow)" in section
    assert "second paragraph" not in section
    para = re.search(r"(word )+word?\S*", section).group(0)
    assert len(para) <= 400


def test_repeated_headings_get_distinct_anchors(tmp_path):
    repo = bare_project(tmp_path)
    write(repo, "docs/design/dup.md",
          "# dup\n\n## Flow\n\n```mermaid\nflowchart TD\n  A-->B\n```\n\n## Flow\n\n"
          "```mermaid\nflowchart TD\n  C-->D\n```\n")
    text = render_docs.render(repo)[ARCH]
    assert "(../design/dup.md#flow)" in text and "(../design/dup.md#flow-1)" in text


# --- AT-14 and the HTML page --------------------------------------------------


def test_html_escapes_every_interpolated_string(tmp_path):
    repo = bare_project(tmp_path)
    policy(repo, {"docs": {"diagrams": {"format": "mermaid"}}})
    write(repo, "docs/design/xss.md",
          '---\ntitle: <script>alert(1)</script>\n---\n\n## Flow <img src=x onerror=1> & "q"\n\n'
          'Para <b>bold</b>.\n\n```mermaid\nflowchart TD\n  A["<script>alert(2)</script>"]\n```\n')
    page = render_docs.render(repo)[HTML]
    assert "<script>alert" not in page and "<img src=x" not in page and "<b>bold" not in page
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page
    assert "&lt;script&gt;alert(2)&lt;/script&gt;" in page
    assert "&amp; &quot;q&quot;" in page or "&amp; &#x27;q&#x27;" in page or "&amp; \"q\"" in page


def test_html_has_pinned_mermaid_themes_and_scrolling_frames(tmp_path):
    repo = bare_project(tmp_path)
    policy(repo, {"docs": {"diagrams": {"format": "mermaid"}}})
    page = render_docs.render(repo)[HTML]
    assert re.search(r'<script src="https://cdn\.jsdelivr\.net/npm/mermaid@\d+\.\d+\.\d+/dist/mermaid\.min\.js"'
                     r'[^>]*integrity="sha384-[A-Za-z0-9+/=]{64}"', page)
    assert "prefers-color-scheme: dark" in page
    assert re.search(r"\.frame\s*\{[^}]*overflow-x:\s*auto", page)
    assert 'class="frame"' in page
    assert 'name="viewport"' in page
    assert page.index(">Project<") < page.index(">Components<")


def test_html_has_zero_cdn_in_d2_mode(tmp_path):
    repo = bare_project(tmp_path)
    page = render_docs.render(repo)[HTML]
    assert "cdn.jsdelivr.net" not in page
    assert 'name="viewport"' in page
    assert page.index(">Project<") < page.index(">Components<")


# --- AT-15: --check -----------------------------------------------------------


def test_check_passes_and_writes_nothing(tmp_path):
    repo = bare_project(tmp_path)
    assert run(repo, "--check", "--no-trigger").returncode == 0
    assert not (repo / "docs/generated").exists()


def test_check_fails_on_broken_diagram(tmp_path):
    repo = bare_project(tmp_path)
    (repo / "docs/diagrams/overview.d2").write_text("broken { syntax error")
    r = run(repo, "--check", "--no-trigger")
    assert r.returncode == 1
    assert "diagram-syntax" in r.stderr


def test_check_writes_nothing(tmp_path):
    repo = bare_project(tmp_path)
    run(repo, "--check", "--no-trigger")
    assert not (repo / "docs/generated").exists()


# --- AT-16, AT-17: input failures ---------------------------------------------


def test_unterminated_fence_exits_2_with_file_and_line_and_writes_nothing(tmp_path):
    repo = bare_project(tmp_path)
    write(repo, "docs/design/open.md", "# open\n\n## Flow\n\n```mermaid\nflowchart TD\n  A-->B\n")
    r = run(repo)
    assert r.returncode == 2
    assert "docs/design/open.md:5" in r.stderr
    assert not (repo / "docs/generated").exists()


def test_no_docs_directory_exits_2(tmp_path):
    (tmp_path / "empty").mkdir()
    r = run(tmp_path / "empty")
    assert r.returncode == 2 and "docs" in r.stderr


def test_bad_component_frontmatter_exits_2_naming_the_page(tmp_path):
    repo = bare_project(tmp_path)
    page = repo / "docs/components/alpha.md"
    page.write_text(page.read_text().replace("component: alpha\n", ""))
    r = run(repo)
    assert r.returncode == 2 and "docs/components/alpha.md" in r.stderr
    assert not (repo / "docs/generated").exists()


def test_depends_on_cycle_exits_2_naming_it(tmp_path):
    repo = bare_project(tmp_path, components=(("a", ("b",)), ("b", ("c",)), ("c", ("a",)), ("z", ())))
    r = run(repo)
    assert r.returncode == 2
    assert "cycle" in r.stderr and "a -> b -> c -> a" in r.stderr
    assert not (repo / "docs/generated").exists()


# --- AT-18 --------------------------------------------------------------------


@pytest.mark.skipif(shutil.which("prettier") is None, reason="prettier is not installed here")
def test_prettier_leaves_the_markdown_output_unchanged(tmp_path):
    repo = bare_project(tmp_path)
    run(repo)
    before = (repo / ARCH).read_bytes()
    subprocess.run(["prettier", "--write", str(repo / ARCH)], check=True, capture_output=True)
    assert (repo / ARCH).read_bytes() == before


# --- AT-19, AT-20: the update trigger -----------------------------------------


def test_new_public_fn_without_a_page_change_warns(tmp_path):
    repo, base = git_project(tmp_path)
    append(repo / "crates/a/src/lib.rs", "pub fn extra() {}\n")
    commit(repo, "feat: extra")
    r = run(repo, "--check", "--base", base)
    assert r.returncode == 0
    assert "warning: component-page-stale: a: crates/a/src/lib.rs" in r.stderr
    assert not any(": b:" in w for w in warnings(r))


def test_fail_mode_exits_1_on_the_same_hit(tmp_path):
    repo, base = git_project(tmp_path)
    append(repo / "crates/a/src/lib.rs", "pub fn extra() {}\n")
    commit(repo, "feat: extra")
    r = run(repo, "--check", "--base", base, "--trigger", "fail")
    assert r.returncode == 1 and "component-page-stale: a:" in r.stderr
    policy(repo, "docs:\n  components:\n    trigger: fail")
    assert run(repo, "--check", "--base", base).returncode == 1
    assert run(repo, "--check", "--base", base, "--trigger", "warn").returncode == 0
    assert run(repo, "--check", "--base", base, "--no-trigger", "--trigger", "fail").returncode == 0


@pytest.mark.parametrize("edit", [
    ("crates/a/src/lib.rs", "pub(crate) fn hidden() {}\n"),
    ("crates/a/src/lib.rs", "pub(super) struct S;\npub(in crate::x) fn y() {}\n"),
    ("crates/a/src/lib.rs", "fn private() {}\n// pub fn in a comment\n"),
    ("crates/a/tests/it.rs", "pub fn helper() {}\n"),
    ("crates/a/examples/demo.rs", "pub fn demo() {}\n"),
    ("crates/a/src/lib_test.rs", "pub fn t() {}\n"),
], ids=["pub-crate", "pub-super-in", "private", "tests-dir", "examples-dir", "test-suffix"])
def test_non_surface_changes_do_not_warn(tmp_path, edit):
    repo, base = git_project(tmp_path)
    rel, text = edit
    write(repo, rel, (repo / rel).read_text() + text if (repo / rel).exists() else text)
    commit(repo, "chore: internal")
    r = run(repo, "--check", "--base", base)
    assert r.returncode == 0 and not warnings(r), r.stderr


def test_whitespace_only_change_does_not_warn(tmp_path):
    repo, base = git_project(tmp_path)
    lib = repo / "crates/a/src/lib.rs"
    lib.write_text(lib.read_text().replace("pub fn Thing() {}", "    pub  fn Thing() {  }"))
    commit(repo, "style: reindent")
    r = run(repo, "--check", "--base", base)
    assert r.returncode == 0 and not warnings(r), r.stderr


@pytest.mark.parametrize("rel,text", [
    ("src/api.ts", "export function f() {}\n"),
    ("pkg/mod.py", "def public():\n    pass\n"),
    ("pkg/mod.py", "__all__ = ['x']\n"),
    ("pkg/mod.py", "class Public:\n    pass\n"),
    ("go/x.go", "func Exported() {}\n"),
    ("go/x.go", "func (r *T) Method() {}\n"),
    ("go/x.go", "type Thing struct{}\n"),
])
def test_other_ecosystems_surface_patterns_warn(tmp_path, rel, text):
    repo, base = git_project(tmp_path)
    write(repo, f"crates/a/{rel}", text)
    commit(repo, "feat: surface")
    assert f"component-page-stale: a: crates/a/{rel}" in run(repo, "--check", "--base", base).stderr


@pytest.mark.parametrize("rel,text", [
    ("pkg/mod.py", "def _private():\n    pass\n"),
    ("pkg/mod.py", "    def method(self):\n        pass\n"),
    ("go/x.go", "func unexported() {}\n"),
    ("src/api.ts", "const x = 1;\n"),
])
def test_other_ecosystems_non_surface_lines_do_not_warn(tmp_path, rel, text):
    repo, base = git_project(tmp_path)
    write(repo, f"crates/a/{rel}", text)
    commit(repo, "chore: internal")
    assert not warnings(run(repo, "--check", "--base", base))


def test_wiring_edit_in_a_manifest_warns_and_a_version_bump_does_not(tmp_path):
    repo, base = git_project(tmp_path)
    manifest = repo / "crates/b/Cargo.toml"
    manifest.write_text(manifest.read_text().replace('version = "0.1.0"', 'version = "0.1.1"'))
    bump = commit(repo, "chore: bump")
    assert not warnings(run(repo, "--check", "--base", base))
    manifest.write_text(manifest.read_text().replace('path = "../a"', 'path = "../a", version = "0.1"'))
    commit(repo, "build: pin a")
    assert "component-page-stale: b: crates/b/Cargo.toml" in run(repo, "--check", "--base", bump).stderr


def test_page_body_change_satisfies_the_trigger(tmp_path):
    repo, base = git_project(tmp_path)
    append(repo / "crates/a/src/lib.rs", "pub fn extra() {}\n")
    page = repo / "docs/components/a.md"
    page.write_text(page.read_text().replace("Calls nothing.", "Calls the disk."))
    commit(repo, "feat: extra")
    r = run(repo, "--check", "--base", base)
    assert r.returncode == 0 and not warnings(r), r.stderr


def test_updated_only_page_edit_does_not_satisfy_the_trigger(tmp_path):
    repo, base = git_project(tmp_path)
    append(repo / "crates/a/src/lib.rs", "pub fn extra() {}\n")
    page = repo / "docs/components/a.md"
    page.write_text(page.read_text().replace("updated: 2026-11-19", "updated: 2026-11-20"))
    commit(repo, "feat: extra")
    assert "component-page-stale: a:" in run(repo, "--check", "--base", base).stderr


def test_whitespace_only_page_edit_does_not_satisfy_the_trigger(tmp_path):
    repo, base = git_project(tmp_path)
    append(repo / "crates/a/src/lib.rs", "pub fn extra() {}\n")
    page = repo / "docs/components/a.md"
    page.write_text(page.read_text().replace("Calls nothing.", "Calls   nothing."))
    commit(repo, "feat: extra")
    assert "component-page-stale: a:" in run(repo, "--check", "--base", base).stderr


def test_docs_unchanged_trailer_satisfies_only_for_that_component_with_a_reason(tmp_path):
    repo, base = git_project(tmp_path)
    append(repo / "crates/a/src/lib.rs", "pub fn extra() {}\n")
    commit(repo, "feat: extra\n\nDocs-Unchanged: a: internal helper, not documented")
    r = run(repo, "--check", "--base", base)
    assert r.returncode == 0 and not warnings(r), r.stderr
    for trailer in ("Docs-Unchanged: b: wrong component", "Docs-Unchanged: a:", "Docs-Unchanged: a"):
        append(repo / "crates/a/src/lib.rs", "pub fn more() {}\n")
        tip = commit(repo, f"feat: more\n\n{trailer}")
        # the earlier trailer commit sits in the range, so measure from the commit before this one
        r = run(repo, "--check", "--base", f"{tip}~1")
        assert "component-page-stale: a:" in r.stderr, trailer


def test_reasonless_trailer_does_not_swallow_the_next_line_or_commit(tmp_path):
    repo, base = git_project(tmp_path)
    append(repo / "crates/a/src/lib.rs", "pub fn extra() {}\n")
    commit(repo, "feat: extra\n\nDocs-Unchanged: a:\nCo-Authored-By: x <x@example.org>")
    assert "component-page-stale: a:" in run(repo, "--check", "--base", base).stderr
    before = git(repo, "rev-parse", "HEAD")
    append(repo / "crates/a/src/lib.rs", "pub fn more() {}\n")
    commit(repo, "feat: more\n\nDocs-Unchanged: a:")
    git(repo, "commit", "-q", "--allow-empty", "-m", "a reason on the next commit is not the trailer's reason")
    assert "component-page-stale: a:" in run(repo, "--check", "--base", before).stderr


def test_rendered_output_leaves_the_project_valid(tmp_path):
    repo = bare_project(tmp_path)
    assert run(repo).returncode == 0
    import validate_docs
    assert not [f for f in validate_docs.validate_project(repo) if "generated" in f.file]


def test_trigger_does_not_run_without_a_component_layer(tmp_path):
    repo, base = git_project(tmp_path)
    shutil.rmtree(repo / "docs/components")
    run(repo)
    commit(repo, "docs: drop components")
    append(repo / "crates/a/src/lib.rs", "pub fn extra() {}\n")
    commit(repo, "feat: extra")
    r = run(repo, "--check", "--trigger", "fail")
    assert r.returncode == 0 and "trigger-skipped" not in r.stderr and not warnings(r)


# --- AT-21, AT-22: the diff base ----------------------------------------------


def test_no_implicit_base_warns_and_skips_exit_0_warn_1_fail(tmp_path):
    repo, _ = git_project(tmp_path)
    r = run(repo, "--check")
    assert r.returncode == 0 and "warning: trigger-skipped: no diff base" in r.stderr
    r = run(repo, "--check", "--trigger", "fail")
    assert r.returncode == 1 and "trigger-skipped: no diff base" in r.stderr
    assert "trigger-skipped" not in run(repo, "--check", "--no-trigger").stderr


def test_a_directory_that_is_not_a_repo_skips_the_trigger_the_same_way(tmp_path):
    repo = bare_project(tmp_path)
    run(repo)
    r = run(repo, "--check")
    assert r.returncode == 0 and "trigger-skipped: no diff base" in r.stderr


def test_implicit_base_is_the_upstream_merge_base(tmp_path):
    repo, base = git_project(tmp_path)
    git(repo, "update-ref", "refs/remotes/origin/main", base)
    git(repo, "remote", "add", "origin", str(repo))
    git(repo, "config", "branch.main.remote", "origin")
    git(repo, "config", "branch.main.merge", "refs/heads/main")
    append(repo / "crates/a/src/lib.rs", "pub fn extra() {}\n")
    commit(repo, "feat: extra")
    r = run(repo, "--check")
    assert "trigger-skipped" not in r.stderr and "component-page-stale: a:" in r.stderr


def test_implicit_base_falls_back_to_origin_head(tmp_path):
    repo, base = git_project(tmp_path)
    git(repo, "update-ref", "refs/remotes/origin/main", base)
    git(repo, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")
    append(repo / "crates/a/src/lib.rs", "pub fn extra() {}\n")
    commit(repo, "feat: extra")
    r = run(repo, "--check")
    assert "trigger-skipped" not in r.stderr and "component-page-stale: a:" in r.stderr


def test_explicit_base_missing_from_a_shallow_clone_exits_2(tmp_path):
    repo, base = git_project(tmp_path)
    append(repo / "crates/a/src/lib.rs", "pub fn extra() {}\n")
    commit(repo, "feat: extra")
    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", "-q", "--depth", "1", f"file://{repo}", str(clone)], check=True,
                   env=GIT_ENV, capture_output=True)
    for mode in ((), ("--check",), ("--pr-summary",)):
        r = run(clone, *mode, "--base", base)
        assert r.returncode == 2 and base[:7] in r.stderr, mode
    assert run(clone, "--check", "--base", base, "--trigger", "fail").returncode == 2


def test_unresolvable_explicit_base_exits_2_in_every_mode(tmp_path):
    repo, _ = git_project(tmp_path)
    modes = ((), ("--check",), ("--check", "--trigger", "fail"), ("--check", "--no-trigger"), ("--pr-summary",))
    for mode in modes:
        r = run(repo, *mode, "--base", "no-such-ref")
        assert r.returncode == 2 and "no-such-ref" in r.stderr, mode
    plain = bare_project(tmp_path / "plain")  # no component layer, so the trigger never asks for a base
    shutil.rmtree(plain / "docs/components")
    git(plain, "init", "-q", "-b", "main")
    commit(plain, "base")
    assert run(plain, "--check", "--base", "no-such-ref").returncode == 2


# --- needs-input and the Python rules (AT-25) ---------------------------------


def test_trigger_halts_with_needs_input_for_an_unparseable_workspace(tmp_path):
    repo, base = git_project(tmp_path)
    write(repo, "pnpm-workspace.yaml", "packages:\n  - 'packages/*'\n")
    commit(repo, "build: pnpm")
    r = run(repo, "--check", "--base", base)
    assert r.returncode == 3
    assert json.loads(r.stdout)["status"] == "needs-input"
    assert json.loads(r.stdout)["missing"][0]["field"] == "components"


def test_without_tomllib_cargo_exits_2_naming_the_file_and_package_json_works(tmp_path, monkeypatch, capsys):
    monkeypatch.setitem(sys.modules, "tomllib", None)  # as on Python 3.9 and 3.10
    repo, base = git_project(tmp_path)
    assert render_docs.main([str(repo), "--check", "--base", base]) == 2
    assert "Cargo.toml" in capsys.readouterr().err

    js = tmp_path / "js"
    shutil.copytree(FIXTURES / "conformant", js)
    package_json(js, "", "root", workspaces=["packages/*"])
    package_json(js, "packages/a", "a")
    write_page(js, "a", "packages/a")
    git(js, "init", "-q", "-b", "main")
    assert render_docs.main([str(js)]) == 0
    first = commit(js, "base")
    write(js, "packages/a/index.ts", "export const x = 1;\n")
    commit(js, "feat: x")
    capsys.readouterr()
    assert render_docs.main([str(js), "--check", "--base", first]) == 0
    assert "component-page-stale: a: packages/a/index.ts" in capsys.readouterr().err


def test_render_alone_needs_no_toml_parser(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "tomllib", None)
    repo = bare_project(tmp_path)
    write(repo, "Cargo.toml", '[package]\nname = "x"\n')
    assert render_docs.main([str(repo)]) == 0


def test_old_python_exits_2_naming_the_interpreter(tmp_path, capsys):
    repo = bare_project(tmp_path)
    assert render_docs.main([str(repo)], version=(3, 12, 9)) == 2
    err = capsys.readouterr().err
    assert "3.12.9" in err and "3.13" in err
    assert not (repo / "docs/generated").exists()


# --- AT-23: --pr-summary ------------------------------------------------------


def pr_repo(tmp_path: Path, remote: str | None = "git@github.com:acme/widgetd.git") -> tuple[Path, str, str]:
    repo, base = git_project(tmp_path)
    overview_d2 = repo / "docs/diagrams/overview.d2"
    overview_d2.write_text(overview_d2.read_text().replace('widgetd -> db: "insert"', 'widgetd -> store: "insert"'))
    run(repo)
    head = commit(repo, "docs: change overview diagram")
    if remote:
        git(repo, "remote", "add", "origin", remote)
    return repo, base, head


def test_pr_summary_links_head_and_shows_only_changed_docs(tmp_path):
    repo, base, head = pr_repo(tmp_path)
    r = run(repo, "--pr-summary", "--base", base)
    assert r.returncode == 0
    link = f"https://github.com/acme/widgetd/blob/{head}/docs/diagrams/overview.d2"
    assert r.stdout.count(link) == 1
    assert 'widgetd -> store: "insert"' in r.stdout
    assert "docs/diagrams/overview.d2" in r.stdout
    assert "INSERT" not in r.stdout  # spec.md did not change
    assert "generated by render_docs.py" not in r.stdout  # generated files are excluded
    assert "```d2" in r.stdout


@pytest.mark.parametrize("remote", ["https://github.com/acme/widgetd.git", "ssh://git@github.com/acme/widgetd.git",
                                    "git@github.com:acme/widgetd"])
def test_pr_summary_github_remote_forms(tmp_path, remote):
    repo, base, head = pr_repo(tmp_path, remote)
    link = f"https://github.com/acme/widgetd/blob/{head}/docs/diagrams/overview.d2"
    assert link in run(repo, "--pr-summary", "--base", base).stdout


def test_pr_summary_non_github_remote_uses_the_relative_form(tmp_path):
    repo, base, head = pr_repo(tmp_path, "https://git.example.org/acme/widgetd.git")
    out = run(repo, "--pr-summary", "--base", base).stdout
    assert f"docs/diagrams/overview.d2 @ {head}" in out
    assert "https://" not in out


def test_pr_summary_without_a_remote_uses_the_relative_form(tmp_path):
    repo, base, head = pr_repo(tmp_path, None)
    assert f"docs/diagrams/overview.d2 @ {head}" in run(repo, "--pr-summary", "--base", base).stdout


def test_pr_summary_warns_when_head_is_unpushed_and_not_when_pushed(tmp_path):
    repo, base, head = pr_repo(tmp_path)
    r = run(repo, "--pr-summary", "--base", base)
    assert "unpushed" in r.stderr and "after push" in r.stderr
    git(repo, "update-ref", "refs/remotes/origin/main", head)
    assert "unpushed" not in run(repo, "--pr-summary", "--base", base).stderr


def test_pr_summary_truncates_an_oversized_block_with_the_count(tmp_path):
    repo, base = git_project(tmp_path)
    policy(repo, {"docs": {"diagrams": {"format": "mermaid"}}})
    body = "".join(f"## Big {i}\n\nPara {i}.\n\n```mermaid\nflowchart TD\n" + "".join(
        f"  N{i}x{j}[node {j}] --> N{i}x{j + 1}\n" for j in range(700)) + "```\n\n" for i in range(5))
    write(repo, "docs/design/big.md", "# big\n\n" + body)
    commit(repo, "docs: big")
    out = run(repo, "--pr-summary", "--base", base).stdout
    assert len(out) <= 60_000
    shown = out.count("```mermaid")
    m = re.search(r"^(\d+) more diagrams omitted$", out, re.M)
    assert m and 0 < shown < 5 and shown + int(m.group(1)) == 5
    assert "Big 0" in out  # drops from the end


# --- trigger audit ------------------------------------------------------------


def test_trigger_audit_lists_exactly_the_hits_with_no_page_change(tmp_path):
    repo, base = git_project(tmp_path)
    append(repo / "crates/a/src/lib.rs", "pub fn hit() {}\n")
    hit = commit(repo, "feat: hit")
    append(repo / "crates/a/src/lib.rs", "pub fn documented() {}\n")
    page = repo / "docs/components/a.md"
    page.write_text(page.read_text().replace("Calls nothing.", "Calls the disk."))
    commit(repo, "feat: documented")
    append(repo / "crates/b/src/lib.rs", "pub fn waived() {}\n")
    commit(repo, "feat: waived\n\nDocs-Unchanged: b: internal")
    append(repo / "crates/a/src/lib.rs", "fn private() {}\n")
    commit(repo, "chore: private")
    r = run(repo, "--trigger-audit", f"{base}..HEAD")
    assert r.returncode == 0
    rows = [ln.split("\t") for ln in r.stdout.splitlines() if ln.strip()]
    assert rows == [[hit, "a", "crates/a/src/lib.rs"]]


def test_trigger_audit_unresolvable_range_exits_2(tmp_path):
    repo, _ = git_project(tmp_path)
    assert run(repo, "--trigger-audit", "nope..HEAD").returncode == 2


# --- AT-24: scale -------------------------------------------------------------


def test_render_time_at_500_docs_and_200_components(tmp_path):
    repo = bare_project(tmp_path, components=())
    policy(repo, {"docs": {"diagrams": {"format": "mermaid"}}})
    for i in range(200):
        write_page(repo, f"c{i:03d}", f"crates/c{i:03d}", (f"c{i - 1:03d}",) if i else ())
    for i in range(300):
        write(repo, f"docs/design/d{i:03d}.md",
              f"# d{i}\n\n## Flow\n\nPara {i}.\n\n```mermaid\nflowchart TD\n  A{i} --> B\n```\n")
    start = time.perf_counter()
    out = render_docs.render(repo)
    elapsed = time.perf_counter() - start
    assert "### c199" in out[ARCH]
    assert elapsed < 3.0, f"{elapsed:.2f}s"


# --- AV tests: D2 caching, salt, and availability ----------------------------


def test_render_cache_incremental_and_import_invalidation_av5(tmp_path):
    repo = bare_project(tmp_path)
    write(repo, "docs/diagrams/common.d2", "colors: { primary: red }\n")
    overview = repo / "docs/diagrams/overview.d2"
    overview.write_text("...@common.d2\n" + overview.read_text())

    assert render_docs.main([str(repo)]) == 0
    cache_file = repo / "docs/generated/.render-cache.json"
    assert cache_file.is_file()

    cache1 = json.loads(cache_file.read_text())
    assert "docs/diagrams/overview.d2" in cache1["diagrams"]
    hash1 = cache1["diagrams"]["docs/diagrams/overview.d2"]["hash"]

    # Rerunning without changes preserves the cache
    assert render_docs.main([str(repo)]) == 0
    cache2 = json.loads(cache_file.read_text())
    assert cache2["diagrams"]["docs/diagrams/overview.d2"]["hash"] == hash1

    # Editing the transitive @import invalidates the cache
    write(repo, "docs/diagrams/common.d2", "colors: { primary: blue }\n")
    assert render_docs.main([str(repo)]) == 0
    cache3 = json.loads(cache_file.read_text())
    hash3 = cache3["diagrams"]["docs/diagrams/overview.d2"]["hash"]
    assert hash3 != hash1

    # --no-cache forces fresh render
    assert render_docs.main([str(repo), "--no-cache"]) == 0


def test_deterministic_salt_av2(tmp_path):
    repo = bare_project(tmp_path)
    out1 = render_docs.render(repo)
    out2 = render_docs.render(repo)
    assert out1[HTML] == out2[HTML]


def test_check_mode_exits_3_when_d2_unavailable_av4(tmp_path, monkeypatch):
    repo = bare_project(tmp_path)
    monkeypatch.setattr(render_docs.d2_cli, "resolve_d2", lambda: (_ for _ in ()).throw(render_docs.d2_cli.D2Unavailable("d2 binary not found")))
    assert render_docs.main([str(repo), "--check", "--no-trigger"]) == 3


def test_render_docs_refuses_symlink_docs_generated(tmp_path):
    repo = bare_project(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    canary = outside / "architecture.md"
    canary.write_text("CANARY\n")

    gen = repo / "docs" / "generated"
    if gen.exists():
        shutil.rmtree(gen)
    gen.symlink_to(outside)

    with pytest.raises(render_docs.d2_cli.SafetyError, match="Refusing to write through symlink"):
        render_docs.main([str(repo)])

    assert canary.read_text() == "CANARY\n"


def test_component_name_d2_variable_interpolation_escaped(tmp_path):
    repo = bare_project(tmp_path, components=(("foo-${bar}", ()),))
    out = render_docs.render(repo)
    assert 'n0: "foo-\\${bar}"' in out[ARCH]

    try:
        render_docs.d2_cli.resolve_d2()
        has_d2 = True
    except render_docs.d2_cli.D2Unavailable:
        has_d2 = False

    if has_d2:
        assert "<svg" in out[HTML]
        assert "foo-${bar}" in out[HTML]

