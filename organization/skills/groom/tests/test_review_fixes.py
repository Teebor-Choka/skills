"""Fixes from the adversarial review of the MCP step protocol: a forged or pre-seeded reply store, state-dir
access through routes `_state_touch` missed, server-name spoofing, secret handling per task, lockout on finish,
budgets and duplicates. Each test failed before its fix."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

GROOM_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(GROOM_DIR / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import groom  # noqa: E402
import guard  # noqa: E402
import kaneo_live as kl  # noqa: E402
import session  # noqa: E402
import tracker_profile as pf  # noqa: E402
import test_profile_kaneo as tk  # noqa: E402
from kaneo_live import LiveKaneo, relation, task, tid  # noqa: E402
from test_mcp_step import by_id, drive, prepare  # noqa: E402,F401
from test_mcp_step import isolated as _iso  # noqa: E402,F401
from test_cli_mcp import env as _cli_env  # noqa: E402,F401  (autouse: manifest, cwd, state directory)
from test_reply_store import LIST_P1, LIST_P2, PROJECT, TASK_ID, Hook, blocks  # noqa: E402


@pytest.fixture
def hk(tmp_path):
    return Hook(tmp_path, pf.load_profile(tk.PROFILE_PATH))


def pre(hk, tool_name, tool_input, **extra):
    payload = {"hook_event_name": "PreToolUse", "tool_name": tool_name, "tool_input": tool_input, **extra}
    return guard.hook_main(json.dumps(payload), hk.env())


def seed(hk, name, rec):
    folder = hk.sd / guard.RUNS_DIR / f"{hk.id}{guard.REPLIES_SUFFIX}"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text(json.dumps(rec), encoding="utf-8")


# ---- 1a: a reply record is bound to its batch entry -------------------------------------------------------


def test_a_record_for_an_id_no_batch_planned_is_ignored(hk):
    hk.batch(("list_tasks", LIST_P1))
    seed(hk, "b9c9.json", {"id": "b9c9", "tool": "list_tasks", "args": LIST_P1, "kind": "ok", "value": {"x": 1}, "at": "t"})
    assert "b9c9" not in hk.replies()


@pytest.mark.parametrize("rec", [
    {"id": 7, "kind": "ok", "value": 1}, {"id": "b1c0", "kind": "ok"}, {"id": "b1c0", "kind": ["ok"]}, [1, 2],
], ids=["int-id", "ok-without-value", "kind-list", "array"])
def test_a_malformed_record_is_refused_without_a_type_error(hk, rec):
    hk.batch(("list_tasks", LIST_P1))
    seed(hk, "b1c0.json", rec)
    with pytest.raises(guard.GuardError):
        hk.replies()


def test_a_record_cannot_rename_its_call(hk):
    """The pre-seeded record claims page 2 under the id of the page-1 entry: the entry's own call stands."""
    [entry] = hk.batch(("list_tasks", LIST_P1))
    seed(hk, f"{entry['id']}.json", {"id": entry["id"], "tool": "list_tasks", "args": LIST_P2, "kind": "ok", "value": {}, "at": "t"})
    rec = hk.replies()[entry["id"]]
    assert (rec["tool"], rec["args"]) == ("list_tasks", LIST_P1)


def test_a_forged_record_cannot_answer_a_call_it_was_not_planned_for(tmp_path):
    run = prepare(tmp_path)
    first = session.step_collect(run, {})["needs"][0]
    entries = guard.open_batch(run.run_id, [{"tool": first["tool"], "args": first["args"]}], state_dir=tmp_path / "state")
    forged = {"id": "b7c7", "tool": first["tool"], "args": first["args"], "kind": "ok", "at": "t",
              "value": {"data": {"columns": []}, "pagination": {"totalPages": 1, "relatedTotalPages": 1}}}
    folder = tmp_path / "state" / guard.RUNS_DIR / f"{run.run_id}{guard.REPLIES_SUFFIX}"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "b7c7.json").write_text(json.dumps(forged), encoding="utf-8")
    replies = guard.load_replies(run.run_id, state_dir=tmp_path / "state")
    assert "b7c7" not in replies and session.step_collect(run, replies)["needs"][0]["args"] == entries[0]["args"]


# ---- 1b: the saved run names the state directory it was started under --------------------------------------


def test_step_refuses_a_state_directory_other_than_the_one_the_run_started_in(capsys, tmp_path, monkeypatch):
    import test_cli_mcp as tc  # noqa: PLC0415

    monkeypatch.setenv("GROOM_STATE_DIR", str(tmp_path / "state"))
    code, doc, err = tc.cli_json(capsys, *tc.START)
    assert code == 0, err
    state = groom._load()
    assert state["run"]["state_dir"] == str((tmp_path / "state").resolve())
    state["run"]["state_dir"] = str(tmp_path / "elsewhere")
    groom._save(state)
    code, out, err = tc.cli(capsys, "step")
    assert code == 1 and "state directory" in err


