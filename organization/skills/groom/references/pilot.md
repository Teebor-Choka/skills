# Pilot protocol

How to run groom against a live tracker for the first time: a read-only pilot, then an additive pilot on
one repo, then (when the org's Kaneo tracker is live) a Kaneo read-only pilot. A fresh session can run it
from this file alone. Record the numbers in the org's pilot report, never in this skill.

`<skill>` below is this skill's directory, `<org>` the directory holding the org's `groom.yaml`, `<ws>` a
scratch workspace for the run (the snapshot lands in `<ws>/.agents/groom/`). Run every command from `<org>`.

## Targets

The owner set these targets after the first pilots. They gate nothing but the pilot's own pass line. A row
marked OPEN has no target yet.

| Measure                        | How                                                                                                                 | Target                                                        |
| ------------------------------ | ------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------- |
| Duplicate-flag precision       | pairs the human confirms as the same work / pairs listed in `duplicate-set` clusters                                | at least 80% (unmeasured until a corpus lists duplicate sets) |
| Stale-flag false-positive rate | stale items the human dismisses as still active (`decide N dismiss --item`) / items in `stale-batch` clusters       | at most 20%                                                   |
| Orphans with an epic reachable | orphans in `orphans` clusters with a proposal / orphans in `orphans`, `needs-epic` and `needs-epic-single` clusters | OPEN                                                          |
| Minutes per run                | wall time of `start`, and of the cluster dialog, per run                                                            | human dialog at most 15 minutes                               |
| Items per run                  | `counts.items`, `counts.pages`, `counts.truncated` from `start`                                                     | OPEN                                                          |
| Minutes per 100 items          | start minutes / items x 100                                                                                         | under 1 (start only)                                          |
| Kaneo relation-read cost       | tracker calls (`get_task_relations`, `list_task_comments`) and seconds per item, `start` to the last `step`         | OPEN                                                          |

## Preconditions

A failed check stops the pilot.

| #   | Command                                                      | Expected                                        |
| --- | ------------------------------------------------------------ | ----------------------------------------------- |
| P1  | `python3 -m pytest <skill>/tests -q -p no:cacheprovider -rf` | see the gate rule below                         |
| P2  | `gh auth status`                                             | exit 0 (GitHub pilots only)                     |
| P3  | `python3 <skill>/scripts/groom.py status`                    | exit 1 and `no active run`: no run is left over |
| P4  | `python3 -c "import yaml"`                                   | exit 0                                          |

Gate rule for P1 (the end-to-end gate is `tests/e2e/test_e2e_fixture.py`):

- Pilot 2 needs P1 fully green: last line `N passed`, nothing failed.
- Pilot 1 may run while only the two `test_AC4_*` tests fail: they cover reruns in write mode. Any other
  failure stops it.
- While `test_c_a_token_in_a_live_item_refuses_naming_the_item_and_never_leaks[comment]` fails, a
  credential written in a live item comment is copied in clear text into the run state file
  (`cli/session.json` in the guard state directory, mode 0600) by every run, read-only included. The owner
  decides whether pilot 1 waits for that fix; record the decision.

## Pilot 1: read-only

1. Put a logging shim in front of `gh`, at an absolute path outside `<ws>` and `<org>` (groom refuses a gh
   inside either, and pins the one it finds at start). Take the real path first: `command -v gh`. Create
   `SHIM/gh` with these three lines, SHIM and REAL replaced by the absolute shim directory and the real
   gh path, make it executable, and put SHIM first on PATH:

   ```sh
   #!/bin/sh
   echo "$*" >> SHIM/argv.log
   exec REAL "$@"
   ```

   Check: `gh --version` works and appends one line to `SHIM/argv.log`. Empty the log after the check.

2. Start, timed:
   `time python3 <skill>/scripts/groom.py --json start --manifest groom.yaml --workspace <ws> > start.json`
   Expected: exit 0; in `start.json` `"mode": "read-only"`, `"transport": "gh"`, `"truncated": false`. A
   `true` means the budget cut the run: raise `budget.max_items` or `budget.max_pages` in `groom.yaml`,
   `finish`, and start again.
3. Record from `start.json`: `run_id`, `counts` (items, pages, flagged, closed, clusters) and the `real`
   time.
4. Walk every cluster with the human: `python3 <skill>/scripts/groom.py cluster N` for N from 1 to the
   cluster count. For each `duplicate-set` cluster the human marks every listed pair confirmed or not; for
   each `stale-batch` cluster every item still active or not. Time the walk.
5. Answer `skip` for each cluster: `python3 <skill>/scripts/groom.py decide N skip`. A stale item the human said is
   still active is answered instead with `decide N dismiss --item ID` (a local verdict in `<ws>/.agents/groom/`, no
   tracker call); count those for the false-positive rate. A later run in the same workspace then leaves them out.
6. Check the mode held: `python3 <skill>/scripts/groom.py --json status`. Expected: `"mode": "read-only"`
   and `"lock_fresh": null`.
7. Check zero write calls: `cut -d' ' -f1,2 SHIM/argv.log | sort -u`. Expected: only `auth status`,
   `issue list` and `issue view`. Any other line is a failed pilot: keep the log.
8. `python3 <skill>/scripts/groom.py finish`. Expected: exit 0 and `finished groom run ro-...`.
9. Check the snapshot reaches the status site:
   - `python3 <skill>/../atlas/scripts/atlas_build.py --workspace <ws> --out <ws>/atlas-ir.json`.
     Expected: exit 0 and a line ending `lenses=['backlog'], warnings=0`.
   - `python3 <skill>/../status/scripts/serve.py --no-gh --atlas-ir <ws>/atlas-ir.json --port 8765` in a
     second shell. Expected: `serving ... on` a `127.0.0.1:8765` address.
   - `curl -s -H 'Host: 127.0.0.1:8765' 127.0.0.1:8765/api/atlas | python3 -c "import json,sys; print('backlog' in json.load(sys.stdin)['lenses'])"`.
     Expected: `True`. Then open the site, go to `#/atlas`, pick the `backlog` lens: every open item sits
     under its segment and no error banner shows. Stop the server.
10. Remove SHIM from PATH.

Pass: steps 2, 6, 7, 8 and 9 meet their expected output. Fail otherwise; record which step.

## Pilot 2: additive, one repo

Only after pilot 1 passed, P1 is fully green, and the owner agreed. Use a manifest whose `tracker.scope`
names one repo.

1. `python3 <skill>/scripts/groom.py --json start --manifest groom.yaml --workspace <ws> --write`.
   Expected: exit 0, `"mode": "write"`, a run id without the `ro-` prefix.
2. Accept only clusters whose proposals are comments: `duplicate-set`, `stale-batch`, `epic-children`,
   `unclear` (`decide N accept`); `skip` the rest, `orphans` included: its moves go through `gh issue edit --parent`.
   That form and its revert (`--remove-parent`) ran on a scratch repo with gh 2.106.1 (`adapters-github-linear.md`);
   `--parent` replaces an existing parent silently, so a move onto an item that has a parent shows as `REPLACES
parent X` in the summary and needs its own approval. Cross-repo URLs and the first gh version with the flag are
   untested.
3. `python3 <skill>/scripts/groom.py summary`. When it ends with `use summary --full` instead of an
   approval hash, run `python3 <skill>/scripts/groom.py summary --full`. Show the whole text to the human
   verbatim. Expected: only the `Additive batch` has entries; `Rewrite` and `Moves` say `none`. Wait for an
   explicit yes.
4. `python3 <skill>/scripts/groom.py --json apply --approve HASH` with the hash the summary printed.
   Expected: every outcome `applied`. Record their count.
5. `python3 <skill>/scripts/groom.py finish`, then start a second write run on the unchanged tracker as in
   step 1. Expected: every cluster in the new `start.json` has `"proposals": 0`. Any proposal is a failed
   INV-14 check: record the item and stop.
6. In that run: `python3 <skill>/scripts/groom.py --json revert RUN_ID` with the run id of step 1.
   Expected: `"proposals": []` and one `manual` entry per comment applied in step 4 (comments have no
   inverse op). Then `finish`.

Pass: steps 1, 3, 4, 5 and 6 meet their expected output.

## Pilot 3: Kaneo, read-only

When the org's Kaneo tracker is live. Its MCP transport runs read-only through `start` and `step`
(`start --connected-server kaneo --live-tool NAME ...`, then run each batch of calls with your own MCP
tools and `step` until the clusters print). The manifest's scope is the Kaneo project id. The same steps as
pilot 1 with the Kaneo manifest, plus the relation-read cost: every open task costs one `get_task_relations`
and one `list_task_comments` call per run (closed tasks none, `get_task` only for a deferred description), on
top of the list and related pages. Count the calls of each kind in the batches `start` and `step` printed,
divide by `counts.items`, and time `start` to the last `step`. Record it; no target exists. Also record
whether each UNVERIFIED reply shape of `adapter-kaneo.md` held: a run stops with a one-line refusal when one
did not.

## Record

One row per run in the org's pilot report:

| Field                                                               | Value |
| ------------------------------------------------------------------- | ----- |
| date, pilot, run id, mode                                           |       |
| items, pages, truncated, flagged, clusters                          |       |
| start minutes, dialog minutes, minutes per 100 items                |       |
| duplicate pairs listed, confirmed, precision                        |       |
| stale items flagged, dismissed as still active, false-positive rate |       |
| orphans: moves proposed, `needs-epic` groups, lone orphans          |       |
| gh argv lines other than list, view, auth (pilot 1: must be none)   |       |
| applied, rerun proposals, revert manual entries (pilot 2)           |       |
| Kaneo relation calls per item, seconds (pilot 3)                    |       |
| the owner's decision on the comment-credential caveat               |       |
| failures and the step that failed                                   |       |
