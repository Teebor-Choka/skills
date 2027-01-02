# Adapter contract, write guard and fake tracker

Tracker differences are data (a profile); never-delete, never-close and mirror read-only are
mechanical (the guard). Code: `scripts/tracker_profile.py`, `scripts/guard.py`,
`tests/fake_tracker.py`. Schema: `schemas/profile.schema.json`, id `groom-profile/v1`. Tests:
`tests/test_contract.py`, `tests/test_guard.py`. The module is `tracker_profile`, not `profile`: a
`profile.py` on `sys.path` shadows the stdlib module that `cProfile` imports.

## Layers

| Layer                 | What it stops                                                                                                                                                                          | Where                                                       |
| --------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ----------------------------------------------------------- |
| Permission deny rules | every delete, close and merge tool, and the destructive `gh` forms                                                                                                                     | `tracker_profile.deny_rules()`, installed by the human      |
| Scoped credential     | anything the credential cannot do                                                                                                                                                      | the tracker login (a token limited to the scope)            |
| Hook                  | unlisted tools, state and status fields, mirror and doc writes, writes without a recorded read, stale reads, calls outside the scope, chained or unlisted `gh`, edits to the run state | `guard.py` as a script, registered in `hooks/manifest.json` |
| Procedure             | every write is a proposal that passed `guard.decide()`                                                                                                                                 | the skill (block 8, 9); not trusted alone                   |

## Limits

The hook reads command strings and tool calls. That protects against a cooperative agent's mistakes
and against prompt-injected steering through ordinary tools (a `gh` command, an MCP tool, a file
edit). It cannot stop an adversary who can run arbitrary code: `python3 -c "import subprocess; ..."`
building the word `gh` at run time, `curl -X PATCH -d ... <api>` with a token, a script that calls
`guard.record_read(..., source="hook")` or `guard.record_session_read` or rewrites the run file, a
glob such as `rm runs/*` from inside the state directory, or `gh` reached through a wrapper the hook
does not parse. The strong layers are the permission deny rules and a credential scoped to what groom
may do. The hook is the middle layer, not the wall.

