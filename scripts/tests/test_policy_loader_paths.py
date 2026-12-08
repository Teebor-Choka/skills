"""The global policy may scope overrides to repos by path: baseline < global < global `paths` < local."""

import importlib.util
from pathlib import Path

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
        f'mode: single\npaths:\n  "{tmp_path}/team/*":\n    mode: team\n'
        f'  "{tmp_path}/team/solo/*":\n    mode: single',
    )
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
    assert loader.resolve(repo, global_path=g)["mode"] == "single"


def test_the_paths_map_is_not_part_of_the_resolved_policy(tmp_path):
    g = _paths_policy(tmp_path)
    assert "paths" not in loader.resolve(_repo(tmp_path, "team", "app"), global_path=g)
