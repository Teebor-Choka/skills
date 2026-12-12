#!/bin/sh
# B0, offline (Tails default; portable to disconnected Linux/macOS): make a RAM keyring and check tools.
# shellcheck disable=SC1091
. "$(dirname "$0")/lib.sh"
require_offline
command -v gpg >/dev/null 2>&1 || die "gpg not found"
command -v ykman >/dev/null 2>&1 || die "ykman not found. Unlock Persistent Storage with Additional Software on the Welcome Screen (or install yubikey-manager)."
if grep -qs '^ID=tails' /etc/os-release 2>/dev/null && [ "$(stat -f -c %T "${TMPDIR:-/tmp}" 2>/dev/null)" != tmpfs ]; then
  die "${TMPDIR:-/tmp} is not RAM-backed. Do not continue."
fi
[ ! -s "$YKHK_STATE/gnupghome" ] || die "a ceremony keyring exists ($(cat "$YKHK_STATE/gnupghome")). Continue from the next step."
d=$(mktemp -d)
chmod 700 "$d"
printf 'disable-ccid\n' >"$d/scdaemon.conf"
printf '%s\n' "$d" >"$YKHK_STATE/gnupghome"
say "RAM keyring: $d"
say "gpg:   $(gpg --version | head -n1)"
say "ykman: $(yk --version)"
mark_done B0
