# GitHub and Linear profiles

Files: `adapters/github.yaml` (`mcp` first, `gh` second), `adapters/linear.yaml` (`mcp` only). Format and
guard rules: [adapter-contract.md](adapter-contract.md). Tests: `tests/test_profile_github.py`,
`tests/test_profile_linear.py` (both run the shared `test_contract.py` suite through a wire stub, and
reuse the guard tables). The stubs are hand-written from the documented tool parameters and the
installed `gh` help text, not captured from a live server: they prove the profile is consistent with
itself and with the guard, not that a real server accepts the calls.

## GitHub, `mcp` (github-mcp-server)

| Op           | Tool and fixed params                                   | Notes                                                                                                                                                                                                    |
| ------------ | ------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `list_items` | `list_issues`                                           | cursor paging (`after`, `pageInfo.endCursor`), 100 per page; no `state` param (forbidden); assumed, not verified: the server returns open and closed by default, so MCP and `gh` runs see different sets |
| `get_item`   | `issue_read` `method: get`                              | other methods (sub-issues, parent) are not ops, so the guard refuses them                                                                                                                                |
| `comment`    | `add_issue_comment`                                     |                                                                                                                                                                                                          |
| `add_label`  | `issue_write` `method: update`, `labels`                | labels replace: `read_before_write`; the change engine sends every label the read saw plus the new one (`structured: [labels]`), and refuses when the read has no label list                             |
| `edit_text`  | `issue_write` `method: update`, `title`, `body`         | both are always sent; the one not edited is the value the read saw                                                                                                                                       |
| `set_parent` | `sub_issue_write` `method: add`, `replace_parent: true` | **unverified, tool in `deny`** (below)                                                                                                                                                                   |
| `add_link`   | none                                                    | no link tool: no op; the change engine reports an `add_link` proposal `denied` (`unsupported`), a suggestion, and the human may approve a comment instead                                                |

`method: update` is a literal, so `issue_write` with `create` is denied. `forbidden_fields`: `state`,
`state_reason`, `status`, `closed`, `cancelled`, `duplicate_of`, `locked`, `lock_reason`.

### `set_parent`: unverified through MCP, enabled through `gh`

