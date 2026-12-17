#!/usr/bin/env bash
# Comprehensive local rehearsal for the sops skill.
# Needs: sops, age, age-keygen, bao, gpg, jq, git. No cloud account or physical YubiKey required.
# Usage: bash tests/rehearse-sops.sh
set -u

here="$(cd "$(dirname "$0")" && pwd)"
scripts="$here/../scripts"
for t in sops age age-keygen bao gpg jq git; do
  command -v "$t" >/dev/null 2>&1 || {
    echo "missing $t" >&2
    exit 2
  }
done

tmp="$(mktemp -d "${TMPDIR:-/tmp}/sops-rehearse.XXXXXX")"
srv=""
# shellcheck disable=SC2329 # invoked via EXIT trap
cleanup() {
  [ -n "$srv" ] && kill "$srv" 2>/dev/null || true
  [ -d "$tmp/gnupg" ] && GNUPGHOME="$tmp/gnupg" gpgconf --kill all 2>/dev/null || true
  rm -rf "$tmp"
}
trap cleanup EXIT INT TERM

fail=0
ok() {
  if [ "$2" = "$3" ]; then
    echo "  ok: $1"
  else
    echo "  FAIL: $1: expected '$2', got '$3'"
    fail=1
  fi
}

echo "=== 1. Hybrid PQ age (age1pq1...) + sops-config-init + sops-encrypt-new ==="
mkdir -p "$tmp/repo-pq"
cd "$tmp/repo-pq" || exit 1
out1=$(sh "$scripts/sops-age-pq-keygen.sh" "$tmp/pq1.key")
pub1=$(printf '%s\n' "$out1" | awk '/^Public recipient:/ {print $NF}')
out2=$(sh "$scripts/sops-age-pq-keygen.sh" "$tmp/pq2.key")
pub2=$(printf '%s\n' "$out2" | awk '/^Public recipient:/ {print $NF}')
ok "age-pq-keygen creates age1pq1 key 1" 1 "$(printf '%s' "$pub1" | grep -c '^age1pq1')"
ok "age-pq-keygen refuses overwrite" 1 "$(sh "$scripts/sops-age-pq-keygen.sh" "$tmp/pq1.key" >/dev/null 2>&1 && echo 0 || echo 1)"
ok "age-pq-keygen never prints private key" 0 "$(printf '%s\n' "$out1" | grep -c 'AGE-SECRET-KEY')"

sh "$scripts/sops-config-init.sh" --mode age-pq --age-pq "$pub1" --age-pq "$pub2" >/dev/null
ok "sops-config-init generates valid PQ age config" 0 "$(sh "$scripts/sops-validate-config.sh" .sops.yaml >/dev/null 2>&1 && echo 0 || echo 1)"

printf 'db_pass: pq-secret-value\n' | sh "$scripts/sops-encrypt-new.sh" secrets/prod.yaml >/dev/null
ok "sops-encrypt-new writes no cleartext" 0 "$(grep -c 'pq-secret-value' secrets/prod.yaml)"
ok "sops-encrypt-new writes ENC[...]" 1 "$(grep -c '^db_pass: ENC\[' secrets/prod.yaml)"
ok "sops-encrypt-new refuses overwrite" 1 "$(printf 'x: 1\n' | sh "$scripts/sops-encrypt-new.sh" secrets/prod.yaml >/dev/null 2>&1 && echo 0 || echo 1)"
ok "key 1 decrypts PQ age file" "db_pass: pq-secret-value" "$(SOPS_AGE_KEY_FILE="$tmp/pq1.key" sops --decrypt secrets/prod.yaml)"
ok "key 2 (recovery) decrypts PQ age file" "db_pass: pq-secret-value" "$(SOPS_AGE_KEY_FILE="$tmp/pq2.key" sops --decrypt secrets/prod.yaml)"
ok "denial check passes with wrong key" 0 "$(SOPS_AGE_KEY_FILE=/dev/null sh "$scripts/sops-verify-denial.sh" secrets/prod.yaml >/dev/null 2>&1 && echo 0 || echo 1)"
ok "denial check fails when key still decrypts" 1 "$(SOPS_AGE_KEY_FILE="$tmp/pq1.key" sh "$scripts/sops-verify-denial.sh" secrets/prod.yaml >/dev/null 2>&1 && echo 0 || echo 1)"

