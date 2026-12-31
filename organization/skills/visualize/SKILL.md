---
name: visualize
description: >
  Turn text, numbers, or a process into a diagram, chart, image, or short animation. Use for "draw",
  "diagram", "chart", or after present picks a visual. Not for present, frame-decision, or tool code.
license: MIT
metadata:
  version: "0.2.0"
---

# visualize: text into a picture that explains

Builds on `visualization:d2` (`d2` or `nix run nixpkgs#d2 --`), `artifact-diagramming`, and `dataviz` skills when the host has them; prefer D2 over Mermaid for multi-container architecture and sequence diagrams where edge labels collide with arrows. Without them, write Mermaid or plain SVG and say so. A visual is one claim made visible. If you cannot state the claim, do not draw.

## Steps

1. **State the claim** in one sentence: "Review loops back to build twice before it reaches the stakeholder".
2. **Pick the kind** from the table. Pick by the claim, not by what is easy.
3. **List the nodes or data** from the source text only. Every box, arrow and number must trace to a sentence or a
   file; do not invent a step to make the picture tidy. Mark a guess as a guess in the label.
4. **Draw small.** At most 9 nodes or 7 series. Split into two pictures before exceeding it. Label arrows with the
   verb. Put the answer the reader needs at the top left or in the title.
5. **Make it readable without color.** Shape or label carries meaning; color only reinforces. Contrast and font
   large enough to read at half size.
6. **Write the caption**: the claim, the source, the date. No caption, no picture.
7. **Check against the text.** Re-read the source and tick each element. Fix what does not match, delete what has
   no source.
8. **Render and look** at the output before handing it over. Source that does not render is not delivered.
   Rasterize SVG output to PNG (`rsvg-convert` or `nix run nixpkgs#librsvg`) and inspect the PNG with the host's image
   reader. Run the checks in `references/layout-checks.md` on the rendered picture and iterate until labels, borders,
   and arrows are clean.

## Kinds

| Claim about                          | Kind                                                                                               |
| ------------------------------------ | -------------------------------------------------------------------------------------------------- |
| Order of steps, who acts             | Flow or sequence diagram                                                                           |
| Parts and what contains what         | Block or tree diagram                                                                              |
| States and moves between them        | State diagram                                                                                      |
| Escalation path, who is above whom   | Tree, delegate at the stakeholder end                                                              |
| A value over time or against another | Line or bar chart, axis from zero for bars                                                         |
| Share of a whole                     | Stacked bar; avoid pie with more than 4 parts                                                      |
| Spatial layout, a UI, hardware       | Image or annotated screenshot                                                                      |
| A change that unfolds over time      | Short animation (3 to 8 steps, 10 s or less), only if a still pair (before, after) loses the point |

Animation and image generation are last resorts: they cost more to check. When used, ship the still frames and the
caption too, so the page works where playback does not.

## Guardrails

- Do not draw a process as agreed when it is only proposed; label it "proposed".
- A diagram of a change to procedure, policy or charter is a proposal. The delegate cannot approve it: the
  stakeholder signs, and the picture must not look final.
- Do not edit the stakeholder's own diagrams; copy and mark the change.
- Tool specification for the scratch pad and drawing board: `references/tools-spec.md`. Do not build them here.

## Example

See `references/example.md`: a bar chart from a thread, and an escalation path diagram.
