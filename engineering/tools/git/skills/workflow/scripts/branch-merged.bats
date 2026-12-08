#!/usr/bin/env bats
# Tests for scripts/branch-merged (pr-landed is an alias, tested at the end). Builds a bare origin + a clone in a temp dir.

bats_require_minimum_version 1.5.0

setup() {
  # Git hooks export these; left set, every `git -C <tmp>` below targets the hook's repo.
  unset GIT_DIR GIT_INDEX_FILE GIT_WORK_TREE GIT_PREFIX GIT_COMMON_DIR
  BRANCH_MERGED="$BATS_TEST_DIRNAME/branch-merged"
  TMP="$(cd "$(mktemp -d)" && pwd -P)"
  export GIT_CONFIG_GLOBAL="$TMP/gitconfig"
  export GIT_CONFIG_SYSTEM=/dev/null
  git config --global user.name test
  git config --global user.email test@example.com
  git config --global commit.gpgsign false
  git config --global init.defaultBranch main
  git config --global protocol.file.allow always

  git init -q --bare "$TMP/origin.git"
  git clone -q "$TMP/origin.git" "$TMP/repo" 2>/dev/null
  git -C "$TMP/repo" commit -q --allow-empty -m init
  git -C "$TMP/repo" push -q origin main
  git -C "$TMP/origin.git" symbolic-ref HEAD refs/heads/main
  git -C "$TMP/repo" remote set-head origin -a >/dev/null

  # A feature branch in its own worktree, pushed.
  git -C "$TMP/repo" worktree add -q -b feat "$TMP/wt-feat" origin/main
  echo x >"$TMP/wt-feat/file"
  git -C "$TMP/wt-feat" add file
  git -C "$TMP/wt-feat" commit -q -m feat
  git -C "$TMP/wt-feat" push -q -u origin feat
}

teardown() {
  rm -rf "$TMP"
}

# Merge feat into origin/main from a scratch clone, the way a PR merge would.
merge_on_origin() {
  rm -rf "$TMP/scratch"
  git clone -q "$TMP/origin.git" "$TMP/scratch" 2>/dev/null
  git -C "$TMP/scratch" merge -q --no-ff -m "merge feat" origin/feat
  git -C "$TMP/scratch" push -q origin main
}

# Squash-merge feat on origin and delete the remote branch (GitHub "squash and delete").
squash_on_origin() {
  rm -rf "$TMP/scratch"
  git clone -q "$TMP/origin.git" "$TMP/scratch" 2>/dev/null
  git -C "$TMP/scratch" merge -q --squash origin/feat
  git -C "$TMP/scratch" commit -q -m "squash feat"
  git -C "$TMP/scratch" push -q origin main
  git -C "$TMP/origin.git" branch -q -D feat
}

@test "lands a merged branch: ff main, drop worktree, local and remote branch" {
  merge_on_origin
  run "$BRANCH_MERGED" -C "$TMP/repo" feat
  [ "$status" -eq 0 ]
  [ ! -d "$TMP/wt-feat" ]
  run ! git -C "$TMP/repo" rev-parse --verify -q refs/heads/feat
  run ! git -C "$TMP/origin.git" rev-parse --verify -q refs/heads/feat
  [ "$(git -C "$TMP/repo" rev-parse main)" = "$(git -C "$TMP/origin.git" rev-parse main)" ]
}

@test "defaults to the current branch when run inside its worktree" {
  merge_on_origin
  cd "$TMP/wt-feat"
  run "$BRANCH_MERGED"
  [ "$status" -eq 0 ]
  [ ! -d "$TMP/wt-feat" ]
  echo "$output" | jq -e --arg wt "$TMP/wt-feat" --arg cd "$TMP/repo" '.worktree_removed == $wt and .cd == $cd'
}

