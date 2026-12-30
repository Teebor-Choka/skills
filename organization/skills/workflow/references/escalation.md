# Typed escalation and the delegate

A person is called for four reasons only. Everything else the agents resolve.

| Reason       | When                                                                 |
| ------------ | -------------------------------------------------------------------- |
| `spec-gap`   | the work item leaves something out                                   |
| `ambiguity`  | the work item says something unclearly                               |
| `unsolvable` | tests found a problem the models and their peers could not solve     |
| `blocker`    | an unknown show-stopper, such as a hard-stop path or a failed deploy |

## The rule the runtime enforces

Every `raise` is refused at load (`run refused: <workflow>: <task>: raise...`) unless its error `type` is the literal
`https://org.example/errors/escalation/<reason>` and it has a `detail`. A raise with `metadata.org.to` (an escalation)
may not sit in a `try` list of its own workflow, where the catch would swallow it; in `catch.do` it is allowed. An
escalation whose `detail` resolves to nothing fails at run time. Any role configured with `extra.isolated-context: true`
must run `--isolated`. The ledger's `escalation` entry records `key`, `to`, `reason`, `type` and the resolved `detail`;
the run result carries the one that ended the run, the dispatcher keeps `escalation: {reason, detail, to, key}` on the
pair, and the watchdog sends the owner the reason and the page (first 1500 characters). The validators are vendored and
unchanged; the rule lives in `scripts/interpreter.py`.

## How a failure reaches the owner

A workflow pack wires typed escalations through bounded retry loops and an isolated delegate role:

1. **Intake guard.** A pack's intake check validates required work-item fields before any model runs and raises
   `spec-gap` when inputs are incomplete.
2. **Bounded retry + isolated triage.** When a bounded loop exhausts its rounds, a triage step runs inside a `try`
   with `agent-run --isolated` on a role declaring `extra.isolated-context: true` (and optional `extra.sees` roles to
   pass their outputs alongside floor outputs and code-step facts). It applies the plugin's `consult`,
   `frame-decision`, and `present` methods.
3. **Resolved verdict.** When the triage role answers from existing docs or senior outputs, the workflow feeds that
   answer back into the context and runs one retry round without paging a person.
4. **Open verdict or exhausted retry.** Anything still open, or a second failure after retry, raises a typed escalation
   (`spec-gap`, `ambiguity`, `unsolvable`, or `blocker`) to `owner` with a single decision page in `detail`.

A delegate role cannot approve. Any change to procedure, policy, charter, or an acceptance criterion stays an open
point for the owner's signature.

## Direct raises

Hard stops, failed deployments, and rejected or non-independent approvals raise `blocker` to `owner` directly without
retrying, ending the run so the owner handles the exception explicitly.

## Known gaps

- A raise ends the run. No gate waits for the owner's answer, so there is nothing to resume: after deciding, the owner
  changes the work item and emits it again. The watchdog notifies once; it does not remind.
- A failing check's reasons do not reach the next round unless the check writes them into structured output (the host
  discards check stderr).
