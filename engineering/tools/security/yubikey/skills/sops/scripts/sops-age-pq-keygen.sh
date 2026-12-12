#!/bin/sh
# Generate a hybrid post-quantum age key (ML-KEM-768 + X25519, age1pq1...) with mode 0600.
# Refuses to overwrite an existing key file. Prints ONLY the public recipient, never the private key.
# Usage: sops-age-pq-keygen.sh OUTPUT_KEY_FILE
set -eu
# shellcheck disable=SC1091
. "$(dirname "$0")/lib.sh"

out=${1-}
[ -n "$out" ] || die "usage: sops-age-pq-keygen.sh OUTPUT_KEY_FILE"
[ ! -e "$out" ] || die "refusing to overwrite existing key file: $out"

dir=$(dirname "$out")
mkdir -p "$dir"
chmod 700 "$dir" 2>/dev/null || true

umask 077
tmpd=$(mktemp -d "$dir/.age-pq.XXXXXX")
chmod 700 "$tmpd"
trap 'rm -rf "$tmpd"' EXIT INT TERM
tmp="$tmpd/key.txt"

age_keygen_bin -pq -o "$tmp" >/dev/null 2>&1 || die "age-keygen -pq failed (needs age 1.3.0 or later)"
pub=$(awk '/^# public key:/ {print $NF; exit}' "$tmp")
case $pub in
age1pq1*) ;;
*) die "generated key is not a post-quantum age1pq1 recipient (got: ${pub:-empty})" ;;
esac

chmod 600 "$tmp"
mv "$tmp" "$out"
rm -rf "$tmpd"
trap - EXIT INT TERM

say "Wrote post-quantum age identity to $out (mode 0600; keep it private)."
say "Public recipient: $pub"