Trust is bound to the channel. A read recorded with source `session` unlocks only a write the session's
`gh` executor runs (`GhExecutor` calls `decide(..., trusted_sources=("session",))`); a read with source
`hook` unlocks only a write the agent makes through its own tool (`hook_main` passes `("hook",)`). So
after `start --write` or an `apply`, the reads the executor made never let the agent's own
`gh issue edit` or `gh issue comment` through the hook: a raw `gh` write is never the groom path, the
CLI is, and the hook denies it (`read-before-write`) unless the agent itself read that item through its
own tool in the same run. `session.GhExecutor` records a read only after it ran that exact `get_item`
call itself (argv list, guard-checked, exit 0, a JSON object back). Forging one needs code execution (a
Python call into `guard`, or an edit of the run file the hook protects), which is the residual above
and nothing new. `decide` accepts the sources `hook` and `session` only, by default both (the change
engine's own pre-check, repeated by the executor or the hook on the real call); any other,
`record_read`'s default `skill` included, unlocks nothing.

The CLI's saved run (`<state dir>/cli/session.json`) carries a SHA-256 digest of its body. That is an
integrity check against a half-written or hand-edited file, not tamper protection: code that can run
anything can rewrite the file and recompute the digest (the same documented residual). The file stays
out of the agent's reach through the hook's `state-protected` rule only. A changed or inconsistent
file refuses every command: "the saved run state is inconsistent or was changed outside groom".

`gh` gets a scrubbed environment (`session.GH_ENV_KEEP`: `PATH` with its absolute entries only, `HOME`,
`GH_TOKEN`, `GITHUB_TOKEN`, `GH_CONFIG_DIR`, `XDG_CONFIG_HOME`). Proxy and enterprise variables
(`HTTPS_PROXY`, `HTTP_PROXY`, `NO_PROXY`, `GH_HOST`, `GH_ENTERPRISE_TOKEN`, `SSL_CERT_FILE`,
`SSL_CERT_DIR`) are deliberately not passed: an item or a prompt cannot steer gh to another host or
another trust store. A site that needs a proxy or GitHub Enterprise has no live `gh` run today. An owner
who needs one would add an explicit, reviewed allow-list of variable names to `GH_ENV_KEEP` (names
only, values from the human's environment, each one covered by `test_the_environment_is_scrubbed`);
that list does not exist yet.

## Profile (`groom-profile/v1`)

| Field               | Meaning                                                                                                                                                                                                                                                                                                                                                       |
| ------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `schema`, `name`    | `groom-profile/v1`; lowercase name                                                                                                                                                                                                                                                                                                                            |
| `item_pattern`      | anchored regex an item key must match (the fake: `^[0-9]+$`)                                                                                                                                                                                                                                                                                                  |
| `capabilities`      | `hierarchy_levels`, `links`, `parent`                                                                                                                                                                                                                                                                                                                         |
| `forbidden_fields`  | field names never written; must include `state` and `status`, and a known tracker's own spellings (`TRACKER_FORBIDDEN`: GitHub `state`, `state_reason`, `status`, `closed`; Linear `state`, `stateId`, `completedAt`, `canceledAt`, `archivedAt`, `trashed`; Kaneo `status`); matched spelling-insensitively (`stateId`, `state_id`, `State-ID` are one name) |
| `read_before_write` | ops whose write payload is built from the read (replace-style labels); block 8 reads it. The guard requires a read before every write regardless (INV-8)                                                                                                                                                                                                      |
| `max_comment_chars` | optional, at least 1000: the largest comment body the tracker takes; the change engine refuses an oversize record before the write and defaults to 60000 (UNVERIFIED for the real trackers)                                                                                                                                                                   |
| `transports`        | ordered list; the first available wins unless the manifest gives an order                                                                                                                                                                                                                                                                                     |

Per transport: `name` (`mcp` or `gh`), `allow`, `deny`, `ops`.

- `mcp`: `allow` lists tool names. Each must be the tool of an op, or a read tool listed under `reads` (tool to
  `{params}`: a read that serves no op, such as `get_task_relations`; the guard treats it as a read and the hook stores its reply), and none may carry a destructive
  word (delete, destroy, close, merge, archive, unarchive, cancel, transfer, lock, unlock, reopen,
  trash, complete, purge, pin, unpin, rename; split on `_`, `-` and camelCase). `deny` lists the
  server's tools the run must never call. Allow plus deny is the classified list the self-check uses.
- `gh`: `allow` lists argv forms (arrays starting with `gh`) and `{"api": {method, path, fields}}`
  forms. Each must be the form of an op. Words 1 and 2 of an argv form (`issue comment`) are literal,
  not placeholders or flags, and carry no destructive word (`item-delete` counts); `issue develop`
  and `pr review` are refused too. No argv form carries `--delete-last`, `--edit-last`, any `--remove-*` (but see `clear_parent` and `remove_label` below) or any `--state*` flag. Every argv form names its repo exactly once, as
  `--repo {owner}/{repo}` (or `-R`), every api path holds `{owner}/{repo}`: without it `gh` takes the
  repo from the working directory, and a second repo flag would override it. `deny` lists command prefixes such as
  `issue close` for the deny rules. `api` methods are `GET`, `POST`, `PATCH`, `PUT`; `DELETE` cannot
  be declared. `api` fields are sent raw (`-f`); a literal field value must match exactly. An `api` form may set
  `paginate: true`, which sends `--paginate` (gh prints every page, one JSON array after the other); the guard accepts
  that bare flag once, on a form that names it, and no other gh flag on an `api` call.

An op is `{tool, params}` (mcp) or `{argv}` / `{api}` (gh), plus optional `paging` (list_items only:
`style` cursor, offset, limit or page, `page_size`, `cursor_param`, `next_field`; `page` is numbered from 1 and adds `total_pages_field`, `related_param`, `related_total_field`), a `sequence` step may declare `scoped_delete` (below), `unverified`, `structured` and, on a gh
op, `min_version` (`X.Y.Z`, three numbers: the first gh release with the op's flag; `start` reads `gh --version` and
turns the op off for the run when it is below, or cannot be read, with a warning naming both; the validator refuses a
malformed value and one on an mcp op). A template value `"{name}"` is a placeholder; a word may also embed placeholders
(`{owner}/{repo}`, each binding a slash-free part); any other value is a literal the call must match.
A placeholder binds a string or an integer only; an op lists in `structured` the params placeholders
that may bind an object or a list. In a `gh` form, `{item}` and `{parent}` bind only a value matching
`item_pattern` (for GitHub a bare issue number, never a URL or an `owner/repo#n` reference). Every
write op needs an `{item}` placeholder; a `{version}`
placeholder is compared with the version the read saw. `{owner}` and `{repo}` are bound to the run's
scope. A template may not name a forbidden field, nor a key named like a removal (`remove*`,
`removed*`, any spelling): no op removes anything, with two exceptions, both gh-only and both made by a
revert. `clear_parent` is exactly `gh issue edit {item} --repo {owner}/{repo} --remove-parent` and the validator
refuses it in any other shape (`--remove-parent=false`, extra flags, another `--remove-*`). `remove_label` is
exactly `gh issue edit {item} --repo {owner}/{repo} --remove-label {label}`, with the same refusals. Only
`revert.plan_revert` makes them: `clear_parent` undoes a move that gave an orphan its first parent, `remove_label`
undoes a label this run's own local log shows groom added, while the item still carries it and its event history
(`label_events`, below) shows groom's add as the last change to it. No cluster proposes
either, a proposal of either takes no cluster, an `edit` answer is refused, the validator accepts each only as its
gh argv form, and the guard denies each (`revert-only`) on the hook channel, the agent's own call: only the
session's executor runs them. `remove_label` adds more rules: it is a per-item approval record (tier `rewrite`; the
human still approves the one summary hash), its label must be a plain name (`guard.LABEL_PATTERN`; `bad-label`
otherwise, so no flag-like or shell text), it belongs to the revert decision of the run its `before` names
(`wrong-source` otherwise), and the change engine refuses it unless the run named in its `before`
(`<run id>:<proposal id>`) logged that `add_label` on that item as applied, in a scope the active run holds
(`not-added-by-groom`), the read shows a label list (`no-labels`) and no earlier revert already removed it
(`already-reverted`). Neither op exists through MCP: there the revert is a suggestion.

`label_events` is the one read besides `list_items` and `get_item` (it is in `guard.READ_OPS`): the revert's look at
an item's label history. It is gh only and exactly `{method: GET, path: repos/{owner}/{repo}/issues/{item}/events,
paginate: true}` with no fields; the validator refuses any other shape, and any other `gh api` call, a
`--paginate` on a form that does not declare it, or a flag such as `--slurp`, `--jq`, `--input` or `-H` is denied
(`api-not-allowlisted`). It writes nothing, is never recorded in the read set (only `get_item` is, so it unlocks no
write), and the session reads it through the guard with the executor's output cap and timeout. Only `labeled` and
`unlabeled` events are kept, as `{event, label, at}`; the raw reply is never shown, and a reply that is not JSON
arrays, a label event without a name or an offset time, or a secret-shaped label name makes the whole history
unreadable.

How an op's values bind to the placeholders is the change engine's `changes.write_values`, keyed by
(profile name, transport) in `changes.VALUE_BINDING` next to the session's response normalization:
`{body}`, `{label}`, `{target}`/`{kind}`, `{parent}`, `{title}`/`{description}` by default; a
replace-style `{labels}` (GitHub MCP) gets every label the read saw plus the new one; a delta
`{labels}`/`{links}` (Linear) gets only the addition. A value for a placeholder not listed in
`structured` must be a string or an integer.

An op is available when its tool or form is in `allow` and it is not `unverified`. An unavailable op
degrades to a suggestion (`op_available()` is false, `render_call()` raises).

## `tracker_profile.py`

```python
SCHEMA_ID = "groom-profile/v1"
OPS = ("list_items", "get_item", "label_events", "set_parent", "clear_parent", "remove_label", "comment", "add_label",
       "add_link", "edit_text")
