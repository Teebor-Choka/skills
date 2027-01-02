# Migration to organization 8.13.0: groom finds its connector

groom loads the tracker connector of a run from the first match of: the `GROOM_CONNECTORS` environment variable (`os.pathsep` list of absolute roots, each holding `<name>/connector.py`), the manifest's new optional `tracker.connector` (a directory, relative to the manifest), the plugin `connectors/` directory of the groom skill, then the built-in Kaneo connector. `<name>` is `tracker.profile`, which must be a plain lowercase name. A connector directory holds `connector.py` (`API = "groom-connector/v1"` and `create(profile)`) and `profile.yaml`, named for the tracker; that `profile.yaml` is the run's guard profile, so an env or plugin connector decides what the guard allows. A manifest path must resolve, symlinks followed, strictly inside an env root or the plugin directory, else the run is refused. A manifest whose `tracker.transports` lists `gh` never loads an external connector. `start` prints the connector line before the first tracker read (name, api, source, path, sha256 of both files) and saves it; `step` and every later command refuse with "the connector changed since `start`" when the file, path or source differs, and a changed `connector.py` is refused before its code runs. With none of the new settings, nothing changes: the built-in connector and `adapters/kaneo.yaml` load as before. A run an older version saved keeps working on the built-in connector; with an env or plugin connector in place it is refused, so `finish` it.

Changed frozen files: `scripts/core_version.py`, `plugin.json`, `marketplace.json`.

# Migration to organization 8.12.0: groom reads a Kaneo task's activity from its comments

A Kaneo task has no update time, so its `activity` was `createdAt` inside the stale window and unknown past it. Now the newest comment time is the activity, even when it is older than the stale window, so the stale check reports such a task as stale instead of "cannot be verified". groom's own comments and change blocks do not count (`session.own_activity`). A task with no comment time keeps the old rule, and a comment older than an in-window `createdAt` never lowers it. Upgrade note: a dismissed proposal on a Kaneo task recorded `activity: None` (or its creation time), so the first 8.12.0 run lifts the verdict of every such task that has a newer comment time; those proposals come back once. A comment time ending in a lowercase `z` is read as `Z`. No new call: the comments were already read. The task activity feed (`list_task_activity`) is not read yet; its reply shape is unverified.

Changed frozen files: `scripts/core_version.py`, `plugin.json`, `marketplace.json`.

# Migration to organization 8.11.0: groom lowers the Kaneo page size by itself

