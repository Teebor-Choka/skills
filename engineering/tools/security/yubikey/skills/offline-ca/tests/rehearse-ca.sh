#!/usr/bin/env bash
# Automated local rehearsal for the offline-ca skill (Path A: P-384 + stubbed ykman; Path B: ML-DSA-87 / ML-DSA-65).
# Needs: openssl (3.5+ for ML-DSA), gpg. No physical YubiKey required.
# Usage: bash tests/rehearse-ca.sh
set -u

here="$(cd "$(dirname "$0")" && pwd)"
scripts="$here/../scripts"
for t in openssl gpg; do
  command -v "$t" >/dev/null 2>&1 || {
    echo "missing $t" >&2
    exit 2
  }
done

tmp="$(mktemp -d "${TMPDIR:-/tmp}/ca-rehearse.XXXXXX")"
# shellcheck disable=SC2329 # invoked via EXIT trap
cleanup() {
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

echo "=== 1. Environment check with stubbed ykman ==="
mkdir -p "$tmp/stub-good" "$tmp/stub-old"
cat >"$tmp/stub-good/ykman" <<'EOF'
#!/bin/sh
case "$*" in
  "--version") echo "YubiKey Manager (ykman) version: 5.9.1" ;;
  "piv keys import --help") echo "--pin-policy TEXT  --touch-policy TEXT" ;;
  "piv certificates import --help") echo "--verify  Verify cert matches key" ;;
esac
exit 0
EOF
cat >"$tmp/stub-old/ykman" <<'EOF'
#!/bin/sh
case "$*" in
  "--version") echo "YubiKey Manager (ykman) version: 5.1.0" ;;
  "piv keys import --help") echo "--pin-policy TEXT  --touch-policy TEXT" ;;
  "piv certificates import --help") echo "Import a certificate" ;;
esac
exit 0
EOF
chmod +x "$tmp/stub-good/ykman" "$tmp/stub-old/ykman"

ok "ca-check-env passes with modern ykman + OpenSSL 3.5+" 0 "$(PATH="$tmp/stub-good:$PATH" sh "$scripts/ca-check-env.sh" --mode both >/dev/null 2>&1 && echo 0 || echo 1)"
ok "ca-check-env fails closed when ykman lacks --verify" 1 "$(PATH="$tmp/stub-old:$PATH" sh "$scripts/ca-check-env.sh" --mode p384 >/dev/null 2>&1 && echo 0 || echo 1)"

mkdir -p "$tmp/net-on" "$tmp/net-off"
printf '#!/bin/sh\necho "default via 10.0.0.1 dev eth0"\n' >"$tmp/net-on/ip"
printf '#!/bin/sh\nexit 0\n' >"$tmp/net-off/ip"
chmod +x "$tmp/net-on/ip" "$tmp/net-off/ip"
ok "ca-check-env --require-offline fails when default route exists" 1 "$(PATH="$tmp/net-on:$tmp/stub-good:$PATH" sh "$scripts/ca-check-env.sh" --require-offline --mode mldsa87 >/dev/null 2>&1 && echo 0 || echo 1)"
ok "ca-check-env --require-offline passes with no default route" 0 "$(PATH="$tmp/net-off:$tmp/stub-good:$PATH" sh "$scripts/ca-check-env.sh" --require-offline --mode mldsa87 >/dev/null 2>&1 && echo 0 || echo 1)"

echo "=== 2. Path A: P-384 Root CA -> Name-Constrained Intermediate -> Leaf ==="
mkdir -p "$tmp/p384"
sh "$scripts/ca-init-root.sh" --algo p384 --cn "Test P384 Root CA" --outdir "$tmp/p384" --days 1825 >/dev/null
ok "P-384 root refuses overwrite" 1 "$(sh "$scripts/ca-init-root.sh" --algo p384 --cn "Dup" --outdir "$tmp/p384" >/dev/null 2>&1 && echo 0 || echo 1)"

openssl genpkey -algorithm EC -pkeyopt ec_paramgen_curve:P-384 -out "$tmp/p384/int.key" 2>/dev/null
openssl req -new -key "$tmp/p384/int.key" -sha384 -subj "/CN=Test P384 Intermediate CA" -out "$tmp/p384/int.csr"
ok "ca-check-csr verifies P-384 CSR" 0 "$(sh "$scripts/ca-check-csr.sh" "$tmp/p384/int.csr" >/dev/null 2>&1 && echo 0 || echo 1)"