echo "=== 2. Validator adversarial HNDL checks ==="
mkdir -p "$tmp/val"
cd "$tmp/val" || exit 1
cls_pub=$(age-keygen -pq=false 2>&1 | awk '/^# public key:/ {print $NF}' | head -n1)
# Fallback for older age without -pq=false if ever needed
[ -n "$cls_pub" ] || cls_pub="age1ql3z7hjy54pw3hyww5ayyfg7zqgvc7w3j2elw8zmrj2kg5sfn9aqmcac8p"
cat >bad-pgp.yaml <<'EOF'
creation_rules:
  - path_regex: ^secrets/.*\.ya?ml$
    pgp: "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
EOF
ok "validator rejects unguarded classical PGP" 1 "$(sh "$scripts/sops-validate-config.sh" bad-pgp.yaml >/dev/null 2>&1 && echo 0 || echo 1)"
ok "validator allows classical PGP only with --allow-classical" 0 "$(sh "$scripts/sops-validate-config.sh" --allow-classical bad-pgp.yaml >/dev/null 2>&1 && echo 0 || echo 1)"

cat >bad-cls-age.yaml <<EOF
creation_rules:
  - path_regex: ^secrets/.*\.ya?ml$
    age: "$cls_pub"
EOF
ok "validator rejects unguarded classical age1..." 1 "$(sh "$scripts/sops-validate-config.sh" bad-cls-age.yaml >/dev/null 2>&1 && echo 0 || echo 1)"

cat >bad-mixed.yaml <<EOF
creation_rules:
  - path_regex: ^secrets/.*\.ya?ml$
    age: "$pub1,$cls_pub"
EOF
ok "validator rejects mixed PQ and classical age in one rule" 1 "$(sh "$scripts/sops-validate-config.sh" bad-mixed.yaml >/dev/null 2>&1 && echo 0 || echo 1)"

cat >bad-http.yaml <<'EOF'
creation_rules:
  - path_regex: ^secrets/.*\.ya?ml$
    hc_vault_transit_uri: "http://openbao.prod:8200/v1/sops/keys/secrets"
EOF
ok "validator rejects plain http:// OpenBao URI" 1 "$(sh "$scripts/sops-validate-config.sh" bad-http.yaml >/dev/null 2>&1 && echo 0 || echo 1)"

cat >bad-placeholder.yaml <<'EOF'
creation_rules:
  - path_regex: ^secrets/.*\.ya?ml$
    gcp_kms: "projects/PROJECT_ID/locations/europe-west1/keyRings/sops/cryptoKeys/secrets"
EOF
ok "validator rejects placeholder PROJECT_ID" 1 "$(sh "$scripts/sops-validate-config.sh" bad-placeholder.yaml >/dev/null 2>&1 && echo 0 || echo 1)"

cat >bad-shamir.yaml <<EOF
creation_rules:
  - path_regex: ^secrets/.*\.ya?ml$
    shamir_threshold: 1
    key_groups:
      - age:
          - "$pub1"
      - pgp:
          - "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
EOF
ok "validator rejects shamir_threshold: 1 with classical group" 1 "$(sh "$scripts/sops-validate-config.sh" bad-shamir.yaml >/dev/null 2>&1 && echo 0 || echo 1)"

