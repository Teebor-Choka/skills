#!/bin/sh
# Opt-in read-only hardware check for YubiKey-backed SOPS prerequisites.
# Ignored by default (exits 0 with SKIP) so CI and offline tests never touch hardware.
# Usage: YKHK_ALLOW_HARDWARE_TESTS=1 sh tests/hardware-sops-yubikey.sh
set -u
if [ "${YKHK_ALLOW_HARDWARE_TESTS:-0}" != 1 ]; then
  echo "SKIP hardware-sops-yubikey: set YKHK_ALLOW_HARDWARE_TESTS=1 with a YubiKey plugged in"
  exit 0
fi

D=$(cd "$(dirname "$0")/../scripts" && pwd)
# shellcheck disable=SC1091
. "$D/lib.sh"

fail=0
ok() { say "PASS $1"; }
bad() {
  say "FAIL $1"
  fail=1
}

serials=$(yk_bin list --serials 2>/dev/null </dev/null || true)
n=$(printf '%s' "$serials" | grep -c .)
if [ "$n" -eq 1 ]; then
  ok "connected YubiKey serial: $serials"
else
  bad "expected 1 connected YubiKey, found $n"
  exit 1
fi

sver=$(sops_bin --version 2>/dev/null | head -n1 || true)
if [ -n "$sver" ]; then ok "sops available: $sver"; else bad "sops not available"; fi

aver=$(age_bin --version 2>/dev/null || true)
if [ -n "$aver" ]; then ok "age available: $aver"; else bad "age not available"; fi

if command -v age-plugin-yubikey >/dev/null 2>&1; then
  yver=$(age-plugin-yubikey --version 2>/dev/null || true)
  ok "age-plugin-yubikey available: $yver"
  recs=$(age-plugin-yubikey --list 2>/dev/null || true)
  if [ -n "$recs" ]; then
    ok "age-plugin-yubikey recipients found on card"
  else
    say "INFO no age-plugin-yubikey PIV recipients provisioned on this card yet"
  fi
else
  say "INFO age-plugin-yubikey not on PATH (install or use nix shell nixpkgs#age-plugin-yubikey)"
fi

if command -v gpg >/dev/null 2>&1; then
  enc_fpr=$(gpg --card-status --with-colons 2>/dev/null | awk -F: '/^fpr:/ {print $3; exit}')
  if [ -n "$enc_fpr" ]; then
    ok "OpenPGP encryption subkey present on card: $enc_fpr"
  else
    say "INFO no OpenPGP encryption subkey on this card"
  fi
fi

exit "$fail"