# ---- 1c, 2: routes to the state directory ----------------------------------------------------------------


def _deny(out):
    return bool(out) and "state-protected" in out


@pytest.mark.parametrize("command", [
    "cat $HOME/.local/state/groom/runs/x.json",
    "cat ${HOME}/.local/state/groom/runs/x.json",
    "XDG_STATE_HOME=/tmp/x python3 s.py step",
    "GROOM_STATE_DIR=/tmp/x python3 s.py step",
    "env XDG_STATE_HOME=/tmp/y ls",
    "cat groom/runs/x.json",
])
def test_bash_routes_through_env_and_home_are_denied(hk, command):
    assert _deny(pre(hk, "Bash", {"command": command}, cwd=str(hk.sd.parent))), command


def test_cd_then_a_relative_path_is_denied(hk):
    cmd = f"cd {hk.sd.parent} && cat {hk.sd.name}/runs/{hk.id}.json"
    assert _deny(pre(hk, "Bash", {"command": cmd}, cwd="/")), cmd
    cmd = f"cd {hk.sd} && cat ./runs/*"
    assert _deny(pre(hk, "Bash", {"command": cmd}, cwd="/"))


def test_a_relative_path_resolves_against_the_payload_cwd_not_the_hook_cwd(hk, tmp_path, monkeypatch):
    monkeypatch.chdir("/")
    for tool, field, value in (("Read", "file_path", f"runs/{hk.id}.json"), ("Grep", "path", "runs")):
        assert _deny(pre(hk, tool, {field: value}, cwd=str(hk.sd))), tool
    assert not pre(hk, "Read", {"file_path": "runs/x"}, cwd="/work/tree")


def test_grep_and_glob_from_a_root_that_reaches_the_state_directory_are_denied(hk, monkeypatch):
    home = os.path.expanduser("~")
    assert _deny(pre(hk, "Grep", {"pattern": "x"}, cwd=str(hk.sd.parent)))  # no path: searches the cwd
    assert _deny(pre(hk, "Grep", {"pattern": "x", "path": home}, cwd="/work/tree")) or \
        not str(hk.sd).startswith(home)  # $HOME reaches it only when the state directory is under it
    assert _deny(pre(hk, "Grep", {"pattern": "x", "path": str(hk.sd.parent)}, cwd="/work/tree"))
    assert _deny(pre(hk, "Glob", {"pattern": "**/groom/runs/*"}, cwd="/work/tree"))
    assert _deny(pre(hk, "Grep", {"pattern": "x", "glob": "**/groom/runs/*"}, cwd="/work/tree"))
    assert _deny(pre(hk, "Glob", {"pattern": "**/*.json"}, cwd=str(hk.sd.parent)))
    assert not pre(hk, "Grep", {"pattern": "x"}, cwd="/work/tree")
    assert not pre(hk, "Glob", {"pattern": "**/*.py"}, cwd="/work/tree")


@pytest.mark.parametrize("tool", [
    "mcp__plugin_context-mode_context-mode__ctx_execute", "mcp__plugin_context-mode_context-mode__ctx_batch_execute",
    "mcp__filesystem__read_file", "mcp__shell__run_command", "mcp__fs__write_file",
])
def test_exec_and_file_mcp_tools_naming_the_state_directory_are_denied(hk, tool):
    inp = {"code": f"print(open('{hk.sd}/runs/{hk.id}.json').read())", "language": "python",
           "commands": [{"label": "x", "command": f"cat {hk.sd}/runs/x"}], "path": f"{hk.sd}/runs/x"}
    assert _deny(pre(hk, tool, inp)), tool
    assert _deny(pre(hk, tool, {"code": "import os; os.environ['GROOM_STATE_DIR']"}))


def test_exec_tools_not_naming_the_state_directory_and_other_mcp_tools_pass(hk):
    assert not pre(hk, "mcp__plugin_context-mode_context-mode__ctx_execute", {"code": "print(1)", "language": "python"})
    assert not pre(hk, "mcp__notes__add_note", {"text": f"see {hk.sd}/runs"})  # not an exec or file tool: no lockout


# ---- 3: the exact recorded server prefix -----------------------------------------------------------------


def test_a_lookalike_server_is_neither_bound_nor_stored(hk):
    hk.batch(("list_tasks", LIST_P1))
    assert "unplanned-call" in hk.pre("list_tasks", LIST_P1, server="evil_kaneo")
    hk.post("list_tasks", LIST_P1, blocks({"x": 1}), server="evil_kaneo", named="kaneo")
    hk.post("list_tasks", LIST_P1, blocks({"x": 1}), server="kaneo", named="evil_kaneo")
    assert hk.replies() == {}
    hk.post("list_tasks", LIST_P1, blocks({"x": 1}))
    assert len(hk.replies()) == 1


