# Backlog lens (groom snapshot)

The `backlog` lens shows the groom snapshot (`groom-snapshot/v1`) in the Atlas graph and the status site.
Code: `scripts/adapters/groom_adapter.py`, registered in `scripts/atlas_build.py`. The status site needs no
change and gains no route (it stays loopback only).

## Feeding the status site

1. Write the snapshot into the workspace state directory (default `.agents/groom/`):
   `snapshot.py --input in.json --out-dir <workspace>/.agents/groom`.
2. Build the IR: `atlas_build.py --workspace <workspace> --out <ir.json>`.
3. Start the site with that file: `serve.py --atlas-ir <ir.json>`, then open `#/atlas`.

`config["groom_state_dir"]` (a workspace-relative path) replaces the default directory. The file must be a
regular file inside the workspace; a symlink is not read.

## Mapping

| Snapshot                                                    | Atlas IR                                                                                        |
| ----------------------------------------------------------- | ----------------------------------------------------------------------------------------------- |
| node `id`                                                   | node `id`, unchanged (`tracker:...`, `doc:...`)                                                 |
| (all nodes)                                                 | `lens: backlog`                                                                                 |
| `kind` (`org`, `segment`, `project`, `epic`, `item`, `doc`) | `kind`, as the same string                                                                      |
| `title` / `description`                                     | `label` (120 chars) / `summary` (300 chars); fall back to the id and to `<kind> <id>` when null |
| `parent`                                                    | `parent`                                                                                        |
| parent depth                                                | `layer` = depth clamped to 0..3; the true depth is the attribute `depth`                        |
| `flags`                                                     | attributes `flags` (names) and `flag_evidence` (`name: evidence`)                               |
| `editable`, `source`, `mirror_of`, `activity`               | attributes of the same name (`mirror_of` and `activity` only when set)                          |
| `refs`                                                      | attributes `refs_verified`, `refs_unverified` (only when non-empty)                             |
| edge `serves` (doc to item or epic)                         | edge `governs`, doc as source; edge id is a digest of both ends                                 |
| source file                                                 | provenance `{path: <state dir>/snapshot.json}`; a doc node adds its repo-relative doc path      |

Attribute keys are fixed; snapshot text never becomes a key. Every string is scrubbed with
`atlas_ir.scrub_secrets` before it is truncated, and the fragment is checked with `atlas_ir.validate_ir`.
Semantic zoom into a node shows the nodes whose `parent` is that node.

## Failure behavior

- No `snapshot.json`: `discover` reports unavailable with a reason; the other lenses build as before.
- A corrupt snapshot (wrong schema, parent cycle, duplicate id, a parent or edge end that is not in the
  snapshot, a relation other than `serves`) or an invalid projection: `project` raises, the registry records
  one `project-error` warning for source `backlog`, and the other lenses render unchanged.
- A projection over 10 MiB (`MAX_IR_BYTES`) raises an error naming the size. The adapter writes nothing.
  `atlas_build.py --out` still rewrites its output file without the `backlog` lens after any
  `project-error`; keep the previous IR yourself if you need it to survive.
