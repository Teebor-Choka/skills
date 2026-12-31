"""Block 0: the groom skill is registered consistently in the plugin version stack.

Checks that `plugin.json`, the `organization` entry of `marketplace.json`, `CORE_VERSION` and the
newest `MIGRATION.md` entry agree, that the version is at least the one that introduced `groom`, and
that the root README lists the skill. The drift cases run against a temp copy so the bad state is
visible without touching the real files.
"""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

import pytest

PLUGIN_DIR = Path(__file__).resolve().parents[3]
REPO_DIR = PLUGIN_DIR.parent
FIRST_GROOM_VERSION = (8, 7, 0)

PLUGIN_JSON = Path(".claude-plugin/plugin.json")
CORE_VERSION_PY = Path("skills/workflow/scripts/core_version.py")
MIGRATION_MD = Path("MIGRATION.md")
MARKETPLACE_JSON = Path(".claude-plugin/marketplace.json")
README_MD = Path("README.md")


def _semver(text: str) -> tuple[int, int, int]:
    major, minor, patch = re.match(r"(\d+)\.(\d+)\.(\d+)", text).groups()
    return int(major), int(minor), int(patch)


def registry_problems(plugin_dir: Path, repo_dir: Path) -> list[str]:
    """Return one message per inconsistency; each message names the file at fault."""
    problems: list[str] = []
    plugin_version = json.loads((plugin_dir / PLUGIN_JSON).read_text(encoding="utf-8"))["version"]

    market = json.loads((repo_dir / MARKETPLACE_JSON).read_text(encoding="utf-8"))
    entry = next(p for p in market["plugins"] if p["name"] == "organization")
    if entry["metadata"]["version"] != plugin_version:
        problems.append(
            f"{MARKETPLACE_JSON} organization entry is {entry['metadata']['version']}, "
            f"{PLUGIN_JSON} is {plugin_version}"
        )

    core_text = (plugin_dir / CORE_VERSION_PY).read_text(encoding="utf-8")
    core = re.search(r'^CORE_VERSION = "([^"]+)"', core_text, re.M).group(1)
    if core != plugin_version:
        problems.append(f"{CORE_VERSION_PY} CORE_VERSION is {core}, {PLUGIN_JSON} is {plugin_version}")

    migration = (plugin_dir / MIGRATION_MD).read_text(encoding="utf-8")
    newest = re.search(r"^# Migration to organization (\S+?):", migration, re.M)
    if not newest or newest.group(1) != plugin_version:
        problems.append(
            f"{MIGRATION_MD} newest entry is {newest.group(1) if newest else 'missing'}, "
            f"{PLUGIN_JSON} is {plugin_version}"
        )

    if _semver(plugin_version) < FIRST_GROOM_VERSION:
        problems.append(f"{PLUGIN_JSON} version {plugin_version} is older than the groom release")

    readme = repo_dir / README_MD
    if readme.exists() and "| `groom`" not in readme.read_text(encoding="utf-8"):
        problems.append(f"{README_MD} has no `groom` row")
    return problems


def _copy_tree(dest: Path) -> tuple[Path, Path]:
    plugin, repo = dest / "organization", dest
    for rel in (PLUGIN_JSON, CORE_VERSION_PY, MIGRATION_MD):
        (plugin / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(PLUGIN_DIR / rel, plugin / rel)
    (repo / MARKETPLACE_JSON).parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(REPO_DIR / MARKETPLACE_JSON, repo / MARKETPLACE_JSON)
    if (REPO_DIR / README_MD).exists():
        shutil.copy(REPO_DIR / README_MD, repo / README_MD)
    return plugin, repo


def test_version_stack_is_consistent():
    assert registry_problems(PLUGIN_DIR, REPO_DIR) == []


def test_version_reaches_groom_release():
    version = json.loads((PLUGIN_DIR / PLUGIN_JSON).read_text(encoding="utf-8"))["version"]
    assert _semver(version) >= FIRST_GROOM_VERSION


@pytest.mark.skipif(not (REPO_DIR / README_MD).exists(), reason="README not copied into the nix check")
def test_readme_lists_groom():
    assert "| `groom`" in (REPO_DIR / README_MD).read_text(encoding="utf-8")


def test_core_version_drift_names_both_files(tmp_path):
    plugin, repo = _copy_tree(tmp_path)
    path = plugin / CORE_VERSION_PY
    path.write_text(re.sub(r'^CORE_VERSION = "[^"]+"', 'CORE_VERSION = "8.6.2"', path.read_text(), flags=re.M))
    found = registry_problems(plugin, repo)
    assert any(str(CORE_VERSION_PY) in p and str(PLUGIN_JSON) in p for p in found)


def test_marketplace_drift_names_marketplace(tmp_path):
    plugin, repo = _copy_tree(tmp_path)
    path = repo / MARKETPLACE_JSON
    market = json.loads(path.read_text())
    next(p for p in market["plugins"] if p["name"] == "organization")["metadata"]["version"] = "0.0.1"
    path.write_text(json.dumps(market))
    found = registry_problems(plugin, repo)
    assert any(str(MARKETPLACE_JSON) in p for p in found)


def test_missing_migration_entry_names_version(tmp_path):
    plugin, repo = _copy_tree(tmp_path)
    path = plugin / MIGRATION_MD
    text = path.read_text()
    version = json.loads((plugin / PLUGIN_JSON).read_text())["version"]
    path.write_text(re.sub(rf"^# Migration to organization {re.escape(version)}:.*?(?=^# Migration to organization )", "", text, flags=re.M | re.S))
    found = registry_problems(plugin, repo)
    assert any(str(MIGRATION_MD) in p and version in p for p in found)


@pytest.mark.skipif(not (REPO_DIR / README_MD).exists(), reason="README not copied into the nix check")
def test_missing_readme_row_is_reported(tmp_path):
    plugin, repo = _copy_tree(tmp_path)
    path = repo / README_MD
    path.write_text("\n".join(line for line in path.read_text().splitlines() if "| `groom`" not in line))
    assert any(str(README_MD) in p for p in registry_problems(plugin, repo))
