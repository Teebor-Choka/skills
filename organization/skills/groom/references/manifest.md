# Groom manifest (`groom-manifest/v1`)

One `groom.yaml` per org describes the single tracker a run addresses, where the code lives, what the
org calls its node kinds and which local docs feed the graph. Everything org-specific lives here, never
in the skill. The schema is `schemas/manifest.schema.json`; `scripts/manifest.py` loads and validates it.

## Minimal example

```yaml
org: example-org
tracker:
  profile: github
  server: example-github
  scope: example-owner/example-repo
repos:
  roots: [./example-repo]
```

This loads with `stale_days: 90`, `repos.default_branch: main` and `tracker.transports: [mcp, gh]`.

## Example: Linear tracker, many repo roots, GitHub mirror

```yaml
schema: groom-manifest/v1
org: second-example-org
tracker:
  profile: linear
  server: example-linear
  scope: example-team
repos:
  default_branch: develop
  roots:
    - ./repos/service-a
    - ./repos/service-b
    - ./repos/service-c
    - ./repos/service-d
    - ./repos/service-e
    - ./repos/service-f
vocabulary:
  project: Workstream
  epic: { name: Initiative, labels: [epic] }
stale_days: 60
segments:
  - { id: backend, name: Backend, match: { repos: [service-a, service-b] } }
  - {
      id: platform,
      name: Platform,
      match: { projects: [Infrastructure], labels: [ops] },
    }
sources:
  - docs/*.md
  - { glob: ideas/*.md, front_matter: true }
mirrors:
  - system: github
    server: example-github
    scope: [example-owner/service-a, example-owner/service-b]
    pair_by: key_in_title
budget: { max_items: 500, max_pages: 20 }
refs:
  org_yaml: ./org.yaml
  org_layout: ./org-layout.json
```

## Fields

| Field                  | Required                  | Meaning                                                                                                                                                                                                                                                                                                                                                                |
| ---------------------- | ------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `schema`               | no                        | If present, must be `groom-manifest/v1`.                                                                                                                                                                                                                                                                                                                               |
| `org`                  | yes                       | Org name, free text.                                                                                                                                                                                                                                                                                                                                                   |
| `tracker`              | yes                       | An object, never a list: a run addresses exactly one tracker.                                                                                                                                                                                                                                                                                                          |
| `tracker.profile`      | yes                       | Adapter profile name (`github`, `linear`, `kaneo`).                                                                                                                                                                                                                                                                                                                    |
| `tracker.server`       | when `mcp` is a transport | Name of the MCP server that serves the tracker.                                                                                                                                                                                                                                                                                                                        |
| `tracker.scope`        | yes                       | One scope (INV-3): one string (a workspace, team or owner). Only for `github` may it be a list, and then every entry is `owner/repo` with one shared owner (compared case-insensitively).                                                                                                                                                                              |
| `tracker.transports`   | no                        | Ordered list from `mcp`, `gh`. Default `[mcp, gh]` for `github`, `[mcp]` otherwise. `gh` is valid only for the `github` profile.                                                                                                                                                                                                                                       |
| `tracker.connector`    | no                        | A connector directory (`connector.py`, `profile.yaml`) for an MCP profile, relative to the manifest. It must resolve strictly inside a `GROOM_CONNECTORS` root or the groom plugin `connectors/` directory. Order: env roots, this path, plugin directory, built-in. Ignored when `tracker.transports` lists `gh`. `start` names the connector it loaded, with hashes. |
| `repos.roots`          | yes                       | Local repo checkouts, never URLs (`scheme://...` is rejected). A repo's name is the last path component.                                                                                                                                                                                                                                                               |
| `repos.default_branch` | no                        | Default `main`.                                                                                                                                                                                                                                                                                                                                                        |
| `vocabulary`           | no                        | Display name per node kind (`org`, `segment`, `project`, `epic`, `item`, `doc`): a string, or `{name, labels}` where `labels` marks which tracker items count as that kind.                                                                                                                                                                                            |
| `stale_days`           | no                        | Integer of at least 1, default 90.                                                                                                                                                                                                                                                                                                                                     |
| `segments`             | no                        | List of `{id, name, match}`. `match` has at least one of `repos`, `projects`, `labels`.                                                                                                                                                                                                                                                                                |
| `sources`              | no                        | Local doc globs, a string or `{glob, front_matter}`. Always read-only.                                                                                                                                                                                                                                                                                                 |
| `mirrors`              | no                        | Rules pairing another system with the primary tracker: `{system, scope, server?, pair_by?}`. Mirrors are always read-only. `pair_by` is one of `key_in_title`, `key_in_body`, `link`.                                                                                                                                                                                  |
| `budget`               | no                        | `{max_items, max_pages}` per run, each at least 1.                                                                                                                                                                                                                                                                                                                     |
| `refs`                 | no                        | `org_yaml` and `org_layout`: paths only, never copied.                                                                                                                                                                                                                                                                                                                 |

