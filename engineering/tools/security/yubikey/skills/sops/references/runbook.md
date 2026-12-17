# SOPS Runbook: KMS, OpenBao, Post-Quantum `age`, and YubiKey Hardware

This runbook pairs with `scripts/*.sh`. Every mutating or credential-handling script runs in the user's terminal;
read-only validators and non-secret config generators can run in session after confirmation.

## 0. Choose a YubiKey profile

Ask which profile the user wants before generating anything. Both stay in this skill.

**Profile A: standalone YubiKey** (classical, AI-safe, not post-quantum)

- Recipients: two `age1yubikey1...` keys (`sops-yubikey-age-init.sh`, run in the user's terminal; PIN + touch policy set
  at generation). The private key never leaves the YubiKey and no key file exists; the identity file is only a stub.
- Not PQ: P-256 ciphertext in git can be harvested now and decrypted later. Say so, get the user's explicit acceptance,
  then run the generator with the flag that records it:

```sh
sh scripts/sops-config-init.sh --mode yubikey --accept-hndl-risk \
  --yubikey-age age1yubikey1...nano \
  --yubikey-age age1yubikey1...nfc
sh scripts/sops-validate-config.sh --allow-classical .sops.yaml   # warns, exits 0
```

- Decrypt: plain `sops <file>` with `SOPS_AGE_KEY_FILE` pointing at the stub identity; the YubiKey asks for PIN/touch.
- Upgrade path to B: add `age1pq1...` recipients under `--mode shamir-agepq-yubikey`, then `sops updatekeys`.

**Profile B: PQ + AI-safe** (default for long-lived secrets)

- Recipients: two `age1pq1...` keys (`sops-age-pq-keygen.sh`). Optionally also a YubiKey group with
  `--mode shamir-agepq-yubikey` (AND, `shamir_threshold: 2`) for one extra touch per decrypt.
- The PQ private key lives in a KDBX 4 database as an entry's Password field (never an attachment, never a file). The
  database is symmetric and is unlocked by the password plus the YubiKey as a challenge-response factor (OTP slot 2,
  HMAC-SHA1, `ykman otp chalresp --touch 2`, which overwrites slot 2). Both are PQ-safe; the YubiKey supplies presence.
- Load the key per command, from the user's own terminal:

```sh
sh scripts/sops-exec-vault.sh --provider keepassxc --db ~/vault.kdbx --entry sops/age-pq --yubikey 2 -- sops secrets/prod.yaml
# or, without the wrapper (confirm flags with `keepassxc-cli show --help`):
export SOPS_AGE_KEY_CMD='keepassxc-cli show -s -a Password -y 2 ~/vault.kdbx sops/age-pq'
```

- Limits to state to the user: `keepassxc-cli` re-opens the file on every call, so each decrypt asks for the password
  and a touch (it cannot attach to a database the GUI holds unlocked); a touch does not show what it approves, so never
  run `sops` from an agent shell; keep a second YubiKey with the same HMAC secret and an offline copy of a second PQ key.
- Do not keep a copy of the PQ key wrapped to a YubiKey recipient for convenience. The wrapper is classical, and it
  turns "disk copy + touch" into the whole secret.

## 1. Threat model: why default OR mode downgrades post-quantum security

SOPS encrypts a file's payload with a random 256-bit data key (`AES256_GCM`, 128-bit post-quantum security against
Grover's algorithm) and wraps that data key for every configured master key.

- **Default OR mode**: anyone who can unwrap **any single** master-key stanza recovers the data key. If `.sops.yaml`
  lists an AES-256 OpenBao/GCP KMS key _or_ an `age1pq1...` key alongside a classical `pgp:` (`cv25519`) or classical
  `age1yubikey1...` (`P-256`) key in one flat rule, an attacker who clones the Git repo today can ignore the PQ/KMS
  stanza and break the classical ECC stanza later (Harvest-Now-Decrypt-Later).
- **Shamir AND mode (`key_groups` + `shamir_threshold: 2`)**: SOPS splits the data key into shares via Shamir's Secret
  Sharing (one share per group). Decrypting requires satisfying at least two groups:
  - Group 1 (PQ-safe): OpenBao transit (`aes256-gcm96`), GCP KMS (symmetric AES-256-GCM), or hybrid PQ `age1pq1...`
    (ML-KEM-768 + X25519).
  - Group 2 (Hardware presence): two daily YubiKeys via OpenPGP encryption subkeys (`yubikey` skill) or
    `age-plugin-yubikey` PIV slots.
  - Result: stolen Git history cannot be decrypted even with a future CRQC (Group 1 holds ML-KEM-768 / AES-256), AND a
    compromised laptop disk or leaked `VAULT_TOKEN`/`pq.key` cannot decrypt without physical YubiKey possession + PIN.
