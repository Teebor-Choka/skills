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

## Sources

- NIST IR 8547 (ECC/RSA deprecation 2030, disallowance 2035): https://csrc.nist.gov/pubs/ir/8547/ipd
- NIST FIPS 203 (ML-KEM): https://csrc.nist.gov/pubs/fips/203/final
- Google DeepMind CaMeL (prompt injection external capability boundaries, 2025): https://arxiv.org/abs/2503.18813
- Anthropic threat intelligence & Project Glasswing (2025-2026): https://www.anthropic.com
- Yubico Firmware 5.8 / CTAP 2.3 human-in-the-loop authorization (2026): https://www.yubico.com
