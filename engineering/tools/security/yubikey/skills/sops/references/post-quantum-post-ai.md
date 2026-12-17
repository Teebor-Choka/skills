# Post-Quantum and Post-AI Posture for SOPS

## 1. Post-Quantum threat model (Harvest-Now-Decrypt-Later)

SOPS encrypts each file's payload with a 256-bit symmetric data key (`AES256_GCM`, 128-bit post-quantum security against
Grover's algorithm) and wraps that data key for each configured backend. Under **NIST IR 8547** (classical ECC/RSA
deprecated after 2030, disallowed after 2035; Gidney's revised estimate below 1M physical qubits for RSA-2048), Git
repositories holding SOPS-encrypted files are primary Harvest-Now-Decrypt-Later (HNDL) targets:

- **Default OR-mode downgrade trap**: Adding a classical recipient (`pgp:` cv25519 or `age-plugin-yubikey 0.5.x`
  `age1yubikey1...` P-256) in a flat creation rule alongside KMS/OpenBao or `age1pq1...` downgrades the file to
  classical security, because an attacker can ignore the PQ stanza and break the classical stanza later.
- **Required posture**: Use PQ-safe Layer 1 backends (`hc_vault` `aes256-gcm96`, GCP KMS symmetric AES-256-GCM,
  `age1pq1...` ML-KEM-768+X25519, or `age-plugin-yubikey 0.6+` `age1tagpq1...`). Pair classical YubiKey recipients ONLY
  via `key_groups` + `shamir_threshold: 2` alongside a pure PQ-safe group (enforced by `scripts/sops-validate-config.sh`).
- **Vault offload + symmetric fallback**: Store software `age1pq1...` keys inside a symmetric 256-bit password vault
  (any KeePass/KDBX 4 storage unlocked via YubiKey OTP Slot 2 `--touch`, or Bitwarden with Argon2id + FIDO2) and keep
  an offline recovery `age1pq1...` key encrypted symmetrically (`gpg --symmetric --cipher-algo AES256`) on air-gapped
  backup media.

## 2. Post-AI workstation posture

2025-2026 AI lab findings (Anthropic Claude Mythos Preview / Project Glasswing zero-day discovery, Google DeepMind Big
Sleep & CaMeL prompt-injection boundary research, METR/Redwood containment incidents, and Yubico 5.8 / CTAP 2.3
per-action intent proofs) establish that ambient credentials on developer workstations are unsafe when autonomous AI
agents run locally:

- **No ambient SOPS credentials in agent environments**: Never export `VAULT_TOKEN`, `SOPS_AGE_KEY`, `SOPS_AGE_KEY_FILE`,
  or mount `~/.config/gcloud` into shells, containers, or microVMs shared with AI coding agents.
- **Ephemeral per-command scope**: Inject credentials only for the single `sops` / `sops exec-env` invocation, keep
  OpenBao token TTLs short, and revoke + verify denial (`scripts/sops-verify-denial.sh`) immediately after suspected
  exposure.
- **Hardware presence via Shamir 2-of-2**: Pairing a software PQ key (`age1pq1...`) or KMS token with a physical YubiKey
  group under `shamir_threshold: 2` ensures host disk or vault RAM compromise alone cannot silently decrypt SOPS files
  without physical hardware touch.

## 3. The two YubiKey profiles side by side

| Property                                     | A. Standalone YubiKey (`age1yubikey1...`)                                  | B. PQ key in YubiKey-gated KeePass (`age1pq1...`)                                          |
| -------------------------------------------- | -------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------ |
| Post-quantum                                 | No. P-256 falls to Shor; git ciphertext is HNDL exposed                    | Yes. ML-KEM-768 + X25519 for the wrap, AES-256-GCM for data                                |
| Where the key lives                          | Inside the YubiKey, not exportable                                         | KDBX 4 entry (AES-256/ChaCha20 + Argon2); unlock factor is HMAC-SHA1 (symmetric)           |
| Malware or prompt-injected agent on the host | Cannot extract the key; needs a touch (+PIN) per use                       | Cannot read the DB without password and a touch; key sits in memory during one `sops` call |
| Touch semantics                              | Per decrypt                                                                | Per `keepassxc-cli` call (DB open); one more per decrypt if the YubiKey group is added     |
| Hardware flaw exposure                       | YubiKey 5 firmware before 5.7: EUCLEAK (ECDSA side channel, not patchable) | Not on the HMAC factor; software key is exposed to host compromise while loaded            |
| Recovery                                     | Second YubiKey recipient                                                   | Second YubiKey with the same HMAC secret, second PQ key stored offline                     |

Neither profile defeats a touch that the user gives for a different request (a touch does not show what it approves).
Run `sops` only from the user's own terminal. A future PQ YubiKey would let profile A become PQ, but today
`age-plugin-yubikey` 0.5.x (nixpkgs) is classical, Yubico's PQC YubiKey is a beta on new hardware (existing YubiKey 5
cannot be upgraded), and no SOPS integration with `age1tagpq1...` has been verified here.

## Sources

- NIST IR 8547 (ECC/RSA deprecation 2030, disallowance 2035): https://csrc.nist.gov/pubs/ir/8547/ipd
- NIST FIPS 203 (ML-KEM): https://csrc.nist.gov/pubs/fips/203/final
- Google DeepMind CaMeL (prompt injection external capability boundaries, 2025): https://arxiv.org/abs/2503.18813
- Anthropic threat intelligence & Project Glasswing (2025-2026): https://www.anthropic.com
- Yubico Firmware 5.8 / CTAP 2.3 human-in-the-loop authorization (2026): https://www.yubico.com
- Yubico PQC beta program (new hardware, not for production, 2026): https://www.yubico.com/pqc-beta-program/