`sub_issue_write` names the child only by internal id (`sub_issue_id`) and the parent by number. The
guard binds `{item}` to that id, but the hook records a read under the issue number. So either the id
slot holds a number, which passes the guard after a read of that number and moves whichever issue owns
that id (`test_guard_cannot_tell_an_internal_id_from_a_number...` shows it), or it holds the real id,
which no read is ever recorded under, and the call is denied `read-before-write`. Fetching the id first
works in the test (`test_enabled_mcp_set_parent_fetches_the_internal_id_first`) but the guard cannot
check it. The op stays `unverified` and `sub_issue_write` stays in `deny` until the guard can bind an id
to the read issue (for example by recording the response's `id` next to the number). Until then
`set_parent` through MCP degrades to a suggestion.

`gh`: `gh issue edit {item} --repo {owner}/{repo} --parent {parent}` is in the help text of gh 2.106.1
("Set the parent issue by number or URL") and names the child by number, so the guard can bind it. The op is
enabled. It ran against a scratch repo with gh 2.106.1, and this is what was seen:

- On an item with no parent, `--parent M` sets it.
- On an item that already has a parent, `--parent M` replaces it silently: no error, no prompt.
- A same-repo issue URL is accepted as the value.
- `--remove-parent` removes the parent. Repeating it when none is set is a harmless no-op.

Version floor: the flags first ship in gh 2.94.0 (Issues 2.0 support, cli/cli#13057, released 2026-06-10), so the
profile sets `min_version: 2.94.0` on `set_parent` and `clear_parent`. `start` reads `gh --version`; below the floor,
or when the version cannot be read (`gh --version` fails, or prints a form other than `gh version X.Y.Z`, a
pre-release included), both ops are off for the run with a warning that names the version and the floor, cluster
planning proposes no move and lists the orphans to move by hand, an `edit` answer for either is refused, and a
hand-built move or clear is denied before gh runs. The run goes on with every other op. Only 2.106.1 was tested: the
flag behaviour above is what that version did, and an equal or newer version is assumed to match. The only `--parent`
value groom ever sends is a bare issue number of the item's own repo, so the cross-repo `--parent` URL form is
intentionally unused and untested: a move stays inside one tracker scope (`clusters.OTHER_SCOPE_NOTE`), and an epic in
another repo is never proposed as a parent. Groom proposes `--parent` for
an orphan (an item with no parent); an `edit` answer or a revert can also send it for an item that has one,
which replaces the parent, so such a move is shown as `REPLACES parent X` in the summary and approved per item,
never by a cluster approval (the revert that restores the old parent is one). The `{parent}` value is bound to
`item_pattern`, a bare issue number, so a URL or an `owner/repo#n` reference is refused by the guard whatever gh
would accept. This replaces the `gh api` form the spec text expected: that
path needs the child's internal id and an integer body field, and the guard refuses typed (`-F`) fields.

`clear_parent` (gh only) is `gh issue edit {item} --repo {owner}/{repo} --remove-parent`. It
is the inverse of a move that gave an orphan its first parent, made by `revert` alone, and one of the two
`--remove-*` forms the profile allows (`adapter-contract.md`). MCP has no such form: there the revert is a suggestion.

`remove_label` (gh only) is `gh issue edit {item} --repo {owner}/{repo} --remove-label {label}`. It is the
inverse of an `add_label`, made by `revert` alone and confined as `clear_parent` is (no cluster, no `edit`
answer, the guard denies it on the agent's own call). It removes only a label the run's local log shows groom
added, only while the item still carries it, only when the item's event history (`label_events`, below) shows
groom's add as the last change to the label, only if the label is a plain name, and only with a per-item approval;
the engine checks the log again at apply (not the history: a change between the plan and the approval is not seen). It was not run against a live repo: the fake `gh` of the
tests accepts it. MCP has no such form (and Linear and Kaneo none): there the revert is a suggestion.

## GitHub, `gh`

Every form carries `--repo {owner}/{repo}` and none carries `--state`. `list` returns open issues only
(gh's default; `--state all` is a forbidden field), newest first, paged by growing `--limit`.
`--add-label` only adds. `--remove-label` is allowed only in the revert-only `remove_label` form (above). Not allowed:
every other `--remove-*` (assignee, milestone, project, reviewer), `issue close`, `delete`, `transfer`, `lock`, `pin`, `reopen`, `pr merge`, `pr close`, and every `gh api` call but the one read below. The
`deny` list repeats the destructive forms for the permission deny rules.

`label_events` (gh only) is `gh api -X GET repos/{owner}/{repo}/issues/{item}/events --paginate`, the one `gh api` form
in the profile. It is a read of the item's event history, used by `revert` before it removes a label: the label is
removed only when the last event for it is a `labeled` one inside the run's apply window (`revert.LABEL_WINDOW_TOLERANCE`,
120 seconds each side). GitHub's events carry no way to tell groom from a person (both use the same login), so the test
is time, not actor. It was not run against a live repo: the fake `gh` of the tests prints events in the documented shape
(`event`, `created_at`, `label.name`), one JSON array per page as `--paginate` does. MCP has no such read: a revert
through MCP is a suggestion anyway.

## Linear, `mcp`

| Op           | Tool               | Params (assumed unless noted)                                                                  |
| ------------ | ------------------ | ---------------------------------------------------------------------------------------------- |
| `list_items` | `ListIssues`       | `limit`, `skip`; 50 per page, no total, so the last page is the short one (named in the brief) |
| `get_item`   | `RetrieveEntities` | `entityType: Issue`, `id`                                                                      |
| `set_parent` | `UpdateIssue`      | `id`, `parent` (`structured`: an id, or null to clear) (`parent` named in the brief)           |
| `comment`    | `PostComment`      | `issueId`, `body`                                                                              |
| `add_label`  | `UpdateIssue`      | `id`, `addLabels` (a delta, `structured`)                                                      |
| `add_link`   | `UpdateIssue`      | `id`, `addLinks` (`structured`)                                                                |
| `edit_text`  | `UpdateIssue`      | `id`, `title`, `description` (replace, so `read_before_write`)                                 |

`project` and `milestone` moves are not abstract ops and are not in the profile. `forbidden_fields`:
`state`, `stateId`, `status`, `statusId`, `completedAt`, `canceledAt`, `archivedAt`, `closed`,
`cancelled`, `canceled`, `trashed`.

## Tool lists assumed

No live list was captured for either server. The tests classify these, written from the brief, the hosted
connector's instructions and memory of the GitHub server's documented tools.

- GitHub MCP: allowed `list_issues`, `issue_read`, `add_issue_comment`, `issue_write`. In `deny`:
  `sub_issue_write` and the other known tools that write, delete or merge (`delete_file`,
  `merge_pull_request`, `update_pull_request`, `create_or_update_file`, `push_files`, `label_write`,
  `projects_write`, `actions_run_trigger` and the rest of the list in the profile). Read-only tools of the
  other toolsets are not classified: start the server with `--tools` limited to the four allowed tools,
  or `self_check` fails naming them.
- Linear: allowed `ListIssues`, `RetrieveEntities`, `UpdateIssue`, `PostComment`. In `deny`: ten
  `Delete*` tools (`DeleteIssue`, `DeleteComment`, `DeleteProject`, `DeleteProjectMilestone`,
  `DeleteInitiative`, `DeleteIssueLabel`, `DeleteDocument`, `DeleteCycle`, `DeleteAttachment`,
  `DeleteIssueRelation`), `BulkUpdateIssue` (it sets state), `CreateIssue`, and the read and guide tools
  `SearchEntities`, `DescribeEntityTypes`, `ReadSkillGuide`, `GetCodeWidgetGuide`. The server has no
  per-tool allow-list, so any tool it has that is not named here fails `self_check`: the real list is
  longer than this one. The profile format has no wildcard, so `Delete*` is spelled out.

## Open items

- Closed: one write call doing the work of several ops (one `issue_write` with `labels: []` plus
  `title`, one `UpdateIssue` mixing a move, labels and text) is denied `multi-op-call`, and every op of
  a shared tool gets the scalar-type check. The guard still cannot check that a replace-style label set
  contains the old one; the change engine builds it from the read (`changes.write_values`).
- Comment size: neither profile sets `max_comment_chars`, so the engine's default 60000 applies.
  UNVERIFIED: the real limits were not read from either tracker.
- Running the Linear profile against the real server fails closed: `self_check` names every tool the
  profile does not classify at run start, until a live list is captured and classified.
- Linear: unknown whether `UpdateIssue` takes the identifier or only the UUID. If only the UUID, the
  read recorded under the identifier never unlocks a write (fail closed, every write disabled).

- Linear: re-verify tool names and every parameter name against the target server's live tool list
  (decision-log open item). A snake_case server fails `self_check` with every allowed tool missing.
- GitHub MCP: capture the live tool list, the `issue_read` method names, the `issue_write` label
  semantics (replace is assumed), and whether `get` returns the parent and comment bodies (assumed).
  If `get` carries no comments, every write refuses `no-comments` (the change record marker cannot be
  checked, so idempotency and revert from the comment would degrade to the local log only) until the
  profile gains a comments read (`issue_read` `get_comments` has no op slot yet).
- Comment author ids: revert from the comments alone trusts only blocks whose comment author is the
  id the caller passes as `groom_author`; the session reads it from `author.login`, `author.name`,
  `user.login` or `user.name` (assumed field names, from the stubs).
- Closed: `gh` `--parent` and `--remove-parent` ran on a scratch repo with gh 2.106.1 (above): an existing parent is
  replaced silently, so a move onto an item that has a parent is shown as `REPLACES parent X` and approved per item.
  The first gh version with the flag is 2.94.0 (the profile's `min_version`); a cross-repo URL value is never sent.
  MCP `set_parent` stays unverified.
- `gh`: `--remove-label` (`remove_label`) has not run against a live repo.
- Guard, for blocks 3 and 8: bind a child id to the issue number (above).
- Neither tracker returns a top-level `version`, so no template has `{version}`: MCP writes get no
  stale-version check from the guard (the `gh` read-age limit still applies). The change engine's
  re-read before each write carries INV-8 for both.
- Read ops of hierarchy (`get_sub_issues`, parent) have no op slot. `get_item` must return the parent
  itself; `gh issue view --json parent` does, per its help text.
- An absent optional (the first page's cursor) is dropped from the planned call: a `None` argument is
  refused by the guard unless the placeholder is `structured`.
