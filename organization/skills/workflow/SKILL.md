---
name: workflow
description: >
  Validate OWS workflow governance metadata (`metadata.org` actors, roles, metrics, floors) against
  the catalog and manifest. Use to write/validate org workflows. Not for OWS schema or GitHub Actions.
license: MIT
compatibility: Python 3.13 or newer; PyYAML only to read YAML files
metadata:
  version: "0.2.0"
---

# workflow: validate `metadata.org`

A workflow is an OWS 1.1.0 document. Governance sits under `metadata.org` on each task. The kind of a
task comes from its OWS task key and is never declared. The rules are in the org-documents spec
(sections 3 to 7); this skill ships the checker for them.

The validators (`expr.py`, `validate_catalog.py`, `validate_manifest.py`, `validate_org.py`) come from the public
`ows` plugin (Teebor-Choka/skills, `engineering/tools/ows`). Do not edit them here: change them in public, then
re-vendor with `scripts/vendor-ows.py`, which rewrites `scripts/vendored.lock.json`.

Briefs can pull craft text from external skill plugins (spec 8.8): a whole line `<!-- craft: <skill>/<name> -->` under
`briefs/` expands to the locked section `crafts/<skill>/<name>.md` in the org root. Source skills mark sections with
`<!-- org:begin <name> -->` and `<!-- org:end <name> -->`. Do not edit `crafts/` by hand: edit the source skill, then
run `scripts/vendor-crafts.py --skills <skills plugin> --out <pack-or-root>/crafts`, which rewrites
`crafts/crafts.lock.json`.

## Run it

```
python3 scripts/validate_org.py --catalog metrics.json [--catalog more.json ...] \
    --manifest manifest.json workflows/example.json
```

- Inputs are JSON. YAML needs PyYAML (`uv run --with pyyaml ...`); without it the command exits 2.
- A valid run prints nothing and exits 0. Each error is `ERROR: <file>: <task path>: <message>` on stderr, exit 1.
- Exit 2 is a usage error: bad arguments, an unknown file extension, YAML without PyYAML.
- Catalog files merge. A metric name in two files is an error with no file prefix.

From Python: `validate_org(doc, catalog, manifest) -> list[str]`. An empty list means valid. It never raises.

## Find a named workflow

```
python3 scripts/resolve_workflow.py <name> --baseline <org-root>/workflows [--repo DIR] [--copy-to <org-root>/workflows [--force]]
```

Prints `<layer><TAB><path>` for the first layer that holds `<name>.{yaml,yml,json}`: local
(`<repo>/.agents/workflows/`), then global (`~/.config/agents/workflows/`), then the baseline you pass, which is
the org root's `workflows/`. The winning file replaces the others as a whole. A name no layer holds exits 1 with
the layers it tried. The command writes nothing unless you pass `--copy-to`.

A manifest entry must name a file under the org root, so a local or global winner needs a copy there.
`--copy-to` makes it: it prints `copied`, the relative path to list in the manifest and the file's sha256, plus a
unified diff when it replaces a different file. It refuses that replacement without `--force` and never writes
through a symlink. Read the diff, run `validate_manifest.py`, then sign. The runtime never resolves layers, so an
unsigned file cannot run.

## What it checks

- Every nested task list: `do`, `for.do`, `fork.branches`, `try.try`, `try.catch.do`, to 16 lists deep.
- Leaf tasks (step, call, gate, emit) need `by`, `role`, `bucket` (`create`, `rule`, `pick`, or `irreversible`),
  non-empty `metrics` and non-empty `acceptance`. Containers carry none of `by`, `role`, `bucket`, `acceptance`.
  Escalations (`raise`) carry `to`.
- A `bucket: pick` step requires a pinned `model` and a `pick` map (`choices`, `exit`, `threshold`,
  `criteria_version`, `mode`, `fallback`). Confidence comes from provider token `logprobs` (on `openai-compat`) or
  k-sample voting (`confidence: vote`), failing closed to escalate when unavailable. `OrgRuntime` refuses a `pick`
  task marked `mode: automatic` unless verified shadow records for the exact `(task, model, criteria_version)` meet
  `min_shadow_samples` and `shadow_floor` across every populated confidence band at or above `threshold`, and checks
  that the task brief declares the matching `criteria_version`.