echo "=== 3. Shamir 2-of-2: PQ age + OpenPGP ==="
mkdir -p "$tmp/gnupg" "$tmp/repo-shamir"
chmod 700 "$tmp/gnupg"
export GNUPGHOME="$tmp/gnupg"
gpg --batch --passphrase '' --quick-generate-key "Test <t@example.org>" ed25519 cert never >/dev/null 2>&1
fpr=$(gpg --with-colons -K | awk -F: '/^fpr:/ {print $10; exit}')
gpg --batch --passphrase '' --quick-add-key "$fpr" cv25519 encr 1y >/dev/null 2>&1

cd "$tmp/repo-shamir" || exit 1
sh "$scripts/sops-config-init.sh" --mode shamir-agepq-pgp --age-pq "$pub1" --age-pq "$pub2" --pgp "$fpr" >/dev/null
ok "shamir-agepq-pgp config validates" 0 "$(sh "$scripts/sops-validate-config.sh" .sops.yaml >/dev/null 2>&1 && echo 0 || echo 1)"
printf 'token: shamir-pq-and-pgp\n' | sh "$scripts/sops-encrypt-new.sh" secrets/app.yaml >/dev/null
ok "Shamir decrypts with BOTH PQ age and PGP" "token: shamir-pq-and-pgp" "$(SOPS_AGE_KEY_FILE="$tmp/pq1.key" sops --decrypt secrets/app.yaml)"
ok "Shamir DENIES PGP alone (missing PQ share)" 0 "$(SOPS_AGE_KEY_FILE=/dev/null sh "$scripts/sops-verify-denial.sh" secrets/app.yaml >/dev/null 2>&1 && echo 0 || echo 1)"
mkdir -m 700 "$tmp/empty-gpg"
ok "Shamir DENIES PQ age alone (missing PGP share)" 0 "$(GNUPGHOME="$tmp/empty-gpg" SOPS_AGE_KEY_FILE="$tmp/pq1.key" sh "$scripts/sops-verify-denial.sh" secrets/app.yaml >/dev/null 2>&1 && echo 0 || echo 1)"

echo "=== 3b. YubiKey profiles: A standalone (classical) and B PQ + YubiKey AND (config only, no hardware) ==="
mkdir -p "$tmp/repo-yk"
cd "$tmp/repo-yk" || exit 1
yk1=age1yubikey1qtestrecipientnano
yk2=age1yubikey1qtestrecipientnfc
ok "profile A refuses without --accept-hndl-risk" 1 "$(sh "$scripts/sops-config-init.sh" --mode yubikey --yubikey-age "$yk1" --yubikey-age "$yk2" >/dev/null 2>&1 && echo 0 || echo 1)"
ok "profile A writes nothing when refused" 0 "$([ -e .sops.yaml ] && echo 1 || echo 0)"
ok "profile A rejects a PQ recipient" 1 "$(sh "$scripts/sops-config-init.sh" --mode yubikey --accept-hndl-risk --yubikey-age "$pub1" >/dev/null 2>&1 && echo 0 || echo 1)"
ok "profile A generates with --accept-hndl-risk" 0 "$(sh "$scripts/sops-config-init.sh" --mode yubikey --accept-hndl-risk --yubikey-age "$yk1" --yubikey-age "$yk2" >/dev/null 2>&1 && echo 0 || echo 1)"
ok "profile A config is marked classical" 1 "$(grep -c '^# CLASSICAL ONLY' .sops.yaml)"
ok "validator rejects profile A without --allow-classical" 1 "$(sh "$scripts/sops-validate-config.sh" .sops.yaml >/dev/null 2>&1 && echo 0 || echo 1)"
ok "validator accepts profile A with --allow-classical" 0 "$(sh "$scripts/sops-validate-config.sh" --allow-classical .sops.yaml >/dev/null 2>&1 && echo 0 || echo 1)"
ok "profile B (PQ + YubiKey AND) validates without --allow-classical" 0 "$(sh "$scripts/sops-config-init.sh" --force --mode shamir-agepq-yubikey --age-pq "$pub1" --age-pq "$pub2" --yubikey-age "$yk1" --yubikey-age "$yk2" >/dev/null 2>&1 && sh "$scripts/sops-validate-config.sh" .sops.yaml >/dev/null 2>&1 && echo 0 || echo 1)"