@test "lands a squash-merged branch once the remote branch is gone" {
  squash_on_origin
  run "$BRANCH_MERGED" -C "$TMP/repo" feat
  [ "$status" -eq 0 ]
  run ! git -C "$TMP/repo" rev-parse --verify -q refs/heads/feat
  [ ! -d "$TMP/wt-feat" ]
}

@test "refuses a dirty worktree and deletes nothing" {
  merge_on_origin
  echo dirty >"$TMP/wt-feat/untracked"
  run "$BRANCH_MERGED" -C "$TMP/repo" feat
  [ "$status" -eq 3 ]
  [ -d "$TMP/wt-feat" ]
  git -C "$TMP/repo" rev-parse --verify -q refs/heads/feat
  git -C "$TMP/origin.git" rev-parse --verify -q refs/heads/feat
}

@test "refuses a branch that is not merged and deletes nothing" {
  run "$BRANCH_MERGED" -C "$TMP/repo" feat
  [ "$status" -eq 4 ]
  [ -d "$TMP/wt-feat" ]
  git -C "$TMP/origin.git" rev-parse --verify -q refs/heads/feat
}

@test "--force lands an unmerged branch" {
  run "$BRANCH_MERGED" --force -C "$TMP/repo" feat
  [ "$status" -eq 0 ]
  [ ! -d "$TMP/wt-feat" ]
  run ! git -C "$TMP/repo" rev-parse --verify -q refs/heads/feat
}

@test "--force still refuses a dirty worktree" {
  echo dirty >"$TMP/wt-feat/untracked"
  run "$BRANCH_MERGED" --force -C "$TMP/repo" feat
  [ "$status" -eq 3 ]
  [ -d "$TMP/wt-feat" ]
}

@test "refuses to land the default branch" {
  run "$BRANCH_MERGED" -C "$TMP/repo" main
  [ "$status" -eq 2 ]
  git -C "$TMP/repo" rev-parse --verify -q refs/heads/main
}

@test "works for a branch with no worktree" {
  merge_on_origin
  git -C "$TMP/repo" worktree remove "$TMP/wt-feat"
  run "$BRANCH_MERGED" -C "$TMP/repo" feat
  [ "$status" -eq 0 ]
  run ! git -C "$TMP/repo" rev-parse --verify -q refs/heads/feat
  run ! git -C "$TMP/origin.git" rev-parse --verify -q refs/heads/feat
}

@test "skips the remote delete when the remote branch is already gone" {
  merge_on_origin
  git -C "$TMP/origin.git" branch -q -D feat
  run "$BRANCH_MERGED" -C "$TMP/repo" feat
  [ "$status" -eq 0 ]
}

@test "does not merge or push the default branch" {
  merge_on_origin
  before=$(git -C "$TMP/origin.git" rev-parse main)
  run "$BRANCH_MERGED" -C "$TMP/repo" feat
  [ "$status" -eq 0 ]
  [ "$(git -C "$TMP/origin.git" rev-parse main)" = "$before" ]
}

@test "exits 2 for an unknown branch" {
  run "$BRANCH_MERGED" -C "$TMP/repo" nope
  [ "$status" -eq 2 ]
}

@test "exits 2 on the default branch with no argument" {
  run "$BRANCH_MERGED" -C "$TMP/repo"
  [ "$status" -eq 2 ]
}

@test "prints one JSON object by default" {
  merge_on_origin
  run "$BRANCH_MERGED" -C "$TMP/repo" feat
  [ "$status" -eq 0 ]
  [ "$(echo "$output" | wc -l)" -eq 1 ]
  echo "$output" | jq -e --arg wt "$TMP/wt-feat" --arg repo "$TMP/repo" --arg sha "$(git -C "$TMP/repo" rev-parse --short main)" \
    '.ok == true and .exit == 0 and .branch == "feat" and .default_branch == "main" and .default_sha == $sha
     and .worktree_removed == $wt and .local_branch_deleted == true and .remote_branch_deleted == true and .cd == $repo'
}

