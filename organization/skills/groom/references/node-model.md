# Node model and snapshot

One graph model for tracker items and local docs. Code: `scripts/nodes.py` (node, validation,
`assert_editable`) and `scripts/snapshot.py` (builder, checks, writer). Schema:
`schemas/snapshot.schema.json`, id `groom-snapshot/v1`.

## Node

| Field                  | Meaning                                                                                                                                                                                                                                   |
| ---------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `id`                   | URI matching the schema pattern `^[a-z][a-z0-9+.-]*:\S+$` in full: `tracker:<scope>/<key>` or `doc:<repo>/<path>`                                                                                                                         |
| `kind`                 | `org`, `segment`, `project`, `epic`, `item`, `doc`. `project` is the tracker's grouping (a repo, a Linear project, a Kaneo project)                                                                                                       |
| `editable`             | derived, never taken from input: true only for a tracker `item` with no `mirror_of`                                                                                                                                                       |
| `parent`               | id of the single parent, or null; see the rank rule below                                                                                                                                                                                 |
| `source`               | `tracker` or `local-doc` (a `doc` node is always `local-doc`, and only a doc is)                                                                                                                                                          |
| `mirror_of`            | id of the primary item when this node is a synced copy; only an `item` carries it, it names another node in the snapshot, and a mirror is read-only (INV-4)                                                                               |
| `flags`                | list of `{name, evidence}`; evidence is required and non-empty                                                                                                                                                                            |
|                        | The snapshot adds one flag, `verdict`, to an item with a human verdict in force (evidence: what was decided and when). It is not a check result: `build_clusters` never sees it and it never places an item.                              |
| `activity`             | ISO 8601 date and time with a UTC offset (`Z` or `+HH:MM`), or null. A naive or date-only value is rejected, not guessed; the string is kept as given                                                                                     |
| `refs`                 | `{verified: [...], unverified: [...]}`, sorted                                                                                                                                                                                            |
| `title`, `description` | optional text; scanned for secrets like every other string                                                                                                                                                                                |
| `closed`               | optional boolean, written only when true: the tracker says the item is closed (`session.analyze` sets it). Kept in the snapshot, never checked or proposed; editability is unchanged. The atlas adapter maps it to the attribute `closed` |

The snapshot holds the current state only. History lives in tracker comments and the run log.

## Edges

One relation, `serves`, from a `doc` node to an `epic` or an `item`. Input form: the doc record
carries `serves: [<node id>, ...]`, a list of strings. Only a doc record may carry `serves`; on any
other record it is an error, not silently dropped. Atlas has no `serves` relation; block 10 projects it to
`governs`.

## Builder

`build_snapshot(items, docs=(), *, budget=None)` takes plain dicts: org, segment, project, epic and
item records in `items`, doc records in `docs`. It fails, naming the node, on:

- node count above `budget` (the count is in the message; nothing is written)
- a secret-shaped key or value anywhere in a record (every field, `id`, `parent`, `mirror_of` and
  `serves` included), checked before anything else by `scripts/secretscan.py`, the detector the
  manifest loader shares: token prefixes in any case (`ghp_`, `gho_`, `ghu_`, `ghs_`, `ghr_`,
  `github_pat_`, `sk-`, `xox*-`, `lin_api_`, `AKIA`, `ASIA`), bearer tokens, JWTs, private key headers,
  any URL userinfo, a value assigned to a credential word (`token=...`; a quoted value
  runs to its closing quote, and an escaped quote such as `secret=\"...\"` counts), hex runs of 48 or more without
  a digest word before them, and opaque runs of 32 or more that mix upper, lower and digits with high
  entropy. Paths, URLs, 40-character git SHAs, `sha256:`/`sha512-` digests (docker, nix SRI), checksums
  and camel or kebab case words pass. The error names the node id and the field path, with a
  secret-shaped key shown as `<redacted key>`, never the value (INV-9)
- more than one parent, a parent not in the snapshot, a duplicate id, a parent cycle (all ids in the
  cycle are named; the check is linear in the node count)
- a rank violation: with rank org 0, segment 1, project 2, epic 3, item 4, a child's rank is at least its
  parent's, so sub-items under items and nested epics are allowed but an epic under an item is not
- a doc as anyone's parent, or a doc whose own parent is not null or a structure node (org, segment,
  project, epic)
- a `mirror_of` on a non-item, naming the node itself, or naming a node that is not in the snapshot
- an unknown field, a flag without evidence, an `editable` claim that disagrees with the derived value,
  an `activity` without a time and offset, a `closed` that is not a boolean
- a `serves` target that is not a string, is missing, or is not an epic or item

Errors never quote a `parent`, `mirror_of` or `serves` value, and a node id is quoted only after the
record has passed the secret scan.

Output is deterministic: nodes sorted by id, edges by (from, to), keys sorted, same bytes on rebuild.
`write_snapshot(snap, out_dir)` writes `snapshot.json` atomically (temp file, fsync, rename). CLI:
`snapshot.py --input in.json --out-dir DIR [--budget N]` with `in.json` as `{"items": [], "docs": []}`.

## Write guard hook

`assert_editable(node)` raises `NodeError` for any node that is not an editable tracker item (docs,
mirrors, structure nodes, or a forged `editable: true`). It fails closed: a mapping missing any of
`editable`, `kind`, `source` or `mirror_of` is rejected. `Node(...)` validates its fields on
construction too, so a node built directly cannot pair a `doc:` id with kind `item`. The change engine calls it on every proposal
target before the profile guard (D10).
