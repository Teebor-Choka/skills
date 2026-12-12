#!/bin/sh
# Daily machine, read-only, no PIN: check the one plugged-in key against the plan and the ceremony record.
# Usage: c-check.sh [--post-ai] [--check-otp-slot2] [RECORD]
#   Default RECORD: /Volumes/PUBLIC/ceremony-record.txt. Exit 1 on any FAIL.
#   --post-ai (or YKHK_POST_AI=1): require daily touch policy "On On Off" instead of "Cached Off Off".
#   --check-otp-slot2 (or YKHK_CHECK_OTP_SLOT2=1): verify OTP Slot 1 empty and Slot 2 programmed.
# A daily key needs a card(label) line in the record, so plug in the PUBLIC stick or pass a copy. The card must also hold
# subkeys of the key imported by c-import.sh, so run that first.
# shellcheck disable=SC1091
. "$(dirname "$0")/lib.sh"
need_init

post_ai=${YKHK_POST_AI:-0}
check_otp=${YKHK_CHECK_OTP_SLOT2:-0}
while [ $# -gt 0 ]; do
  case $1 in
  --post-ai)
    post_ai=1
    shift
    ;;
  --check-otp-slot2)
    check_otp=1
    shift
    ;;
  --)
    shift
    break
    ;;
  -*)
    die "unknown option: $1 (usage: c-check.sh [--post-ai] [--check-otp-slot2] [RECORD])"
    ;;
  *) break ;;
  esac
done

rec=${1:-$(default_mount PUBLIC)/ceremony-record.txt}
serials=$(yk list --serials 2>/dev/null </dev/null)
n=$(printf '%s' "$serials" | grep -c .)
[ "$n" -eq 1 ] || die "found $n YubiKeys. Plug in exactly one."
label=$(awk -F'\t' -v s="$serials" '$4==s {print $3}' "$YKHK_STATE/devices.tsv")
[ -n "$label" ] || die "serial $serials is not in devices.tsv"
role=$(label_role "$label")
fail=0
chk() { if [ "$2" = "$3" ]; then say "PASS $1: $3"; else
  say "FAIL $1: got '$3', want '$2'"
  fail=1
fi; }
info=$(yk openpgp info </dev/null 2>&1)
tries=$(printf '%s\n' "$info" | awk -F': *' '/tries remaining/ {printf "%s ", $2}')
chk "PIN counters (user reset admin)" "3 3 3 " "$tries"
pol=$(printf '%s\n' "$info" | awk '/Touch policy:/ {printf "%s ", $3}')
if [ "$role" = root ]; then
  chk "signature touch" On "$(printf '%s' "$pol" | awk '{print $1}')"
else
  want_pol="Cached Off Off "
  [ "$post_ai" = 1 ] && want_pol="On On Off "
  chk "touch policy (sig enc aut)" "$want_pol" "$pol"
  chk "signature PIN" Once "$(printf '%s\n' "$info" | awk -F': *' '/Require PIN for signature/ {print $2}')"
  fi_info=$(yk fido info </dev/null 2>&1)
  chk "FIDO2 PIN attempts" 8 "$(printf '%s\n' "$fi_info" | awk '/^PIN:/ {print $2}')"
  free=$(printf '%s\n' "$fi_info" | awk '/Credential storage remaining/ {print $NF}')
  case $free in '' | *[!0-9]*) free=100 ;; esac
  if [ "$free" -lt 100 ]; then
    say "PASS FIDO2 credential stored (storage free: $free)"
  else
    say "FAIL no FIDO2 credential stored"
    fail=1
  fi
  if [ "$check_otp" = 1 ]; then
    otp_info=$(yk otp info </dev/null 2>&1 || true)
    if printf '%s\n' "$otp_info" | grep -Eqi 'Slot 1:[[:space:]]*empty'; then
      say "PASS OTP Slot 1: empty"
    else
      say "FAIL OTP Slot 1 is not empty"
      fail=1
    fi
    if printf '%s\n' "$otp_info" | grep -Eqi 'Slot 2:[[:space:]]*programmed'; then
      say "PASS OTP Slot 2: programmed"
    else
      say "FAIL OTP Slot 2 is not programmed"
      fail=1
    fi
  fi
  if command -v ssh >/dev/null 2>&1; then
    if ssh -Q kex 2>/dev/null | grep -qx 'mlkem768x25519-sha256'; then
      say "PASS OpenSSH hybrid PQ KEX: mlkem768x25519-sha256"
    elif [ "${YKHK_REQUIRE_PQ_KEX:-0}" = 1 ]; then
      say "FAIL OpenSSH lacks mlkem768x25519-sha256 (upgrade to OpenSSH 10.0+)"
      fail=1
    else
      say "WARN OpenSSH lacks mlkem768x25519-sha256 (upgrade to OpenSSH 10.0+)"
    fi
  fi
  # An installed SSH key must be a FIDO2 key. A plain software key swapped in for a handle is not one.
  sshpub="$HOME/.ssh/id_ed25519_sk_$label.pub"
  if [ -f "$sshpub" ]; then
    sshl=$(ssh-keygen -l -f "$sshpub" 2>/dev/null)
    case $sshl in
    *"(ED25519-SK)") say "PASS SSH key $label is a FIDO2 key: $(printf '%s' "$sshl" | awk '{print $2}')" ;;
    *)
      say "FAIL SSH key $label is not an ED25519-SK key: ${sshl:-unreadable}"
      fail=1
      ;;
    esac
  else
    say "SKIP no SSH key $sshpub installed yet"
  fi
  # The record must vouch for this card. A missing record or card line fails: it must not read as a pass.
  want=$(awk -v l="$label" '$1=="card(" l "):" {print $2, $3, $4}' "$rec" 2>/dev/null)
  if [ -n "$want" ]; then
    cf=$(card_fprs)
    got=$(printf '%s\n' "$cf" | tr '\n' ' ' | sed 's/ $//')
    chk "card subkeys match the record" "$want" "$got"
    # The record sits on the writable stick, so it cannot vouch alone. The card must also hold subkeys of the key that
    # c-import.sh imported under your paper fingerprint, which is the only key with ultimate trust that the record names.
    primary=$(awk '/^primary:/ {print $2; exit}' "$rec")
    if [ -n "$primary" ] && gpg --export-ownertrust 2>/dev/null | grep -q "^$primary:6:"; then
      keyset=$(gpg --with-colons --list-keys --with-subkey-fingerprints "$primary" 2>/dev/null | awk -F: '/^sub:/ {s=1; next} /^fpr:/ && s {print $10; s=0}')
      inkeys=yes
      [ "$(printf '%s\n' "$cf" | grep -c .)" -eq 3 ] || inkeys=no
      for f in $cf; do printf '%s\n' "$keyset" | grep -qx "$f" || inkeys=no; done
      chk "card subkeys belong to the imported identity" yes "$inkeys"
    else
      say "FAIL the record's primary key is not imported and trusted on this machine: run c-import.sh with your paper fingerprint first"
      fail=1
    fi
  else
    say "FAIL no card($label) line in $rec: the record cannot vouch for this key"
    fail=1
  fi
fi
if [ "$fail" -eq 0 ]; then
  say "$label (serial $serials): all checks passed"
else
  say "$label (serial $serials): FAILED"
  exit 1
fi
