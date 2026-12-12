#!/bin/sh
# Pre-commit / staged-diff cleartext guard for SOPS-managed files.
# Mode 1 (default, no args): inspects staged Git index entries (`git show :FILE`) matching .sops.yaml path_regexes
#   plus fails on any staged *.dec.* or *.plain.* file.
# Mode 2 (explicit FILE args): inspects the named files on disk directly.
# Exit 1 on any plaintext or missing SOPS metadata; exit 0 on PASS.
set -eu
# shellcheck disable=SC1091
. "$(dirname "$0")/lib.sh"

config=".sops.yaml"
if [ "${1-}" = "--config" ]; then
  config=${2-}
  shift 2
fi

fail=0
checked=0

check_content() {
  path=$1
  src=$2
  checked=$((checked + 1))

  case $path in
  *.dec.* | *.plain.*)
    say "FAIL $path: looks like a decrypted plaintext dump (must never be committed)"
    fail=1
    return
    ;;
  esac

  case $path in
  *.json)
    if ! grep -q '"sops"[[:space:]]*:' "$src"; then
      say "FAIL $path: missing \"sops\" metadata block (unencrypted JSON)"
      fail=1
      return
    fi
    say "PASS $path (JSON sops metadata present)"
    ;;
  *.env)
    if ! grep -q '^sops_version=' "$src"; then
      say "FAIL $path: missing sops_version metadata (unencrypted dotenv)"
      fail=1
      return
    fi
    bad_env=$(awk -F= '/^sops_/ {next} /^[[:space:]]*($|#)/ {next} $2 !~ /^ENC\[/ {print NR ": " $1}' "$src")
    if [ -n "$bad_env" ]; then
      say "FAIL $path: unencrypted dotenv value(s):"
      say "$bad_env"
      fail=1
      return
    fi
    say "PASS $path (dotenv encrypted)"
    ;;
  *)
    if ! grep -q '^sops:' "$src"; then
      say "FAIL $path: missing top-level sops: metadata block (unencrypted YAML)"
      fail=1
      return
    fi
    # Check every YAML scalar line before top-level `sops:` has an ENC[...] value.
    bad_yaml=$(awk '
      /^sops:[[:space:]]*$/ { exit }
      /^[[:space:]]*($|#|---|\.\.\.)/ { next }
      # Block-scalar continuations or indented ENC continuations under an already-ENC key
      in_enc && /^[[:space:]]+/ { next }
      { in_enc = 0 }
      # Mapping key with a value on the same line:
      /^[[:space:]]*(-[[:space:]]+)?[^:#]+:[[:space:]]+[^[:space:]]/ {
        val = $0
        sub(/^[^:]+:[[:space:]]+/, "", val)
        sub(/[[:space:]]+#.*$/, "", val)
        if (val == "{}" || val == "[]" || val == "|" || val == ">" || val == "|-" || val == ">-") next
        if (val ~ /^["\x27]?ENC\[/) { in_enc = 1; next }
        print NR ": " $0
      }
      # Sequence scalar item (`- value` without nested mapping key):
      /^[[:space:]]*-[[:space:]]+[^[:space:]]/ && !/^[[:space:]]*-[[:space:]]+[^:#]+:/ {
        val = $0
        sub(/^[[:space:]]*-[[:space:]]+/, "", val)
        sub(/[[:space:]]+#.*$/, "", val)
        if (val ~ /^["\x27]?ENC\[/) { in_enc = 1; next }
        print NR ": " $0
      }
    ' "$src")
    if [ -n "$bad_yaml" ]; then
      say "FAIL $path: unencrypted value(s) detected before sops: block"
      fail=1
      return
    fi
    say "PASS $path (YAML encrypted, sops: metadata present)"
    ;;
  esac
}

if [ $# -gt 0 ]; then
  for f in "$@"; do
    [ -f "$f" ] || {
      say "FAIL $f: file not found"
      fail=1
      continue
    }
    check_content "$f" "$f"
  done
else
  git rev-parse --is-inside-work-tree >/dev/null 2>&1 || die "not in a git repository; pass explicit file paths"
  regexes=""
  if [ -s "$config" ]; then
    regexes=$(awk '/path_regex:/ { sub(/.*path_regex:[[:space:]]*/, ""); sub(/[[:space:]]+#.*$/, ""); gsub(/^["\x27]|["\x27]$/, ""); if (NF) print }' "$config")
  fi
  staged=$(git diff --cached --name-only --diff-filter=ACM)
  [ -n "$staged" ] || {
    say "PASS no staged files"
    exit 0
  }
  tmp=$(mktemp)
  trap 'rm -f "$tmp"' EXIT INT TERM
  # Use a newline loop without subshell so $fail and $checked persist.
  old_ifs=$IFS
  IFS='
'
  for f in $staged; do
    IFS=$old_ifs
    case $f in
    *.dec.* | *.plain.*)
      say "FAIL $f: staged decrypted/plain file"
      fail=1
      checked=$((checked + 1))
      continue
      ;;
    esac
    matched=0
    if [ -n "$regexes" ]; then
      for rx in $regexes; do
        if printf '%s\n' "$f" | grep -Eq "$rx"; then
          matched=1
          break
        fi
      done
    fi
    if [ "$matched" -eq 1 ]; then
      git show ":$f" >"$tmp" || die "could not read staged blob :$f"
      check_content "$f" "$tmp"
    fi
  done
  IFS=$old_ifs
fi

if [ "$fail" -ne 0 ]; then
  die "SOPS cleartext check FAILED ($checked file(s) checked). Do not commit."
fi
say "PASS SOPS cleartext check ($checked file(s) checked)"
