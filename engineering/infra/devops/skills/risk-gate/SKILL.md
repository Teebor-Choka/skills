---
name: risk-gate
description: >
  Set up or run a deterministic risk gate for infrastructure and CI changes: a no-LLM
  step that reads a diff, assigns a tier (T0 to T3), lists the rules that decided it, and
  sets how much review follows. Use when designing a review pipeline for IaC, Kubernetes,
  GitOps or workflow repos, adding a tier or seed rule after a missed defect, or asking
  "how much review does this diff need". Not for the review itself, scanners (use
  security) or workflow hardening (use ci).
license: MIT
compatibility: any
---

# risk-gate

A gate turns a diff into a tier before any model or person reads it. The tier sets the review
depth. The gate is plain code and config, so the same diff always gets the same tier.

| Tier | Meaning                                             | Review that follows             |
| ---- | --------------------------------------------------- | ------------------------------- |
| T0   | Docs, comments, pinned-version or digest lines only | None. The gate alone is enough. |
| T1   | Everything else                                     | One review round.               |
| T2   | Touches a sensitive area (see rules) or is large    | T1 plus a security pass.        |
| T3   | Can change who is trusted or destroy state          | T2 plus a named human sign-off. |

## Build the gate

1. **Write rules as data**, not as prose. Each rule has a stable kebab-case `id`, a tier, a match
   (path glob, or a regex on added or removed lines) and one sentence on why it exists.
   Format and examples: [references/rules.md](references/rules.md).
2. **Resolve the tier**: the highest matching tier wins. T0 applies only when every changed
   line is docs, comment or a version bump, and no higher rule matches.
3. **Match lines, not only paths.** A path rule misses a T2 change inside a file that is
   otherwise T1. Size raises the tier (over N lines or M files). It never lowers it.
4. **Run the gate from the base branch.** Load rules, hooks and the gate itself from the
   base commit. A PR must not be able to weaken the check that judges it.
5. **Write the result to files**: `tier`, the ids of the rules that decided it, seed hits, and
   the route. Later steps and reviewers read these files and do not re-derive them.
6. **Name the rule ids in the output.** An id is how a reader finds why a diff got its tier, and
   how a replay or an event log refers to it. Never rename one.

## Seeds

A seed is a rule for a defect class you already missed once, such as a feature-branch ref
shipped to clusters or a data read of a secret that does not exist yet. A seed hit is a
reviewer prompt, not a failure.

- Add a seed only with a test: one file that must match and one that must not.
- Record where the miss was found (PR, incident) in the rule's `source`.

## Route

The route says whether a change needs a design before the build. Trigger it on structure,
never on size:

- a new or removed unit, app or workflow;
- moved, removed or import blocks (state moves);
- a new external source (chart repo, provider, registry);
- more than one deploy domain in one diff;
- a major version bump.

## Keep it honest

- **Every miss becomes a rule.** When review or production finds what the gate rated too low,
  the fix PR adds a rule or seed. Do not tune a threshold to catch one case.
- **Check the gate with fixtures.** Keep one small diff per rule, with its expected tier, and run
  all of them in CI. A rule with no fixture is untested.
- **Attack the gate.** Split a T2 change over several PRs, rename a sensitive path, hide a
  change in a generated file or a lockfile. For each, say which rule stops it, or add one.
- **Review the misses monthly.** List merged PRs that got a later `fix` commit, read their tier
  and turn each real miss into a rule.

## Does not do

The gate does not review code, run scanners or apply anything. Hand the tier and seed hits to
the review step. Hand secrets, dependency and SAST scans to `devops:security`, and workflow
hardening to `devops:ci`.