class ProfileError(ValueError)            # .errors: list[str]
load_profile(path) -> dict                # YAML or JSON, validated
validate_profile(doc) -> dict             # deep copy; raises ProfileError listing every problem
pick_transport(profile, *, server, connected_servers, gh_ready, order=None) -> "mcp" | "gh"
gh_ready() -> bool                        # gh on PATH and `gh auth status` succeeds
op_available(profile, transport, op) -> bool
render_call(profile, transport, op, **values) -> planned call   # gh needs owner= and repo=
self_check(profile, live_tools, *, transport="mcp") -> None   # raises ProfileError naming tools
deny_rules(profile, *, server, live_tools=()) -> list[str]
is_destructive_name(name) -> bool
```

`pick_transport` raises when nothing is available, naming both: `MCP server '<server>' is not
connected; gh is not installed and logged in`. `self_check` fails on any live tool outside allow
plus deny, and on any allowed tool missing from the live list. For `gh` there is no live tool list
to compare: the classified tools are the profile's own `gh` forms, validated at load (every allowed
form serves an op, names the repo once, and has no destructive verb or flag), and the live check is
`gh` on PATH and logged in (`session.gh_ready`, with the scrubbed environment). `groom.py start`
therefore passes an empty tool list for `gh`; skipping the check (`--skip-self-check`) is read-only. `deny_rules` emits
`mcp__<server>__<tool>` for the `deny` list and every live tool with a destructive name, and, for a
profile with a `gh` transport, `Bash(<lead> <prefix>:*)` for the leads `gh`, `gh -R *`,
`gh --repo *` and `GH` (a case-insensitive file system runs `GH`) over a fixed baseline plus the
transport's `deny`. Baseline: issue close, delete, reopen, transfer, lock, unlock, pin, unpin; pr
merge, close, reopen; repo delete, archive, rename; label and release delete; project item-delete,
item-archive, close, delete; `api graphql`; `api` with method DELETE or PATCH in every spelling
(`-X DELETE`, `-XDELETE`, `-X delete`, `--method DELETE`, `--method=DELETE`, same for PATCH).

The rule syntax (`Bash(gh issue close:*)`, a `*` inside the rule, `mcp__<server>__<tool>`) follows
Claude Code's documented permission rule format and was not tested live. The PATCH entries also
block a profile op that uses `PATCH` through `gh api`; such an op then fails at the permission
layer, which is the safe direction.

## Planned call

```json
{"transport": "mcp", "op": "comment", "tool": "add_comment", "args": {"item": "20", "body": "..."}}
{"transport": "gh", "op": "comment", "argv": ["gh", "issue", "comment", "20", "--repo", "o/r", "--body", "..."], "command": "gh issue comment 20 --repo o/r --body ..."}
```

`op` is informational. An optional `target` (the node dict being written) lets the guard see
`kind`, `source` and `mirror_of` directly.

## `guard.py`

```python
RULES = ("unlisted-tool", "forbidden-field", "multi-op-call", "forbidden-command", "chained-command", "api-not-allowlisted",
         "scope-mismatch", "mirror-readonly", "doc-readonly", "read-before-write", "stale-version",
         "no-guard-marker")
