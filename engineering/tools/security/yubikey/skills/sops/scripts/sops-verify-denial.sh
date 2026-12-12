#!/bin/sh
# Revocation denial check: prove the current credential CANNOT decrypt a SOPS file.
# Exits 0 ONLY when `sops --decrypt` fails (permission denied / no valid key); exits 1 if it decrypts!
# Never prints decrypted output (stdout redirected to /dev/null).
# Usage: sops-verify-denial.sh ENCRYPTED_FILE
set -eu
# shellcheck disable=SC1091
. "$(dirname "$0")/lib.sh"

target=${1-}
[ -n "$target" ] || die "usage: sops-verify-denial.sh ENCRYPTED_FILE"
[ -s "$target" ] || die "file missing or empty: $target"

err=$(sops_bin --decrypt "$target" 2>&1 >/dev/null) && {
  die "FAIL revocation check: decryption SUCCEEDED for $target (access is still live!)"
}

say "PASS denial verified: decryption failed for $target"
first_line=$(printf '%s\n' "$err" | head -n 1)
[ -n "$first_line" ] && say "  error: $first_line"
exit 0
