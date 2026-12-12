# Post-Quantum, Post-AI, and Hardware + Vault Hybrid Posture

This reference defines the post-quantum and post-AI posture for pairing YubiKey 5 hardware with a password vault
(any **KeePass/KDBX 4** storage such as KeePassXC, KeePassDX, or Strongbox, or a hardware-2FA vault such as
**Bitwarden**), including symmetric recovery fallbacks when hardware tokens are lost or cannot yet execute post-quantum
algorithms on-card.

## 1. Notifications to state to the user before setup

- **Post-Quantum notice**: YubiKey 5 firmware (`5.7.4+` and `5.8`) is immutable and classical-only (ECC/RSA). Under
  NIST IR 8547 (classical ECC/RSA deprecated after 2030, disallowed after 2035), do not rely on classical ECC alone for
  long-lived confidentiality at rest (Git-committed SOPS files or 10-year offline CA roots). Use hybrid post-quantum
  keys (`age1pq1...`), symmetric AES-256 KMS/OpenBao/backups, or SOPS `shamir_threshold: 2` pairing a PQ-safe group
  with the YubiKey.
- **Post-AI notice**: 2025-2026 findings from frontier AI labs (machine-paced zero-day/LPE discovery, prompt injection
  requiring deterministic external boundaries, and ambient-credential harvesting by autonomous agents) mean ambient
  authority on a developer workstation is unsafe. On machines running AI coding agents, silent caching windows
  (`Touch: Cached`, SSH `ControlPersist 1h`, exposed `SSH_AUTH_SOCK`/`gpg-agent`, long-lived `VAULT_TOKEN`/ADC, or an
  always-unlocked password vault with unconfirmed SSH keys) let a compromised or prompt-injected process sign, push, or
  decrypt without human intent.

## 2. Why YubiKey + a symmetric vault (KDBX 4 or Bitwarden) is post-quantum safe at rest

Both vault classes protect stored secrets at rest with symmetric 256-bit encryption (128-bit post-quantum security
against Grover's algorithm), with no classical public-key stanza in the encrypted vault payload:

- **KeePass / KDBX 4 storage (e.g. KeePassXC, KeePassDX, Strongbox)**: local-first encrypted `.kdbx` database using
  **Argon2id** over a composite key: a strong master passphrase plus a **160-bit (20-byte / 40-hex) HMAC-SHA1
  Challenge-Response secret** in **YubiKey OTP Slot 2** with `--touch` (`ykman otp chalresp --touch 2`; keep OTP Slot 1
  deleted to prevent stray `cccccd...` strings and keep the OTP USB/NFC interface enabled). Encrypts the vault with
  **AES-256 or ChaCha20**. Uses zero slots from OpenPGP, FIDO2, or PIV.
- **Hardware-2FA cloud/self-hosted vaults (e.g. Bitwarden)**: encrypts vault data end-to-end with **AES-256** (KDF
  Argon2id recommended) and gates login with **YubiKey FIDO2/WebAuthn** (register both daily keys). Set the vault
  timeout trigger to _On system lock_ and the action to _Log out_ (not merely _Lock_) so re-entry requires the full
  login and hardware FIDO2 factor.

## 3. Symmetric fallbacks for vaults and YubiKey utilities

Never let loss of physical hardware or classical-only firmware become a permanent lockout or quantum downgrade:

- **KDBX 4 OTP Slot 2 symmetric fallback**: Generate the 20-byte (40-hex) HMAC-SHA1 secret offline in RAM (never pass it
  on `ykman` CLI argv), program the **same** secret into all daily YubiKeys plus a spare/backup YubiKey (each with
  `--touch`), and seal a copy of the 40-hex secret offline (paper away from the keys plus symmetrically encrypted
  `gpg --symmetric --cipher-algo AES256` on LUKS backup media). If every YubiKey is lost, program a fresh key from the
  offline secret to regain vault access.
- **Cloud/self-hosted vault (Bitwarden) symmetric fallback**: Keep an offline encrypted vault export (symmetric
  `AES256`) plus printed/sealed 2FA recovery codes stored apart from the YubiKeys.
- **YubiKey OpenPGP & offline CA symmetric fallback**: Both `yubikey` (`b4-backup.sh` for the OpenPGP primary key) and
  `offline-ca` (`ca-backup-mldsa.sh` for the `ML-DSA-87` root key) back up root material using symmetric
  `gpg --symmetric --cipher-algo AES256` with an independent high-entropy passphrase. Recovery depends on no classical
  asymmetric algorithm and remains Grover-resistant.
- **SOPS symmetric + PQ fallback**: Store hybrid PQ `age1pq1...` recovery keys encrypted symmetrically with AES-256
  offline (or inside a high-trust vault), and pair daily YubiKey access with a PQ-safe group (`age1pq1...`, OpenBao
  `aes256-gcm96`, or GCP KMS) under `shamir_threshold: 2`.

## 4. Tiered boundary: YubiKey direct vs offloaded to a vault

| Tier                            | Custody                                                                                           | What belongs here                                                                                                                                                                                 |
| ------------------------------- | ------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **Tier 0 (Hardware-only)**      | YubiKey 5 applets (physical touch)                                                                | OpenPGP primary/daily signing subkeys, Tier-0 FIDO2 SSH (`ed25519-sk`, `verify-required`), WebAuthn 2FA, SOPS hardware half (`shamir_threshold: 2`), KDBX 4 Slot 2 `--touch` unlock factor.       |
| **Tier 1 (Offloaded to vault)** | KDBX 4 (Argon2id + AES-256/ChaCha20 + Slot 2 `--touch`) or Bitwarden (Argon2id + AES-256 + FIDO2) | Post-quantum keys YubiKey 5 cannot run on-card (`age1pq1...`, offline `ML-DSA` recovery), multi-host/legacy software SSH keys, recovery codes, TOTP backup seeds, backup passphrases, API tokens. |

## 5. Hardened Post-AI operating posture

1. **Compartmentalize by blast radius**:
   - **Daily vault** (e.g. `daily.kdbx` or standard vault): routine logins, browser integration (only if needed),
     low-privilege SSH keys with per-key confirmation (`ssh-add -c` / approve-per-use) and remove-on-lock. Auto-lock on
     screen lock, suspend, and 5-15 minutes of idle (for Bitwarden: _On system lock -> Log out_).
   - **High-trust vault** (e.g. `vault-high.kdbx`): `age1pq1...` private keys, production/infra SSH keys, cloud/OpenBao
     break-glass, recovery codes, backup passphrases. **Browser integration OFF, Auto-Type OFF, SSH auto-load OFF**,
     unlocked only for the single operation needed, auto-lock 60-120 seconds.
2. **Eliminate silent touch/session windows on AI-agent workstations**:
   - Prefer `Touch: On` (every operation) over `Touch: Cached` on workstations running autonomous agents.
   - Disable SSH `ControlPersist` on privileged/production hosts.
   - Source `SOPS_AGE_KEY`, `VAULT_TOKEN`, or ADC only inside short-lived per-command subshells, never exported into
     shells shared with AI agents.
3. **Sever AI agent sandboxes from host credential sockets**:
   - Do not forward or mount host `SSH_AUTH_SOCK`, `gpg-agent`, password-manager native-messaging sockets, or
     `~/.config/gcloud` into AI agent sandboxes or dev microVMs.