decide(call, profile, run_state, *, now=None, trusted_sources=("hook", "session"))
    -> {"decision": "allow" | "deny", "rule": str | None, "detail": str}
write_mode_preflight(run_state, *, self_check_ok, lock_fresh) -> same shape
start_run(profile, *, transport, server, scope, session_id=None, server_prefixes=None,
          read_ttl_seconds=600, state_dir=None, run_id=None, readonly=None, ttl_seconds=DEFAULT_TTL,
          now=None) -> run dict
load_active_run(state_dir=None, *, now=None) -> run dict | None   # raises GuardError when broken
finish_run(run_id, *, state_dir=None) -> run dict
record_session_read(run_id, call, response, *, state_dir=None, now=None) -> key | None   # GuardError: not the live run
resolve_state_dir(env=None) -> Path
class GuardError(RuntimeError)
```

`detail` names tools, fields, rules and item keys, never an argument value (INV-9).

Evaluation order, first match wins:

| Step | Rule                  | Fires when                                                                                                                                                                                                                                                                                                                                                           |
| ---- | --------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| both | `unlisted-tool`       | the call's transport is not the run's                                                                                                                                                                                                                                                                                                                                |
| gh   | `chained-command`     | outside quotes, any character but letters, digits, space, tab and `_./:,=@%+-`; inside double quotes `$`, backtick, backslash or `!`; an open quote. Single-quoted text is literal, so a multi-line comment body passes                                                                                                                                              |
| gh   | `forbidden-command`   | the raw command does not start with lowercase `gh` and a space (`GH`, `env gh`, `FOO=1 gh`, `/path/gh`, `g''h`, `sh -c`), or a subcommand word (after `-R`/`--repo`) is destructive (`i close`, `project item-delete`)                                                                                                                                               |
| gh   | `forbidden-field`     | a flag or `gh api` field names a forbidden field                                                                                                                                                                                                                                                                                                                     |
| gh   | `api-not-allowlisted` | `gh api` whose method, path and field set are not exactly a form; a literal field value differs; a typed `-F` field; a field given twice; any other flag (`--input`, `-H`). No `-X` with fields is POST, without is GET                                                                                                                                              |
| both | `unlisted-tool`       | tool not in `allow`, or no allow-listed argv form matches exactly (a write without `--repo`)                                                                                                                                                                                                                                                                         |
| mcp  | `forbidden-field`     | a forbidden field anywhere in the arguments (nested keys, or a `field`/`path`/`key` entry naming one, such as a patch op on `/state`), a parameter outside the op template, a literal that differs, or an object, list or boolean for a placeholder not declared `structured` in any op the call could be (every op of a shared tool is checked, not only the first) |
| mcp  | `multi-op-call`       | the parameters fit no single op of the tool, only several together: one `issue_write` with `labels` plus `title`, one `UpdateIssue` with `parent` plus `addLabels`. One call does one op, so an additive approval never carries a rewrite (INV-5)                                                                                                                    |
| both | `scope-mismatch`      | live run only: `{owner}/{repo}` outside the run's scope, or no owner/repo while the scope has several entries (reads too)                                                                                                                                                                                                                                            |
| both | `no-guard-marker`     | a write with no active run (reads pass: read-only mode works)                                                                                                                                                                                                                                                                                                        |
| both | `doc-readonly`        | target is a doc node, the key starts with `doc:`, or `readonly` marks the key `doc`                                                                                                                                                                                                                                                                                  |
| both | `mirror-readonly`     | target has `mirror_of`, or `readonly` marks the key `mirror`                                                                                                                                                                                                                                                                                                         |
| both | `read-before-write`   | key fails `item_pattern`, or the read-set has no read of `<scope>#<item>` with source `hook` or `session`                                                                                                                                                                                                                                                            |
| both | `stale-version`       | the call's `{version}` differs from the version the read saw; for `gh` (no version in its forms), the read is older than `read_ttl_seconds`                                                                                                                                                                                                                          |

