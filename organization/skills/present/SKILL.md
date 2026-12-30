---
name: present
description: >
  Choose the form and structure (text, table, diagram, image) for stakeholder updates so they can
  decide. Use for "present" or "summarize for stakeholder". Not visualize, frame-decision, or consult.
license: MIT
metadata:
  version: "0.1.0"
---

# present: show the stakeholder what they need, in the form that fits

The stakeholder has little time and no thread context. Everything here is cut to what changes their next action.
Builds on the `artifact-diagramming` and `dataviz` skills where a visual is chosen; neither is required.

## Steps

1. **Name the purpose.** One sentence: "The stakeholder must decide X", "must know Y before Z", or "needs nothing, FYI".
   An FYI with no action is not presented; log it. State the purpose first in the output.
2. **Fix the scope.** Pick the smallest scope that serves the purpose: this item, this unit, this workflow, the
   organization. A wider scope is a link, not a section.
3. **Pick topics.** One topic per decision or fact. Drop what the layers below resolved. Keep what they could not.
   Order: decisions first, then facts that bear on them, then context. Never order by when it happened.
4. **Pick the form per topic.** Use the table below. One form per topic; do not repeat the same content in two forms.
5. **Write for the decision.** Lead each topic with the ask or the conclusion. Give the number, the name, the date.
   Cut how the work went. Keep what the stakeholder cannot see for themselves: evidence, risk, cost.
6. **Mark what is open and what is not.** Separate "decided" (cite who and where) from "open" (what you need). Never
   present an assumption as a decision.
7. **State the guardrail.** The delegate cannot approve. A change to procedure, policy or charter needs the
   stakeholder's own signature: say what must be signed and offer no default that implies consent.
8. **Cut and check.** Remove any sentence that does not change what the stakeholder does. Confirm a reader who sees
   only this page can answer: what is asked, why now, what each answer costs.

## Form

| Information                                          | Form                                              |
| ---------------------------------------------------- | ------------------------------------------------- |
| Reasoning, caveat, a single fact                     | Text, two sentences or fewer                      |
| Options or items compared on the same attributes     | Table, at most 6 rows and 5 columns               |
| Order, dependency, flow, who talks to whom           | Diagram (use visualize)                           |
| A trend, a distribution, a share                     | Chart (use visualize)                             |
| Something physical or spatial, a UI, a layout        | Image or screenshot                               |
| A sequence where timing or state change is the point | Short animation, only if a still diagram loses it |

Default to text and a table. A visual earns its place only if it replaces a paragraph.

## Do not

- Do not paste the thread, a log or a diff; quote the one line that matters and link the rest.
- Do not promise the stakeholder's approval to a lower layer. Pass the signed decision down only after it is signed.

## Example

See `references/example.md`.
