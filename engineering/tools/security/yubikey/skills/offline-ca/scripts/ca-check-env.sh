#!/bin/sh
# Read-only environment check for an offline CA ceremony (Path A: p384 on YubiKey PIV, Path B: mldsa87).
# Usage: ca-check-env.sh [--require-offline] [--mode p384|mldsa87|both]
set -eu
# shellcheck disable=SC1091
. "$(dirname "$0")/lib.sh"

req_offline=0
mode="both"

while [ $# -gt 0 ]; do
  case $1 in
  --require-offline)
    req_offline=1
    shift
    ;;
  --mode)
    mode=${2-}
    shift 2
    ;;
  *) die "unknown argument: $1" ;;
  esac
done

case $mode in p384 | mldsa87 | both) ;; *) die "mode must be p384, mldsa87, or both" ;; esac

if [ "$req_offline" -eq 1 ]; then
  require_offline
  say "PASS offline check (no default route)"
fi

command -v openssl >/dev/null 2>&1 || die "openssl not found"
ossl_ver=$(openssl version)
if printf '%s\n' "$ossl_ver" | grep -qi 'LibreSSL'; then
  die "found $ossl_ver (macOS LibreSSL lacks -ext and ML-DSA); put OpenSSL 3.5+ ahead of /usr/bin (e.g. nix shell nixpkgs#openssl)"
fi
say "PASS openssl: $ossl_ver"

if [ "$mode" = "mldsa87" ] || [ "$mode" = "both" ]; then
  sigs=$(openssl list -signature-algorithms 2>/dev/null || true)
  printf '%s\n' "$sigs" | grep -qi 'ML-DSA-87' || die "OpenSSL lacks ML-DSA-87 support (needs OpenSSL 3.5+)"
  printf '%s\n' "$sigs" | grep -qi 'ML-DSA-65' || die "OpenSSL lacks ML-DSA-65 support (needs OpenSSL 3.5+)"
  say "PASS OpenSSL supports ML-DSA-87 and ML-DSA-65 (FIPS 204)"
fi

if [ "$mode" = "p384" ] || [ "$mode" = "both" ]; then
  command -v ykman >/dev/null 2>&1 || die "ykman not found"
  say "PASS ykman: $(yk --version)"
  yk piv keys import --help 2>/dev/null | grep -q -- '--pin-policy' || die "ykman piv keys import lacks --pin-policy"
  yk piv keys import --help 2>/dev/null | grep -q -- '--touch-policy' || die "ykman piv keys import lacks --touch-policy"
  yk piv certificates import --help 2>/dev/null | grep -q -- '--verify' || die "ykman piv certificates import lacks --verify (required before destroying root.key)"
  say "PASS ykman PIV supports --pin-policy, --touch-policy, and --verify"
fi