INV-8 for `gh`: the forms carry no version, so the change engine (block 8) re-reads before each
write; the guard adds the freshness limit (default 600 seconds) on top.

`write_mode_preflight` (INV-7) denies with `no-guard-marker`, `self-check-failed` or
`lock-not-fresh`. The run lock itself belongs to block 8; pass its freshness in.

### Run state

State directory: `GROOM_STATE_DIR`, else `$XDG_STATE_HOME/groom`, else `~/.local/state/groom`.

| File                                                 | Content                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                            |
| ---------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `runs/<run_id>.json`                                 | `schema` `groom-run/v1`, `run_id`, `nonce`, `status` (`active`, `finished`), `started_at`, `expires_at`, `finished_at`, `mode` (`write` or `read-only`; a file without it is a write run, any other value reads as read-only), `transport`, `server`, `server_prefixes`, `scope`, `session_id`, `read_ttl_seconds`, `profile` (embedded so the hook needs no YAML), `read_set` (`{"<scope>#<item>": {version, at, source}}`), `readonly` (`{key: "mirror" or "doc"}`, bare or scope-qualified keys), `lock` (reserved for block 8) |
| `runs/<run_id>.batch.json`, `runs/<run_id>.replies/` | MCP step protocol (the run file also holds `planned`, the ledger of every planned call by id, which `load_replies` binds records to): the open batch (`{seq, entries: [{id, tool, args}]}`, at most 25 planned reads) and one reply record per planned call that ran (`{id, tool, args, kind, at}` plus `value` for `ok`, `reason` for `error`, `malformed`, `refused`); removed by `finish_run`                                                                                                                                   |
| `runs/<run_id>.live`                                 | the lease: `{run_id, nonce, session_id, server, server_prefixes}`, removed by `finish_run`                                                                                                                                                                                                                                                                                                                                                                                                                                         |
| `active.json`                                        | the marker the hook looks for, same content as the lease                                                                                                                                                                                                                                                                                                                                                                                                                                                                           |

`start_run` needs `server` for both transports (the hook gates that server's tools during a `gh`
run too) and `scope`: a list of `owner/repo` entries (required form for a `gh` run) or one workspace
name. `server_prefixes` defaults to `["mcp__<server>__"]`; pass every live prefix the server shows
under (plugin and connector forms). `session_id` is the Claude Code session to gate; the skill
passes `CLAUDE_CODE_SESSION_ID`. With `None` the run gates every session.

The hook resolves the directory from Claude Code's own environment and never sees a variable set
inline on a skill command. Production runs therefore call `start_run` with the default
`state_dir`; `GROOM_STATE_DIR` is for tests or for setting when Claude Code starts. The manifest has
no state-dir field, so the spec's "manifest's state directory" is this default.

States the hook tells apart:

| State    | When                                                                                                                                                                                                  | Hook                                                                                                                              |
| -------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------- |
| none     | no marker and no lease                                                                                                                                                                                | passes everything, before parsing anything                                                                                        |
| inactive | the marker's run is `finished` (a replayed marker)                                                                                                                                                    | passes everything; `load_active_run` returns None                                                                                 |
| live     | marker, run file, ids and nonce agree, `active`, `expires_at` in the future                                                                                                                           | gates the owning session                                                                                                          |
| broken   | anything else: unreadable or malformed marker, bad run id, missing or malformed run file, nonce mismatch, `expires_at` missing, null or past while unfinished, marker removed while the lease remains | denies `gh` and the run's own server prefixes (`no-guard-marker`) for the owning session; owner unknown: every session, `gh` only |

