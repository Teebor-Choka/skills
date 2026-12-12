---
name: sops
description: >
  Encrypt repository secrets with SOPS using post-quantum-safe backends: OpenBao transit, Google Cloud KMS,
  hybrid post-quantum age (`age1pq1...`), `age-plugin-yubikey`, and Shamir-guarded YubiKey OpenPGP
  (`key_groups` + `shamir_threshold`). Install and verify SOPS, generate and validate `.sops.yaml`,
  create and edit secrets without cleartext on disk, guard staged Git diffs, run `sops updatekeys`, and
  verify credential revocation. Not for YubiKey identity setup (use the yubikey skill), offline PKI roots
  (use the offline-ca skill), or AWS KMS / Azure Key Vault.
license: MIT
compatibility: any
metadata:
  version: "1.0.0"
---

# SOPS: post-quantum-safe repository secrets

SOPS encrypts each file's symmetric data key (`AES256_GCM`) to one or more backends. Git-committed secrets are
Harvest-Now-Decrypt-Later (HNDL) targets under NIST IR 8547 (ECC/RSA deprecated 2030, disallowed 2035).

- **PQ-safe Layer 1**: OpenBao transit (`aes256-gcm96`), Google Cloud KMS (two-region symmetric AES-256-GCM), hybrid PQ
  `age` (`age1pq1...`, ML-KEM-768 + X25519), or `age-plugin-yubikey` 0.6+ (`age1tagpq1...`).
- **YubiKey hardware Layer 2**: `age-plugin-yubikey` 0.5.x (`age1yubikey1...`, P-256 PIV) or the `yubikey` skill's
  OpenPGP subkeys (`cv25519`). Never list classical YubiKey keys in default OR mode alongside KMS/PQ (HNDL downgrade);
  pair them with a Layer 1 group via `key_groups` + `shamir_threshold: 2` (AND logic).

## Operating contract

- **Privacy, Post-Quantum, and Post-AI notices.** State before starting: hostnames, GCP project IDs, key URIs, and paths
  enter session logs (prefer a local model when sensitive); Git-committed secrets require PQ-safe backends or Shamir
  2-of-2; never expose `VAULT_TOKEN`, ADC, or `SOPS_AGE_KEY` to autonomous AI agent environments. Offload `age1pq1...`
  private keys to a symmetric password vault (KDBX 4 / KeePass with YubiKey Slot 2 `--touch`, or Bitwarden with FIDO2)
  with an offline symmetric AES-256 recovery fallback.
- **No secrets in chat, argv, or state.** Never ask for, print, log, or pass on the CLI any `VAULT_TOKEN`, ADC JSON,
  `AGE-SECRET-KEY-*`, PIN, passphrase, or decrypted output.
- **State the trust boundary before starting** (details in `references/runbook.md`): ADC and `VAULT_TOKEN` are software
  credentials (require full-disk encryption; use `https://` for real OpenBao); `age1pq1...` is software-backed unless
  stored encrypted offline or Shamir-paired with a YubiKey; `age-plugin-yubikey` 0.5.x is classical P-256.
- **Confirm before every mutation.** Ask interactively (Claude Code: AskUserQuestion; Antigravity: ask_question)
  before installs (`sudo install`), cloud/OpenBao writes (`gcloud`, `bao`), logins/revocations, or `sops updatekeys`.
- **Verify with read-only checks.** Run `scripts/sops-validate-config.sh` on `.sops.yaml` and `scripts/sops-check-staged.sh`
  before every commit. Continue only on PASS.

## Who runs what

| Where            | Who                       | Scripts                                                                                                                                                |
| ---------------- | ------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------ |
| Repo, in session | agent, after confirmation | `sops-config-init.sh`, `sops-validate-config.sh`, `sops-check-staged.sh`, `sops-verify-denial.sh`                                                      |
| User's terminal  | user (prompts/tokens)     | `sops-install-verify.sh`, `sops-openbao-setup.sh`, `sops-gcp-kms-setup.sh`, `sops-age-pq-keygen.sh`, `sops-yubikey-age-init.sh`, `sops-encrypt-new.sh` |