- An acceptance item is exactly one of `check`, `rubric` with `judge`, `human` (gates only).
- Metrics must be in the catalog. Roles, judges and escalation targets must be in the manifest or `owner`.
- Floors both ways against `manifest.workflows.<name>.floors`; a floor may not sit under `if`, `fork` or `try`.
- Loops and retries are bounded, durations are inline literals, gates have an inline `timeout`.
- Task names are unique kebab-case. `then` may only jump forward and may not skip a floor.

It does not check that briefs, rubrics, check scripts or collectors exist, and it does not validate the
manifest or the catalog.

## Metrics at run time

The org runtime (`scripts/org_runtime.py`) computes metrics in-process with `scripts/metric_collectors.py`: a
registry with one collector per `reads` source (`run-ledger`, `session-record`). A catalog `collector` file is a
named shim that exits 3 on its own. Every result goes to the run ledger as an appended entry, never a rewrite:

- after each accepted node, a `metric` row per metric the task names;
- at run end, one `org.metric` entry per catalog metric;
- at a turn boundary (`OrgRuntime.turn_boundary()`), the export, one `org.metric` per metric, the reflection and
  `org.turn-complete`, in that order (spec 13.3). `compaction_allowed(turn)` reads the ledger.

Each row holds a `value`, a `reason` (for example `no collector for git-diff`) or an `error`, never a silent zero.
`metrics.runtime.json` adds run metrics (duration, model calls, cost, tokens, reruns, gate wait, session tool
calls). The entry shapes are in the org-documents spec, update 13.

## Run the organization

`scripts/org.py` runs the organization on one machine (usage only; the rules are in `scripts/org.py` and the spec).

```
python3 scripts/org.py emit   --inbox INBOX --type org.scan-requested [--data '{"k": 1}'] [--id ID] [--source S]
python3 scripts/org.py serve  --root ORG_ROOT --state STATE --inbox INBOX [--once] [--poll SECONDS] [--unsigned]
python3 scripts/org.py status --state STATE [--json]
```

- `emit` writes one event file into the inbox. It refuses the reserved types `org.owner-` and `org.task-`.
- `serve` hands each event to the dispatcher and runs the workflows it starts. A signed decision file put in the
  inbox later wakes a waiting gate. Bad files move to `.rejected`, handled ones to `.seen`.
- `STATE` must hold `ledger.key` (mode 0600, 32 bytes or more), `keys/` (public keys, `<role> <key>` per line) and
  `snapshots/`. The org root must hold `stack.yaml` or `stack.json`. `serve` refuses to start without them.
- The stack's `roles.<workflow>.<role>` takes `tools`, `workdir` and `model`; the runtime passes the model as
  `agent-run --model` to steps and to rubric judges (which always run `--isolated`). Workflow packs may define
  independent approval steps, model-separation checks, and path-based hard stops via their own `checks/`, `bin/`,
  `criteria/`, and `bin-env.<wf>` stack entries.
- Exit codes of `serve`: 0 ok, 1 a run ended in error, 2 usage or a refusal. One `serve` per `STATE`.
- A person is called only for a typed reason, through the delegate: `references/escalation.md`.
- `serve` compares the frozen files outside the org root with the signed snapshot. The repository is `--repo`, or the
  git top level of the org root; with neither, `serve` refuses. `--no-outside-check` turns this off, warns, and is
  recorded in the state. `--unsigned` runs without owner-signed snapshots (for single-operator setups without signing
  keys); it warns on stderr, records `snapshot_check: disabled` and `outside_check: disabled` in state, and still
  requires `ledger.key`, `stack.json`/`stack.yaml`, and valid workflow/manifest checks.
- After a crash `serve` resumes each run left "starting". A run whose ledger does not verify is reported and left.
- A run the runtime refused is marked done: after fixing the root, `emit --id <new id>` starts it again.
- `status` only reads. It lists each started pair with its run result (and the refusal reason) and the last ledger entry.

## Watch for stuck runs

`scripts/watchdog.py --state STATE [--inbox INBOX] [--stale-minutes 30] [--poll 60] [--once] [--notify-cmd CMD]` runs
beside `serve`. It escalates (reason `blocker`) a stale run, a dead `serve` pid, a refused run, and an unhandled
inbox event: one line in `STATE/escalations.jsonl` and one call to the notify command (env `ORG_NOTIFY_CMD`), once
per run and kind. It writes `STATE/watchdog.heartbeat` each poll for an outside supervisor. Details, the notify
contract and a launchd example: `references/watchdog.md`.