- **No single point of loss**: put at least **two** independent keys inside each group (two regions, two OpenBao keys,
  two daily YubiKeys, or a primary + offline recovery `age1pq1...` key).

## 2. Install and verify SOPS

Minimum target: **SOPS 3.13.x** (supports `age` 1.3+ hybrid PQ `age1pq1...` recipients and `age` plugins) and
**`age` 1.3.2+** (`age-keygen -pq`).

- **Nix**: `nix shell nixpkgs#sops nixpkgs#age nixpkgs#age-plugin-yubikey nixpkgs#openbao` (or add to `home.packages`).
- **macOS (Homebrew)**: `brew install sops age age-plugin-yubikey`. Warn the user: Homebrew does not run cosign or SLSA
  provenance checks; compare `sops --version` with the approved release.
- **Debian / Ubuntu (verified install)**: run in the user's terminal after confirming the approved release at
  https://github.com/getsops/sops/releases:

```sh
sh scripts/sops-install-verify.sh 3.13.3
```

The script verifies `cosign verify-blob` against the strict `getsops/sops/.github/workflows/release.yml@refs/tags/v`
identity regexp, `sha256sum -c`, and `slsa-verifier verify-artifact` before running `sudo install` (never loosen the
cosign regexp to a bare organization match).

## 3. Provision backends

### 3a. OpenBao transit (operator terminal)

Prerequisites: reachable OpenBao over `https://` with valid TLS certificate, rights to enable a secrets engine and write
policies, and a login method (for example OIDC) for key users.

```sh
export VAULT_ADDR="https://openbao.example.com:8200"
sh scripts/sops-openbao-setup.sh sops secrets secrets2
```

This enables `-path=sops transit`, creates two `aes256-gcm96` keys (`secrets`, `secrets2`), writes least-privilege
policy `sops-user` (`update` on `sops/encrypt/*` and `sops/decrypt/*` only; no read, rotate, export, or delete), and
reads back `bao list sops/keys`.

User login (always unset `BAO_TOKEN`, because `bao` prefers `BAO_TOKEN` over `VAULT_TOKEN` while `sops` reads only
`VAULT_TOKEN`):

```sh
export VAULT_ADDR="https://openbao.example.com:8200"
unset BAO_TOKEN
VAULT_TOKEN=$(bao login -method=<method> -no-store -token-only)
export VAULT_TOKEN
```

### 3b. Google Cloud KMS (operator terminal)

Prerequisites: dedicated GCP project with billing, `roles/serviceusage.serviceUsageAdmin` and `roles/cloudkms.admin` for
the operator, a managed key-user group (e.g. `secrets-users@example.org`), audit logging, and billing alerts.

```sh
sh scripts/sops-gcp-kms-setup.sh my-project-id secrets-users@example.org europe-west1 us-central1
```

Confirms `gcloud config set project`, API enablement, and each region separately, binds
`roles/cloudkms.cryptoKeyEncrypterDecrypter` to the group, and checks `gcloud kms keys list`.

User credentials: `gcloud auth application-default login`.

### 3c. Hybrid post-quantum `age` (`age1pq1...`)

Generate a hybrid ML-KEM-768 + X25519 key in the user's terminal:

```sh
sh scripts/sops-age-pq-keygen.sh ~/.config/sops/age/keys.txt
```

Mode `0600`, prints ONLY the `age1pq1...` public recipient. For recovery keys, encrypt the private key symmetrically
with AES-256 (`gpg --symmetric --cipher-algo AES256`) and store offline.

### 3d. YubiKey hardware recipients (`age-plugin-yubikey` or OpenPGP)

- **`age-plugin-yubikey`**: run `sh scripts/sops-yubikey-age-init.sh` in the user's terminal (requires `age-plugin-yubikey`).
  - `age-plugin-yubikey 0.6.0+` introduces hybrid PQ tagged PIV recipients (`age1tagpq1...`, `mlkem768p256tag`); note the
    upstream caveat that the PQ component is PIN-protected and physical possession + PIN may bypass touch on the PQ
    component. Do not mix classical `age1...` and PQ `age1pq1...`/`age1tagpq1...` in the same `age` recipient list.
  - `age-plugin-yubikey 0.5.x` (current nixpkgs) generates classical P-256 PIV recipients (`age1yubikey1...`). **Pair it
    in `shamir_threshold: 2` with a PQ-safe group** (OpenBao, GCP KMS, or `age1pq1...`).
- **YubiKey OpenPGP subkeys** (from the `yubikey` skill): use the 40-hex fingerprints of your daily YubiKeys' identity
  inside a `shamir_threshold: 2` hardware group paired with a PQ-safe group. Never use classical OpenPGP alone in Git.