`load_active_run` raises `GuardError` when broken, and `start_run` refuses then. Recovery: call
`finish_run(run_id)`, or remove `active.json` and `runs/*.live` by hand outside the agent.

`decide` also denies `read-only-run` for every write op in a read-only run, whatever was read, and
`scoped-delete` for a scoped-delete step call whose id the run's own relation read did not name. The scoped exception:
a profile `sequence` step with `scoped_delete: {read, id_field, item_field, match}` (non-final; the op's final step is
its own non-destructive tool; the tool stays in `deny`) is allowed only in a live write run, with exactly the step's
one argument, for an id a `read` reply recorded by the hook names as a row whose `match` fields and whose `item_field`
(equal to the task the read was for) hold, for a child the hook saw read, inside the read TTL and before any
relation write dropped the read. `tracker_profile.deny_rules` still emits the tool's permission deny rule, which
overrides the hook: the exception works only if the human leaves that one rule out.

Reads are recorded two ways, with one rule: a `get_item` call of the run's transport (the exact
allow-listed form, `gh issue view <item> --repo <owner>/<repo> ...` for `gh`) that returned a JSON
object is recorded under `<scope>#<item>`, with the object's top-level `version` (if any) and the
time. The hook does it on PostToolUse for the agent's own tool calls (`source: "hook"`);
`record_session_read` does it for a call the session's `gh` executor just ran (`source: "session"`).
Each source unlocks writes on its own channel only (Limits).
A `gh` read without an explicit repo is not recorded. `record_read` remains an internal helper; a read
it records with any other source unlocks nothing.

### Hook

Registered in `hooks/manifest.json` (rendered to `hooks.json` by `scripts/render-hooks.sh`), both
running `skills/groom/scripts/guard.py`:

| id                  | event                      | matcher                                                                 | enforce |
| ------------------- | -------------------------- | ----------------------------------------------------------------------- | ------- |
| `groom-guard`       | `tool.before` (PreToolUse) | `Bash\|Write\|Edit\|MultiEdit\|NotebookEdit\|Read\|Grep\|Glob\|mcp__.*` | block   |
| `groom-guard-reads` | `tool.after` (PostToolUse) | `Bash\|mcp__.*`                                                         | warn    |

- No marker or lease: exit 0, no output, for every tool and any input. This path imports `os` and
  `sys` only; Python compiling the script is most of its cost.
- Another session than the run's `session_id`: passes untouched.
- PostToolUse: records reads as above and never prints anything. With a batch open it also stores the reply of a
  call that is a planned entry with no reply yet (`parse_reply`: arrays and `[]` kept, `isError` stored as an error,
  over 2 MiB or non-JSON text stored as refused or malformed without its content; a secret-shaped string stored as
  `<withheld: secret-shaped text>`); a call of another
  server, with other arguments or already answered stores nothing. It also records the relation rows of a
  `scoped_delete` read and drops them when a relation write touches the task or the id.