@test "JSON has null worktree and cd when the branch has no worktree" {
  merge_on_origin
  git -C "$TMP/repo" worktree remove "$TMP/wt-feat"
  run "$BRANCH_MERGED" -C "$TMP/repo" feat
  [ "$status" -eq 0 ]
  echo "$output" | jq -e '.worktree_removed == null and .cd == null'
}

@test "JSON reports remote_branch_deleted false when the remote branch is already gone" {
  merge_on_origin
  git -C "$TMP/origin.git" branch -q -D feat
  run "$BRANCH_MERGED" -C "$TMP/repo" feat
  [ "$status" -eq 0 ]
  echo "$output" | jq -e '.remote_branch_deleted == false'
}

@test "reports a dirty worktree as JSON with exit 3" {
  merge_on_origin
  echo dirty >"$TMP/wt-feat/untracked"
  run "$BRANCH_MERGED" -C "$TMP/repo" feat
  [ "$status" -eq 3 ]
  echo "$output" | jq -e '.ok == false and .exit == 3 and (.error | test("dirty"))'
}

@test "reports an unlanded branch as JSON with exit 4" {
  run "$BRANCH_MERGED" -C "$TMP/repo" feat
  [ "$status" -eq 4 ]
  echo "$output" | jq -e '.ok == false and .exit == 4 and (.error | test("not merged"))'
}

@test "reports usage errors as JSON with exit 2" {
  run "$BRANCH_MERGED" --bogus
  [ "$status" -eq 2 ]
  echo "$output" | jq -e '.ok == false and .exit == 2 and (.error | test("unknown option"))'
}

@test "-o plain prints progress lines on stdout and no JSON" {
  merge_on_origin
  run --separate-stderr "$BRANCH_MERGED" -o plain -C "$TMP/repo" feat
  [ "$status" -eq 0 ]
  [[ "$output" == *"fast-forwarded main to "* ]]
  [[ "$output" == *"removed worktree $TMP/wt-feat"* ]]
  [[ "$output" == *"deleted local branch feat"* ]]
  [[ "$output" == *"deleted origin/feat"* ]]
  [[ "$output" != *'"ok"'* ]]
}

@test "--output plain sends errors to stderr and leaves stdout empty" {
  run --separate-stderr "$BRANCH_MERGED" -o plain -C "$TMP/repo" feat
  [ "$status" -eq 4 ]
  [ -z "$output" ]
  [[ "$stderr" == "branch-merged: "*"not merged"* ]]
}

@test "-o json is the explicit default" {
  merge_on_origin
  run "$BRANCH_MERGED" --output json -C "$TMP/repo" feat
  [ "$status" -eq 0 ]
  echo "$output" | jq -e '.ok == true'
}

@test "rejects an unknown --output value as JSON usage error" {
  run "$BRANCH_MERGED" -o yaml -C "$TMP/repo" feat
  [ "$status" -eq 2 ]
  echo "$output" | jq -e '.ok == false and (.error | test("--output must be plain or json"))'
}

@test "-o without a value exits 2 and does not eat the branch" {
  run "$BRANCH_MERGED" -C "$TMP/repo" -o
  [ "$status" -eq 2 ]
  git -C "$TMP/repo" rev-parse --verify -q refs/heads/feat
}

# --- proof that origin/<default> holds the change (git only, so it holds on every forge) ----------

# Delete feat on origin without merging it (a closed PR, or "delete branch" on an unmerged one).
abandon_on_origin() {
  git -C "$TMP/origin.git" branch -q -D feat
}

@test "refuses a branch whose remote branch was deleted without merging, and deletes nothing" {
  abandon_on_origin
  run "$BRANCH_MERGED" -C "$TMP/repo" feat
  [ "$status" -eq 4 ]
  [ -d "$TMP/wt-feat" ]
  git -C "$TMP/repo" rev-parse --verify -q refs/heads/feat
}

