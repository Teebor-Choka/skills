#!/bin/sh
# Symmetrically encrypt an offline ML-DSA root key with AES-256 and run a blocking restore test.
# Usage: ca-backup-mldsa.sh ROOT_KEY_FILE DEST_GPG_FILE
# Pass CA_GPG_EXTRA only for automated non-interactive rehearsal tests.
set -eu
# shellcheck disable=SC1091
. "$(dirname "$0")/lib.sh"

src=${1-}
dest=${2-}
[ -n "$src" ] && [ -n "$dest" ] || die "usage: ca-backup-mldsa.sh ROOT_KEY_FILE DEST_GPG_FILE"
[ -s "$src" ] || die "source key missing or empty: $src"
[ ! -e "$dest" ] || die "refusing to overwrite existing backup: $dest"

# shellcheck disable=SC2086 # test hook for loopback passphrase in rehearsals
g() { gpg ${CA_GPG_EXTRA-} "$@"; }

work=$(mktemp -d)
chmod 700 "$work"
trap 'rm -rf "$work"' EXIT INT TERM

umask 077
mkdir -p "$(dirname "$dest")"
g --symmetric --cipher-algo AES256 --output "$work/backup.gpg" "$src" || die "AES-256 encryption failed"
[ -s "$work/backup.gpg" ] || die "encrypted backup is empty"

cp "$work/backup.gpg" "$dest" || die "failed to write $dest"
sync
cmp -s "$work/backup.gpg" "$dest" || die "backup file differs after copy: $dest"

# Blocking restore verification (no symmetric cache so the passphrase is checked).
g --no-symkey-cache --decrypt --output "$work/restored.key" "$dest" || die "restore test failed for $dest"
cmp -s "$src" "$work/restored.key" || die "restored key does not match original!"
say "PASS AES-256 backup written and restore-verified: $dest"
