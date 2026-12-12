#!/bin/sh
# Optional step B1b: program YubiKey OTP Slot 2 for KDBX 4 / KeePass Challenge-Response with --touch.
# Usage: b1b-vault-slot2.sh LABEL
# ykman prompts interactively for the 40-hex HMAC-SHA1 secret so the key NEVER passes through CLI argv (ps).
# Reads back `ykman otp info` to verify Slot 1 is empty and Slot 2 is programmed.
# shellcheck disable=SC1091
. "$(dirname "$0")/lib.sh"
need_init

label=${1-}
[ -n "$label" ] || die "usage: b1b-vault-slot2.sh LABEL"
role=$(label_role "$label")
[ -n "$role" ] || die "unknown label: $label"

if [ "$role" = root ]; then
  confirm "Key '$label' has role root. Normally daily/spare keys hold OTP Slot 2. Continue anyway?" || die "stopped"
fi

ask_card "$label"

info=$(yk otp info </dev/null 2>&1) || die "could not read OTP slot status"

if printf '%s\n' "$info" | grep -Eqi 'Slot 1:[[:space:]]*programmed'; then
  say "OTP Slot 1 on $label is programmed (factory Yubico OTP types stray strings on accidental touch)."
  if confirm "Delete OTP Slot 1 on $label before programming Slot 2?"; then
    yk otp delete 1 || die "failed to delete OTP Slot 1"
  elif [ "${YKHK_ALLOW_OTP_SLOT1:-0}" != 1 ]; then
    die "OTP Slot 1 is still programmed. Delete it or set YKHK_ALLOW_OTP_SLOT1=1 to override."
  fi
fi

if printf '%s\n' "$info" | grep -Eqi 'Slot 2:[[:space:]]*programmed'; then
  confirm "OTP Slot 2 on $label is ALREADY programmed. Overwrite it (irreversible)?" || die "stopped"
fi

say "Generate ONE 40-hex secret offline (openssl rand -hex 20), seal a paper + AES-256 backup,"
say "and enter that same secret into every daily and spare YubiKey when ykman prompts below."
say "The secret is NEVER passed on the command line; --touch is always enabled."
confirm "Program OTP Slot 2 (HMAC-SHA1 Challenge-Response with --touch) on $label now?" || die "stopped"

# Never pass the secret on argv: omit [KEY] so ykman prompts interactively on the terminal.
yk otp chalresp --touch 2 || die "ykman otp chalresp --touch 2 failed"

after=$(yk otp info </dev/null 2>&1) || die "could not read OTP slot status back"
say "$after"

if ! printf '%s\n' "$after" | grep -Eqi 'Slot 2:[[:space:]]*programmed'; then
  die "read-back failed: OTP Slot 2 does not report programmed on $label"
fi

if [ "${YKHK_ALLOW_OTP_SLOT1:-0}" != 1 ] && printf '%s\n' "$after" | grep -Eqi 'Slot 1:[[:space:]]*programmed'; then
  die "read-back failed: OTP Slot 1 is still programmed on $label"
fi

say "PASS $label: OTP Slot 2 programmed (--touch) and verified."
mark_done "B1b.$label"
