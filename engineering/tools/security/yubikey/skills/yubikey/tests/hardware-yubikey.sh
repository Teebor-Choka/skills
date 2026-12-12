#!/bin/sh
# Opt-in read-only hardware check against a plugged-in YubiKey.
# Ignored by default (exits 0 with SKIP) so CI and local offline rehearsals never touch hardware.
# Usage: YKHK_ALLOW_HARDWARE_TESTS=1 sh tests/hardware-yubikey.sh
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

serials=$(yk list --serials 2>/dev/null </dev/null || true)
n=$(printf '%s' "$serials" | grep -c .)
if [ "$n" -eq 1 ]; then
  ok "exactly one YubiKey connected (serial $serials)"
else
  bad "expected 1 YubiKey connected, found $n"
  exit 1
fi

fw=$(yk info 2>/dev/null </dev/null | awk -F': *' '/Firmware version/ {print $2; exit}')
if [ -n "$fw" ] && ver_ge "$fw" "$YKHK_MIN_FW"; then
  ok "firmware $fw >= $YKHK_MIN_FW"
else
  bad "firmware '${fw:-unknown}' is below $YKHK_MIN_FW"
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

if command -v ssh >/dev/null 2>&1 && ssh -Q kex 2>/dev/null | grep -qx 'mlkem768x25519-sha256'; then
  ok "OpenSSH supports hybrid PQ KEX (mlkem768x25519-sha256)"
else
  bad "OpenSSH lacks mlkem768x25519-sha256 (upgrade to OpenSSH 10.0+)"
fi

exit "$fail"
