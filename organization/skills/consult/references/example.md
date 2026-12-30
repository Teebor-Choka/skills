# Worked example: three questions, one reaches the stakeholder

Escalation: unit `auth-session` is stuck in review on the token TTL, a release date and a log format.

| Question          | Where looked                                                                                        | Finding                                           | Class                                   |
| ----------------- | --------------------------------------------------------------------------------------------------- | ------------------------------------------------- | --------------------------------------- |
| Which log format? | `docs/logging.md`, heading "Format"                                                                 | "JSON lines, one object per event"                | Decided: tell the worker, no escalation |
| Is Friday fixed?  | Asked the project manager                                                                           | "Fixed for the mobile store review; web can slip" | Decided (pm), noted as constraint       |
| What is the TTL?  | `docs/adr/ADR-12.md`: "sessions should be short"; the architect: "1h, refresh tokens, no hard rule" | Document gives no number, architect gives a view  | Silent: open (advice only)              |

Also found: a hard 1h limit for all services would amend ADR-12. Class: needs signature, not asked here.

Handover: one open question (the TTL, with the architect's view and the Friday constraint as evidence) and one
needs-signature note. The log format never reaches the stakeholder.
