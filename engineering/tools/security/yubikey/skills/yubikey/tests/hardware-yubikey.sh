#!/bin/sh
# Opt-in read-only hardware check against a plugged-in YubiKey.
# Ignored by default (exits 0 with SKIP) so CI and local offline rehearsals never touch hardware.
# Usage:
#   YKHK_ALLOW_HARDWARE_TESTS=1 sh tests/hardware-yubikey.sh
#   YKHK_ALLOW_HARDWARE_TESTS=1 YKHK_CHECK_OTP_SLOT2=1 sh tests/hardware-yubikey.sh
set -u
if [ "${YKHK_ALLOW_HARDWARE_TESTS:-0}" != 1 ]; then
  echo "SKIP hardware-yubikey: set YKHK_ALLOW_HARDWARE_TESTS=1 with one YubiKey plugged in"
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

if sh "$D/fw-check.sh"; then
  ok "firmware audit passed"
else
  bad "firmware audit failed"
  exit 1
fi

pgp=$(yk openpgp info 2>/dev/null </dev/null || true)
tries=$(printf '%s\n' "$pgp" | awk -F': *' '/tries remaining/ {printf "%s ", $2}')
if [ -n "$tries" ]; then
  ok "OpenPGP applet readable (tries remaining: $tries)"
else
  bad "could not read OpenPGP applet info"
fi

fido=$(yk fido info 2>/dev/null </dev/null || true)
if [ -n "$fido" ]; then
  ok "FIDO2 applet readable"
else
  bad "could not read FIDO2 applet info"
fi

if [ "${YKHK_CHECK_OTP_SLOT2:-0}" = 1 ]; then
  otp=$(yk otp info 2>/dev/null </dev/null || true)
  if printf '%s\n' "$otp" | grep -Eqi 'Slot 1:[[:space:]]*empty'; then
    ok "OTP Slot 1 empty"
  else
    bad "OTP Slot 1 is not empty"
  fi
  if printf '%s\n' "$otp" | grep -Eqi 'Slot 2:[[:space:]]*programmed'; then
    ok "OTP Slot 2 programmed"
  else
    bad "OTP Slot 2 is not programmed"
  fi
fi

if command -v ssh >/dev/null 2>&1 && ssh -Q kex 2>/dev/null | grep -qx 'mlkem768x25519-sha256'; then
  ok "OpenSSH supports hybrid PQ KEX (mlkem768x25519-sha256)"
else
  bad "OpenSSH lacks mlkem768x25519-sha256 (upgrade to OpenSSH 10.0+)"
fi

exit "$fail"
