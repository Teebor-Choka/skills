"""Tests for harvest-jobs.py: proposes replay jobs (task, known-good merged change) from sessions."""
import json

import pytest

from helpers import asst_text, at, load, user_text, write

harvest = load("harvest-jobs.py")

REF = "o/r#7"
START, MID, END = "2026-03-04T10:00:00Z", "2026-03-04T10:30:00Z", "2026-03-04T11:00:00Z"
PROMPT = "Add a --top flag to cost.py that lists the most expensive requests"


@pytest.fixture(autouse=True)
def gh_present(monkeypatch):
    monkeypatch.setattr(harvest.shutil, "which", lambda name: "/bin/gh")


def pr_link(ref=REF):
    repo, num = ref.rsplit("#", 1)
    return {"type": "pr-link", "prRepository": repo, "prNumber": int(num)}


def session(tmp_path, *, prompt=PROMPT, refs=(REF,), name="s.jsonl", extra=()):
    rows = [at(user_text(prompt), START), at(asst_text("done", msg_id="m1", model="claude-sonnet-5-5"), MID)]
    rows += [at(pr_link(r), MID) for r in refs] + [at(r, END) for r in extra]
    rows.append(at(asst_text("end", msg_id="m2", model="claude-sonnet-5-5"), END))
    return write(tmp_path, rows, name=name)


def outcome(ref=REF, state="MERGED", created=MID, check="SUCCESS"):
    return {"ref": ref, "state": state, "created": created, "last_check": check}


def details(ref):
    return {"baseRefOid": "b" * 40, "headRefOid": "h" * 40, "mergeCommit": {"oid": "m" * 40}}


def run(tmp_path, outcomes, **kw):
    return harvest.harvest([str(tmp_path)], {o["ref"]: o for o in outcomes}, details, **kw)


def test_a_clean_session_that_created_a_merged_green_pr_is_a_candidate(tmp_path):
    session(tmp_path)
    jobs, dropped = run(tmp_path, [outcome()])
    assert [j["id"] for j in jobs] == [REF] and dropped == {}
    job = jobs[0]
    assert job["prompt"] == PROMPT and job["approved"] is False and job["check_command"] is None
    assert job["source"]["base_sha"] == "b" * 40 and job["source"]["merge_sha"] == "m" * 40
    assert job["source"]["models"] == ["claude-sonnet-5-5"]
    assert {"id", "name", "prompt", "expected_output", "files", "assertions"} <= set(job)


def test_a_pr_the_session_only_touched_is_not_a_job(tmp_path):
    session(tmp_path)  # session ran 10:00-11:00 but the PR was created a day earlier
    jobs, dropped = run(tmp_path, [outcome(created="2026-03-03T09:00:00Z")])
    assert jobs == [] and dropped == {"not created in session": 1}


def test_a_session_with_several_created_prs_has_no_single_task(tmp_path):
    session(tmp_path, refs=(REF, "o/r#8"))
    jobs, dropped = run(tmp_path, [outcome(), outcome("o/r#8")])
    assert jobs == [] and dropped == {"several PRs": 1}


def test_a_pr_two_sessions_both_claim_is_dropped_from_both(tmp_path):
    session(tmp_path, name="a.jsonl")
    session(tmp_path, name="b.jsonl")
    jobs, dropped = run(tmp_path, [outcome()])
    assert jobs == [] and dropped == {"claimed by two sessions": 2}


def test_unmerged_or_not_green_prs_are_dropped_with_a_reason(tmp_path):
    session(tmp_path)
    assert run(tmp_path, [outcome(state="OPEN")])[1] == {"not merged": 1}
    assert run(tmp_path, [outcome(check="FAILURE")])[1] == {"checks not green": 1}
    assert run(tmp_path, [outcome(check=None)])[1] == {"checks not green": 1}


def test_a_human_correction_in_the_session_drops_it(tmp_path):
    interrupt = user_text("[Request interrupted by user]")
    session(tmp_path, extra=[interrupt])
    jobs, dropped = run(tmp_path, [outcome()])
    assert jobs == [] and dropped == {"human correction": 1}


def test_a_prompt_too_short_to_be_a_task_is_dropped(tmp_path):
    session(tmp_path, prompt="fix the build")
    assert run(tmp_path, [outcome()])[1] == {"prompt too short": 1}


