---
name: decision-cascade
description: Cut the cost and latency of an agent or pipeline by moving its small pick-from-known-answers calls (route, rank, keep or drop, safe or not, done or not) off the main LLM onto a typed, confidence-scoring classifier, with a stronger model for low-confidence cases and a human for irreversible ones. Use when designing or auditing an agent loop's cost, adding an escalation threshold, or writing classifier questions and criteria. Not for choosing a subagent's model (use tiers), and not for single one-off prompts.
license: MIT
compatibility: any
---

# Decision cascade

Most agent loops spend frontier-model generations on small decisions. Sort the steps, send the
bounded ones to a cheap classifier that reports calibrated probabilities, and escalate only what it
is unsure about. For picking a subagent's model tier, use `tiers`; this skill is about the pipeline.

## 1. Sort every step

Take one real transcript and put each step in one bucket:

| Step                                                                        | Owner      |
| --------------------------------------------------------------------------- | ---------- |
| Must create text, code or a plan                                            | LLM        |
| Follows an exact rule (retry limit, budget, allowlist, date math, counting) | Code       |
| Picks from answers you can list in advance                                  | Classifier |
| Cannot be undone (send, pay, publish, delete, change permissions)           | Human      |

The classifier bucket is usually the largest. Move only that one.

## 2. The cascade

Each decision stops at the first layer that is sure:

1. **Code** for exact rules.
2. **Classifier** when its confidence is at or above the threshold for that action and the answer is not the exit option.
3. **Stronger model** otherwise, given the classifier's guess as context. It also takes anything that needs a written reason, an image or a long history.
4. **Human** for irreversible actions and for cases where both models are unsure. Show both answers side by side.

## 3. Write the questions

Bad answers mostly come from bad questions. Treat a question like code.

- One judgment per question. Split "urgent and from a paying customer" in two and combine in code.
- Describe situations, not degrees. "Mentions cancelling or a chargeback" is checkable; "very frustrated" is not.
- Write each level so it stands alone. Levels are judged independently.
- Phrase every yes/no so a high probability means yes.
- Always include an exit option (`other`, `none`) so uncertainty has somewhere to go.
- Point at the exact field of the state the question is about.
- Filter evidence in code first. Irrelevant state lowers accuracy.
- Turn extraction into selection: give a list of known values and ask for one.
- Ask all questions that share the same state in one call. Unrelated questions go in separate calls. A question cannot read another's answer; fetch new evidence and ask again.
- The question's ID or field name is not part of the prompt. Put the meaning in the instructions and criteria.

## 4. Keep these in code

A classifier of this kind is weak at: counting and arithmetic, date ordering, multi-hop chains,
explaining itself, images, and resisting adversarial text inside the state. Count, compare and
compute dates in code and pass results in. Split a chain into several calls with state updates.
Keep permission checks and allowlists deterministic. A typed schema stops invalid values, not
wrong valid ones; thresholds and a second model catch those.

## 5. Thresholds and rollout

1. Set the threshold per action, not per model. Filing a newsletter can run automatic at a low
   threshold; anything destructive needs a high one. Treat vendor example values as examples.
2. Run a shadow period: the classifier labels while the old path decides. Compare by confidence
   band. Move the highest band to automatic first, only if it matches the old path nearly always.
3. Pin the model version and log model ID, full distribution, threshold, which layer answered and
   what happened next. The log becomes the evaluation set.
4. Version, test and roll back question and criteria changes like code.

## 6. Check the economics before building

Estimate monthly cost for three setups: the main model on everything, the stronger model on
everything, and the cascade with your measured escalation share. Build only if the cascade wins by
a margin you can verify in the shadow run. Do not trust vendor speed and price figures unmeasured.

A worked example with one vendor's API, the claimed numbers and their source is in
`references/typesafe-jev.md`.