echo "=== 4. Pre-commit staged-diff cleartext guard ==="
git init -q "$tmp/repo-pq"
cd "$tmp/repo-pq" || exit 1
git add .sops.yaml secrets/prod.yaml
ok "staged check passes encrypted secret" 0 "$(sh "$scripts/sops-check-staged.sh" >/dev/null 2>&1 && echo 0 || echo 1)"
printf 'api_key: plaintext-leak\n' >secrets/leak.yaml
git add secrets/leak.yaml
ok "staged check rejects unencrypted YAML under secrets/" 1 "$(sh "$scripts/sops-check-staged.sh" >/dev/null 2>&1 && echo 0 || echo 1)"
git rm --cached -q secrets/leak.yaml
rm -f secrets/leak.yaml
printf 'secret: clear\n' >secrets/prod.dec.yaml
git add secrets/prod.dec.yaml
ok "staged check rejects *.dec.yaml file" 1 "$(sh "$scripts/sops-check-staged.sh" >/dev/null 2>&1 && echo 0 || echo 1)"
git rm --cached -q secrets/prod.dec.yaml
rm -f secrets/prod.dec.yaml

echo "=== 5. OpenBao transit + Shamir OpenBao+PGP + updatekeys + revocation ==="
port=$((18200 + RANDOM % 500))
export VAULT_ADDR="http://127.0.0.1:$port" BAO_ADDR="http://127.0.0.1:$port"
bao server -dev -dev-root-token-id=root -dev-listen-address="127.0.0.1:$port" >"$tmp/server.log" 2>&1 &
srv=$!
n=0
until BAO_TOKEN=root bao status >/dev/null 2>&1; do
  n=$((n + 1))
  [ "$n" -gt 50 ] && {
    echo "dev server did not start"
    tail -5 "$tmp/server.log"
    exit 1
  }
  sleep 0.2
done

export BAO_TOKEN=root VAULT_TOKEN=root
ok "sops-openbao-setup refuses plain http without override" 1 "$(SOPS_ASSUME_YES=1 sh "$scripts/sops-openbao-setup.sh" sops secrets secrets2 sops-user >/dev/null 2>&1 && echo 0 || echo 1)"
SOPS_ALLOW_INSECURE_HTTP=1 SOPS_ASSUME_YES=1 sh "$scripts/sops-openbao-setup.sh" sops secrets secrets2 sops-user >/dev/null
ok "bao list shows both transit keys" "secrets secrets2" "$(bao list -format=json sops/keys | jq -r 'join(" ")')"

bao auth enable userpass >/dev/null
bao write auth/userpass/users/alice password=throwaway-test-password policies=sops-user >/dev/null
user_token=$(env -u BAO_TOKEN -u VAULT_TOKEN bao login -method=userpass -no-store -token-only username=alice password=throwaway-test-password)

mkdir -p "$tmp/repo-bao"
cd "$tmp/repo-bao" || exit 1
SOPS_ALLOW_INSECURE_HTTP=1 sh "$scripts/sops-config-init.sh" --mode openbao \
  --openbao-uri "$VAULT_ADDR/v1/sops/keys/secrets" >/dev/null
printf 'name: value-that-must-not-appear\n' | VAULT_TOKEN="$user_token" sh "$scripts/sops-encrypt-new.sh" secrets/prod.yaml >/dev/null
ok "OpenBao: no cleartext value" 0 "$(grep -c 'value-that-must-not-appear' secrets/prod.yaml)"
ok "OpenBao: policy user decrypts" "name: value-that-must-not-appear" "$(VAULT_TOKEN="$user_token" sops --decrypt secrets/prod.yaml)"
ok "OpenBao: policy user cannot read key metadata" 1 "$(env -u BAO_TOKEN VAULT_TOKEN="$user_token" bao read sops/keys/secrets >/dev/null 2>&1 && echo 0 || echo 1)"
ok "OpenBao: policy user cannot rotate key" 1 "$(env -u BAO_TOKEN VAULT_TOKEN="$user_token" bao write -f sops/keys/secrets/rotate >/dev/null 2>&1 && echo 0 || echo 1)"