def test_a_continue_nudge_counts_as_a_human_correction(tmp_path):
    session(tmp_path, extra=[user_text("continue")])
    assert run(tmp_path, [outcome()])[1] == {"human correction": 1}


def test_the_prompt_is_scrubbed_before_it_is_stored(tmp_path):
    secret = "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"
    session(tmp_path, prompt=f"{PROMPT} using token {secret}")
    jobs, _ = run(tmp_path, [outcome()])
    assert secret not in json.dumps(jobs)


def test_sessions_without_outcome_rows_are_dropped_not_guessed(tmp_path):
    session(tmp_path)
    assert run(tmp_path, [])[1] == {"no outcome row": 1}


def test_a_pr_whose_details_cannot_be_read_is_dropped(tmp_path):
    session(tmp_path)
    jobs, dropped = harvest.harvest([str(tmp_path)], {REF: outcome()}, lambda ref: None)
    assert jobs == [] and dropped == {"no PR details": 1}


def test_subagent_transcripts_are_not_sessions(tmp_path):
    sub = tmp_path / "subagents"
    sub.mkdir()
    session(sub)
    assert run(tmp_path, [outcome()]) == ([], {})


def test_merge_keeps_approvals_and_check_commands_of_jobs_already_stored(tmp_path):
    old = {"id": REF, "prompt": "old", "approved": True, "check_command": "just test"}
    new = {"id": "o/r#9", "prompt": "new", "approved": False, "check_command": None}
    merged = harvest.merge_store([old], [{**old, "approved": False, "check_command": None}, new])
    assert merged[0]["approved"] is True and merged[0]["check_command"] == "just test"
    assert [j["id"] for j in merged] == [REF, "o/r#9"]


def test_cli_writes_the_store_and_prints_a_summary(tmp_path, capsys, monkeypatch):
    session(tmp_path)
    oc = tmp_path / "outcomes.jsonl"
    oc.write_text(json.dumps(outcome()) + "\n")
    out = tmp_path / "state" / "jobs.jsonl"
    monkeypatch.setattr(harvest, "pr_details", details)
    monkeypatch.setattr(harvest.shutil, "which", lambda name: "/bin/gh")
    assert harvest.main([str(tmp_path), "--outcomes", str(oc), "--out", str(out)]) == 0
    assert json.loads(capsys.readouterr().out) == {"candidates": 1, "dropped": {}, "stored": 1}
    assert [json.loads(line)["id"] for line in out.read_text().splitlines()] == [REF]


def test_a_session_with_a_pr_but_no_timestamps_is_skipped_not_fatal(tmp_path):
    write(tmp_path, [user_text(PROMPT), pr_link()], name="s.jsonl")
    assert run(tmp_path, [outcome()]) == ([], {"no timestamps": 1})


def test_a_corrupt_store_line_aborts_the_run_and_leaves_the_store_untouched(tmp_path, capsys):
    session(tmp_path)
    oc = tmp_path / "outcomes.jsonl"
    oc.write_text(json.dumps(outcome()) + "\n")
    store = tmp_path / "jobs.jsonl"
    store.write_text('{"id": "a#1", "approved": true}\nGARBAGE\n')
    before = store.read_text()
    assert harvest.main([str(tmp_path), "--outcomes", str(oc), "--out", str(store)]) == 2
    assert store.read_text() == before and "jobs.jsonl" in capsys.readouterr().err


def test_a_store_row_without_an_id_aborts_the_run(tmp_path):
    oc = tmp_path / "outcomes.jsonl"
    oc.write_text("")
    store = tmp_path / "jobs.jsonl"
    store.write_text('["not", "a", "job"]\n')
    assert harvest.main([str(tmp_path), "--outcomes", str(oc), "--out", str(store)]) == 2


def test_a_missing_gh_stops_the_run_with_its_own_message(tmp_path, monkeypatch, capsys):
    oc = tmp_path / "outcomes.jsonl"
    oc.write_text("")
    monkeypatch.setattr(harvest.shutil, "which", lambda name: None)
    assert harvest.main([str(tmp_path), "--outcomes", str(oc), "--out", str(tmp_path / "j")]) == 2
    assert "gh" in capsys.readouterr().err
