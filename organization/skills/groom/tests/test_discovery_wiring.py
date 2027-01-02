"""Discovery wired into `groom.py start`/`step` and `session.prepare_run`.

The connector is found before the first tracker read and named in the start output. Its `profile.yaml` is the guard
profile of the run, and both files are pinned by hash: a change between `start` and `step` ends the run.
"""

from __future__ import annotations

import hashlib
import sys
from pathlib import Path

import pytest

GROOM_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(GROOM_DIR / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import discovery  # noqa: E402
import kaneo_live as kl  # noqa: E402
import session  # noqa: E402
import tracker_profile  # noqa: E402
from kaneo_live import LiveKaneo, task  # noqa: E402
from test_cli_mcp import START, TRACKER, cli_json, env, sd  # noqa: E402,F401
from test_mcp_step import NOW  # noqa: E402
from test_session import write_manifest  # noqa: E402

CONNECTOR = 'import session\nAPI = "groom-connector/v1"\n\ndef create(profile):\n    return session.KaneoConnector(profile)\n'


@pytest.fixture(autouse=True)
def fresh():
    discovery.forget()


def plant(root: Path, *, description: str | None = None) -> Path:
    d = root / "kaneo"
    d.mkdir(parents=True)
    (d / "connector.py").write_text(CONNECTOR)
    profile = (GROOM_DIR / "adapters" / "kaneo.yaml").read_text()
    if description:
        profile = profile.replace("description: Kaneo through", f"description: {description} Kaneo through", 1)
    (d / "profile.yaml").write_text(profile)
    return d


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_start_names_the_built_in_connector_when_nothing_else_is_found(capsys):
    code, doc, err = cli_json(capsys, *START)
    assert code == 0, err
    assert "source=built-in" in doc["connector"] and "connector kaneo api=groom-connector/v1" in doc["connector"]


def test_start_names_an_env_connector_with_its_path_and_hashes(tmp_path, monkeypatch, capsys):
    d = plant(tmp_path / "roots")
    monkeypatch.setenv("GROOM_CONNECTORS", str(tmp_path / "roots"))
    code, doc, err = cli_json(capsys, *START)
    assert code == 0, err
    line = doc["connector"]
    assert "source=env" in line and str(d.resolve()) in line
    assert sha(d / "connector.py") in line and sha(d / "profile.yaml") in line
    assert doc["calls"][0]["tool"] == "list_tasks"


def test_the_found_profile_is_the_guard_profile_of_the_run(tmp_path, monkeypatch):
    d = plant(tmp_path / "roots", description="Variant.")
    monkeypatch.setenv("GROOM_CONNECTORS", str(tmp_path / "roots"))
    root = tmp_path / "org"
    root.mkdir()
    ws = tmp_path / "ws"
    ws.mkdir()
    path = write_manifest(root, tracker=TRACKER)
    run = session.prepare_run(path, workspace=ws, state_dir=tmp_path / "state", connected_servers=("kaneo",), now=NOW)
    assert run.found.source == "env"
    assert run.profile == tracker_profile.load_profile(d / "profile.yaml")
    assert run.profile["description"].startswith("Variant.")


def test_a_manifest_connector_path_outside_the_roots_refuses_the_start(tmp_path, capsys):
    outside = plant(tmp_path / "elsewhere")
    root = Path.cwd()
    write_manifest(root, tracker={**TRACKER, "connector": str(outside)})
    code, doc, err = cli_json(capsys, *START)
    assert code != 0 and "outside" in (err + str(doc))


def test_a_connector_changed_between_start_and_step_ends_the_run(tmp_path, monkeypatch, capsys, sd):
    d = plant(tmp_path / "roots")
    monkeypatch.setenv("GROOM_CONNECTORS", str(tmp_path / "roots"))
    code, doc, err = cli_json(capsys, *START)
    assert code == 0, err
    agent = kl.Agent(sd, LiveKaneo([task(1)]), session_id="s1")
    agent.run_batch(doc["calls"])
    (d / "connector.py").write_text(CONNECTOR + "# edited\n")
    code, _, err = cli_json(capsys, "step")
    assert code != 0 and "connector changed since `start`" in err


def test_a_profile_changed_between_start_and_step_ends_the_run(tmp_path, monkeypatch, capsys, sd):
    d = plant(tmp_path / "roots")
    monkeypatch.setenv("GROOM_CONNECTORS", str(tmp_path / "roots"))
    code, doc, err = cli_json(capsys, *START)
    assert code == 0, err
    agent = kl.Agent(sd, LiveKaneo([task(1)]), session_id="s1")
    agent.run_batch(doc["calls"])
    (d / "profile.yaml").write_text((d / "profile.yaml").read_text() + "# edited\n")
    code, _, err = cli_json(capsys, "step")
    assert code != 0 and "changed since `start`" in err


def test_an_env_connector_drives_a_whole_run(tmp_path, monkeypatch, capsys, sd):
    plant(tmp_path / "roots")
    monkeypatch.setenv("GROOM_CONNECTORS", str(tmp_path / "roots"))
    server = LiveKaneo([task(n) for n in range(1, 4)])
    code, doc, err = cli_json(capsys, *START)
    assert code == 0, err
    agent = kl.Agent(sd, server, session_id="s1")
    for _ in range(30):
        if doc["status"] == "done":
            break
        agent.run_batch(doc["calls"])
        code, doc, err = cli_json(capsys, "step")
        assert code == 0, err
    assert doc["status"] == "done"


def test_a_profile_with_no_connector_anywhere_keeps_the_no_step_flow_refusal(capsys):
    write_manifest(Path.cwd(), tracker={"profile": "linear", "server": "linear", "scope": "team", "transports": ["mcp"]})
    code, _, err = cli_json(capsys, "start", "--manifest", "groom.yaml", "--workspace", ".", "--now", NOW,
                            "--connected-server", "linear")
    assert code != 0 and "no MCP step flow" in err