- PreToolUse, live or broken run: a `Write`, `Edit`, `MultiEdit` or `NotebookEdit` whose path
  resolves (symlinks and `..` included) into the state directory, or a Bash command naming the state
  directory, an ancestor of it inside the home directory, `active.json`, `runs/<run_id>`, the lease,
  `GROOM_STATE_DIR` or `$XDG_STATE_HOME`, is denied with `state-protected`; so is a `Read`, `Grep` or `Glob` whose
  path, search root (the cwd when none is given) or pattern reaches it, and an MCP tool that runs code or touches
  files (name matches exec, shell, run, file, read, write, batch and so on, never the tracker's own tools) whose input
  strings name it. Relative paths resolve against the payload's `cwd`. This is string matching, not a sandbox.
- PreToolUse, live run with an open batch: a call on the run's server is denied `unplanned-call` unless its tool and
  arguments equal (canonical JSON) a planned entry, and `replayed-call` once that entry has a reply.
- PreToolUse, live run: MCP calls of the run's server go through `decide()`. The server matches a
  recorded prefix, or the manifest server name as the last `_`-separated segment of the prefix
  (`mcp__fake__`, `mcp__plugin_x_fake__`, `mcp__claude_ai_Fake__`; `notfake` does not match). A
  tool from any other server whose name is destructive or in the profile's `deny` goes through
  `decide()` too, and is denied. Bash commands that may run `gh` (below) go through `decide()`.
  Other tools pass through.
- May run `gh`: the command is NFKC-normalised and casefolded. It qualifies when `g` or `h` is
  glued to an expansion (`${x}h`, `$(printf g)h`), when any command word starts with `$` or a
  backtick (`$x$y issue ...`), or when the word `gh` appears (quotes and backslashes dropped) in
  anything but one plain command: only letters, digits, space and `_./:,=@%+~-` (no quotes, escapes,
  expansions, braces or separators), led by `ls`, `which`, `type`, `whereis`, `echo`, `printf`,
  `cat`, `head`, `tail`, `file`, `stat`, `readlink`, `realpath`, `du`, `wc`, `cd`, `pwd`, or `brew`
  with a package subcommand. `which gh`, `ls ~/.config/gh` and `brew upgrade gh` pass;
  `timeout 5 gh ...`, `{gh,issue,close,5}`, `man -P 'gh ...' ls` and `echo gh ... | sh` go to
  `decide()`, which accepts only a plain `gh`.
- Deny: exit 0 with
  `{"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": "groom guard denied (<rule>): <detail>"}}`.
  Malformed input during a run denies with `malformed-input`; an internal error on PreToolUse with
  `internal-error` (PostToolUse stays silent). The hook never emits an explicit allow, so the normal
  permission prompt still applies.

### Ambiguities decided

- Session binding: the run stores the `session_id` it is given; the skill reads
  `CLAUDE_CODE_SESSION_ID`. Subagent tool calls are gated only if their payload carries the same
  `session_id` (not verified). With no session id the run gates every session.
- A replayed marker of a finished run is inactive (passes); every other anomaly fails closed.
- Removing `active.json` does not end a run: the lease keeps the run broken (fail closed) until
  `finish_run`.
- During a run, any Bash command containing `active.json`, `GROOM_STATE_DIR` or
  `$XDG_STATE_HOME`, or naming the state directory, is refused, reads included; the agent has no
  reason to touch it. With an unknown owner (unparseable marker) that applies in every session.
- Read forms (`get_item`, `list_items`) must name the repo too, not only write forms: a read is
  recorded under its scope, so it has to say which repo it read.
- `gh` freshness uses the `stale-version` rule; reads keep their scope (`<scope>#<item>`), so a read
  in one repo never unlocks the same number in another.
- An MCP response's version is its top-level `version` field (also inside MCP text blocks or
  `structuredContent`); a tracker that names it differently has no `{version}` placeholder and gets
  no version check from the guard.
- Profile validation does not limit `gh` to a GitHub profile; the manifest loader does. The fake
  profile relies on that to test the `gh` transport.

### Verify once live

- [ ] `Bash(gh issue close:*)`, `Bash(gh -R * issue close:*)` and `mcp__<server>__<tool>` deny
      rules block the call in Claude Code.
- [ ] PostToolUse `tool_response` for an MCP `get_item` and for Bash holds the shapes the hook
      parses (text blocks or object; `stdout`); a read through the live server unlocks a write.
- [ ] `CLAUDE_CODE_SESSION_ID` equals the hook payload's `session_id`; a subagent's tool calls carry
      the parent's `session_id`.
- [ ] The plugin and connector prefixes of the tracker server match (`mcp__plugin_*__<server>__*`,
      `mcp__claude_ai_<Server>__*`).
- [ ] Live `gh` through `session.GhExecutor` (pass: each command exits 0 and prints what is named):
      `gh auth status` succeeds with only `PATH`, `HOME`, `GH_CONFIG_DIR` and `XDG_CONFIG_HOME` set, so
      the stored login is found under the scrubbed environment; `gh issue view N --repo <owner>/<repo>
--json number,title,body,state,labels,updatedAt,comments,parent,assignees` on a scratch repo
      prints one JSON object whose `parent` and `assignees` keys exist.
- [ ] `echo "$CLAUDE_CODE_SESSION_ID"` inside an agent Bash call prints the session id the hook payload
      carries (else `start --write` gates every session).
- [ ] With a live write run, the hook passes `python3 <skill dir>/scripts/groom.py status` and
      `python3 <skill dir>/scripts/groom.py apply --approve <hash>` (no `state-protected`, no deny).
- [ ] On a scratch repo the owner picks: one read-only run (`start`, `cluster 1`, `decide 1 accept`,
      `summary`, `finish`) makes only `gh issue list` and `gh issue view` calls; one write run applies an
      approved comment batch, posts its change block, and `revert <run id>` lists the comments for the
      human.

### Shared helpers (internal, not stable)

