# Worked example, end to end: an unresolved escalation in, a decision page out

## Input: the escalation (what the delegate receives)

```
type: review-not-approved   status: 409   to: stakeholder   unit: auth-session   run: r-0412
thread (40 messages, condensed):
 worker:   built 24h session tokens per the spec.
 reviewer: round 1 naming, round 2 tests, both fixed. Round 3: token TTL 24h too long, cut to 1h.
 worker:   1h logs mobile users out hourly; spec says nothing on TTL.
 lead:     bound of 3 rounds reached, escalating.
 (pm, in another channel): mobile release is Friday, store review cannot move.
 (architect, in docs/adr/ADR-12.md): "sessions should be short".
```

## Step 1: consult (what is already decided)

| Point                                                 | Source                        | Class                           |
| ----------------------------------------------------- | ----------------------------- | ------------------------------- |
| Naming and tests                                      | review rounds 1 and 2, closed | Decided                         |
| Release Friday, store review fixed                    | pm                            | Decided                         |
| ADR-12 says "short", no number                        | ADR-12                        | Silent on the number            |
| Architect view: 1h with refresh token, "no hard rule" | architect                     | Silent (advice only)            |
| A hard 1h limit for all services                      | would amend ADR-12            | Needs signature, not asked here |

Open: the TTL. Nothing else goes to the stakeholder.

## Step 2: frame-decision, then present

Output (the page the stakeholder reads; the thread is not needed):

> **Decision.** Session token TTL for `auth-session`: 24h, 1h, or 1h with a refresh token?
>
> **Needed by.** Thursday, to ship in Friday's mobile release. After Thursday only the 24h build can ship (it
> already exists).
>
> **Already decided.** Naming and tests are fixed and closed. Release Friday is fixed by the store (pm).
> ADR-12 says sessions "should be short" with no number.
>
> | Option             | What it changes                                                               | Evidence                                                              |
> | ------------------ | ----------------------------------------------------------------------------- | --------------------------------------------------------------------- |
> | A. 24h (as built)  | Nothing. Longer exposure of a stolen token.                                   | Exists and passes tests; contradicts the reviewer's round 3           |
> | B. 1h              | One constant. Mobile users re-login hourly.                                   | Worker: spec silent; hourly logout reported as unacceptable on mobile |
> | C. 1h with refresh | Adds a refresh endpoint, about 2 days. Web ships Monday; mobile ships Friday. | Architect: matches ADR-12 intent; pm: web may slip, mobile may not    |
>
> **Recommendation.** C. It meets the reviewer's concern and keeps mobile usable; the cost is a Monday web
> release. Choose A instead if Friday is worth more to you than the shorter session. This holds only if two days
> of work is accurate: the worker's estimate, not yet measured.
>
> **Needs your signature.** No. ADR-12 gives no number, so any TTL fits it. A hard 1h rule for all services would
> amend ADR-12; that is not asked here.
>
> **After your answer.** A: lead merges, run r-0412 closes. B or C: signed decision goes to lead, worker
> changes the constant (B) or adds the refresh flow (C); the lead decides how review continues.

## Why the stakeholder can decide from this

One question, closed answers, a date and its consequence, what each choice changes, the source for each claim,
a stated recommendation with its weak point, and an explicit signature mark. No part of the thread is needed.
