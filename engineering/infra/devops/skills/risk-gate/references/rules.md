# Rule format

One rule file per repo, kept in the repo so the base branch owns it. TOML is shown. Any format
works if the gate reads ids, tiers and matches the same way.

## Tier rule

```toml
[[tier]]
id = "t2-workflow-or-action"        # kebab-case, unique, never renamed
tier = "T2"
paths = [".github/workflows/**", ".github/actions/**"]
why = "CI runs with repo credentials; a bad edit reaches every later job."

[[tier]]
id = "t3-ci-oidc-trust"
tier = "T3"
lines = "(?i)(token\\.actions\\.githubusercontent\\.com|attribute_condition)"
on = "any"                          # added | removed | any
why = "Changes which CI identities the cloud account trusts."

[[tier]]
id = "t2-size"
tier = "T2"
max_lines = 400                     # counted lines: skip lockfiles and generated files
max_files = 20
why = "Large diffs hide a sensitive line."
```

Rules for the rules:

- `id` is required and unique. A missing or duplicate id is a setup error, not a warning.
- A rule has `paths`, `lines` or a size limit, and `why`. Without `why`, a reader cannot judge a hit.
- Count lines that a person wrote. Skip lockfiles, generated, vendored and snapshot files.
- Keep T3 narrow: trust, org-wide IAM, state surgery on production. A broad T3 trains people to
  click through the sign-off.

## T0 rule

T0 is the exception to "highest wins". Grant it only when all hold:

1. every changed file is docs, or every changed line is a comment, a version or a digest;
2. no T2 or T3 rule matched;
3. the version bump is not a major bump (that is a route trigger).

A README that contains commands to run is docs, but check it by hand once: the gate cannot tell
a command from a sentence.

## Seed

```toml
[[seed]]
id = "git-branch-pin"
on = "added"                        # only new lines are checked
lines = "targetRevision:\\s*[\"']?[A-Za-z]"
unless = "targetRevision:\\s*[\"']?(main|HEAD|v[0-9])"
why = "A feature-branch ref breaks when the branch is deleted or rebased."
source = "found in review of <PR or incident>"
tests = { match = "tests/seeds/git-branch-pin.match.yaml", clean = "tests/seeds/git-branch-pin.clean.yaml" }
```

Run the seed over its two test files in CI: `match` must hit, `clean` must not.

## Fixture per rule

```
tests/fixtures/
  base/                     # the tree before the change
  changes/
    t2-workflow-or-action/  # files as they look after the change
      expect                # one line: T2 t2-workflow-or-action
```

The gate test copies `base/`, overlays one `changes/<name>/`, runs the gate and compares with
`expect`. Add a negative case for every T0 rule: a docs-looking change that must stay T1.

## Output files

Write these per run so reviewers read them and never re-derive the result:

| File        | Content                                          |
| ----------- | ------------------------------------------------ |
| `tier.env`  | `TIER=T2` and `TIER_RULES=id1,id2`               |
| `tier.why`  | one line per matched rule: id, file, line, `why` |
| `seeds.md`  | seed hits with file and line                     |
| `route.txt` | `route: change` or `route: design (reasons)`     |