@test "lands a squash merge while the remote branch still exists (tree proof)" {
  rm -rf "$TMP/scratch"
  git clone -q "$TMP/origin.git" "$TMP/scratch" 2>/dev/null
  git -C "$TMP/scratch" merge -q --squash origin/feat
  git -C "$TMP/scratch" commit -q -m "squash feat"
  git -C "$TMP/scratch" push -q origin main
  run "$BRANCH_MERGED" -C "$TMP/repo" feat
  [ "$status" -eq 0 ]
  [[ "$output" == *'"proof":"tree"'* ]]
}

@test "a later commit on another file does not hide a squash merge" {
  squash_on_origin
  git -C "$TMP/scratch" pull -q origin main 2>/dev/null
  echo y >"$TMP/scratch/other"
  git -C "$TMP/scratch" add other
  git -C "$TMP/scratch" commit -q -m later
  git -C "$TMP/scratch" push -q origin main
  run "$BRANCH_MERGED" -C "$TMP/repo" feat
  [ "$status" -eq 0 ]
  [[ "$output" == *'"proof":"tree"'* ]]
}

@test "refuses a squash merge that left out a later local commit" {
  squash_on_origin
  git -C "$TMP/wt-feat" commit -q --allow-empty -m "unmerged follow-up"
  echo z >"$TMP/wt-feat/more"
  git -C "$TMP/wt-feat" add more
  git -C "$TMP/wt-feat" commit -q -m "more work"
  run "$BRANCH_MERGED" -C "$TMP/repo" feat
  [ "$status" -eq 4 ]
  [ -d "$TMP/wt-feat" ]
}

@test "a regular merge reports the ancestor proof" {
  merge_on_origin
  run "$BRANCH_MERGED" -C "$TMP/repo" feat
  [ "$status" -eq 0 ]
  [[ "$output" == *'"proof":"ancestor"'* ]]
}

@test "--force reports the forced proof" {
  run "$BRANCH_MERGED" -f -C "$TMP/repo" feat
  [ "$status" -eq 0 ]
  [[ "$output" == *'"proof":"forced"'* ]]
}

@test "a repo with no forge at all (local bare origin, direct merge to main) works" {
  git -C "$TMP/repo" checkout -q main
  git -C "$TMP/repo" merge -q --ff-only feat
  git -C "$TMP/repo" push -q origin main
  run "$BRANCH_MERGED" -C "$TMP/repo" feat
  [ "$status" -eq 0 ]
}

# --- the target branch: not every change is merged into the default branch --------------------------

# A release branch on origin, cut from main; feat is then merged into it (a PR whose base is rel).
make_rel() {
  git -C "$TMP/repo" push -q origin origin/main:refs/heads/rel
}
merge_into_rel() {
  make_rel
  rm -rf "$TMP/scratch"
  git clone -q -b rel "$TMP/origin.git" "$TMP/scratch" 2>/dev/null
  git -C "$TMP/scratch" merge -q --no-ff -m "merge feat into rel" origin/feat
  git -C "$TMP/scratch" push -q origin rel
}

@test "--into proves the merge against the named target branch" {
  merge_into_rel
  run "$BRANCH_MERGED" --into rel -C "$TMP/repo" feat
  [ "$status" -eq 0 ]
  [ "$(jq -r .target_branch <<<"$output")" = rel ]
  [ "$(jq -r .proof <<<"$output")" = ancestor ]
  [ ! -d "$TMP/wt-feat" ]
}

@test "a branch merged only into a branch that is not an integration branch is refused without --into" {
  merge_into_rel
  run "$BRANCH_MERGED" -C "$TMP/repo" feat
  [ "$status" -eq 4 ]
  [ -d "$TMP/wt-feat" ]
}

@test "--into refuses a change that is only in the default branch" {
  merge_on_origin
  make_rel
  run "$BRANCH_MERGED" --into rel -C "$TMP/repo" feat
  [ "$status" -eq 4 ]
  [ -d "$TMP/wt-feat" ]
}

