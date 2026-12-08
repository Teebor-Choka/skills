"""The global policy may scope overrides to repos by path: baseline < global < global `paths` < local."""

import importlib.util
import json
from pathlib import Path

import pytest

LOADER = Path(__file__).resolve().parents[2] / "ai/harness/skills/policy/policy_loader.py"
spec = importlib.util.spec_from_file_location("policy_loader", LOADER)
loader = importlib.util.module_from_spec(spec)
spec.loader.exec_module(loader)


def _global(tmp_path, body):
    g = tmp_path / "global.md"
    g.write_text(f"---\n{body}\n---\n")
    return str(g)


def _repo(tmp_path, *parts, local=None):
    repo = tmp_path.joinpath(*parts)
    repo.mkdir(parents=True)
    if local is not None:
        (repo / ".agents").mkdir()
        (repo / ".agents" / "policy.md").write_text(f"---\n{local}\n---\n")
    return str(repo)


def _paths_policy(tmp_path):
    return _global(tmp_path, f'mode: single\npaths:\n  "{tmp_path}/team/*":\n    mode: team')


def test_a_repo_under_a_matching_path_gets_the_path_override(tmp_path):
    g = _paths_policy(tmp_path)
    r = loader.resolve(_repo(tmp_path, "team", "app"), global_path=g)
    assert r["mode"] == "team"
    assert r["_provenance"]["mode"] == "global:paths"


def test_a_nested_repo_matches_too(tmp_path):
    g = _paths_policy(tmp_path)
    assert loader.resolve(_repo(tmp_path, "team", "org", "app"), global_path=g)["mode"] == "team"


def test_a_repo_outside_every_path_keeps_the_global_value(tmp_path):
    g = _paths_policy(tmp_path)
    assert loader.resolve(_repo(tmp_path, "other", "app"), global_path=g)["mode"] == "single"


def test_the_local_policy_beats_the_path_override(tmp_path):
    g = _paths_policy(tmp_path)
    r = loader.resolve(_repo(tmp_path, "team", "app", local="mode: single"), global_path=g)
    assert r["mode"] == "single"


def test_the_most_specific_path_wins(tmp_path):
    g = _global(
        tmp_path,
        f'mode: single\npaths:\n  "{tmp_path}/team/solo/*":\n    mode: single\n'
        f'  "{tmp_path}/team/*":\n    mode: team',
    )  # the specific glob comes first, so file order alone would let the general one win
    assert loader.resolve(_repo(tmp_path, "team", "solo", "app"), global_path=g)["mode"] == "single"
    assert loader.resolve(_repo(tmp_path, "team", "app"), global_path=g)["mode"] == "team"


def test_a_leading_tilde_expands_to_home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    g = _global(tmp_path, 'mode: single\npaths:\n  "~/team/*":\n    mode: team')
    assert loader.resolve(_repo(tmp_path, "team", "app"), global_path=g)["mode"] == "team"


def test_a_locked_key_keeps_the_global_value_over_a_path_override(tmp_path):
    g = _global(
        tmp_path,
        f'mode: single\nlocked: [mode]\npaths:\n  "{tmp_path}/team/*":\n    mode: team',
    )
    # Locks guard against the project layer; the user's own path rule is the user's policy.
    assert loader.resolve(_repo(tmp_path, "team", "app", local="mode: single"), global_path=g)["mode"] == "team"


def test_paths_in_a_local_policy_are_ignored(tmp_path):
    g = _global(tmp_path, "mode: single")
    repo = _repo(tmp_path, "app", local=f'paths:\n  "{tmp_path}/app":\n    mode: team')
    r = loader.resolve(repo, global_path=g)
    assert r["mode"] == "single"
    assert "paths" not in r and "paths" not in r["_provenance"]


def test_the_paths_map_is_not_part_of_the_resolved_policy(tmp_path):
    g = _paths_policy(tmp_path)
    assert "paths" not in loader.resolve(_repo(tmp_path, "team", "app"), global_path=g)


# --- shapes a path rule may take ------------------------------------------------------------------

def test_a_path_override_adds_keys_the_global_policy_lacks(tmp_path):
    g = _global(tmp_path, f'mode: single\npaths:\n  "{tmp_path}/team/*":\n    comms: slack')
    r = loader.resolve(_repo(tmp_path, "team", "app"), global_path=g)
    assert r["comms"] == "slack"
    assert r["mode"] == "single"


def test_a_nested_override_merges_one_level_with_the_global_section(tmp_path):
    g = _global(
        tmp_path,
        f'work:\n  tracker: github\n  board: main\npaths:\n  "{tmp_path}/team/*":\n    work:\n      tracker: linear',
    )
    r = loader.resolve(_repo(tmp_path, "team", "app"), global_path=g)
    assert r["work"] == {"tracker": "linear", "board": "main"}
    assert r["_provenance"]["work.tracker"] == "global:paths"
    assert r["_provenance"]["work"] == "global"  # the section came from global; only tracker was overridden


