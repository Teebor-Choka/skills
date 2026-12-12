#!/bin/sh
# Operator script: set up OpenBao transit mount, two aes256-gcm96 keys, and a least-privilege sops-user policy.
# Requires VAULT_ADDR (https:// unless SOPS_ALLOW_INSECURE_HTTP=1 for local dev tests). Never reads or logs tokens.
# Usage: sops-openbao-setup.sh [MOUNT [KEY1 [KEY2 [POLICY]]]]   (defaults: sops secrets secrets2 sops-user)
set -eu
# shellcheck disable=SC1091
. "$(dirname "$0")/lib.sh"

mount=${1:-sops}
key1=${2:-secrets}
key2=${3:-secrets2}
policy=${4:-sops-user}

addr=${VAULT_ADDR:-${BAO_ADDR-}}
[ -n "$addr" ] || die "VAULT_ADDR (or BAO_ADDR) must be set"
case $addr in
https://*) ;;
http://*)
  [ "${SOPS_ALLOW_INSECURE_HTTP:-0}" = 1 ] || die "VAULT_ADDR must use https:// (set SOPS_ALLOW_INSECURE_HTTP=1 only for local dev tests)"
  ;;
*) die "VAULT_ADDR must start with https:// (got: $addr)" ;;
esac

if [ "${SOPS_ASSUME_YES:-0}" != 1 ]; then
  confirm "Enable transit at '$mount', create aes256-gcm96 keys '$key1' and '$key2', and write policy '$policy' on $addr?" || die "stopped"
fi

# shellcheck disable=SC2016 # $m is a jq variable, not a shell expansion
if ! bao_bin secrets list -format=json 2>/dev/null | jq_bin -e --arg m "${mount}/" 'has($m)' >/dev/null 2>&1; then
  bao_bin secrets enable -path="$mount" transit >/dev/null || die "could not enable transit mount $mount"
fi

bao_bin write "$mount/keys/$key1" type=aes256-gcm96 >/dev/null || die "could not create key $key1"
bao_bin write "$mount/keys/$key2" type=aes256-gcm96 >/dev/null || die "could not create key $key2"

bao_bin policy write "$policy" - >/dev/null <<EOF
path "${mount}/encrypt/${key1}" { capabilities = ["update"] }
path "${mount}/decrypt/${key1}" { capabilities = ["update"] }
path "${mount}/encrypt/${key2}" { capabilities = ["update"] }
path "${mount}/decrypt/${key2}" { capabilities = ["update"] }
EOF

keys=$(bao_bin list -format=json "$mount/keys" | jq_bin -r 'join(" ")')
say "Transit mount '$mount' keys: $keys"
printf '%s\n' "$keys" | grep -qw "$key1" || die "key $key1 missing from $mount/keys"
printf '%s\n' "$keys" | grep -qw "$key2" || die "key $key2 missing from $mount/keys"
say "PASS OpenBao transit ready ($addr/v1/$mount/keys/$key1, $addr/v1/$mount/keys/$key2; policy $policy)"