## Behaviour

- Relative paths (`repos.roots`, `sources` globs, `refs`) resolve against the directory of the manifest
  file, not the working directory. A leading `~` expands to the home directory. `..` is resolved
  lexically (`os.path.normpath`), not through the file system, so `a/link/..` is `a` even when `link`
  is a symlink.
- Segments: an item belongs to the first declared segment that matches it by any of its `repos`,
  `projects` or `labels`. A repo entry matches the item's repo exactly, or by its name when the item's
  repo reads `owner/name` and that owner is in `tracker.scope`. An item's `labels` must be a list.
  Items matching none go to the reserved segment `unassigned` and are reported. The id `unassigned`
  cannot be declared. `assign_segments(manifest, items)` does the mapping.
- `refs.org_layout`: the segments in that file are exposed as `manifest.vocabulary_candidates`
  (`id` and `name` only). They are suggestions for vocabulary and segments; nothing is copied.
- Missing paths are warnings, never errors: a repo root that does not exist is listed in
  `manifest.missing_roots` and the run stays read-only for it; a missing `refs` file is reported too.
  A warning quotes the resolved file path. By then the whole file has passed the credential scan and
  no root is URL-shaped, so a warning never carries a credential-shaped value.
- YAML anchors and aliases work. YAML merge keys (`<<:`) are not supported and are rejected.

## Rejected input

| Input                                                                                                                                                                                                                                         | Result                                                                                                                                 |
| --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------- |
| `tracker` as a list, or two `tracker` keys                                                                                                                                                                                                    | Error naming the field.                                                                                                                |
| Unknown field at any level                                                                                                                                                                                                                    | Error naming the field.                                                                                                                |
| Credential-shaped key (`api_key`, `token`, `password`, ...) or value anywhere, including YAML comments and every line of a multi-line scalar. The detector is `scripts/secretscan.py`, shared with the snapshot builder (see `node-model.md`) | Error naming the key path, or the line for a comment. The value is never echoed, and a secret-shaped key is shown as `<redacted key>`. |
| `tracker.scope` naming several scopes (a list on a non-GitHub profile, a GitHub list across owners or with entries that are not `owner/repo`)                                                                                                 | Error on `tracker.scope`.                                                                                                              |
| A URL as a repo root                                                                                                                                                                                                                          | Error on `repos.roots[i]`.                                                                                                             |
| A value that matches a `pattern` only in part (`abc` followed by a newline as a segment id)                                                                                                                                                   | Error naming the field; patterns match the whole value.                                                                                |
| `gh` transport on a non-GitHub profile                                                                                                                                                                                                        | Error on `tracker.transports`.                                                                                                         |
| Duplicate keys (`1` and `true` are different keys; `null` and `~` are the same), merge keys, bad YAML                                                                                                                                         | Error with line and column only.                                                                                                       |
| A file over 1 MiB, or alias expansion over 100000 YAML nodes                                                                                                                                                                                  | Rejected before the content is walked.                                                                                                 |

All problems are collected into one `ManifestError` (`.errors` is the list). Error text quotes key
paths and line numbers, never values from the file; warnings quote file paths only.
