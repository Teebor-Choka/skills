#!/bin/sh
# Opt-in read-only hardware check for YubiKey PIV CA readiness (firmware >= 5.7.4, PIV info, slot 9c check).
# Ignored by default (exits 0 with SKIP) so CI and offline tests never touch hardware.
# Usage: YKHK_ALLOW_HARDWARE_TESTS=1 sh tests/hardware-piv-ca.sh
set -u
if [ "${YKHK_ALLOW_HARDWARE_TESTS:-0}" != 1 ]; then
  echo "SKIP hardware-piv-ca: set YKHK_ALLOW_HARDWARE_TESTS=1 with one YubiKey plugged in"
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
if [ -n "$fw" ] && ver_ge "$fw" "$CA_MIN_FW"; then
  ok "firmware $fw >= $CA_MIN_FW"
else
  bad "firmware '${fw:-unknown}' is below $CA_MIN_FW"
fi

piv=$(yk piv info 2>/dev/null </dev/null || true)
if [ -n "$piv" ]; then
  ok "PIV applet readable"
  if printf '%s\n' "$piv" | grep -qi 'Slot 9c'; then
    say "INFO PIV slot 9c currently holds a certificate (verify before importing)"
  else
    ok "PIV slot 9c is currently empty"
  fi
else
  bad "could not read PIV applet info"
fi

sh "$D/ca-check-env.sh" --mode both || fail=1
exit "$fail"
