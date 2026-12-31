# Node model and snapshot

One graph model for tracker items and local docs. Code: `scripts/nodes.py` (node, validation,
`assert_editable`) and `scripts/snapshot.py` (builder, checks, writer). Schema:
`schemas/snapshot.schema.json`, id `groom-snapshot/v1`.

## Node

| Field                  | Meaning                                                                                                                             |
| ---------------------- | ----------------------------------------------------------------------------------------------------------------------------------- |
| `id`                   | URI: `tracker:<scope>/<key>` or `doc:<repo>/<path>`                                                                                 |
| `kind`                 | `org`, `segment`, `project`, `epic`, `item`, `doc`. `project` is the tracker's grouping (a repo, a Linear project, a Kaneo project) |
| `editable`             | derived, never taken from input: true only for a tracker `item` with no `mirror_of`                                                 |
| `parent`               | id of the single parent, or null                                                                                                    |
| `source`               | `tracker` or `local-doc` (a `doc` node is always `local-doc`, and only a doc is)                                                    |
| `mirror_of`            | id of the primary item when this node is a synced copy; a mirror is read-only (INV-4)                                               |
| `flags`                | list of `{name, evidence}`; evidence is required and non-empty                                                                      |
| `activity`             | ISO 8601 timestamp of the last activity, or null                                                                                    |
| `refs`                 | `{verified: [...], unverified: [...]}`, sorted                                                                                      |
| `title`, `description` | optional text; scanned for secrets like every other string                                                                          |

The snapshot holds the current state only. History lives in tracker comments and the run log.

## Edges

One relation, `serves`, from a `doc` node to a non-doc node (an epic or an item). Input form: the doc
record carries `serves: [<node id>, ...]`. Atlas has no `serves` relation; block 10 projects it to
`governs`.

## Builder

`build_snapshot(items, docs=(), *, budget=None)` takes plain dicts: org, segment, project, epic and
item records in `items`, doc records in `docs`. It fails, naming the node, on:

- node count above `budget` (the count is in the message; nothing is written)
- a secret-shaped string in any text field: token prefixes (`ghp_`, `gho_`, `ghu_`, `ghs_`, `ghr_`,
  `github_pat_`, `sk-`, `xox*-`, `AKIA`), private key headers, hex runs of 48 or more characters
  (a 40-character git SHA passes), base64 runs of 40 or more with upper, lower and digit. The error
  names the node id and the field path, never the value (INV-9)
- more than one parent, a parent not in the snapshot, a duplicate id, a parent cycle (all ids in the
  cycle are named)
- an unknown field, a flag without evidence, an `editable` claim that disagrees with the derived value
- a `serves` target that is missing or is itself a doc

Output is deterministic: nodes sorted by id, edges by (from, to), keys sorted, same bytes on rebuild.
`write_snapshot(snap, out_dir)` writes `snapshot.json` atomically. CLI:
`snapshot.py --input in.json --out-dir DIR [--budget N]` with `in.json` as `{"items": [], "docs": []}`.

## Write guard hook

`assert_editable(node)` raises `NodeError` for any node that is not an editable tracker item (docs,
mirrors, structure nodes, or a forged `editable: true`). The change engine calls it on every proposal
target before the profile guard (D10).
