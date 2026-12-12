#!/bin/sh
# Operator script: provision Google Cloud KMS keys for SOPS in one or more regions, confirming each region separately.
# Usage: sops-gcp-kms-setup.sh PROJECT_ID KEY_USERS_GROUP [REGION ...]
# Defaults: regions = "europe-west1 us-central1", keyring = "sops", key = "secrets" (override with SOPS_GCP_KEYRING / SOPS_GCP_KEY).
set -eu
# shellcheck disable=SC1091
. "$(dirname "$0")/lib.sh"

project=${1-}
group=${2-}
[ -n "$project" ] && [ -n "$group" ] || die "usage: sops-gcp-kms-setup.sh PROJECT_ID KEY_USERS_GROUP [REGION ...]"
shift 2
if [ $# -eq 0 ]; then
  set -- europe-west1 us-central1
fi

case $project in *replace* | *PROJECT_ID* | *example*) die "replace placeholder project id: $project" ;; esac
case $group in *@*) ;; *) die "KEY_USERS_GROUP must be an email/group address: $group" ;; esac

keyring=${SOPS_GCP_KEYRING:-sops}
keyname=${SOPS_GCP_KEY:-secrets}

if [ "${SOPS_ASSUME_YES:-0}" != 1 ]; then
  confirm "Set active gcloud project to '$project' and enable cloudkms.googleapis.com?" || die "stopped"
fi
gcloud_bin config set project "$project" || die "gcloud config set project failed"
gcloud_bin services enable cloudkms.googleapis.com || die "failed to enable Cloud KMS API"

uris=""
for location in "$@"; do
  if [ "${SOPS_ASSUME_YES:-0}" != 1 ]; then
    confirm "Create keyring '$keyring', symmetric encryption key '$keyname', and bind group:$group in region '$location'?" || die "stopped at region $location"
  fi
  gcloud_bin kms keyrings create "$keyring" --location "$location" 2>/dev/null || true
  gcloud_bin kms keys create "$keyname" --location "$location" --keyring "$keyring" --purpose encryption 2>/dev/null || true
  gcloud_bin kms keys add-iam-policy-binding "$keyname" \
    --location "$location" --keyring "$keyring" \
    --member "group:${group}" \
    --role roles/cloudkms.cryptoKeyEncrypterDecrypter || die "IAM binding failed in $location"

  listing=$(gcloud_bin kms keys list --location "$location" --keyring "$keyring") || die "could not list keys in $location"
  printf '%s\n' "$listing" | grep -q "$keyname" || die "key $keyname not listed in $location"
  say "PASS region $location verified"
  uri="projects/${project}/locations/${location}/keyRings/${keyring}/cryptoKeys/${keyname}"
  if [ -z "$uris" ]; then uris="$uri"; else uris="${uris},${uri}"; fi
done

say "GCP KMS resource URIs: $uris"
