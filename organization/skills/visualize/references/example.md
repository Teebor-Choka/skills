# Worked example: a thread becomes a chart

Source text: "Review rounds per unit this week: auth-session 3, billing-export 1, search-index 2, mail-queue 1,
ui-theme 4. The bound is 3."

1. Claim: "Two units reached or passed the review bound of 3." (ui-theme 4, auth-session 3).
2. Kind: bar chart, one bar per unit, a line at 3 for the bound. Axis starts at 0.
3. Data: five values from the text only. No average added (nobody asked, nothing in the text states one).
4. Order bars by value, descending, so the claim is the top two bars. Highlight those two by shape (hatched), not
   by color alone.
5. Caption: "Review rounds per unit, this week, bound 3. Source: the escalation thread. ui-theme exceeded the bound."
6. Check: five bars, five numbers, the bound line; each matches the text. Render and view before sending.

If the reader needs only "which two", a two-row table beats the chart: present decides; visualize draws only when
the picture replaces a paragraph.

# Worked example: an escalation path

Claim: "An unresolved review escalates from worker and reviewer to lead, then to the stakeholder; a delegate
between lead and stakeholder is proposed." Source: manifest roles (`worker` and `reviewer` escalate to `lead`,
`lead` to the stakeholder, the `owner` role). The delegate is not in the manifest, so its node and edges are
dashed and labelled proposed.

```mermaid
flowchart LR
  worker -->|escalates| lead
  reviewer -->|escalates| lead
  lead -->|escalates| stakeholder
  lead -.->|proposed: unresolved| delegate["delegate (proposed)"]
  delegate -.->|proposed: decision page| stakeholder
```

Caption: "Escalation path (solid: in the manifest; dashed: proposed delegate). Source: manifest.json roles,
2026-11-22." Render and view it before handing it over (step 8).
