#!/bin/sh
# Create a new SOPS-encrypted file from stdin without ever writing cleartext to disk.
# Uses /dev/stdin (required by SOPS 3.13+). Refuses to overwrite an existing target.
# Usage: printf 'key: value\n' | sops-encrypt-new.sh TARGET_FILE [--type yaml|json|dotenv|ini]
set -eu
# shellcheck disable=SC1091
. "$(dirname "$0")/lib.sh"

target=${1-}
[ -n "$target" ] || die "usage: printf '{}\\n' | sops-encrypt-new.sh TARGET_FILE [--type yaml|json|dotenv|ini]"
shift

ftype=""
while [ $# -gt 0 ]; do
  case $1 in
  --type)
    ftype=${2-}
    shift 2
    ;;
  *) die "unknown argument: $1" ;;
  esac
done

[ ! -e "$target" ] || die "target already exists: $target (edit in place with: sops $target)"

if [ -z "$ftype" ]; then
  case $target in
  *.yaml | *.yml) ftype=yaml ;;
  *.json) ftype=json ;;
  *.env) ftype=dotenv ;;
  *.ini) ftype=ini ;;
  *) ftype=yaml ;;
  esac
fi

dir=$(dirname "$target")
mkdir -p "$dir"
umask 077
tmp=$(mktemp "$dir/.sops-enc.XXXXXX")
trap 'rm -f "$tmp"' EXIT INT TERM

if sops_bin --encrypt --input-type "$ftype" --output-type "$ftype" \
  --filename-override "$target" /dev/stdin >"$tmp"; then
  [ -s "$tmp" ] || die "SOPS produced empty output; $target was not created"
  grep -q 'sops' "$tmp" || die "encrypted output lacks sops metadata block; $target was not created"
  chmod 644 "$tmp"
  mv "$tmp" "$target"
  trap - EXIT INT TERM
  say "Created encrypted file: $target"
else
  die "SOPS encryption failed; $target was not created"
fi