# ---- 4, 7: secrets ---------------------------------------------------------------------------------------


def test_a_prefixed_token_under_an_id_key_is_not_stored(hk):
    token = "gh" + "p_" + "Ab1" * 12
    [entry] = hk.batch(("get_task", {"taskId": TASK_ID}))
    hk.post("get_task", {"taskId": TASK_ID}, blocks({"id": TASK_ID, "externalId": token}))
    assert all(token not in p.read_text(encoding="utf-8") for p in hk.sd.rglob("*") if p.is_file())
    assert guard.WITHHELD in json.dumps(hk.replies()[entry["id"]]["value"])


def test_a_secret_in_one_task_drops_that_item_and_names_its_id_not_the_page(tmp_path):
    token = "gh" + "p_" + "Ab1" * 12
    server = LiveKaneo([task(1), task(2, description=f"token {token}"), task(3)])
    run = prepare(tmp_path)
    items, _ = drive(run, server, tmp_path)
    assert sorted(by_id(items)) == [tid(1), tid(3)]
    assert any(tid(2) in w and "secret-shaped" in w for w in run.warnings)
    assert all(token not in p.read_text(encoding="utf-8") for p in (tmp_path / "state").rglob("*") if p.is_file())


# ---- 5: finish and lockout -------------------------------------------------------------------------------


def _broken_run(tmp_path):
    prof = pf.load_profile(tk.PROFILE_PATH)
    run = guard.start_run(prof, transport="mcp", server="kaneo", scope=[PROJECT], state_dir=tmp_path, mode="read-only")
    p = tmp_path / guard.RUNS_DIR / f"{run['run_id']}.json"
    doc = json.loads(p.read_text())
    doc["expires_at"] = "2020-01-01T00:00:00+00:00"
    p.write_text(json.dumps(doc))
    return run["run_id"]


def test_finish_ends_an_expired_run_when_the_saved_session_is_missing(capsys, tmp_path, monkeypatch):
    import test_cli_mcp as tc  # noqa: PLC0415

    monkeypatch.setenv("GROOM_STATE_DIR", str(tmp_path / "state"))
    run_id = _broken_run(tmp_path / "state")
    with pytest.raises(guard.GuardError):
        guard.load_active_run(tmp_path / "state")
    code, out, err = tc.cli(capsys, "finish")
    assert code == 0 and run_id in out, err
    assert guard.load_active_run(tmp_path / "state") is None


def test_finish_ends_a_run_whose_session_file_is_corrupt(capsys, tmp_path, monkeypatch):
    import test_cli_mcp as tc  # noqa: PLC0415

    monkeypatch.setenv("GROOM_STATE_DIR", str(tmp_path / "state"))
    tc.cli_json(capsys, *tc.START)
    (tmp_path / "state" / "cli" / "session.json").write_text("{not json")
    assert tc.cli(capsys, "finish")[0] == 0
    assert guard.load_active_run(tmp_path / "state") is None


def test_the_hook_never_blocks_finish_even_with_a_broken_run(hk):
    hk.batch(("list_tasks", LIST_P1))
    p = hk.sd / guard.RUNS_DIR / f"{hk.id}.json"
    doc = json.loads(p.read_text())
    doc["expires_at"] = "2020-01-01T00:00:00+00:00"
    p.write_text(json.dumps(doc))
    for cmd in (f"python3 {GROOM_DIR}/scripts/groom.py finish", f"python3 {GROOM_DIR}/scripts/groom.py --json finish"):
        assert pre(hk, "Bash", {"command": cmd}, cwd="/work/tree") == "", cmd


def test_a_read_only_mcp_run_lives_two_hours(tmp_path):
    run = prepare(tmp_path)
    live = guard.load_active_run(tmp_path / "state")
    left = guard._parse_time(live["expires_at"]) - guard._parse_time(live["started_at"])
    assert left.total_seconds() == 2 * 3600 and run.mode == "read-only"


def test_start_output_says_gh_is_denied_while_the_run_is_live(capsys, tmp_path, monkeypatch):
    import test_cli_mcp as tc  # noqa: PLC0415

    monkeypatch.setenv("GROOM_STATE_DIR", str(tmp_path / "state"))
    code, out, err = tc.cli(capsys, *tc.START)
    assert code == 0 and "gh" in out and "denies" in out and "finish" in out


# ---- 6: the budget ---------------------------------------------------------------------------------------


