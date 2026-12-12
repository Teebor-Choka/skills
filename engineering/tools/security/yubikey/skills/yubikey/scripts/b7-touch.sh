#!/bin/sh
# B7: touch policy, and PIN-once for signatures, on one key. Usage: b7-touch.sh LABEL
# ykman prompts for the Admin PIN on the terminal itself so the PIN never passes through argv (ps).
# The result is read back from the card, and the step fails on any mismatch.
. "$(dirname "$0")/lib.sh"
need_init
label=${1-}
[ -n "$label" ] || die "usage: b7-touch.sh LABEL"
role=$(label_role "$label")
[ -n "$role" ] || die "unknown label: $label"
ask_card "$label"
say "ykman will prompt for the Admin PIN of the $label key."
if [ "$role" = root ]; then
  yk openpgp keys set-touch sig on || die "set-touch sig failed"
else
  yk openpgp keys set-touch sig cached || die "set-touch sig failed"
  yk openpgp keys set-touch enc off || die "set-touch enc failed"
  yk openpgp keys set-touch aut off || die "set-touch aut failed"
  yk openpgp access set-signature-policy once || die "set-signature-policy failed"
fi
info=$(yk openpgp info </dev/null 2>&1) || die "could not read the card back"
pol=$(printf '%s\n' "$info" | awk '/Touch policy:/ {printf "%s ", $3}')
sigpin=$(printf '%s\n' "$info" | awk -F': *' '/Require PIN for signature/ {print $2}')
say "Touch policy (sig enc aut): $pol"
say "Signature PIN: $sigpin"
if [ "$role" = root ]; then
  case $pol in "On "*) ;; *) die "root signature touch policy is not On (read: $pol)" ;; esac
else
  [ "$pol" = "Cached Off Off " ] || die "daily touch policy is not Cached Off Off (read: $pol)"
  [ "$sigpin" = Once ] || die "signature PIN policy is not Once (read: $sigpin)"
fi
mark_done "B7.$label"