sh "$scripts/ca-sign-intermediate.sh" --root-dir "$tmp/p384" --csr "$tmp/p384/int.csr" --dns example.com --days 730 >/dev/null
ok "ca-verify-chain passes P-384 root + intermediate + SHA256SUMS" 0 "$(sh "$scripts/ca-verify-chain.sh" "$tmp/p384/root.crt" "$tmp/p384/int.crt" "" "$tmp/p384/SHA256SUMS" >/dev/null 2>&1 && echo 0 || echo 1)"

openssl genpkey -algorithm EC -pkeyopt ec_paramgen_curve:P-256 -out "$tmp/p384/leaf.key" 2>/dev/null
openssl req -new -key "$tmp/p384/leaf.key" -subj "/CN=app.example.com" -out "$tmp/p384/leaf.csr"
printf 'basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\nextendedKeyUsage=serverAuth\nsubjectAltName=DNS:app.example.com\n' >"$tmp/p384/leaf.ext"
openssl x509 -req -in "$tmp/p384/leaf.csr" -CA "$tmp/p384/int.crt" -CAkey "$tmp/p384/int.key" -CAcreateserial -days 90 -sha256 -extfile "$tmp/p384/leaf.ext" -out "$tmp/p384/leaf.crt" 2>/dev/null
ok "P-384 allowed leaf (app.example.com) verifies" 0 "$(sh "$scripts/ca-verify-chain.sh" "$tmp/p384/root.crt" "$tmp/p384/int.crt" "$tmp/p384/leaf.crt" >/dev/null 2>&1 && echo 0 || echo 1)"

# Adversarial: foreign DNS + IP SAN + sub-CA violation
openssl req -new -key "$tmp/p384/leaf.key" -subj "/CN=evil.org" -out "$tmp/p384/evil.csr"
printf 'basicConstraints=critical,CA:FALSE\nsubjectAltName=DNS:evil.org\n' >"$tmp/p384/evil.ext"
openssl x509 -req -in "$tmp/p384/evil.csr" -CA "$tmp/p384/int.crt" -CAkey "$tmp/p384/int.key" -CAcreateserial -days 90 -sha256 -extfile "$tmp/p384/evil.ext" -out "$tmp/p384/evil.crt" 2>/dev/null
ok "P-384 foreign DNS leaf (evil.org) REJECTED by nameConstraints" 1 "$(sh "$scripts/ca-verify-chain.sh" "$tmp/p384/root.crt" "$tmp/p384/int.crt" "$tmp/p384/evil.crt" >/dev/null 2>&1 && echo 0 || echo 1)"

printf 'basicConstraints=critical,CA:FALSE\nsubjectAltName=IP:127.0.0.1\n' >"$tmp/p384/ip.ext"
openssl x509 -req -in "$tmp/p384/leaf.csr" -CA "$tmp/p384/int.crt" -CAkey "$tmp/p384/int.key" -CAcreateserial -days 90 -sha256 -extfile "$tmp/p384/ip.ext" -out "$tmp/p384/ip.crt" 2>/dev/null
ok "P-384 IP SAN leaf (127.0.0.1) REJECTED by excluded IP constraint" 1 "$(sh "$scripts/ca-verify-chain.sh" "$tmp/p384/root.crt" "$tmp/p384/int.crt" "$tmp/p384/ip.crt" >/dev/null 2>&1 && echo 0 || echo 1)"

openssl genpkey -algorithm EC -pkeyopt ec_paramgen_curve:P-256 -out "$tmp/p384/subca.key" 2>/dev/null
openssl req -new -key "$tmp/p384/subca.key" -subj "/CN=Rogue Sub CA" -out "$tmp/p384/subca.csr"
printf 'basicConstraints=critical,CA:TRUE\nkeyUsage=critical,keyCertSign\n' >"$tmp/p384/subca.ext"
openssl x509 -req -in "$tmp/p384/subca.csr" -CA "$tmp/p384/int.crt" -CAkey "$tmp/p384/int.key" -CAcreateserial -days 90 -sha256 -extfile "$tmp/p384/subca.ext" -out "$tmp/p384/subca.crt" 2>/dev/null
openssl x509 -req -in "$tmp/p384/leaf.csr" -CA "$tmp/p384/subca.crt" -CAkey "$tmp/p384/subca.key" -CAcreateserial -days 30 -sha256 -extfile "$tmp/p384/leaf.ext" -out "$tmp/p384/subleaf.crt" 2>/dev/null
cat "$tmp/p384/subca.crt" "$tmp/p384/int.crt" >"$tmp/p384/subchain.pem"
ok "P-384 leaf signed by rogue sub-CA under pathlen:0 intermediate REJECTED" 1 "$(openssl verify -CAfile "$tmp/p384/root.crt" -untrusted "$tmp/p384/subchain.pem" "$tmp/p384/subleaf.crt" >/dev/null 2>&1 && echo 0 || echo 1)"

