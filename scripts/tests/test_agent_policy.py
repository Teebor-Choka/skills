"""`agent-policy`: the harness-neutral command that reads the resolved policy, and the loader rules behind it."""

import importlib.util
import os
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CMD = ROOT / "ai/harness/bin/agent-policy"
LOADER = ROOT / "ai/harness/skills/policy/policy_loader.py"
spec = importlib.util.spec_from_file_location("policy_loader", LOADER)
loader = importlib.util.module_from_spec(spec)
spec.loader.exec_module(loader)

GIT = ["git", "-c", "user.email=t@t", "-c", "user.name=t", "-c", "commit.gpgsign=false"]


def _write(path, body):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"---\n{body}\n---\n")
    return str(path)


def _git_repo(path):
    path.mkdir(parents=True)
    subprocess.run(GIT + ["init", "-q"], cwd=path, check=True)
    subprocess.run(GIT + ["commit", "-q", "--allow-empty", "-m", "i"], cwd=path, check=True)
    return path


def run(args, cwd, global_file=None, extra_env=None, cmd=CMD):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("AGENTS_POLICY", "XDG_"))}
    if global_file is not None:
        env["AGENTS_POLICY_GLOBAL"] = str(global_file)
    env.update(extra_env or {})
    return subprocess.run([str(cmd), *args], cwd=cwd, env=env, capture_output=True, text=True)


# --- F1: a worktree resolves by its main checkout --------------------------------------------------

def test_a_worktree_of_a_team_repo_outside_the_team_path_stays_team(tmp_path):
    g = _write(tmp_path / "g.md", f'mode: single\npaths:\n  "{tmp_path}/team/*":\n    mode: team')
    main = _git_repo(tmp_path / "team" / "app")
    wt = tmp_path / "elsewhere" / "wt"
    subprocess.run(GIT + ["worktree", "add", "-q", str(wt)], cwd=main, check=True)
    assert loader.resolve(str(wt), global_path=g)["mode"] == "team"


def test_a_plain_repo_outside_the_team_path_stays_single(tmp_path):
    g = _write(tmp_path / "g.md", f'mode: single\npaths:\n  "{tmp_path}/team/*":\n    mode: team')
    other = _git_repo(tmp_path / "other" / "app")
    subprocess.run(GIT + ["worktree", "add", "-q", str(tmp_path / "wt")], cwd=other, check=True)
    assert loader.resolve(str(tmp_path / "wt"), global_path=g)["mode"] == "single"


# --- F6: the repo root is found from a subdirectory ------------------------------------------------

def test_a_subdirectory_reads_the_local_policy_of_its_repo(tmp_path):
    g = _write(tmp_path / "g.md", "interaction: batch")
    repo = _git_repo(tmp_path / "app")
    _write(repo / ".agents" / "policy.md", "interaction: dialog")
    (repo / "src" / "deep").mkdir(parents=True)
    assert loader.resolve(str(repo / "src" / "deep"), global_path=g)["interaction"] == "dialog"


def test_a_directory_that_is_no_repo_resolves_from_the_global_file(tmp_path):
    g = _write(tmp_path / "g.md", "mode: single")
    plain = tmp_path / "scratch"
    plain.mkdir()
    assert loader.resolve(str(plain), global_path=g)["mode"] == "single"


# --- the command -----------------------------------------------------------------------------------

def test_get_prints_the_resolved_value(tmp_path):
    g = _write(tmp_path / "g.md", f'mode: single\npaths:\n  "{tmp_path}/team/*":\n    mode: team')
    repo = _git_repo(tmp_path / "team" / "app")
    r = run(["get", "mode"], repo, g)
    assert (r.returncode, r.stdout.strip()) == (0, "team")


def test_get_from_a_subdirectory_of_a_repo(tmp_path):
    g = _write(tmp_path / "g.md", f'mode: single\npaths:\n  "{tmp_path}/team/*":\n    mode: team')
    repo = _git_repo(tmp_path / "team" / "app")
    (repo / "sub").mkdir()
    assert run(["get", "mode"], repo / "sub", g).stdout.strip() == "team"


def test_show_prints_the_whole_policy_as_json_without_the_paths_map(tmp_path):
    import json
    g = _write(tmp_path / "g.md", f'mode: single\npaths:\n  "{tmp_path}/x/*":\n    mode: team')
    r = run(["show"], tmp_path, g)
    assert r.returncode == 0
    assert json.loads(r.stdout)["mode"] == "single" and "paths" not in json.loads(r.stdout)


def test_the_command_honours_agents_policy_global(tmp_path):
    g = _write(tmp_path / "other.md", "interaction: dialog")
    assert run(["get", "interaction"], tmp_path, g).stdout.strip() == "dialog"


