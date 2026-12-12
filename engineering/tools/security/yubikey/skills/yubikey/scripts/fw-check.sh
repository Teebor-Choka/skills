#!/bin/sh
# Read-only, non-interactive, no PIN: audit the plugged-in YubiKey firmware against the security floor.
# Usage: fw-check.sh
# Does not require devices.tsv. Exits 0 on firmware >= 5.7.4, exits 1 below 5.7.4 or on read error.
# shellcheck disable=SC1091
. "$(dirname "$0")/lib.sh"

serials=$(yk list --serials 2>/dev/null </dev/null || true)
n=$(printf '%s' "$serials" | grep -c .)
[ "$n" -eq 1 ] || die "found $n YubiKeys. Plug in exactly one."

fw=$(yk info 2>/dev/null </dev/null | awk -F': *' '/Firmware version/ {print $2; exit}')
[ -n "$fw" ] || die "could not read firmware version for serial $serials"

say "Serial:   $serials"
say "Firmware: $fw"

if ! ver_ge "$fw" 5.7.0; then
  say "FAIL firmware $fw is below 5.7.0 (affected by YSA-2024-03 EUCLEAK and YSA-2025-02)."
  say "YubiKey firmware is immutable and cannot be updated in the field. Replace the key (references/firmware-upgrade.md)."
  exit 1
fi

if ! ver_ge "$fw" "$YKHK_MIN_FW"; then
  say "FAIL firmware $fw is below $YKHK_MIN_FW (affected by YSA-2025-02 FIDO CTAP2 non-conformance)."
  say "YubiKey firmware is immutable and cannot be updated in the field. Replace the key (references/firmware-upgrade.md)."
  exit 1
fi

if ver_ge "$fw" 5.8.0; then
  say "PASS firmware $fw >= $YKHK_MIN_FW (5.8+ line; classical ECC/RSA only; future PQC hardware requires identity migration)."
else
  say "PASS firmware $fw >= $YKHK_MIN_FW (note: 5.8+ adds CTAP 2.3 HITL; future PQC hardware requires identity migration)."
fi
exit 0