echo "=== 3. Path B: Post-Quantum ML-DSA-87 Root -> ML-DSA-65 Intermediate -> Leaf + AES-256 backup ==="
mkdir -p "$tmp/pq" "$tmp/gnupg"
chmod 700 "$tmp/gnupg"
export GNUPGHOME="$tmp/gnupg"

sh "$scripts/ca-init-root.sh" --algo mldsa87 --cn "Test PQ Root CA" --outdir "$tmp/pq" --days 3650 >/dev/null
openssl genpkey -algorithm ML-DSA-65 -out "$tmp/pq/int.key" 2>/dev/null
openssl req -new -key "$tmp/pq/int.key" -subj "/CN=Test PQ Intermediate CA" -out "$tmp/pq/int.csr"
ok "ca-check-csr verifies ML-DSA-65 CSR" 0 "$(sh "$scripts/ca-check-csr.sh" "$tmp/pq/int.csr" >/dev/null 2>&1 && echo 0 || echo 1)"

sh "$scripts/ca-sign-intermediate.sh" --root-dir "$tmp/pq" --csr "$tmp/pq/int.csr" --dns example.com --days 730 >/dev/null
ok "ca-verify-chain passes ML-DSA-87 root + ML-DSA-65 intermediate + SHA256SUMS" 0 "$(sh "$scripts/ca-verify-chain.sh" "$tmp/pq/root.crt" "$tmp/pq/int.crt" "" "$tmp/pq/SHA256SUMS" >/dev/null 2>&1 && echo 0 || echo 1)"

openssl genpkey -algorithm ML-DSA-65 -out "$tmp/pq/leaf.key" 2>/dev/null
openssl req -new -key "$tmp/pq/leaf.key" -subj "/CN=svc.example.com" -out "$tmp/pq/leaf.csr"
printf 'basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\nextendedKeyUsage=serverAuth\nsubjectAltName=DNS:svc.example.com\n' >"$tmp/pq/leaf.ext"
openssl x509 -req -in "$tmp/pq/leaf.csr" -CA "$tmp/pq/int.crt" -CAkey "$tmp/pq/int.key" -CAcreateserial -days 90 -extfile "$tmp/pq/leaf.ext" -out "$tmp/pq/leaf.crt" 2>/dev/null
ok "ML-DSA allowed leaf (svc.example.com) verifies" 0 "$(sh "$scripts/ca-verify-chain.sh" "$tmp/pq/root.crt" "$tmp/pq/int.crt" "$tmp/pq/leaf.crt" >/dev/null 2>&1 && echo 0 || echo 1)"

printf 'basicConstraints=critical,CA:FALSE\nsubjectAltName=DNS:other.net\n' >"$tmp/pq/bad.ext"
openssl x509 -req -in "$tmp/pq/leaf.csr" -CA "$tmp/pq/int.crt" -CAkey "$tmp/pq/int.key" -CAcreateserial -days 90 -extfile "$tmp/pq/bad.ext" -out "$tmp/pq/bad.crt" 2>/dev/null
ok "ML-DSA foreign DNS leaf (other.net) REJECTED by nameConstraints" 1 "$(sh "$scripts/ca-verify-chain.sh" "$tmp/pq/root.crt" "$tmp/pq/int.crt" "$tmp/pq/bad.crt" >/dev/null 2>&1 && echo 0 || echo 1)"

CA_GPG_EXTRA="--batch --pinentry-mode loopback --passphrase pq-test-backup-pass" \
  sh "$scripts/ca-backup-mldsa.sh" "$tmp/pq/root.key" "$tmp/pq/backup1.gpg" >/dev/null
ok "ca-backup-mldsa encrypts and restore-verifies ML-DSA-87 root key" 0 "$([ -s "$tmp/pq/backup1.gpg" ] && echo 0 || echo 1)"
ok "ca-backup-mldsa refuses overwrite" 1 "$(CA_GPG_EXTRA="--batch --pinentry-mode loopback --passphrase pq-test-backup-pass" sh "$scripts/ca-backup-mldsa.sh" "$tmp/pq/root.key" "$tmp/pq/backup1.gpg" >/dev/null 2>&1 && echo 0 || echo 1)"

[ "$fail" = 0 ] && echo "PASS" || echo "FAIL"
exit "$fail"