bare=$(bao token create -policy=default -field=token)
ok "OpenBao: bare token denied" 0 "$(VAULT_TOKEN="$bare" sh "$scripts/sops-verify-denial.sh" secrets/prod.yaml >/dev/null 2>&1 && echo 0 || echo 1)"

SOPS_ALLOW_INSECURE_HTTP=1 sh "$scripts/sops-config-init.sh" --force --mode openbao \
  --openbao-uri "$VAULT_ADDR/v1/sops/keys/secrets" \
  --openbao-uri "$VAULT_ADDR/v1/sops/keys/secrets2" >/dev/null
sops updatekeys -y secrets/prod.yaml >/dev/null 2>&1
ok "OpenBao: updatekeys records both keys" 2 "$(grep -c '^ *key_name: ' secrets/prod.yaml)"

env -u BAO_TOKEN VAULT_TOKEN="$user_token" bao token revoke -self >/dev/null
ok "OpenBao: revoked token denied" 0 "$(VAULT_TOKEN="$user_token" sh "$scripts/sops-verify-denial.sh" secrets/prod.yaml >/dev/null 2>&1 && echo 0 || echo 1)"

# Shamir 2-of-2: OpenBao transit + OpenPGP
mkdir -p "$tmp/repo-bao-pgp"
cd "$tmp/repo-bao-pgp" || exit 1
SOPS_ALLOW_INSECURE_HTTP=1 sh "$scripts/sops-config-init.sh" --mode shamir-openbao-pgp \
  --openbao-uri "$VAULT_ADDR/v1/sops/keys/secrets" \
  --openbao-uri "$VAULT_ADDR/v1/sops/keys/secrets2" \
  --pgp "$fpr" >/dev/null
printf 'k: bao-plus-pgp\n' | sh "$scripts/sops-encrypt-new.sh" secrets/dual.yaml >/dev/null
ok "Shamir OpenBao+PGP decrypts with both" "k: bao-plus-pgp" "$(sops --decrypt secrets/dual.yaml)"
ok "Shamir OpenBao+PGP denies OpenBao alone" 0 "$(GNUPGHOME="$tmp/empty-gpg" sh "$scripts/sops-verify-denial.sh" secrets/dual.yaml >/dev/null 2>&1 && echo 0 || echo 1)"
ok "Shamir OpenBao+PGP denies PGP alone" 0 "$(VAULT_TOKEN="$bare" sh "$scripts/sops-verify-denial.sh" secrets/dual.yaml >/dev/null 2>&1 && echo 0 || echo 1)"

echo "=== 6. Stubbed install-verify and gcp-kms-setup ==="
mkdir -p "$tmp/stubs" "$tmp/dl" "$tmp/install-dest"
printf '#!/bin/sh\necho sops-stub\n' >"$tmp/dl/sops-v3.13.3.linux.amd64"
if command -v sha256sum >/dev/null 2>&1; then
  sha_val=$(sha256sum "$tmp/dl/sops-v3.13.3.linux.amd64" | cut -d' ' -f1)
else
  sha_val=$(shasum -a 256 "$tmp/dl/sops-v3.13.3.linux.amd64" | cut -d' ' -f1)
fi
printf '%s  sops-v3.13.3.linux.amd64\n' "$sha_val" >"$tmp/dl/sops-v3.13.3.checksums.txt"
printf '{}' >"$tmp/dl/sops-v3.13.3.checksums.sigstore.json"
printf '{}' >"$tmp/dl/sops-v3.13.3.intoto.jsonl"

cat >"$tmp/stubs/curl" <<'EOF'
#!/bin/sh
out=""; url=""
while [ $# -gt 0 ]; do
  case $1 in -o) out=$2; shift 2 ;; -*) shift ;; *) url=$1; shift ;; esac
