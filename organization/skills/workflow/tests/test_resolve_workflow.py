"""resolve_workflow finds the winning file for a named workflow across local, global and baseline layers.

It is an authoring-time aid: it prints a path for the owner to list in the manifest and sign. The runtime
never calls it, so an unsigned layer file cannot run.
"""
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "scripts"))

import resolve_workflow as rw  # noqa: E402


def put(root, rel, text="x"):
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    return p


@pytest.fixture
def layers(tmp_path):
    repo, home, base = tmp_path / "repo", tmp_path / "home", tmp_path / "base"
    for d in (repo, home, base):
        d.mkdir()
    return repo, home, base


def test_local_beats_global_beats_baseline(layers):
    repo, home, base = layers
    local = put(repo, ".agents/workflows/w.yaml")
    put(home, ".config/agents/workflows/w.yaml")
    put(base, "w.yaml")
    assert rw.resolve("w", repo, home, base) == ("local", local)


def test_global_wins_when_there_is_no_local_file(layers):
    repo, home, base = layers
    glob = put(home, ".config/agents/workflows/w.yaml")
    put(base, "w.yaml")
    assert rw.resolve("w", repo, home, base) == ("global", glob)


def test_baseline_is_the_last_resort(layers):
    repo, home, base = layers
    b = put(base, "w.json")
    assert rw.resolve("w", repo, home, base) == ("baseline", b)


def test_a_missing_workflow_is_a_named_error_not_a_default(layers):
    repo, home, base = layers
    put(base, "other.yaml")
    with pytest.raises(rw.NotFound, match="'w'.*local.*global.*baseline"):
        rw.resolve("w", repo, home, base)


def test_a_name_with_a_path_part_is_refused(layers):
    repo, home, base = layers
    put(home, "evil.yaml")
    for bad in ("../evil", "a/b", "", ".hidden"):
        with pytest.raises(rw.BadName):
            rw.resolve(bad, repo, home, base)


def test_a_symlink_out_of_the_layer_is_refused(layers, tmp_path):
    repo, home, base = layers
    outside = tmp_path / "outside.yaml"
    outside.write_text("x")
    d = repo / ".agents/workflows"
    d.mkdir(parents=True)
    (d / "w.yaml").symlink_to(outside)
    with pytest.raises(rw.BadName, match="outside"):
        rw.resolve("w", repo, home, base)


def test_cli_prints_layer_and_path_and_exits_1_when_missing(layers, capsys):
    repo, home, base = layers
    put(base, "w.yaml")
    assert rw.main(["w", "--repo", str(repo), "--home", str(home), "--baseline", str(base)]) == 0
    assert capsys.readouterr().out.split("\t")[0] == "baseline"
    assert rw.main(["nope", "--repo", str(repo), "--home", str(home), "--baseline", str(base)]) == 1


def run(layers, *extra, name="w"):
    repo, home, base = layers
    return rw.main([name, "--repo", str(repo), "--home", str(home), "--baseline", str(base), *extra])


def test_the_baseline_is_required_there_is_no_plugin_default(layers, capsys):
    repo, home, _ = layers
    with pytest.raises(SystemExit) as e:
        rw.main(["w", "--repo", str(repo), "--home", str(home)])
    assert e.value.code == 2


def test_copy_to_places_a_local_winner_and_prints_path_hash_and_no_diff_when_new(layers, tmp_path, capsys):
    repo, home, base = layers
    put(repo, ".agents/workflows/w.yaml", "new\n")
    dest = tmp_path / "orgroot" / "workflows"
    assert run(layers, "--copy-to", str(dest)) == 0
    out = capsys.readouterr().out
    assert (dest / "w.yaml").read_text() == "new\n"
    assert "workflows/w.yaml" in out and rw.sha256_text("new\n") in out


def test_copy_to_does_nothing_when_the_winner_is_the_baseline_file(layers, tmp_path, capsys):
    repo, home, base = layers
    put(base, "w.yaml", "b\n")
    dest = tmp_path / "orgroot" / "workflows"
    assert run(layers, "--copy-to", str(dest)) == 0
    assert not (dest / "w.yaml").exists()
    assert "baseline" in capsys.readouterr().out


def test_copy_to_refuses_to_overwrite_a_different_file_and_shows_the_diff(layers, tmp_path, capsys):
    repo, home, base = layers
    put(repo, ".agents/workflows/w.yaml", "new\n")
    dest = tmp_path / "orgroot" / "workflows"
    put(dest, "w.yaml", "old\n")
    assert run(layers, "--copy-to", str(dest)) == 1
    cap = capsys.readouterr()
    assert (dest / "w.yaml").read_text() == "old\n"
    assert "--force" in cap.err and "-old" in cap.out and "+new" in cap.out


def test_force_overwrites_and_an_identical_file_needs_no_force(layers, tmp_path, capsys):
    repo, home, base = layers
    put(repo, ".agents/workflows/w.yaml", "new\n")
    dest = tmp_path / "orgroot" / "workflows"
    put(dest, "w.yaml", "same-check\n")
    assert run(layers, "--copy-to", str(dest), "--force") == 0
    assert (dest / "w.yaml").read_text() == "new\n"
    assert run(layers, "--copy-to", str(dest)) == 0


def test_copy_to_never_follows_a_symlink_at_the_destination(layers, tmp_path):
    repo, home, base = layers
    put(repo, ".agents/workflows/w.yaml", "new\n")
    dest = tmp_path / "orgroot" / "workflows"
    dest.mkdir(parents=True)
    victim = tmp_path / "victim.txt"
    victim.write_text("keep")
    (dest / "w.yaml").symlink_to(victim)
    assert run(layers, "--copy-to", str(dest), "--force") == 1
    assert victim.read_text() == "keep"