def test_a_per_file_rule_inside_a_path_override_applies(tmp_path):
    g = _global(
        tmp_path,
        f'paths:\n  "{tmp_path}/team/*":\n    files:\n      "*.rs":\n        gate: tests',
    )
    r = loader.resolve(_repo(tmp_path, "team", "app"), global_path=g)
    assert loader.get(r, "gate", target="lib.rs") == "tests"
    assert loader.get(r, "gate", target="notes.md") == "plain"


def test_a_local_per_file_rule_merges_with_the_path_override(tmp_path):
    g = _global(
        tmp_path,
        f'paths:\n  "{tmp_path}/team/*":\n    files:\n      "*.rs":\n        gate: tests',
    )
    repo = _repo(tmp_path, "team", "app", local='files:\n  "*.md":\n    gate: rubric')
    r = loader.resolve(repo, global_path=g)
    assert loader.get(r, "gate", target="lib.rs") == "tests"
    assert loader.get(r, "gate", target="notes.md") == "rubric"


def test_a_path_override_applies_to_one_skill_section(tmp_path):
    g = _global(
        tmp_path,
        f'interaction: batch\npaths:\n  "{tmp_path}/team/*":\n    ramble:\n      interaction: dialog',
    )
    r = loader.resolve(_repo(tmp_path, "team", "app"), global_path=g)
    assert loader.get(r, "interaction", skill="ramble") == "dialog"
    assert loader.get(r, "interaction", skill="architect") == "batch"


# --- matching -------------------------------------------------------------------------------------

def test_an_exact_path_glob_matches_only_that_repo(tmp_path):
    g = _global(tmp_path, f'mode: single\npaths:\n  "{tmp_path}/team/app":\n    mode: team')
    assert loader.resolve(_repo(tmp_path, "team", "app"), global_path=g)["mode"] == "team"
    assert loader.resolve(_repo(tmp_path, "team", "other"), global_path=g)["mode"] == "single"


def test_a_sibling_with_the_same_prefix_does_not_match(tmp_path):
    g = _global(tmp_path, f'mode: single\npaths:\n  "{tmp_path}/team/*":\n    mode: team')
    assert loader.resolve(_repo(tmp_path, "team-extra", "app"), global_path=g)["mode"] == "single"


def test_a_symlinked_repo_path_matches_by_its_real_location(tmp_path):
    g = _paths_policy(tmp_path)
    real = _repo(tmp_path, "team", "app")
    link = tmp_path / "elsewhere"
    link.symlink_to(real)
    assert loader.resolve(str(link), global_path=g)["mode"] == "team"


def test_a_relative_repo_path_matches_by_its_absolute_location(tmp_path, monkeypatch):
    g = _paths_policy(tmp_path)
    _repo(tmp_path, "team", "app")
    monkeypatch.chdir(tmp_path / "team")
    assert loader.resolve("app", global_path=g)["mode"] == "team"


def test_equally_specific_globs_resolve_the_same_way_every_time(tmp_path):
    g = _global(
        tmp_path,
        f'paths:\n  "{tmp_path}/t?am/*":\n    mode: team\n  "{tmp_path}/te?m/*":\n    mode: single',
    )
    repo = _repo(tmp_path, "team", "app")
    assert {loader.resolve(repo, global_path=g)["mode"] for _ in range(5)} == {"single"}


# --- bad input ------------------------------------------------------------------------------------

def test_a_non_map_override_is_skipped(tmp_path):
    g = _global(tmp_path, f'mode: single\npaths:\n  "{tmp_path}/team/*": team')
    assert loader.resolve(_repo(tmp_path, "team", "app"), global_path=g)["mode"] == "single"


def test_a_paths_value_that_is_not_a_map_is_skipped(tmp_path):
    g = _global(tmp_path, "mode: single\npaths: team")
    r = loader.resolve(_repo(tmp_path, "team", "app"), global_path=g)
    assert r["mode"] == "single" and "paths" not in r


def test_a_missing_global_file_means_no_path_rules(tmp_path):
    r = loader.resolve(_repo(tmp_path, "team", "app"), global_path=str(tmp_path / "absent.md"))
    assert r["mode"] == "single"


def test_a_repeated_glob_is_an_error(tmp_path):
    g = _global(
        tmp_path,
        f'paths:\n  "{tmp_path}/team/*":\n    mode: team\n  "{tmp_path}/team/*":\n    mode: single',
    )
    with pytest.raises(loader.PolicyError, match="repeated"):
        loader.resolve(_repo(tmp_path, "team", "app"), global_path=g)


# --- entry points ---------------------------------------------------------------------------------

def test_the_cli_reads_the_path_override(tmp_path, capsys):
    g = _paths_policy(tmp_path)
    repo = _repo(tmp_path, "team", "app")
    assert loader.main([repo, "--global", g, "--get", "mode"]) == 0
    assert capsys.readouterr().out.strip() == "team"


def test_the_cli_json_leaves_out_the_paths_map(tmp_path, capsys):
    g = _paths_policy(tmp_path)
    repo = _repo(tmp_path, "team", "app")
    assert loader.main([repo, "--global", g, "--json"]) == 0
    assert "paths" not in json.loads(capsys.readouterr().out)
