#!/bin/sh
# B7: touch policy, and PIN-once for signatures, on one key.
# Usage: b7-touch.sh [--post-ai] LABEL
# Default daily policy (Option B): sig=Cached, enc=Off, aut=Off, signature-policy=Once.
# Post-AI policy (--post-ai or YKHK_POST_AI=1): sig=On, enc=On, aut=Off, signature-policy=Once.
# ykman prompts for the Admin PIN on the terminal itself so the PIN never passes through argv (ps).
# The result is read back from the card, and the step fails on any mismatch.
# shellcheck disable=SC1091
. "$(dirname "$0")/lib.sh"
need_init

post_ai=${YKHK_POST_AI:-0}
while [ $# -gt 0 ]; do
  case $1 in
  --post-ai)
    post_ai=1
    shift
    ;;
  --)
    shift
    break
    ;;
  -*)
    die "unknown option: $1 (usage: b7-touch.sh [--post-ai] LABEL)"
    ;;
  *) break ;;
  esac
done

label=${1-}
[ -n "$label" ] || die "usage: b7-touch.sh [--post-ai] LABEL"
role=$(label_role "$label")
[ -n "$role" ] || die "unknown label: $label"
ask_card "$label"
say "ykman will prompt for the Admin PIN of the $label key."
if [ "$role" = root ]; then
  yk openpgp keys set-touch sig on || die "set-touch sig failed"
elif [ "$post_ai" = 1 ]; then
  yk openpgp keys set-touch sig on || die "set-touch sig failed"
  yk openpgp keys set-touch enc on || die "set-touch enc failed"
  yk openpgp keys set-touch aut off || die "set-touch aut failed"
  yk openpgp access set-signature-policy once || die "set-signature-policy failed"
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
  want_pol="Cached Off Off "
  [ "$post_ai" = 1 ] && want_pol="On On Off "
  [ "$pol" = "$want_pol" ] || die "daily touch policy is not ${want_pol% } (read: $pol)"
  [ "$sigpin" = Once ] || die "signature PIN policy is not Once (read: $sigpin)"
fi
mark_done "B7.$label"