done
cp "${url#file://}" "$out"
EOF
cat >"$tmp/stubs/cosign" <<'EOF'
#!/bin/sh
[ "${STUB_COSIGN_FAIL:-0}" = 1 ] && exit 1
exit 0
EOF
cat >"$tmp/stubs/slsa-verifier" <<'EOF'
#!/bin/sh
[ "${STUB_SLSA_FAIL:-0}" = 1 ] && exit 1
exit 0
EOF
cat >"$tmp/stubs/gcloud" <<'EOF'
#!/bin/sh
echo "gcloud $*" >>"$STUB_GCLOUD_LOG"
case "$1 $2 $3" in
  "kms keys list") echo "NAME  PURPOSE  STATE"; echo "secrets  ENCRYPT_DECRYPT  ENABLED" ;;
esac
exit 0
EOF
chmod +x "$tmp/stubs/"*

ok "install-verify fails closed when cosign fails" 1 "$(PATH="$tmp/stubs:$PATH" STUB_COSIGN_FAIL=1 sh "$scripts/sops-install-verify.sh" 3.13.3 --arch amd64 --no-sudo --destdir "$tmp/install-dest" --base-url "file://$tmp/dl" >/dev/null 2>&1 && echo 0 || echo 1)"
ok "install-verify does not install after cosign failure" 0 "$([ -e "$tmp/install-dest/sops" ] && echo 1 || echo 0)"
ok "install-verify fails closed when SLSA fails" 1 "$(PATH="$tmp/stubs:$PATH" STUB_SLSA_FAIL=1 sh "$scripts/sops-install-verify.sh" 3.13.3 --arch amd64 --no-sudo --destdir "$tmp/install-dest" --base-url "file://$tmp/dl" >/dev/null 2>&1 && echo 0 || echo 1)"
ok "install-verify succeeds when all checks pass" 0 "$(PATH="$tmp/stubs:$PATH" sh "$scripts/sops-install-verify.sh" 3.13.3 --arch amd64 --no-sudo --destdir "$tmp/install-dest" --base-url "file://$tmp/dl" >/dev/null 2>&1 && [ -x "$tmp/install-dest/sops" ] && echo 0 || echo 1)"

export STUB_GCLOUD_LOG="$tmp/gcloud.log"
: >"$STUB_GCLOUD_LOG"
ok "gcp-kms-setup refuses placeholder project" 1 "$(PATH="$tmp/stubs:$PATH" SOPS_ASSUME_YES=1 sh "$scripts/sops-gcp-kms-setup.sh" replace-with-project-id g@corp.com >/dev/null 2>&1 && echo 0 || echo 1)"
ok "gcp-kms-setup runs both regions and validates" 0 "$(PATH="$tmp/stubs:$PATH" SOPS_ASSUME_YES=1 sh "$scripts/sops-gcp-kms-setup.sh" real-proj-123 team@corp.com europe-west1 us-central1 >/dev/null 2>&1 && grep -q 'europe-west1' "$STUB_GCLOUD_LOG" && grep -q 'us-central1' "$STUB_GCLOUD_LOG" && echo 0 || echo 1)"

echo "=== 7. sops-exec-vault.sh (ephemeral SOPS_AGE_KEY from KeePassXC / Bitwarden) ==="
mkdir -p "$tmp/vault-stubs" "$tmp/vault-work"
: >"$tmp/vault-work/vault.kdbx"
cat >"$tmp/vault-stubs/keepassxc-cli" <<'EOF'
#!/bin/sh
echo "keepassxc-cli $*" >>"$STUB_KP_LOG"
cat "$STUB_VAULT_SECRET"
EOF
cat >"$tmp/vault-stubs/bw" <<'EOF'
#!/bin/sh
if [ "$1 $2" = "get notes" ]; then
  cat "$STUB_VAULT_SECRET"