## Decide first

| Input                                        | Why it matters                                                                     |
| -------------------------------------------- | ---------------------------------------------------------------------------------- |
| Backend topology                             | OpenBao/GCP KMS, PQ `age`, or Shamir 2-of-2 (`shamir_threshold: 2` + YubiKey).     |
| Redundancy (no single point of loss)         | Put >= 2 independent keys in every group (two regions, two keys, or two YubiKeys). |
| Approved SOPS release (minimum `3.13.x`)     | Pinned for verified Linux installs; macOS `brew` skips signature checks.           |
| `path_regex` (default `^secrets/.*\.ya?ml$`) | Also add `*.dec.*` and `secrets/*.plain.*` to `.gitignore`.                        |

## Phases

1. **Install SOPS** (`references/runbook.md`): Linux uses `scripts/sops-install-verify.sh` (`cosign` + `sha256` +
   `slsa-verifier`, fail-closed); macOS warns `brew` skips signatures; Nix uses `nixpkgs#sops`.
2. **Provision backends**: `sops-openbao-setup.sh` (two `aes256-gcm96` keys + `sops-user` policy),
   `sops-gcp-kms-setup.sh` (one confirmation per region), `sops-age-pq-keygen.sh` (`age-keygen -pq`, mode `0600`),
   and/or `sops-yubikey-age-init.sh` + daily OpenPGP fingerprints.
3. **Generate and validate `.sops.yaml`**: `sops-config-init.sh` then `sops-validate-config.sh` (exits 0 only with no
   placeholders, HTTPS OpenBao, and no unguarded classical keys).
4. **Encrypt, edit, and guard commits**: create via stdin with `sops-encrypt-new.sh` (uses `/dev/stdin`, zero cleartext
   on disk), edit with `sops <file>`, guard commits with `sops-check-staged.sh` (pre-commit hook or manual run).
5. **Rotate and verify revocation**: `sops updatekeys <file>` after config edits; prove revoked credentials fail with
   `sops-verify-denial.sh`.

## Verified and not verified

- **Verified locally** (`tests/rehearse-sops.sh`): SOPS 3.13.3 + `age` 1.3.2 (`age1pq1...` via `/dev/stdin`);
  `key_groups` + `shamir_threshold: 2` (`age1pq1...` + PGP and OpenBao + PGP, both shares pass and single share fails);
  OpenBao 2.6.6 dev server (two keys, least-privilege policy, denials, revoked token, `updatekeys`); `.sops.yaml` HNDL
  validator; staged-diff cleartext guard; stubbed `sops-install-verify.sh` and `sops-gcp-kms-setup.sh`.
- **Not verified in CI**: live GCP KMS; live Debian `cosign`/`slsa-verifier` against a GitHub release bundle; OpenBao
  over TLS with OIDC; physical YubiKey with `age-plugin-yubikey` 0.6+ (`age1tagpq1...`, nixpkgs ships `0.5.1`). Opt-in
  hardware check: `YKHK_ALLOW_HARDWARE_TESTS=1 sh tests/hardware-sops-yubikey.sh`.

## References

| File                                 | Read when                                                                     |
| ------------------------------------ | ----------------------------------------------------------------------------- |
| `references/runbook.md`              | Running any phase, checking flags/examples, or setting up pre-commit.         |
| `references/post-quantum-post-ai.md` | Post-quantum HNDL posture, vault + symmetric fallback, and post-AI isolation. |
| `references/sources.md`              | Citing or re-checking crypto standards, advisories, or tool documentation.    |
| `tests/rehearse-sops.sh`             | Re-running the full local rehearsal (`sops`, `age`, `bao`, `gpg`, `jq`).      |
| `tests/hardware-sops-yubikey.sh`     | Opt-in read-only check against a plugged-in YubiKey.                          |
