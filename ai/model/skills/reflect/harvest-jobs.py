#!/usr/bin/env python3
"""Propose replay jobs from past sessions: a task plus a known-good, merged answer.

A job is the first human prompt of a session that created exactly one PR, where the PR merged
with green checks and the session had no interrupt, denial or nudge. The jobs let a model swap
be tried on work whose good outcome is already known (see the `tiers` skill). History holds
one model per job, so a job set is a test bed, not a model comparison.

    harvest-jobs.py PATH [PATH ...] --outcomes outcomes.jsonl --out jobs.jsonl

PATH is a transcript or folder (subagent transcripts are skipped). --outcomes is outcomes.py's
file. A session created a PR when the PR's creation time falls inside the session's own time span
(a session that only linked or babysat a PR does not count). A PR that two sessions claim, or a
session with several PRs, has no single task and is dropped.

--out is the durable job store (JSONL, one job per line, in the shape of an evals.json
`outcome_evals` entry plus `source`, `check_command` and `approved`). Keep it OUTSIDE any public
repo: prompts name private repos. A job already in the store keeps its `approved` and
`check_command`; only new jobs are appended. Transcripts expire, so run this on a schedule you
keep and let the store accumulate. Nothing is replayed here; a job is a candidate until a person
sets `approved` and a `check_command`.

Network: one `gh pr view` per surviving PR, read-only. Prints one JSON summary line.
"""
import argparse
import collections
import datetime
import json
import os
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # works under python -I
import metrics  # noqa: E402
import reflectlib as lib  # noqa: E402

MIN_PROMPT = 20  # chars; "continue" or "yes" is a continuation, not a task
SLACK_S = 60  # a PR is created just before the session's last event
DETAIL_FIELDS = "baseRefOid,headRefOid,mergeCommit"


def pr_details(ref):
    repo, number = ref.rsplit("#", 1)
    try:
        p = subprocess.run(["gh", "pr", "view", number, "--repo", repo, "--json", DETAIL_FIELDS],
                           capture_output=True, text=True, timeout=60)
        return json.loads(p.stdout) if p.returncode == 0 else None
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def first_prompt(path):
    for _, o in lib.iter_entries(path):
        if o.get("type") == "user" and lib.classify_user_turn(o) == "human":
            text = lib.text_of(lib.message_of(o).get("content")).strip()
            if not text.startswith(lib.INTERRUPT_PREFIX):
                return lib.scrub(text)
    return ""


def created_in(rec, outcomes):
    lo, hi = lib.parse_ts(rec["ts_first"]), lib.parse_ts(rec["ts_last"])
    refs = []
    if lo is None or hi is None:
        return refs
    for ref in rec["prs"]:
        made = lib.parse_ts((outcomes.get(ref) or {}).get("created"))
        if made is not None and lo <= made <= hi + SLACK_S:
            refs.append(ref)
    return refs


def harvest(paths, outcomes, details=pr_details):
    """(jobs, dropped): dropped counts sessions by the reason they gave no job."""
    records = []
    for path in lib.collect_files(paths, include_subagents=False):
        try:
            records.append((path, metrics.full_record(path)))
        except (OSError, ValueError):
            continue
    claims = collections.Counter(ref for _, r in records for ref in created_in(r, outcomes))
    jobs, dropped = [], collections.Counter()
    for path, rec in records:
        if rec["prs"] and not (rec["ts_first"] and rec["ts_last"]):
            dropped["no timestamps"] += 1
            continue
        refs = created_in(rec, outcomes)
        if not refs:
            if rec["prs"]:
                known = any(r in outcomes for r in rec["prs"])
                dropped["not created in session" if known else "no outcome row"] += 1
            continue
        if len(refs) > 1:
            dropped["several PRs"] += 1
            continue
        ref, row = refs[0], outcomes[refs[0]]
        if claims[ref] > 1:
            dropped["claimed by two sessions"] += 1
        elif row.get("state") != "MERGED":
            dropped["not merged"] += 1
        elif row.get("last_check") != "SUCCESS":
            dropped["checks not green"] += 1
        elif rec["interrupts"] or rec["denials"] or rec["nudges"]:
            dropped["human correction"] += 1
        else:
            prompt = first_prompt(path)
            if len(prompt) < MIN_PROMPT:
                dropped["prompt too short"] += 1
                continue
            info = details(ref)
            if not info:
                dropped["no PR details"] += 1
                continue
            jobs.append(job_of(ref, row, rec, prompt, info))
    return jobs, dict(dropped)


def job_of(ref, row, rec, prompt, info):
    merge = (info.get("mergeCommit") or {}).get("oid")
    return {
        "id": ref,
        "name": ref.replace("/", "-").replace("#", "-"),
        "prompt": prompt,
        "expected_output": f"A change equivalent to merged PR {ref} (merge commit {merge})",
        "files": [],
        "assertions": [],
        "check_command": None,
        "approved": False,
        "source": {
            "repo": ref.rsplit("#", 1)[0], "pr": int(ref.rsplit("#", 1)[1]),
            "session_id": rec["session_id"], "project": rec["project"],
            "models": [m for m in rec["models"] if m != "<synthetic>"],
            "base_sha": info.get("baseRefOid"), "head_sha": info.get("headRefOid"),
            "merge_sha": merge, "created": row.get("created"), "merged": row.get("merged"),
            "harvested": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d"),
        },
    }


def merge_store(old, new):
    """Old jobs first and untouched, then jobs whose id is not stored yet."""
    seen = {j["id"] for j in old}
    return list(old) + [j for j in new if j["id"] not in seen]


def read_jsonl(path):
    rows = []
    try:
        with open(path) as fh:
            for line in fh:
                try:
                    rows.append(json.loads(line))
                except ValueError:
                    continue
    except OSError:
        pass
    return rows


def read_store(path):
    """The stored jobs. A line that is not a job object with an id stops the run: the store holds
    human edits, and rewriting it without that line would delete them."""
    rows = []
    try:
        with open(path) as fh:
            for n, line in enumerate(fh, 1):
                if not line.strip():
                    continue
                try:
                    row = json.loads(line)
                except ValueError:
                    row = None
                if not isinstance(row, dict) or not isinstance(row.get("id"), str):
                    raise ValueError(f"{path} line {n} is not a job with an id; fix or remove it")
                rows.append(row)
    except FileNotFoundError:
        pass
    return rows


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("paths", nargs="+")
    ap.add_argument("--outcomes", required=True)
    ap.add_argument("--out", required=True, help="job store, outside any public repo")
    a = ap.parse_args(argv)
    if not shutil.which("gh"):
        print("harvest-jobs: `gh` is not on PATH; it is needed to read PR details", file=sys.stderr)
        return 2
    outcomes = {r["ref"]: r for r in read_jsonl(a.outcomes) if isinstance(r, dict) and r.get("ref")}
    try:
        old = read_store(a.out)
    except ValueError as e:
        print(f"harvest-jobs: {e}", file=sys.stderr)
        return 2
    jobs, dropped = harvest(a.paths, outcomes, pr_details)
    stored = merge_store(old, jobs)
    out_dir = os.path.dirname(os.path.abspath(a.out))
    os.makedirs(out_dir, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=out_dir, prefix=".jobs-")
    with os.fdopen(fd, "w") as fh:  # write then rename: a crash never truncates the store
        for j in stored:
            fh.write(json.dumps(j, sort_keys=True) + "\n")
    os.replace(tmp, a.out)
    print(json.dumps({"candidates": len(jobs), "dropped": dropped, "stored": len(stored)},
                     sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
