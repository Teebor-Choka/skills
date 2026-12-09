# Evidence ledger, claim check and keyword traps

Read at the start of a task (traps) and before the write-up (ledger and check). Ideas adapted
from 199-biotechnologies/claude-deep-research-skill and mvanhorn/last30days-skill (both MIT
in their READMEs), written in this skill's terms.

## Keyword traps (check before searching)

A trap query returns plausible, wrong results. Reframe or ask before spending searches.

- **Colliding numbers**: a version, year or count that also names something else ("Python 3.12"
  vs a model named 3.12). Add the product or owner.
- **Tutorial-shaped phrasing** ("how to X"): returns guides, not the origin. Search the
  vendor's doc or spec name.
- **Single common noun**: returns the dictionary sense. Add a distinguishing term.
- **Non-Latin script or transliteration**: search both forms.
- **Demographic or "best X for Y" shopping phrasing**: returns affiliate pages. Search the
  criterion, not the audience.

## Ledger

Keep one entry per claim, append only, in the working notes (or a file when the task is long):

| id  | claim as written | quote (short) | locator (section, line, page) | URL | accessed |
| --- | ---------------- | ------------- | ----------------------------- | --- | -------- |

Rules:

- An entry needs a quote and a locator you read. A search snippet is not an entry.
- Never edit an entry to match a claim. Change the claim, or add a new entry.
- Verified in the answer means a ledger entry exists.

## Claim check

For each claim in the draft answer, compare it to its quote:

1. Every number in the claim appears in the quote, unrounded.
2. Every year and date in the claim appears in the quote.
3. Every named entity (product, person, version, licence) appears in the quote.
4. The claim does not say more than the quote does (scope, certainty, "all", "always").

A claim that fails one item moves to Hearsay or Unverified, or is rewritten to what the quote
supports. Run the check, fix, run it again; stop after 3 cycles and report what still fails.
