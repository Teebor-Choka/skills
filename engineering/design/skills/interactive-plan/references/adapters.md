# Adapters

The core is the loopback bridge in `scripts/bridge.py`. Every harness uses it the same way. An adapter only decides
how the harness waits for events and how it is told about them. Nothing here is required.

## Generic: poll, or tail the log

Any harness that can run a shell command can wait on the bridge:

```sh
python3 scripts/bridge.py events --run .plan-run --since "$N" --wait 30 --source page
```

It prints one JSON object, `{"events": [...], "next": N}`, and returns early when something arrives. Loop it in the
background and read the output when it exits. Keep the last `next` as the new `since`.

A harness with no way to run a long-lived command can read the log instead. `.plan-run/events.jsonl` is append only,
one event per line, durable kinds only (`comment`, `suggest`, `reply`, `resolve`, `decide`, `status`). Tail it, or
remember the last `seq` and re-read. `plan.threads.json` always has the full threads. `.plan-run/state.json` has the
latest pointer and selection.

Send replies with `bridge.py reply`, `bridge.py suggest`, or `POST /reply` and `POST /event` using the agent token
from `.plan-run/run.json`.

## Harness examples

These show where the generic loop attaches. They are examples, not requirements; check each tool's current
documentation for exact options.

| Harness     | Run the server                | Wait for events                                                                                                                   |
| ----------- | ----------------------------- | --------------------------------------------------------------------------------------------------------------------------------- |
| Claude Code | a background shell command    | the Monitor tool on `bridge.py watch`, `timeout_ms` at its maximum (one notification per page event; it ends when the tab closes) |
| Codex       | a background terminal session | `bridge.py watch` as a background session, or the `events --wait` loop between steps                                              |
| OpenCode    | a background shell command    | the same `events --wait` loop between steps                                                                                       |

In each, the loop is: wait, read the threads, edit the content file or post suggestions, reply in the thread, wait
again. If the harness has hooks that run on a user prompt, a hook can print `bridge.py events --wait 0` so each turn
starts with what changed on the page.

## Optional: a hosted artifact runtime (off by default)

Some harnesses can publish a page to a hosted viewer that has its own comments, suggestions and live presence. This is
a different transport for the same review model, and it sends the page content to a hosted service, so keep it off
unless the user asks for it.

Map the model onto the runtime's native features instead of rebuilding them:

| This skill                | Hosted runtime                                                                     |
| ------------------------- | ---------------------------------------------------------------------------------- |
| a `comment` thread        | a native comment thread on the element or text range                               |
| a `suggest` thread        | a native suggestion if it has one; otherwise a comment that holds old and new text |
| `reply` from the agent    | a reply in the native thread                                                       |
| only the user resolves    | leave resolve to the viewer; the agent never calls it                              |
| `pointer` and `selection` | the runtime's presence or cursor channel                                           |
| content edits             | republish the page; the runtime reloads open viewers                               |

The runtime's comment channel is write-mostly: the page cannot list threads back, so the harness must read threads
through the runtime's own tool and keep `plan.threads.json` as the local copy. The template in `assets/template.html`
does not use any hosted API, and a hosted adapter should ship its own page rather than patch it.