@test "a squash merge into the target is proven by tree" {
  make_rel
  rm -rf "$TMP/scratch"
  git clone -q -b rel "$TMP/origin.git" "$TMP/scratch" 2>/dev/null
  git -C "$TMP/scratch" merge -q --squash origin/feat
  git -C "$TMP/scratch" commit -q -m "squash feat into rel"
  git -C "$TMP/scratch" push -q origin rel
  run "$BRANCH_MERGED" --into rel -C "$TMP/repo" feat
  [ "$status" -eq 0 ]
  [ "$(jq -r .proof <<<"$output")" = tree ]
}

@test "--into a branch that is not on origin exits 2" {
  run "$BRANCH_MERGED" --into nope -C "$TMP/repo" feat
  [ "$status" -eq 2 ]
  [[ "$output" == *"origin/nope"* ]]
  [ -d "$TMP/wt-feat" ]
}

@test "--into the branch itself exits 2" {
  run "$BRANCH_MERGED" --into feat -C "$TMP/repo" feat
  [ "$status" -eq 2 ]
}

@test "--into without a value exits 2" {
  run "$BRANCH_MERGED" -C "$TMP/repo" feat --into
  [ "$status" -eq 2 ]
}

@test "landing into a target does not move the default branch" {
  merge_into_rel
  before=$(git -C "$TMP/repo" rev-parse main)
  run "$BRANCH_MERGED" --into rel -C "$TMP/repo" feat
  [ "$status" -eq 0 ]
  [ "$(git -C "$TMP/repo" rev-parse main)" = "$before" ]
}

@test "a local copy of the target is fast-forwarded, and none is created when absent" {
  merge_into_rel
  run "$BRANCH_MERGED" --into rel -C "$TMP/repo" feat
  [ "$status" -eq 0 ]
  run ! git -C "$TMP/repo" rev-parse --verify -q refs/heads/rel
}

@test "a stack: the child is landed into its parent branch and the parent is left alone" {
  git -C "$TMP/repo" worktree add -q -b child "$TMP/wt-child" origin/feat
  echo c >"$TMP/wt-child/child"
  git -C "$TMP/wt-child" add child
  git -C "$TMP/wt-child" commit -q -m child
  git -C "$TMP/wt-child" push -q -u origin child
  rm -rf "$TMP/scratch"
  git clone -q -b feat "$TMP/origin.git" "$TMP/scratch" 2>/dev/null
  git -C "$TMP/scratch" merge -q --no-ff -m "merge child into feat" origin/child
  git -C "$TMP/scratch" push -q origin feat
  run "$BRANCH_MERGED" --into feat -C "$TMP/repo" child
  [ "$status" -eq 0 ]
  [ ! -d "$TMP/wt-child" ]
  [ -d "$TMP/wt-feat" ]
  git -C "$TMP/repo" rev-parse --verify -q refs/heads/feat
}

# --- git only: no forge, no remote, no network ---------------------------------------------------------

merge_into_release() {
  git -C "$TMP/repo" push -q origin origin/main:refs/heads/release/1
  rm -rf "$TMP/scratch"
  git clone -q -b release/1 "$TMP/origin.git" "$TMP/scratch" 2>/dev/null
  git -C "$TMP/scratch" merge -q --no-ff -m "merge feat into release/1" origin/feat
  git -C "$TMP/scratch" push -q origin release/1
}

@test "the target is inferred from git when the change sits in an integration branch" {
  merge_into_release
  run "$BRANCH_MERGED" --no-forge -C "$TMP/repo" feat
  [ "$status" -eq 0 ]
  [ "$(jq -r .target_branch <<<"$output")" = release/1 ]
  [ "$(jq -r .target_source <<<"$output")" = inferred ]
  [ "$(jq -r .proof_ref <<<"$output")" = origin/release/1 ]
}

