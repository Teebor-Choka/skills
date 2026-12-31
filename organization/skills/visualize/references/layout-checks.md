# Layout checks

Run on the rendered picture (step 8), after the claim, nodes and caption are settled. Checks
adapted from yizhiyanhua-ai/fireworks-tech-graph and nicobailon/visual-explainer (MIT).

## Diagram

- **No edge crossings.** Reorder the nodes until none cross. If one crossing is unavoidable,
  say why in the caption.
- **At most 2 bends per arrow.** A longer route means the layout is wrong.
- **Space.** Keep at least 40 px between nodes and 20 px inside a container, so labels do not
  touch borders.
- **Labels fit.** No clipped or ellipsized text. An arrow label must not sit on its own arrow
  stroke, another arrow, a container title, or a node. Shorten and wrap edge labels onto 2 short
  lines (`\n`, <=30 chars/line) before shrinking the font, and inspect the rasterized PNG
  (`rsvg-convert` / `nix run nixpkgs#librsvg`) to verify.
- **Draw the difference, not the name.** Show what changes between two states, not two
  boxes labelled with the state names.
- **State in shape, not color alone.** A reader with a grayscale print must still tell
  states apart.

## Chart

- **One claim per chart.** The title states it as a takeaway ("Reviews loop back twice"), not
  the topic ("Review loops").
- **Honest scale.** Bars start at zero. Do not break or truncate an axis. Say so when a log
  scale is used.
- **One accent.** Use one color for the point and a quiet gray for the rest. The accent covers
  about a tenth of the picture at most.
- **Every number is readable.** A figure the claim depends on carries its value as a label.

## Result

Write the checks you ran and what you changed in one line of the hand-off message. A check you
could not run (no renderer) is reported as not run.
