#!/bin/sh
# Read-only verification of an intermediate CA Certificate Signing Request (CSR).
# Usage: ca-check-csr.sh CSR_FILE
set -eu
# shellcheck disable=SC1091
. "$(dirname "$0")/lib.sh"

csr=${1-}
[ -n "$csr" ] || die "usage: ca-check-csr.sh CSR_FILE"
[ -s "$csr" ] || die "CSR missing or empty: $csr"

out=$(openssl req -in "$csr" -noout -verify -subject 2>&1) || die "CSR verification failed: $out"
printf '%s\n' "$out" | grep -qi 'verify OK' || die "CSR did not report verify OK: $out"
algo=$(openssl req -in "$csr" -noout -text 2>/dev/null | awk -F': *' '/Public Key Algorithm:/ {print $2; exit}')
say "PASS CSR verified: $csr"
say "  $(printf '%s\n' "$out" | grep '^subject=' || true)"
say "  Public Key Algorithm: ${algo:-unknown}"