@test "the default branch is preferred when both it and a release branch hold the change" {
  merge_into_release
  merge_on_origin
  run "$BRANCH_MERGED" --no-forge -C "$TMP/repo" feat
  [ "$status" -eq 0 ]
  [ "$(jq -r .target_branch <<<"$output")" = main ]
  [ "$(jq -r .target_source <<<"$output")" = default ]
}

@test "branch-merged.targets in git config widens the inference" {
  merge_into_rel
  git -C "$TMP/repo" config branch-merged.targets 'rel'
  run "$BRANCH_MERGED" --no-forge -C "$TMP/repo" feat
  [ "$status" -eq 0 ]
  [ "$(jq -r .target_branch <<<"$output")" = rel ]
}

@test "branch.<name>.gh-merge-base is tried before the default branch" {
  merge_into_rel
  merge_on_origin
  git -C "$TMP/repo" config branch.feat.gh-merge-base rel
  run "$BRANCH_MERGED" --no-forge -C "$TMP/repo" feat
  [ "$status" -eq 0 ]
  [ "$(jq -r .target_branch <<<"$output")" = rel ]
  [ "$(jq -r .target_source <<<"$output")" = config ]
}

@test "a hint that does not hold the change is not trusted" {
  merge_on_origin
  make_rel
  git -C "$TMP/repo" config branch.feat.gh-merge-base rel
  run "$BRANCH_MERGED" --no-forge -C "$TMP/repo" feat
  [ "$status" -eq 0 ]
  [ "$(jq -r .target_branch <<<"$output")" = main ]
}

# A stub gh that answers the GitHub backend with a merged PR whose base is release/9.
forge_stub() {
  mkdir -p "$TMP/bin"
  printf '#!%s\n' "$(command -v bash)" >"$TMP/bin/gh"
  cat >>"$TMP/bin/gh" <<'EOF'
echo x >>"$GH_CALLS"
cat <<'JSON'
{"data":{"viewer":{"login":"me"},"repository":{"pullRequests":{"nodes":[{"state":"MERGED","isDraft":false,"mergeStateStatus":"CLEAN","reviewDecision":null,"baseRefName":"release/9","commits":{"nodes":[{"commit":{"oid":"abc","statusCheckRollup":{"state":"SUCCESS","contexts":{"nodes":[]}}}}]},"reviewThreads":{"nodes":[]},"comments":{"nodes":[]},"reviews":{"nodes":[]}}]}}}}
JSON
EOF
  chmod +x "$TMP/bin/gh"
  export GH_CALLS="$TMP/gh-calls"
  : >"$GH_CALLS"
  git -C "$TMP/repo" config babysit.forge github
  git -C "$TMP/repo" remote set-url origin git@github.com:o/r.git
  git -C "$TMP/repo" config "url.$TMP/origin.git.insteadOf" git@github.com:o/r.git
}

@test "the forge CLI supplies the target when present, and git still proves it" {
  forge_stub
  git -C "$TMP/repo" push -q origin origin/main:refs/heads/release/9
  rm -rf "$TMP/scratch"
  git clone -q -b release/9 "$TMP/origin.git" "$TMP/scratch" 2>/dev/null
  git -C "$TMP/scratch" merge -q --no-ff -m "merge feat into release/9" origin/feat
  git -C "$TMP/scratch" push -q origin release/9
  merge_on_origin
  PATH="$TMP/bin:$PATH" run "$BRANCH_MERGED" -C "$TMP/repo" feat
  [ "$status" -eq 0 ]
  [ "$(jq -r .target_branch <<<"$output")" = release/9 ]
  [ "$(jq -r .target_source <<<"$output")" = forge ]
}

@test "a forge base that does not hold the change falls back to git inference" {
  forge_stub
  merge_on_origin
  PATH="$TMP/bin:$PATH" run "$BRANCH_MERGED" -C "$TMP/repo" feat
  [ "$status" -eq 0 ]
  [ "$(jq -r .target_branch <<<"$output")" = main ]
}

