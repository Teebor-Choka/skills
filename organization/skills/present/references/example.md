# Worked example: a status report becomes a decision page

Input (thread summary): "Review round 3 of unit `auth-session` ended without approval. The reviewer wants the
token TTL cut from 24h to 1h; the worker says mobile users would be logged out hourly. Architect doc ADR-12 says
sessions "should be short". The pm says the mobile release is Friday. Two earlier rounds fixed naming and tests."

Wrong (status report): a timeline of rounds 1 to 3, the naming fixes, then "review not approved, please advise".

Right (decision page):

**Purpose.** Decide the session token TTL for `auth-session` before Friday's mobile release.

**Decided already.** Naming and tests (rounds 1 and 2, closed). ADR-12 asks for "short" sessions, no number.

**Open: the TTL.** Form: table, because the options share attributes.

| Option             | Security                          | Mobile impact   | Changes                                |
| ------------------ | --------------------------------- | --------------- | -------------------------------------- |
| 24h (as built)     | Longer exposure of a stolen token | None            | Nothing                                |
| 1h (reviewer)      | Matches ADR-12 intent             | Hourly re-login | One constant                           |
| 1h + refresh token | Matches ADR-12 intent             | None            | Adds refresh flow, web slips to Monday |

**Recommendation.** 1h + refresh token, web release Monday. (Detail: frame-decision.)

**Needs your signature.** No. ADR-12 gives no number, so any TTL fits it.

Form chosen: text for purpose and status, one table for the options, no diagram (nothing is a flow), no image.