## 4. Generate and validate `.sops.yaml`

Examples using `scripts/sops-config-init.sh`:

```sh
# OpenBao transit (two keys)
sh scripts/sops-config-init.sh --mode openbao \
  --openbao-uri https://openbao.example.com:8200/v1/sops/keys/secrets \
  --openbao-uri https://openbao.example.com:8200/v1/sops/keys/secrets2

# Google Cloud KMS (two regions)
sh scripts/sops-config-init.sh --mode gcp-kms \
  --gcp-kms projects/my-proj/locations/europe-west1/keyRings/sops/cryptoKeys/secrets \
  --gcp-kms projects/my-proj/locations/us-central1/keyRings/sops/cryptoKeys/secrets

# Hybrid PQ age only (primary + offline recovery key)
sh scripts/sops-config-init.sh --mode age-pq \
  --age-pq age1pq1...primary \
  --age-pq age1pq1...recovery

# Shamir 2-of-2: OpenBao transit (PQ-safe symmetric) + two YubiKeys (OpenPGP)
sh scripts/sops-config-init.sh --mode shamir-openbao-pgp \
  --openbao-uri https://openbao.example.com:8200/v1/sops/keys/secrets \
  --openbao-uri https://openbao.example.com:8200/v1/sops/keys/secrets2 \
  --pgp AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA

# Shamir 2-of-2: Hybrid PQ age + YubiKey age-plugin-yubikey (0.5.x)
sh scripts/sops-config-init.sh --mode shamir-agepq-yubikey \
  --age-pq age1pq1... \
  --yubikey-age age1yubikey1...nano \
  --yubikey-age age1yubikey1...nfc
```

Always validate before committing:

```sh
sh scripts/sops-validate-config.sh .sops.yaml
```

## 5. Create, edit, and guard commits (zero cleartext on disk)

Create a new encrypted file directly from stdin (note `/dev/stdin`, required by SOPS 3.13+):

```sh
printf '{}\n' | sh scripts/sops-encrypt-new.sh secrets/prod.yaml
```

Edit in place (SOPS decrypts to an ephemeral editor temp file and re-encrypts on save):

```sh
sops secrets/prod.yaml
```

Read without writing files: `sops --decrypt secrets/prod.yaml` or `sops exec-env secrets/prod.yaml 'your-app'`.
Add `*.dec.yaml`, `*.dec.json`, and `secrets/*.plain.*` to `.gitignore`.

### 5a. Ephemeral decryption from a password vault (no `keys.txt` on disk)

When your hybrid PQ `age1pq1...` private key is stored inside a high-trust vault (`vault-high.kdbx` or Bitwarden)
instead of `~/.config/sops/age/keys.txt`, invoke `sops` through `scripts/sops-exec-vault.sh` so `SOPS_AGE_KEY` exists
only for that single `sops` process and never touches disk or agent shells:

```sh
# KeePass / KDBX 4 (with YubiKey OTP Slot 2)
sh scripts/sops-exec-vault.sh --provider keepassxc --db ~/vault-high.kdbx --entry sops/age-pq --yubikey 2 -- sops --decrypt secrets/prod.yaml

# Bitwarden (notes or custom field)
sh scripts/sops-exec-vault.sh --provider bitwarden --item "sops-age-pq" -- sops secrets/prod.yaml
```

The wrapper refuses any command other than `sops` after `--` so a caller cannot pass `env` or `printenv` to dump
`SOPS_AGE_KEY`.

Guard every commit against accidental cleartext:

```sh
sh scripts/sops-check-staged.sh
```

To wire as a Git pre-commit hook (`.git/hooks/pre-commit` or `.pre-commit-config.yaml`): invoke
`sh path/to/sops-check-staged.sh`. It fails if any staged file matching `.sops.yaml`'s `path_regex` lacks a `sops:`
block or has an unencrypted value, or if any `*.dec.*` / `*.plain.*` file is staged.

## 6. Key rotation (`updatekeys`) and revocation denial check

After adding or removing a key in `.sops.yaml`:

```sh
sh scripts/sops-validate-config.sh .sops.yaml
sops updatekeys secrets/prod.yaml
git diff -- secrets/prod.yaml
```

Revoke credentials on a machine you control:

- OpenBao: `bao token revoke -self`
- Google Cloud KMS: `gcloud auth application-default revoke`

Then **prove** access is denied (IAM propagation is eventually consistent; treat access as live until this passes):

```sh
sh scripts/sops-verify-denial.sh secrets/prod.yaml
```

`sops-verify-denial.sh` exits `0` **only** when `sops --decrypt` fails with an error (and exits `1` if decryption
unexpectedly succeeds).