@test "--no-forge makes no forge call at all" {
  forge_stub
  merge_on_origin
  PATH="$TMP/bin:$PATH" run "$BRANCH_MERGED" --no-forge -C "$TMP/repo" feat
  [ "$status" -eq 0 ]
  [ ! -s "$GH_CALLS" ]
}

@test "--into never calls the forge" {
  forge_stub
  merge_on_origin
  PATH="$TMP/bin:$PATH" run "$BRANCH_MERGED" --into main -C "$TMP/repo" feat
  [ "$status" -eq 0 ]
  [ ! -s "$GH_CALLS" ]
}

@test "a repo with no remote at all proves the merge against the local target" {
  git -C "$TMP/repo" remote remove origin
  git -C "$TMP/repo" checkout -q main
  git -C "$TMP/repo" merge -q --no-ff -m "merge feat" feat
  run "$BRANCH_MERGED" -C "$TMP/repo" feat
  [ "$status" -eq 0 ]
  [ "$(jq -r .remote <<<"$output")" = false ]
  [ "$(jq -r .proof_ref <<<"$output")" = main ]
  [ ! -d "$TMP/wt-feat" ]
  run ! git -C "$TMP/repo" rev-parse --verify -q refs/heads/feat
}

@test "a repo with no remote refuses an unmerged branch" {
  git -C "$TMP/repo" remote remove origin
  run "$BRANCH_MERGED" -C "$TMP/repo" feat
  [ "$status" -eq 4 ]
  [ -d "$TMP/wt-feat" ]
}

@test "with origin unreachable the proof uses the last fetch, and the remote branch is left for later" {
  merge_on_origin
  git -C "$TMP/repo" fetch -q origin
  git -C "$TMP/repo" remote set-url origin "$TMP/gone.git"
  run --separate-stderr "$BRANCH_MERGED" -C "$TMP/repo" feat
  [ "$status" -eq 0 ]
  [ "$(jq -r .fetched <<<"$output")" = false ]
  [ "$(jq -r .remote_branch_deleted <<<"$output")" = false ]
  [[ "$stderr" == *"cannot reach origin"* ]]
  [ ! -d "$TMP/wt-feat" ]
}

@test "unreachable origin never turns an unmerged branch into a merged one" {
  git -C "$TMP/repo" remote set-url origin "$TMP/gone.git"
  run "$BRANCH_MERGED" -C "$TMP/repo" feat
  [ "$status" -eq 4 ]
}

@test "dependent branches and the old tip are reported for a stack" {
  git -C "$TMP/repo" worktree add -q -b child "$TMP/wt-child" feat
  echo c >"$TMP/wt-child/child"
  git -C "$TMP/wt-child" add child
  git -C "$TMP/wt-child" commit -q -m child
  tip=$(git -C "$TMP/repo" rev-parse --short feat)
  merge_on_origin
  run "$BRANCH_MERGED" -C "$TMP/repo" feat
  [ "$status" -eq 0 ]
  [ "$(jq -r .branch_tip <<<"$output")" = "$tip" ]
  [ "$(jq -r '.dependents[0].branch' <<<"$output")" = child ]
  [ "$(jq -r '.dependents[0].worktree' <<<"$output")" = "$TMP/wt-child" ]
}

@test "a branch nobody builds on reports no dependents" {
  merge_on_origin
  run "$BRANCH_MERGED" -C "$TMP/repo" feat
  [ "$(jq -c .dependents <<<"$output")" = '[]' ]
}

# --- the old name -----------------------------------------------------------------------------------

@test "pr-landed is an alias for branch-merged" {
  merge_on_origin
  run "$BATS_TEST_DIRNAME/pr-landed" -C "$TMP/repo" feat
  [ "$status" -eq 0 ]
  [[ "$output" == *'"proof":"ancestor"'* ]]
  [ ! -d "$TMP/wt-feat" ]
}