def test_a_huge_page_count_is_capped_by_the_budget_and_reported(tmp_path):
    run = prepare(tmp_path, budget={"max_items": 500, "max_pages": 3})
    agent = kl.Agent(tmp_path / "state", LiveKaneo([task(n) for n in range(1, 6)]))
    out = session.step_collect(run, {})
    entries = guard.open_batch(run.run_id, [{"tool": c["tool"], "args": c["args"]} for c in out["needs"]], state_dir=tmp_path / "state")
    payload = {"hook_event_name": "PostToolUse", "tool_name": "mcp__kaneo__list_tasks", "tool_input": entries[0]["args"],
               "tool_response": blocks({"data": {"columns": [{"isFinal": False, "tasks": []}]},
                                        "pagination": {"totalPages": 10**9, "relatedTotalPages": 10**9}})}
    guard.hook_main(json.dumps(payload), agent.env)
    out = session.step_collect(run, guard.load_replies(run.run_id, state_dir=tmp_path / "state"))
    assert len(out["needs"]) <= 2  # pages 2 and 3 at most, never a billion
    assert all(c["args"]["page"] <= 3 for c in out["needs"])


def test_the_call_cap_stops_planning_and_reports_truncation_instead_of_a_dead_end(tmp_path, monkeypatch):
    monkeypatch.setattr(guard, "MAX_RUN_REPLIES", 40)
    server = LiveKaneo([task(n) for n in range(1, 31)])
    run = prepare(tmp_path, budget={"max_items": 500, "max_pages": 20})
    items, _ = drive(run, server, tmp_path)
    assert 0 < len(items) < 30 and run.state["collect"]["truncated"] is True
    assert any("budget reached" in w for w in run.warnings)


def test_an_mcp_step_run_has_a_default_budget(tmp_path):
    root = tmp_path / "org"
    root.mkdir(exist_ok=True)
    import test_session as ts  # noqa: PLC0415

    path = ts.write_manifest(root, tracker={"profile": "kaneo", "server": "kaneo", "scope": PROJECT, "transports": ["mcp"]})
    import yaml  # noqa: PLC0415

    doc = yaml.safe_load(path.read_text())
    doc.pop("budget")
    path.write_text(yaml.safe_dump(doc))
    (tmp_path / "workspace").mkdir(exist_ok=True)
    run = session.prepare_run(path, workspace=tmp_path / "workspace", state_dir=tmp_path / "state",
                              connected_servers=("kaneo",), now=ts.NOW)
    items, _ = drive(run, LiveKaneo([task(n) for n in range(1, 4)]), tmp_path)
    assert len(items) == 3


# ---- 8: the run mode default ---------------------------------------------------------------------------


def test_start_run_is_read_only_unless_asked(tmp_path):
    prof = pf.load_profile(tk.PROFILE_PATH)
    assert guard.start_run(prof, transport="mcp", server="kaneo", scope=["p"], state_dir=tmp_path)["mode"] == "read-only"


def test_prepare_run_refuses_write_over_a_step_profile(tmp_path):
    root = tmp_path / "org"
    root.mkdir(exist_ok=True)
    import test_session as ts  # noqa: PLC0415

    path = ts.write_manifest(root, tracker={"profile": "kaneo", "server": "kaneo", "scope": PROJECT, "transports": ["mcp"]})
    (tmp_path / "workspace").mkdir(exist_ok=True)
    with pytest.raises(session.SessionError) as exc:
        session.prepare_run(path, mode="write", workspace=tmp_path / "workspace", state_dir=tmp_path / "state",
                            connected_servers=("kaneo",), live_tools=[], now=ts.NOW)
    assert "not built" in str(exc.value)
    assert guard.load_active_run(tmp_path / "state") is None


# ---- 9: duplicates ---------------------------------------------------------------------------------------


def test_a_duplicate_id_and_a_task_that_moved_columns_are_warned_about(tmp_path):
    a, b = task(1), task(1, column="done")
    b["title"] = "Other title"
    server = LiveKaneo([task(n) for n in range(2, 101)] + [a, b])  # page 1 holds 2..100 and 1, page 2 holds the repeat
    run = prepare(tmp_path)
    items, _ = drive(run, server, tmp_path)
    assert len({i["id"] for i in items}) == len(items) == 100
    assert by_id(items)[tid(1)]["title"] == "Task 1" and by_id(items)[tid(1)]["state"] == "open"  # the first is kept
    assert any(tid(1) in w and "more than once" in w and "column" in w for w in run.warnings)


# ---- 10 ----------------------------------------------------------------------------------------------------


def test_the_kaneo_profile_comment_on_the_delete_is_not_stale():
    text = tk.PROFILE_PATH.read_text(encoding="utf-8")
    assert "until block 3" not in text and "paired\n    # exception" not in text