elif [ "$1 $2" = "get item" ]; then
  val=$(cat "$STUB_VAULT_SECRET")
  jq -n --arg v "$val" '{fields: [{name: "age_key", value: $v}]}'
else
  exit 1
fi
EOF
chmod +x "$tmp/vault-stubs/"*

export STUB_KP_LOG="$tmp/kp.log"
export STUB_VAULT_SECRET="$tmp/pq1.key"
: >"$STUB_KP_LOG"
cd "$tmp/repo-pq" || exit 1

kp_out=$(env -u SOPS_AGE_KEY -u SOPS_AGE_KEY_FILE PATH="$tmp/vault-stubs:$PATH" \
  sh "$scripts/sops-exec-vault.sh" --provider keepassxc --db "$tmp/vault-work/vault.kdbx" --entry sops/age-pq --yubikey 2 \
  -- sops --decrypt secrets/prod.yaml 2>&1)
ok "sops-exec-vault keepassxc decrypts PQ age file" "db_pass: pq-secret-value" "$kp_out"
ok "sops-exec-vault keepassxc passes -y 2" 1 "$(grep -c -- ' -y 2 ' "$STUB_KP_LOG")"
ok "sops-exec-vault keepassxc never leaks AGE-SECRET-KEY" 0 "$(printf '%s\n' "$kp_out" | grep -c 'AGE-SECRET-KEY')"

bw_notes_out=$(env -u SOPS_AGE_KEY -u SOPS_AGE_KEY_FILE PATH="$tmp/vault-stubs:$PATH" \
  sh "$scripts/sops-exec-vault.sh" --provider bitwarden --item sops-age-pq \
  -- sops --decrypt secrets/prod.yaml 2>&1)
ok "sops-exec-vault bitwarden notes decrypts PQ age file" "db_pass: pq-secret-value" "$bw_notes_out"

bw_field_out=$(env -u SOPS_AGE_KEY -u SOPS_AGE_KEY_FILE PATH="$tmp/vault-stubs:$PATH" \
  sh "$scripts/sops-exec-vault.sh" --provider bitwarden --item sops-age-pq --field age_key \
  -- sops --decrypt secrets/prod.yaml 2>&1)
ok "sops-exec-vault bitwarden custom field decrypts PQ age file" "db_pass: pq-secret-value" "$bw_field_out"

non_sops_out=$(env -u SOPS_AGE_KEY -u SOPS_AGE_KEY_FILE PATH="$tmp/vault-stubs:$PATH" \
  sh "$scripts/sops-exec-vault.sh" --provider bitwarden --item sops-age-pq -- env 2>&1 || true)
ok "sops-exec-vault refuses non-sops commands (env)" 1 "$(printf '%s\n' "$non_sops_out" | grep -c "only 'sops' is permitted")"
ok "sops-exec-vault non-sops refusal leaks no key" 0 "$(printf '%s\n' "$non_sops_out" | grep -c 'AGE-SECRET-KEY')"

printf 'NOT-A-KEY-SENSITIVE-VALUE\n' >"$tmp/bad-vault-entry"
bad_entry_out=$(env -u SOPS_AGE_KEY -u SOPS_AGE_KEY_FILE STUB_VAULT_SECRET="$tmp/bad-vault-entry" PATH="$tmp/vault-stubs:$PATH" \
  sh "$scripts/sops-exec-vault.sh" --provider bitwarden --item bad -- sops --decrypt secrets/prod.yaml 2>&1 || true)
ok "sops-exec-vault rejects non-age entry" 1 "$(printf '%s\n' "$bad_entry_out" | grep -c 'did not contain a valid AGE-SECRET-KEY-')"
ok "sops-exec-vault never echoes raw invalid vault secret" 0 "$(printf '%s\n' "$bad_entry_out" | grep -c 'NOT-A-KEY-SENSITIVE-VALUE')"

[ "$fail" = 0 ] && echo "PASS" || echo "FAIL"
exit "$fail"
