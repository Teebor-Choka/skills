#!/bin/sh
# Interactive user-terminal helper for age-plugin-yubikey (PIV slots).
# Checks plugin version (0.6.0+ hybrid PQ vs 0.5.x classical P-256) and prints the SOPS guidance.
# Usage: sops-yubikey-age-init.sh [--generate] [--slot SLOT] [--name NAME] [--serial SERIAL] [--identity-out FILE]
set -eu
# shellcheck disable=SC1091
. "$(dirname "$0")/lib.sh"

do_gen=0
slot=""
name=""
serial=""
id_out=""

while [ $# -gt 0 ]; do
  case $1 in
  --generate)
    do_gen=1
    shift
    ;;
  --slot)
    slot=${2-}
    shift 2
    ;;
  --name)
    name=${2-}
    shift 2
    ;;
  --serial)
    serial=${2-}
    shift 2
    ;;
  --identity-out)
    id_out=${2-}
    shift 2
    ;;
  *) die "unknown argument: $1" ;;
  esac
done

ver_line=$(age_yk_bin --version 2>/dev/null || die "age-plugin-yubikey failed")
ver=$(printf '%s\n' "$ver_line" | awk '{print $NF; exit}')
say "Detected: $ver_line"
if ver_ge "$ver" "0.6.0"; then
  say "Version $ver supports hybrid post-quantum PIV recipients (age1tagpq1...)."
  say "Note: verify touch-policy behavior for the PQ component on your key."
else
  say "WARNING: age-plugin-yubikey $ver produces classical P-256 PIV recipients (age1yubikey1...)."
  say "For Git-committed SOPS files, pair it with a PQ-safe group (OpenBao, GCP KMS, or age1pq1...) via shamir_threshold: 2."
fi

if [ "$do_gen" -eq 1 ]; then
  confirm "Generate a new age identity on the connected YubiKey PIV slot (requires PIN and touch)?" || die "stopped"
  set -- --generate --pin-policy once --touch-policy always
  [ -n "$slot" ] && set -- "$@" --slot "$slot"
  [ -n "$name" ] && set -- "$@" --name "$name"
  [ -n "$serial" ] && set -- "$@" --serial "$serial"
  age_yk_bin "$@"
fi

say ""
say "Connected YubiKey age recipients:"
if [ -n "$serial" ]; then
  age_yk_bin --list --serial "$serial"
else
  age_yk_bin --list
fi

if [ -n "$id_out" ]; then
  [ ! -e "$id_out" ] || die "refusing to overwrite existing identity file: $id_out"
  mkdir -p "$(dirname "$id_out")"
  umask 077
  if [ -n "$serial" ]; then
    age_yk_bin --identity --serial "$serial" >"$id_out"
  else
    age_yk_bin --identity >"$id_out"
  fi
  chmod 600 "$id_out"
  say "Wrote YubiKey identity stub (no private key material; references card slot) to $id_out."
fi