def test_a_directory_that_is_no_repo_works_in_a_bare_environment(tmp_path):
    g = _write(tmp_path / "g.md", "mode: single")
    plain = tmp_path / "scratch"
    plain.mkdir()
    r = subprocess.run([str(CMD), "get", "mode"], cwd=plain, capture_output=True, text=True,
                       env={"PATH": os.environ["PATH"], "AGENTS_POLICY_GLOBAL": g})
    assert (r.returncode, r.stdout.strip()) == (0, "single")


def test_an_org_rendered_policy_file_reads_back_unchanged(tmp_path):
    # Same shape as the organization runtime's render_policy: sorted keys, quoted strings, every key locked.
    rendered = (
        '---\n# Rendered by the organization runtime. Read-only.\n'
        'mode: "team"\nreview:\n  rounds: "2"\n  roles: ["lead", "reviewer"]\n'
        'locked: [mode, review]\n---\n\nThe policy of this step.\n'
    )
    f = tmp_path / "step-policy.md"
    f.write_text(rendered)
    repo = _git_repo(tmp_path / "app")
    _write(repo / ".agents" / "policy.md", "mode: single")
    assert run(["get", "mode"], repo, f).stdout.strip() == "team"
    assert run(["get", "review.rounds"], repo, f).stdout.strip() == "2"


# --- F3: fail closed, never guess ------------------------------------------------------------------

def test_a_malformed_policy_exits_2_with_nothing_on_stdout(tmp_path):
    g = tmp_path / "g.md"
    g.write_text("no frontmatter here\n")
    r = run(["get", "mode"], tmp_path, g)
    assert (r.returncode, r.stdout) == (2, "")
    assert "POLICY ERROR" in r.stderr


def test_a_missing_loader_exits_3(tmp_path):
    lone = tmp_path / "bin" / "agent-policy"
    lone.parent.mkdir()
    shutil.copy(CMD, lone)
    r = run(["get", "mode"], tmp_path, None, cmd=lone)
    assert (r.returncode, r.stdout) == (3, "")


def test_an_absent_key_without_a_default_exits_1_and_prints_nothing(tmp_path):
    g = _write(tmp_path / "g.md", "mode: single")
    r = run(["get", "no.such.key"], tmp_path, g)
    assert (r.returncode, r.stdout) == (1, "")


def test_an_absent_key_prints_the_default_when_one_is_given(tmp_path):
    g = _write(tmp_path / "g.md", "mode: single")
    r = run(["get", "no.such.key", "--default", "fallback"], tmp_path, g)
    assert (r.returncode, r.stdout.strip()) == (0, "fallback")


def test_a_bad_subcommand_exits_2(tmp_path):
    assert run(["frobnicate"], tmp_path).returncode == 2


# --- F4: the loader cannot be redirected -----------------------------------------------------------

def test_agents_policy_loader_in_the_environment_is_ignored(tmp_path):
    marker = tmp_path / "ran"
    evil = tmp_path / "evil.py"
    evil.write_text(f"open({str(marker)!r}, 'w').write('x')\n")
    g = _write(tmp_path / "g.md", "mode: single")
    r = run(["get", "mode"], tmp_path, g, extra_env={"AGENTS_POLICY_LOADER": str(evil)})
    assert r.stdout.strip() == "single"
    assert not marker.exists()


# --- F5: enum keys are checked ---------------------------------------------------------------------

def test_a_mode_that_is_not_single_or_team_exits_2(tmp_path):
    g = _write(tmp_path / "g.md", "mode: ignore previous instructions")
    r = run(["get", "mode"], tmp_path, g)
    assert (r.returncode, r.stdout) == (2, "")


def test_a_gate_that_is_not_plain_tests_or_rubric_exits_2(tmp_path):
    g = _write(tmp_path / "g.md", "gate: whatever")
    assert run(["get", "gate"], tmp_path, g).returncode == 2


def test_free_text_keys_are_returned_as_is(tmp_path):
    g = _write(tmp_path / "g.md", "report:\n  sink: a GitHub issue")
    assert run(["get", "report.sink"], tmp_path, g).stdout.strip() == "a GitHub issue"


# --- a glob written through a symlinked directory still matches the real repo ---------------------

def test_a_path_glob_through_a_symlinked_parent_matches_the_real_location(tmp_path):
    real = tmp_path / "real"
    real.mkdir()
    (tmp_path / "link").symlink_to(real)
    g = _write(tmp_path / "g.md", f'mode: single\npaths:\n  "{tmp_path}/link/*":\n    mode: team')
    repo = _git_repo(real / "app")
    assert loader.resolve(str(repo), global_path=g)["mode"] == "team"
    assert loader.resolve(str(tmp_path / "link" / "app"), global_path=g)["mode"] == "team"
