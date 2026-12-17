#!/bin/sh
# Generate a post-quantum-safe .sops.yaml and validate it before writing.
# Usage:
#   sops-config-init.sh --mode MODE [OPTIONS]
# Modes:
#   openbao | gcp-kms | age-pq |
#   shamir-openbao-pgp | shamir-openbao-yubikey |
#   shamir-agepq-pgp | shamir-agepq-yubikey |
#   shamir-gcp-pgp | shamir-gcp-yubikey |
#   yubikey   (standalone, CLASSICAL P-256: AI-safe but NOT post-quantum; needs --accept-hndl-risk)
# Options:
#   --output FILE           (default: .sops.yaml)
#   --path-regex REGEX      (default: ^secrets/.*\.ya?ml$)
#   --openbao-uri URI       (repeatable)
#   --gcp-kms RESOURCE_ID   (repeatable)
#   --age-pq RECIPIENT      (repeatable; age1pq1... or age1tagpq1...)
#   --yubikey-age RECIPIENT (repeatable; age1yubikey1... or age1tagpq1...)
#   --pgp FINGERPRINT       (repeatable; 40-hex OpenPGP fingerprint)
#   --accept-hndl-risk      required by --mode yubikey: the committed ciphertext is harvest-now-decrypt-later exposed
#   --force                 overwrite existing output file
set -eu
D=$(cd "$(dirname "$0")" && pwd)
# shellcheck disable=SC1091
. "$D/lib.sh"

mode=""
output=".sops.yaml"
path_regex='^secrets/.*\.ya?ml$'
force=0
openbao_uris=""
gcp_uris=""
age_pq_keys=""
yk_age_keys=""
pgp_fprs=""
accept_hndl=0

append_line() {
  if [ -z "$1" ]; then printf '%s' "$2"; else printf '%s\n%s' "$1" "$2"; fi
}

while [ $# -gt 0 ]; do
  case $1 in
  --mode)
    mode=${2-}
    shift 2
    ;;
  --output)
    output=${2-}
    shift 2
    ;;
  --path-regex)
    path_regex=${2-}
    shift 2
    ;;
  --openbao-uri)
    openbao_uris=$(append_line "$openbao_uris" "${2-}")
    shift 2
    ;;
  --gcp-kms)
    gcp_uris=$(append_line "$gcp_uris" "${2-}")
    shift 2
    ;;
  --age-pq)
    age_pq_keys=$(append_line "$age_pq_keys" "${2-}")
    shift 2
    ;;
  --yubikey-age)
    yk_age_keys=$(append_line "$yk_age_keys" "${2-}")
    shift 2
    ;;
  --pgp)
    fpr=$(printf '%s' "${2-}" | tr -d ' ' | tr '[:lower:]' '[:upper:]')
    printf '%s' "$fpr" | grep -Eq '^[0-9A-F]{40}$' || die "invalid 40-hex OpenPGP fingerprint: ${2-}"
    pgp_fprs=$(append_line "$pgp_fprs" "$fpr")
    shift 2
    ;;
  --accept-hndl-risk)
    accept_hndl=1
    shift
    ;;
  --force)
    force=1
    shift
    ;;
  *) die "unknown argument: $1" ;;
  esac
done

[ -n "$mode" ] || die "missing --mode"
if [ -e "$output" ] && [ "$force" -ne 1 ]; then
  die "refusing to overwrite $output (pass --force to replace)"
fi

join_csv() {
  printf '%s\n' "$1" | awk 'NF { if (n++) printf ","; printf "%s", $0 }'
}

emit_yaml_list() {
  key=$1
  items=$2
  printf '      - %s:\n' "$key"
  printf '%s\n' "$items" | while IFS= read -r item; do
    [ -n "$item" ] || continue
    printf '          - "%s"\n' "$item"
  done
}

tmp=$(mktemp)
trap 'rm -f "$tmp"' EXIT INT TERM

validate_flags=""
if [ "$mode" = "yubikey" ]; then
  [ "$accept_hndl" -eq 1 ] || die "--mode yubikey is classical P-256 only: git-committed ciphertext can be harvested now and decrypted by a future quantum computer. Pass --accept-hndl-risk to confirm, or use --mode age-pq / shamir-agepq-yubikey."
  validate_flags="--allow-classical"
fi

