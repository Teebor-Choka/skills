---
name: consult
description: >
  Check what is already decided before escalating to the stakeholder: read docs, ask architect and
  PM, list settled vs open. Use for "is this already decided". Not for present or frame-decision.
license: MIT
metadata:
  version: "0.1.0"
---

# consult: ask the stakeholder only what is open

Information bubbles up from the workers and is filtered at each layer. This skill is the delegate's filter: before
anything reaches the stakeholder, exhaust the documentation and the senior entities.

## Steps

1. **State the question with a little context.** Two or three short lines first (the situation, what is already
   decided, what blocks), then the question in one sentence that a yes, a no or a choice would answer. Expect
   clarifying questions and answer them briefly.
2. **Read the documents first**, nearest to the work first: the unit's spec and brief, the repo README and docs,
   architecture decision records, the manifest and charter, the workflow file, `MIGRATION.md`, the issue and its
   comments. Search by the question's nouns; quote the line, with file and heading.
3. **Query seniors for what the documents do not say.** Ask the architect for design intent and constraints, the
   project manager for scope, schedule and priority. Send each one short question with the context needed to
   answer alone, and the options if you have them. Ask a role only about its own area. If a senior cannot be
   reached, classify the point Silent and name who you could not ask; never guess their view.
4. **Record each answer** as: question, answer, source (document line or entity), date. An entity's answer is
   evidence of intent, not an approval.
5. **Classify** every point:
   - Decided: a document or a senior with authority states it. Cite it.
   - Contradicted: two sources disagree. This is open; show both.
   - Silent: nothing says. This is open.
   - Needs signature: it changes procedure, policy or charter. Only the stakeholder can sign it, whatever any
     document or senior suggests. The delegate cannot approve.
6. **Stop at the first sufficient answer.** If the question is decided, answer the layer below and do not escalate.
7. **Hand over** the open and needs-signature points, with the decided points as a short context list, to
   frame-decision and present.

## Do not

- Do not ask the stakeholder what a document answers.
- Do not treat an old plan or a draft as a decision; check status and date.
- Do not relay a senior's view as the stakeholder's.
- Do not ask a senior to approve a change to procedure, policy or charter; they can advise.
- Do not edit documents to make a point decided.

## Example

See `references/example.md`.