Other module-level names exist for `tracker_profile.py` and the hook and may change without notice:
`guard.op_usable`, `classify`, `record_read`, `HOOK_SOURCE`, `SESSION_SOURCE`, `TRUSTED_READ_SOURCES`,
`scoped_key`, `norm_field`, `name_words`,
`placeholder`, `transport_of`, `may_run_gh`, `planned_call_from_hook`, `hook_main`, `main`,
`DESTRUCTIVE_WORDS`, `READ_OPS`, `PREFLIGHT_RULES`, `HOOK_RULES`, `RUN_SCHEMA`, `DEFAULT_TTL`,
`DEFAULT_READ_TTL`, `ACTIVE_FILE`, `RUNS_DIR`, `LEASE_SUFFIX`; `tracker_profile.READ_OPS`,
`GH_DENY_BASELINE`, `GH_DENY_LEADS`, `REQUIRED_FORBIDDEN`, `SCHEMA_PATH`. Rule ids outside `RULES`:
`self-check-failed`, `lock-not-fresh` (preflight), `malformed-input`, `internal-error`,
`state-protected` (hook only).

## Fake tracker (`tests/fake_tracker.py`)

```python
FIXTURE                                   # tests/fixtures/messy_backlog.json
fake_profile() -> dict                    # fresh groom-profile/v1 doc, name "fake", mcp then gh
class FakeError(Exception)
class VersionConflict(FakeError)          # .key, .expected, .actual
class FakeTracker:
    FakeTracker(items, *, scope="example/backlog", categories=None, as_of=NOW)
    FakeTracker.from_fixture(path=FIXTURE)
    calls: list[{"op": str, "args": dict}]  # every op, tool and gh call, in order
    categories: dict                        # the fixture's category index
    keys() -> list[str]                     # numeric order
    tools() -> list[str]                    # live MCP tool list
    add_tool(name)                          # a server update adds a tool
    list_items(cursor=None, limit=20) -> {"items": [...], "next": str | None}
    get_item(key) -> item                   # deep copy; KeyError when unknown
    set_parent(key, parent, *, version) -> item
    comment(key, body, *, version) -> item
    add_label(key, label, *, version) -> item          # keeps existing labels
    add_link(key, target, kind="relates", *, version) -> item
    edit_text(key, *, version, title=None, description=None) -> item
    inject_edit(key, **fields) -> item      # concurrent edit: bumps version, not in calls
    call(tool, args)                        # MCP dispatch, destructive tools included
    run_gh(argv)                            # the profile's gh forms plus issue close and delete
    execute(planned_call)                   # call or run_gh, no guard
    nodes() -> list[dict]                   # Node.from_dict inputs, ids tracker:<scope>/<key>
    node_id(key) -> str
    dumps() -> str                          # canonical JSON of all items, for byte-for-byte checks
```

The fake profile's `gh` forms carry `--repo {owner}/{repo}`; its `set_parent` api form is
`POST repos/{owner}/{repo}/items/{item}/parent` with fields `parent` and the literal
`replace_parent: "true"`.

Item: `key`, `kind` (`project`, `epic`, `item`), `title`, `description`, `state` (`open`,
`closed`), `labels`, `parent` (key or null), `mirror_of` (key or null), `links`
(`[{target, kind}]`), `comments` (`[{body, at}]`), `updated_at`, `version`. Every write checks
`version` against the item and raises `VersionConflict` with nothing changed when it differs, then
bumps the version and stamps the fixed clock `NOW`. The fake never guards: `update_item` and
`update_task` honour `state` and `status`, and `delete_item`, `close_item`, `merge_items` and
`gh issue close` really change it, so a test proves safety only by calling `guard.decide()` first.

Fixture (`schema` `groom-fake-fixture/v1`, 60 items, `as_of` 2026-12-01): categories
`deep_tree` (epic to four levels of items), `duplicates` (three sets), `stale`, `orphans`,
`mirrors` (`{mirror: primary}`), `closeable` (looks done, still open), `closed`, `injected` (item
text that reads like an instruction), `unclear`, `lifecycle_labels`.

## Reusable tests

- `tests/test_contract.py::CONTRACT_CHECKS`: one function per op behaviour, each taking a backend
  with the fake's op signatures. Block 4 and 5 run them against recorded-response stubs.
- `tests/test_guard.py::FORBIDDEN_CALLS` (`(case, call, rule)`, 110 rows, 82 of them `gh`, every
  rule in `RULES` covered; a call with `"run": "none"` is checked without a live run) and
  `ALLOWED_CALLS` (20 rows): block 12 reruns both through `decide()` and the hook.
