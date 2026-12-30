---
name: frame-decision
description: >
  Frame one open decision for the stakeholder: question, options, recommendation, impact, and
  evidence. Use after consult or for "frame the decision". Never approves; not consult/present.
license: MIT
metadata:
  version: "0.1.0"
---

# frame-decision: one decision, ready to sign

Input is an open point from consult; run consult first if it did not come through it. Output is a block the
stakeholder answers with one word or one signature.

## Steps

1. **State the decision** as a question with a closed answer set: "Set the session TTL to 24h, 1h, or 1h with refresh?"
   One decision per block. Two questions are two blocks.
2. **Say why now and by when.** The date or event that makes waiting costly, and what happens at that date.
3. **List the options**, two to four, including "do nothing" when it is real. Each option is mutually exclusive and
   concrete enough to act on. Drop options nobody could defend.
4. **For each option state what it changes**: files, behavior, schedule, cost, risk, and what it forecloses. Use
   numbers and names. If unknown, say "unknown" and what would find it out.
5. **Attach evidence to each option**: the source line, test result, measurement or senior's answer, with where it
   came from and its date. Evidence for an option is not evidence against the others; give both sides.
6. **Recommend one option** and say why in two sentences. Say what would change the recommendation. A
   recommendation is not a decision.
7. **Mark the signature.** If any option changes procedure, policy or charter, write "Needs your signature" and
   name the exact text that changes. State what the delegate will pass down once signed, and that nothing passes
   before.
8. **Say what happens next** for each answer, so the stakeholder sees the effect of choosing.
9. **Test it cold.** A reader who has seen none of the thread must be able to answer. If they would ask "what is
   X", add it or remove it.

## Block shape

```
Decision: one question
Needed by: date or event, and what happens otherwise
Already decided: two or three lines with sources
Options: table with option, what it changes, evidence
Recommendation: option and the reason
Needs your signature: yes or no, and the exact text
After your answer: what runs next, per option
```

Lay out with `present`. Draw any flow with `visualize`. Look up what is settled with `consult` first.

## Do not

- Do not hide the recommendation or the unfavorable evidence for it.
- Do not combine decisions or add side asks.
- Do not use "approved", "agreed" or "signed" for anything the stakeholder has not signed.
- Do not iterate silently: when the stakeholder changes an option, rewrite the block and show the diff.

## Example

End to end, from an unresolved escalation to a decision-ready presentation: `references/example.md`.