An oversize list reply (the hook's `refused` reply: the host spilled it to a file, or it passed the byte cap) no longer ends a groom MCP run. The Kaneo connector restarts the scope's list at half the page size (50, 25, 12, 6; the run ends with a reason when half the size would drop below 5) and says so in a warning. Page numbers only line up under one limit, so the replies read at the larger limit are not reused, and a different limit is a different call for the hook. `groom.py step` no longer refuses such a reply (`session.unusable_replies`). The profile's `page_size` stays the first try. A spill the host flags as an error (`isError`) is read as oversize too. Each halving also halves how many tasks `max_pages` covers. No change to the protocol, the guard rules or the run files.

Changed frozen files: `scripts/core_version.py`, `plugin.json`, `marketplace.json`.

# Migration to organization 8.10.5: groom reads Kaneo ticket keys, and a top-level epic is no orphan

Two fixes from pilot 3b (#273). A Kaneo item now carries `key`, the project slug and task number as the tracker shows them (`COM-18`), and `issue_refs.cited(..., keys=)` reads `SLUG-N` in a description as a reference to the item with that key in the same project (case-insensitive, not inside code). Orphans that cite an epic by key are grouped under it as `#N` does on gh. A GitHub or Linear profile has no `key`, so nothing changes there. The `no-parent` check skips an item whose kind is `epic`: a top-level epic has no epic above it, so it no longer appears in the `orphans` cluster. An epic that lacks an owner and has no parent now goes to the queue (an owner is a human decision) instead of sitting read-only in `orphans`. A key that two open items share, or a project slug that is not 1 to 16 letters and digits (with a warning), cites nothing.

Changed frozen files: `scripts/core_version.py`, `plugin.json`, `marketplace.json`.

# Migration to organization 8.10.4: one rate-limit reply no longer ends a groom MCP run

Kaneo answered `RATE_LIMITED` after about 12 calls in one burst, and the step protocol ended the run on any error reply (#272). Now a batch holds at most 10 calls (`KaneoConnector` capability `burst`), the hook classes an error reply whose text says rate limit (reason `rate limited: the tracker asked to slow down`; it still stores none of the tracker's text), and the connector plans such a call again once, in a batch half as long. A second rate limit on the same call, and any other error reply, still end the run. The core passes each reply's `attempts` (records stored for that call) to the connector. A retry is a new batch entry, so the hook's replay rule (one run of an entry per batch) is unchanged. A large board takes more `step` rounds (batches are shorter).

Changed frozen files: `scripts/core_version.py`, `plugin.json`, `marketplace.json`.

# Migration to organization 8.10.3: groom reads trackers through a connector interface

The Kaneo MCP read planner now sits behind `groom-connector/v1` (`scripts/connector.py`: `Call`, `Reply`, `Ctx`, `Needs`, `Done`, `Capabilities`, `Connector`). `session.step_collect` keeps its signature and result: it looks up the connector for the run's profile in `session.CONNECTORS`, cuts a batch at the connector's `burst` and the guard's maximum, refuses a planned call the guard denies, and applies `Done` (run steps, warnings, state). `KaneoConnector` is a pure function of a `Ctx` and the stored replies; the core resolves `now`. No behaviour change: same calls, same items, same warnings, same refusals. The one new path, the core refusing a planned call the guard denies (`SessionError`), cannot fire for Kaneo: the hook would deny the same call. `STEP_PROFILES` is now derived from `CONNECTORS`. Design: `skill-groom-impls/docs/connector-interface.md`.

Changed frozen files: `scripts/core_version.py`, `plugin.json`, `marketplace.json`.

# Migration to organization 8.10.2: clearer groom step refusals

Two refusals in the MCP step flow now say more. `step` with planned calls that have no stored reply reprints each call with its arguments, so a lost or cut first print no longer forces `finish` and a new `start` (#271). A reply that is the host's notice that it saved an oversize result to a file is stored as `refused` with the reason "too large, lower the page size of the profile's list op", not as `malformed` (#270). No change to the protocol, the guard rules or the run files.

Changed frozen files: `scripts/core_version.py`, `plugin.json`, `marketplace.json`.

# Migration to organization 8.10.1: groom lists Kaneo tasks 50 per page

The Kaneo profile asked for 100 tasks per `list_tasks` page. A page of 100 tasks came back as about 100 KB live, over the host's reply cap: Claude Code saved it to a file and handed the agent a notice instead of the JSON, so the hook stored a reply `step` refused as unparseable and the run ended. `page_size` is now 50, the live server default (its maximum is 100), which gives about twice the headroom on a board with short descriptions. A task with a very long description can still fill a page; the limit is recorded in `adapter-kaneo.md`. No change to the protocol, the guard or the run files.

Changed frozen files: `scripts/core_version.py`, `plugin.json`, `marketplace.json`.

# Migration to organization 8.10.0: groom reads Kaneo over MCP

`groom` runs read-only against an MCP tracker (Kaneo first) through a step protocol: `start` saves the run and prints a batch of planned read calls, the agent runs each with its own MCP tool, the hook stores each raw reply in the guard state directory, and the new `step` command reads them and prints the next batch (list pages, related pages, one `get_task_relations` and `list_task_comments` per open task) or finishes the reads, after which the run is the same as on gh. The hook binds each call to one planned entry by exact tool and arguments, denies any other call on the tracker server while a batch is open, and stores nothing it did not plan; each record is bound to its batch entry, a secret-shaped string is withheld (its task is left out by name), and the hook denies the known routes to the store (the PreToolUse matcher gains `Read|Grep|Glob`; Bash, file tools and code-running MCP tools are matched on strings, which is not a sandbox). The step run has a default budget, a 2 hour lifetime, and `guard.start_run` now defaults to `read-only`. A read-only MCP run now has a guard run (`mode: read-only`, absent in older run files and then read as write) that denies every write. A profile transport may list `reads` (read tools that serve no op), a `sequence` step may declare `scoped_delete` (the Kaneo move's `delete_task_relation`, allowed only for a relation id this run's `get_task_relations` read named as the child's own `subtask` relation; it takes effect only if the human leaves `mcp__kaneo__delete_task_relation` out of the installed permission deny rules), and `paging` gains `style: page`. `kaneo.yaml` now uses the live parameter names (`content`, `id`, `relatedPage`). Write mode, `apply` and `revert` over MCP are refused, not built. `session.json` gains an optional `mcp` key while the reads run.

Changed frozen files: `scripts/core_version.py`, `plugin.json`, `marketplace.json`.

# Migration to organization 8.9.2: groom revert label check and gh version floor

`groom` closes two edges. A revert removes a label only when the item's own event history (`label_events`, a new gh-only read op, one paged `gh api` GET of the issue events) shows groom's add as the last change to it, inside the run's apply window plus or minus 120 seconds (`revert.LABEL_WINDOW_TOLERANCE`): a label a person took off and put back is listed for a manual look, as is any label whose history cannot be read. The change engine now stamps each log line as it is written (the record keeps the batch stamp), so a long batch keeps its window. `set_parent` and `clear_parent` declare `min_version: 2.94.0` (the first gh with issue parents; only 2.106.1 was tested); `start` reads `gh --version` and turns both off for the run below the floor or when the version cannot be read, with a warning, no proposed moves, and a denial before any gh call. `session.json` gains an optional `run.unsupported_ops`; a file without it still loads, and its first `apply` or `revert` runs the version check. Cross-repo parents are never proposed, so the cross-repo `--parent` URL form is intentionally unused. A profile op may set `min_version` (gh ops only), and a gh `api` form may set `paginate`.

Changed frozen files: `scripts/core_version.py`, `plugin.json`, `marketplace.json`.

# Migration to organization 8.9.1: D2 visual verification and label mask preservation

`atlas` and `visualize` require rasterizing rendered D2 diagrams to PNG and inspecting them visually before delivery, and `atlas/scripts/render_view.py` preserves D2 SVG label masks in offline HTML views. No workflow execution core behavior changes.

Changed frozen files: `scripts/core_version.py`, `plugin.json`, `marketplace.json`.

# Migration to organization 8.9.0: groom open items

`groom` fixes the open items of 8.8.0. A verdict has one status (active, lifted, expired or absent), and only an active one is counted, noted in the snapshot or applied; `verdicts` shows the status. A `needs-epic` group suggests its epic from the repo holding most of the group. `session.json` from 8.7.0 is read by every command (tests pin it). Quality checks build their reference index once, so analyze on 2,000 items drops from about 10 s to about 4 s. A revert can now undo a label groom added, through the new gh-only, revert-only op `remove_label` (`--remove-label`, per-item approval, only from the run's local log, only while the item carries the label). A run on a scratch repo showed that `gh issue edit --parent` replaces an existing parent silently, so a move onto an item that has a parent shows as `REPLACES parent X` and needs a per-item approval, never a cluster one. The docs now say what ran on gh 2.106.1 and what did not (a cross-repo URL, the first gh version with the flag); MCP `set_parent` stays unverified.

Changed frozen files: `scripts/core_version.py`, `plugin.json`, `marketplace.json`.

# Migration to organization 8.8.0: groom verdict memory and orphan epics

`groom` gains `decide N dismiss [--item ID ...]` and `verdicts` (local, append-only verdict memory in the workspace; nothing is written to the tracker), which stops a dismissed proposal coming back and restarts the stale clock for an item a human calls still active. Orphans are grouped by the issue references in their descriptions into moves under an epic, `needs-epic` groups and `needs-epic-single` entries. The `gh` profile enables `gh issue edit --parent` (confirmed from the CLI help only) and adds the gh-only revert op `clear_parent` (`--remove-parent`). The `url-userinfo` secret scan no longer exempts a short key-shaped login.

Changed frozen files: `scripts/core_version.py`, `plugin.json`, `marketplace.json`.

# Migration to organization 8.7.0: groom skill

Adds the `groom` skill: a human-led, agent-assisted clean-up of an organization's backlog through the tracker's MCP server (GitHub through the allow-listed `gh` CLI when no MCP server is available). It never deletes, closes or merges, and it renders its graph snapshot as the `backlog` lens of the atlas view in the status site. No existing skill changes behaviour.

Changed frozen files: `scripts/core_version.py`, `plugin.json`, `marketplace.json`.

# Migration to organization 8.6.2: synthetic workflow test fixtures

Replaces real domain workflow fixtures and private workflow or owner names in tests with compact synthetic samples (`sample-flow.yaml`, `delivery-flow.json`, `rollout-flow`, `audit-scan`, `example-owner`), and expands `test_public_export_purity` to enforce fixture size limits and zero pack-specific or personal handle leaks.

Changed frozen files: `scripts/core_version.py`, `plugin.json`, `marketplace.json`.

# Migration to organization 8.6.1: public-export cleanup

Scrubs pre-8.0.0 workflow-pack history from `MIGRATION.md`, generalizes `workflow` docs and craft vendoring (`--skills`, keeping `--swe` as an alias), removes internal infrastructure names from `atlas` and `status` examples and tests, and adds `test_public_export_purity` to enforce zero private URLs or pack-specific paths in the execution core.

Changed frozen files: `scripts/core_version.py`, `scripts/crafts.py`, `scripts/vendor-crafts.py`, `SKILL.md`, `plugin.json`, `marketplace.json`.

# Migration to organization 8.0.0-rc.1: core version contract and pack schemas

Begins the `8.0.0` decoupling series separating the domain-neutral execution core (`org-core` and `mkOrgRoot`) from external workflow packs. Adds `scripts/core_version.py` (`CORE_VERSION`, `CORE_API = 1`, `CORE_BINS = ("org-memory",)`, shebang-normalized `engine_digest()`, stdlib SemVer 2.0.0 prerelease range matcher, and schema validators) plus Draft 2020-12 JSON Schemas under `schemas/org-core/` (`pack.schema.json`, `org-config.schema.json`, `org-lock.schema.json`).

## Signing a new snapshot

`skills/workflow/scripts/` and the other core paths are frozen outside the org root (`DEFAULT_FROZEN_OUTSIDE` in `org_runtime.py`). When running `org.py serve` in signed mode, upgrading the core requires the owner to sign a new snapshot against the target org root (`ROOT`), state directory (`STATE`), repository (`REPO`), owner SSH private key (`OWNER_KEY`), and plugin directory (`PLUGIN`):

```sh
python3 - "$ROOT" "$STATE" "$REPO" "$OWNER_KEY" "$PLUGIN" <<'EOF'
import hashlib, os, subprocess, sys
root, state, repo, key, plugin = sys.argv[1:6]
sys.path.insert(0, os.path.join(plugin, "skills", "workflow", "scripts"))
import org, org_runtime as ort
ring = org._load_ring(state, ort.SshKeygenVerifier())
store = ort.SnapshotStore(os.path.join(state, "snapshots"))
files = ort.build_file_map(root)
outside = ort.FrozenOutside(repo, ort.DEFAULT_FROZEN_OUTSIDE).map()
root_id = hashlib.sha256(os.path.realpath(root).encode()).hexdigest()[:32]
event = store.next_event(files, outside, root_id, ring)
sig = subprocess.run(["ssh-keygen", "-Y", "sign", "-q", "-f", key, "-n", "org-snapshot"],
                     input=ort.event_payload(event), capture_output=True, check=True).stdout.decode()
store.add(event, sig, files, outside)
print(f"signed snapshot {event['data']['seq']} of {root} ({len(files)} root files, {len(outside)} outside)")
EOF
```
