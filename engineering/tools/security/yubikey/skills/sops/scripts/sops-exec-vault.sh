#!/bin/sh
# Run a single sops command with SOPS_AGE_KEY loaded ephemerally from a password vault.
# Never writes the private key to disk, never prints the key, and refuses non-sops commands.
# Usage:
#   sops-exec-vault.sh --provider keepassxc --db VAULT.kdbx --entry ENTRY [--attr Password] [--yubikey SLOT] [--key-file PATH] -- sops [ARGS...]
#   sops-exec-vault.sh --provider bitwarden --item ITEM [--field FIELD] -- sops [ARGS...]
set -u
set +x # never trace secret values even if caller ran sh -x
# shellcheck disable=SC1091
. "$(dirname "$0")/lib.sh"

provider=""
db=""
entry=""
attr="Password"
yubikey=""
key_file=""
item=""
field=""

usage() {
  die "usage: sops-exec-vault.sh --provider keepassxc --db PATH --entry NAME [--attr ATTR] [--yubikey SLOT] [--key-file PATH] -- sops [ARGS...] | --provider bitwarden --item ITEM [--field FIELD] -- sops [ARGS...]"
}

while [ $# -gt 0 ]; do
  case $1 in
  --provider)
    provider=${2-}
    shift 2
    ;;
  --db)
    db=${2-}
    shift 2
    ;;
  --entry)
    entry=${2-}
    shift 2
    ;;
  --attr)
    attr=${2-}
    shift 2
    ;;
  --yubikey)
    yubikey=${2-}
    shift 2
    ;;
  --key-file)
    key_file=${2-}
    shift 2
    ;;
  --item)
    item=${2-}
    shift 2
    ;;
  --field)
    field=${2-}
    shift 2
    ;;
  --)
    shift
    break
    ;;
  *)
    usage
    ;;
  esac
done

[ $# -ge 1 ] || usage
cmd_base=$(basename "$1")
[ "$cmd_base" = "sops" ] || die "refusing to expose SOPS_AGE_KEY to '$1': only 'sops' is permitted after --"

fetch_keepassxc() {
  set -- show -s -a "$attr"
  [ -n "$yubikey" ] && set -- "$@" -y "$yubikey"
  [ -n "$key_file" ] && set -- "$@" -k "$key_file"
  keepassxc-cli "$@" "$db" "$entry"
}

fetch_bitwarden() {
  if [ -n "$field" ]; then
    # shellcheck disable=SC2016 # $f is a jq --arg variable, not a shell expansion
    bw get item "$item" | jq_bin -r --arg f "$field" '.fields[]? | select(.name == $f) | .value'
  else
    bw get notes "$item"
  fi
}

raw=""
case $provider in
keepassxc)
  [ -n "$db" ] && [ -n "$entry" ] || usage
  [ -r "$db" ] || die "KeePass database not readable: $db"
  command -v keepassxc-cli >/dev/null 2>&1 || die "keepassxc-cli not found in PATH"
  raw=$(fetch_keepassxc) || die "keepassxc-cli failed to read entry '$entry'"
  ;;
bitwarden)
  [ -n "$item" ] || usage
  command -v bw >/dev/null 2>&1 || die "bw (Bitwarden CLI) not found in PATH"
  raw=$(fetch_bitwarden) || die "bw failed to read item '$item'"
  ;;
*)
  usage
  ;;
esac

# Extract only AGE-SECRET-KEY-* line(s) (ignores comment/blank lines if a full keys.txt block is stored in notes).
# Never echo or print $raw or $age_key on any path.
age_key=$(printf '%s\n' "$raw" | awk '/^AGE-SECRET-KEY-/ {print}')
unset raw

if [ -z "$age_key" ]; then
  unset age_key
  die "vault entry did not contain a valid AGE-SECRET-KEY- line"
fi

rc=0
# Run sops in a subshell with SOPS_AGE_KEY bound only for this command; never touch disk.
SOPS_AGE_KEY="$age_key" "$@" || rc=$?
unset age_key
exit "$rc"