{
  [ "$mode" != "yubikey" ] || printf '# CLASSICAL ONLY (age-plugin-yubikey P-256): AI-safe, NOT post-quantum. Harvest-now-decrypt-later exposed.\n'
  printf 'creation_rules:\n'
  printf '  - path_regex: %s\n' "$path_regex"
  case $mode in
  openbao)
    [ -n "$openbao_uris" ] || die "--mode openbao requires at least one --openbao-uri"
    printf '    hc_vault_transit_uri: "%s"\n' "$(join_csv "$openbao_uris")"
    ;;
  gcp-kms)
    [ -n "$gcp_uris" ] || die "--mode gcp-kms requires at least one --gcp-kms"
    printf '    gcp_kms: "%s"\n' "$(join_csv "$gcp_uris")"
    ;;
  age-pq)
    [ -n "$age_pq_keys" ] || die "--mode age-pq requires at least one --age-pq"
    printf '    age: "%s"\n' "$(join_csv "$age_pq_keys")"
    ;;
  shamir-openbao-pgp)
    [ -n "$openbao_uris" ] && [ -n "$pgp_fprs" ] || die "--mode shamir-openbao-pgp requires --openbao-uri and --pgp"
    printf '    shamir_threshold: 2\n'
    printf '    key_groups:\n'
    emit_yaml_list hc_vault "$openbao_uris"
    emit_yaml_list pgp "$pgp_fprs"
    ;;
  shamir-openbao-yubikey)
    [ -n "$openbao_uris" ] && [ -n "$yk_age_keys" ] || die "--mode shamir-openbao-yubikey requires --openbao-uri and --yubikey-age"
    printf '    shamir_threshold: 2\n'
    printf '    key_groups:\n'
    emit_yaml_list hc_vault "$openbao_uris"
    emit_yaml_list age "$yk_age_keys"
    ;;
  shamir-agepq-pgp)
    [ -n "$age_pq_keys" ] && [ -n "$pgp_fprs" ] || die "--mode shamir-agepq-pgp requires --age-pq and --pgp"
    printf '    shamir_threshold: 2\n'
    printf '    key_groups:\n'
    emit_yaml_list age "$age_pq_keys"
    emit_yaml_list pgp "$pgp_fprs"
    ;;
  shamir-agepq-yubikey)
    [ -n "$age_pq_keys" ] && [ -n "$yk_age_keys" ] || die "--mode shamir-agepq-yubikey requires --age-pq and --yubikey-age"
    printf '    shamir_threshold: 2\n'
    printf '    key_groups:\n'
    emit_yaml_list age "$age_pq_keys"
    emit_yaml_list age "$yk_age_keys"
    ;;
  shamir-gcp-pgp)
    [ -n "$gcp_uris" ] && [ -n "$pgp_fprs" ] || die "--mode shamir-gcp-pgp requires --gcp-kms and --pgp"
    printf '    shamir_threshold: 2\n'
    printf '    key_groups:\n'
    emit_yaml_list gcp_kms "$gcp_uris"
    emit_yaml_list pgp "$pgp_fprs"
    ;;
  shamir-gcp-yubikey)
    [ -n "$gcp_uris" ] && [ -n "$yk_age_keys" ] || die "--mode shamir-gcp-yubikey requires --gcp-kms and --yubikey-age"
    printf '    shamir_threshold: 2\n'
    printf '    key_groups:\n'
    emit_yaml_list gcp_kms "$gcp_uris"
    emit_yaml_list age "$yk_age_keys"
    ;;
  yubikey)
    [ -n "$yk_age_keys" ] || die "--mode yubikey requires at least one --yubikey-age (use two YubiKeys: no single point of loss)"
    printf '%s\n' "$yk_age_keys" | grep -Eq '^age1yubikey1[a-z0-9]+$' || die "--mode yubikey takes age1yubikey1... recipients only"
    printf '    age: "%s"\n' "$(join_csv "$yk_age_keys")"
    ;;
  *) die "unknown mode: $mode" ;;
  esac
} >"$tmp"

# shellcheck disable=SC2086 # validate_flags is empty or one flag
sh "$D/sops-validate-config.sh" $validate_flags "$tmp" || die "generated config failed validation; $output was not written"
mv "$tmp" "$output"
trap - EXIT INT TERM
say "Wrote validated SOPS config to $output (mode: $mode)."
