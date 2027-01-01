# Protocol: HTTP API, events, threads, security

The bridge is `scripts/bridge.py`. It speaks plain HTTP on `127.0.0.1` and JSON. Event schema version 1
is `assets/event.schema.json`; `validate_event` in the bridge enforces it, and the tests check both agree.

## Run files

`bridge.py serve --content plan.json` writes, next to the content file unless `--state-dir` says otherwise:

| File                     | Holds                                                                                  |
| ------------------------ | -------------------------------------------------------------------------------------- |
| `plan.threads.json`      | every thread, schema `interactive-plan/threads/1` (the sidecar; read it with any tool) |
| `.plan-run/run.json`     | mode 0600: `url`, `port`, `page_token`, `agent_token`, paths, `pid`                    |
| `.plan-run/events.jsonl` | durable events, one JSON object per line                                               |
| `.plan-run/state.json`   | latest pointer, selection, presence                                                    |
| `.plan-run/port`         | last port, reused on restart so the page keeps its origin and its saved drafts         |

`serve` prints one JSON line (`url`, `run`, `events_log`, `threads_file`) and never opens a browser. The URL
carries the page token.

## Roles and tokens

Two random tokens per run. The agent reads the agent token from `run.json` and sends it as the header
`X-Plan-Token`. The page token is in the URL the user opens. Roles decide which kinds an event may have:

| Kind                               | Sender      | Effect                                                    |
| ---------------------------------- | ----------- | --------------------------------------------------------- |
| `comment`                          | page        | opens a thread; its id is the event id; anchor says where |
| `suggest`                          | page, agent | opens a suggestion thread (a tracked change)              |
| `reply`                            | page, agent | adds a message to a thread                                |
| `resolve`                          | page only   | the user resolves or reopens a thread                     |
| `decide`                           | page only   | the user accepts or rejects a pending suggestion          |
| `pointer`, `selection`, `presence` | page only   | ephemeral context, never logged                           |
| `status`                           | agent only  | shown as a chip in the page header                        |

A token sent for the wrong role gets 403. The server sets `id` (`e<seq>`), `seq`, `ts` and `source`; a client
that sends them gets 400.

## Anchors

`anchor` = `{section, pid?, quote?, start?, end?}`. `section` is a content section id, or `_page` for the
whole page. `pid` is a JSON Pointer ([RFC 6901](https://datatracker.ietf.org/doc/html/rfc6901)) into the content
file. `start` and `end` are character offsets into the string at `pid`, in the source text with its
mini-markup. A suggestion needs `pid`, `quote`, `start` and `end` with `len(quote) == end - start`;
`start == end` is a pure insertion. Whole-page messages use `{"section": "_page"}`.

## Threads

Each `comment` or `suggest` event opens one thread. Messages never share a thread. The sidecar shape:

```json
{
  "schema": "interactive-plan/threads/1",
  "threads": [
    {
      "id": "e16",
      "type": "comment|suggestion",
      "status": "open|resolved",
      "created": "2026-01-01T00:00:00Z",
      "anchor": {
        "section": "tiers",
        "quote": "...",
        "pid": "...",
        "start": 0,
        "end": 5
      },
      "messages": [
        { "id": "e16", "author": "user|agent", "ts": "...", "text": "..." }
      ],
      "suggestion": {
        "del": "old",
        "ins": "new",
        "state": "pending|accepted|rejected|conflict"
      }
    }
  ]
}
```

- Only `resolve` changes `status`, and only the page may send it. An agent never closes a thread.
- `decide accept` applies the edit to the content file in the bridge (atomic write), shifts the offsets of other
  pending suggestions on the same text, and resolves the thread, because the user's decision is the closing act.
  If the text changed since the suggestion was made the answer is 409 and the state becomes `conflict`.
- Event ids never repeat after a restart: the sequence resumes from the largest id in the sidecar and the log.

## HTTP routes

All routes need a token (header, `?t=`, or for the page role the cookie below). Wrong or missing: 401.

| Route                                                   | Use                                                                                                                               |
| ------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------- |
| `GET /`                                                 | the page (page role only); sets the cookie when the token came in `?t=`                                                           |
| `GET /content`                                          | `{rev, content}`                                                                                                                  |
| `GET /threads`                                          | the sidecar document                                                                                                              |
| `GET /state`                                            | `{pointer, selection, presence, mode, typing, rev, seq, page_connections, page_idle_s}`                                           |
| `GET /poll?since=N&wait=S&kinds=a,b&source=page\|agent` | long poll, `wait` up to 30 s. Default kinds: the durable ones                                                                     |
| `GET /events`                                           | server-sent events ([spec](https://html.spec.whatwg.org/multipage/server-sent-events.html)); each event has `id`, `event`, `data` |
| `POST /event`                                           | one event as JSON, at most 16 KiB, `Content-Type: application/json`                                                               |
| `POST /reply`                                           | short form `{"threadId": "e3", "text": "..."}` for the agent                                                                      |

Bridge-originated kinds, readable on `/poll` and `/events`: `content` (`rev`), `content_error` (`message`),
`template` (`rev`). Ephemeral kinds are rate limited to about 20 per second per kind (429).

## State, typing and mode

`page_connections` counts open page event streams (an agent-token stream does not count). `page_idle_s` is 0 while
one is open, else the seconds since the last request that carried the page token (since start-up if none yet).
`bridge.py watch` ends when it reaches `--idle`.

`presence` carries `typing` and `mode` (`editing` or `suggesting`). `state.typing` falls back to false when the
page stops refreshing it for 10 seconds. The page also waits for an idle moment before a full reload.

## Live reload and edits

The bridge polls the content file and the template file. A valid content change emits `content`; the page patches
only the changed blocks (see `workflow.md`). An invalid write (bad JSON or failing lint) is held for two polls,
then reported as `content_error`; the last good content stays in use. A changed template emits `template` and the
page reloads once the user is idle.

## Security model

- Binds `127.0.0.1` only; a random port the first time, the same port after a restart.
- `Host` must be `127.0.0.1:<port>` or `localhost:<port>`; an `Origin`, when present, must be the same. This
  stops DNS rebinding and cross-site posts.
- Page token in the URL on the first visit; the response sets a session cookie `plan_t_<port>` with `HttpOnly`,
  `SameSite=Strict`, `Path=/` and no `Domain` ([Set-Cookie](https://developer.mozilla.org/en-US/docs/Web/HTTP/Reference/Headers/Set-Cookie)).
  The cookie holds the page token only, so it can never grant the agent role. A cookie-authenticated POST must carry
  a same-origin `Origin` header. **Limit:** cookies are not isolated by port
  ([RFC 6265, section 8.5](https://www.rfc-editor.org/rfc/rfc6265#section-8.5)), so another service on `127.0.0.1` would be sent
  this cookie. The port in the name keeps runs apart, not services.
- The page is served with a Content Security Policy that allows only inline script and style, Google Fonts and
  same-origin requests ([CSP](https://developer.mozilla.org/en-US/docs/Web/HTTP/Guides/CSP)), plus `no-referrer`, `nosniff` and `no-store`.
- Event text is data: the page inserts it with `textContent`, diagrams are rebuilt from an allow list of SVG elements
  and attributes, and links must be `https://`.
- The bridge makes no outbound request and the template loads nothing but Google Fonts.
