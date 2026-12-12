#!/bin/sh
# Read-only verification of an offline CA chain (root, intermediate, optional leaf, optional SHA256SUMS).
# Checks: root CA:TRUE pathlen:1, intermediate CA:TRUE pathlen:0 + Name Constraints, openssl verify chain.
# Usage: ca-verify-chain.sh ROOT_CRT INT_CRT [LEAF_CRT [SHA256SUMS]]
set -eu
# shellcheck disable=SC1091
. "$(dirname "$0")/lib.sh"

root=${1-}
inter=${2-}
leaf=${3-}
sums=${4-}
[ -n "$root" ] && [ -n "$inter" ] || die "usage: ca-verify-chain.sh ROOT_CRT INT_CRT [LEAF_CRT [SHA256SUMS]]"
[ -s "$root" ] || die "root cert missing: $root"
[ -s "$inter" ] || die "intermediate cert missing: $inter"

fail=0
ok() { say "PASS $1"; }
bad() {
  say "FAIL $1"
  fail=1
}

root_bc=$(openssl x509 -in "$root" -noout -ext basicConstraints 2>/dev/null || true)
if printf '%s\n' "$root_bc" | grep -q 'CA:TRUE' && printf '%s\n' "$root_bc" | grep -q 'pathlen:1'; then
  ok "root basicConstraints: CA:TRUE, pathlen:1"
else
  bad "root basicConstraints missing CA:TRUE or pathlen:1"
fi

int_bc=$(openssl x509 -in "$inter" -noout -ext basicConstraints 2>/dev/null || true)
if printf '%s\n' "$int_bc" | grep -q 'CA:TRUE' && printf '%s\n' "$int_bc" | grep -q 'pathlen:0'; then
  ok "intermediate basicConstraints: CA:TRUE, pathlen:0"
else
  bad "intermediate basicConstraints missing CA:TRUE or pathlen:0"
fi

int_nc=$(openssl x509 -in "$inter" -noout -ext nameConstraints 2>/dev/null || true)
if printf '%s\n' "$int_nc" | grep -q 'Permitted:' && printf '%s\n' "$int_nc" | grep -q 'Excluded:'; then
  ok "intermediate has Permitted DNS and Excluded IP nameConstraints"
else
  bad "intermediate missing expected nameConstraints"
fi

if openssl verify -CAfile "$root" "$inter" >/dev/null 2>&1; then
  ok "intermediate verifies against root"
else
  bad "intermediate failed verification against root"
fi

if [ -n "$leaf" ]; then
  if [ -s "$leaf" ] && openssl verify -CAfile "$root" -untrusted "$inter" "$leaf" >/dev/null 2>&1; then
    ok "leaf $leaf verifies against chain"
  else
    bad "leaf $leaf failed chain verification"
  fi
fi

if [ -n "$sums" ]; then
  sdir=$(dirname "$sums")
  sbase=$(basename "$sums")
  if (cd "$sdir" && sha -c "$sbase" >/dev/null 2>&1); then
    ok "SHA256SUMS verified"
  else
    bad "SHA256SUMS check failed"
  fi
fi

exit "$fail"
