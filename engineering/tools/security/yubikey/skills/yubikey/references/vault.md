# Password Vault + YubiKey Manual (KDBX 4 and Hardware-2FA Vaults)

This manual covers pairing YubiKey 5 hardware with a symmetric password vault so you can offload secrets that YubiKey 5
cannot hold or run on-card (hybrid PQ `age1pq1...` keys, offline `ML-DSA` recovery keys, multi-host/legacy SSH keys,
recovery codes, TOTP backup seeds, and API tokens) while staying post-quantum safe at rest and hardened against
autonomous AI agent threats.

It applies to any **KeePass / KDBX 4** client (KeePassXC, KeePassDX, Strongbox) and any **hardware-2FA vault** (such as
Bitwarden). For the threat model behind these settings, see `references/post-quantum-post-ai.md`.

## Contents

- Two-vault split (blast-radius compartmentalization)
- Option 1: KeePass / KDBX 4 with YubiKey OTP Slot 2 (`--touch`)
- Option 2: Hardware-2FA vault (Bitwarden with FIDO2)
- SSH agent and browser/socket hardening
- Ephemeral SOPS decryption from a vault
- Loss and recovery runbook

## Two-vault split (blast-radius compartmentalization)

Separate routine credentials from high-trust keys so a compromised browser or AI coding session never gains silent
access to infrastructure keys:

| Vault                                                 | Examples of stored secrets                                                                                                    | Hardening settings                                                                                                                                                                 |
| ----------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **Daily vault** (e.g. `daily.kdbx` or standard vault) | Routine website logins, low-privilege SSH keys, non-production tokens.                                                        | Auto-lock on screen lock, suspend, and 5-15 min idle. Bitwarden: _On system lock -> Log out_. SSH agent: per-key confirmation (`ssh-add -c` / approve-per-use) and remove-on-lock. |
| **High-trust vault** (e.g. `vault-high.kdbx`)         | SOPS `age1pq1...` private keys, production/infra SSH keys, OpenBao/cloud break-glass, 2FA recovery codes, backup passphrases. | **Browser integration OFF, Auto-Type OFF, SSH agent auto-load OFF.** Unlock only for a single operation; auto-lock in 60-120 seconds.                                              |

## Option 1: KeePass / KDBX 4 with YubiKey OTP Slot 2 (`--touch`)

KDBX 4 derives the database key with **Argon2id** over a composite key (strong master passphrase + 160-bit HMAC-SHA1
Challenge-Response in YubiKey OTP Slot 2) and encrypts the vault with **AES-256** or **ChaCha20** (128-bit post-quantum
security against Grover's algorithm). OTP Slot 2 uses no slots from OpenPGP, FIDO2, or PIV.

### 1. Generate ONE shared secret offline and back it up symmetrically

On offline Tails (in RAM, `umask 077`), generate a single 20-byte (40-hex) HMAC-SHA1 secret:

```sh
openssl rand -hex 20
```

Before programming any key:

1. Write the 40-hex secret on a sealed paper card stored apart from your YubiKeys.
2. Save a symmetrically encrypted copy (`gpg --symmetric --cipher-algo AES256`) onto your offline LUKS backup stick.
3. Never pass the 40-hex secret on the `ykman` command line (visible in `ps` and shell history).

### 2. Program the same secret onto every daily YubiKey and a spare key

Run `scripts/b1b-vault-slot2.sh` once per key (for example `nano`, `nfc`, and a cold spare):

```sh
sh scripts/b1b-vault-slot2.sh nano
sh scripts/b1b-vault-slot2.sh nfc
```

What the script enforces:

- Deletes factory OTP Slot 1 (which otherwise types stray `cccccd...` strings on accidental touch) while keeping the
  OTP USB/NFC interface enabled for Slot 2.
- Programs Slot 2 with `ykman otp chalresp --touch 2` (interactive key prompt; secret never enters `argv`; `--touch`
  always required so no background process can silently derive the vault key).
- Reads back `ykman otp info` to verify Slot 1 is empty and Slot 2 is programmed.

### 3. Configure the KDBX 4 database

When creating or updating `daily.kdbx` and `vault-high.kdbx` in KeePassXC (or another KDBX 4 client):

- **Format**: KDBX 4.
- **Encryption algorithm**: AES-256 or ChaCha20.
- **Key derivation function**: Argon2id (tune memory/iterations to ~0.5-1.0s unlock on your daily machine).
- **Composite key**: strong independent master passphrase + **Challenge-Response** pointing at **YubiKey Slot 2**.
- **Verify all keys**: lock the database and test unlocking it with Nano, then lock and test with NFC (and spare).

### 4. Harden KeePassXC client settings

For KeePassXC (`keepassxc.ini` or Settings UI):

- Lock database on session lock, suspend/lid close, and idle timeout (5-15 min for `daily.kdbx`, 60-120s for
  `vault-high.kdbx`).
- Clear clipboard after 10-15 seconds.
- On `vault-high.kdbx`: disable Browser Integration, Auto-Type, and SSH Agent auto-add completely.
- Treat the KeePassXC config directory (`~/.config/keepassxc/keepassxc.ini`) as security-sensitive: if an untrusted
  process can edit it, it can re-enable browser/CLI hooks. Keep AI agent sandboxes isolated from `~/.config/keepassxc`
  and from the vault `.kdbx` files.

## Option 2: Hardware-2FA vault (Bitwarden with FIDO2)

If you use Bitwarden (cloud or self-hosted Vaultwarden):

1. Set the vault KDF to **Argon2id** (Settings -> Security -> Keys) with a strong independent master password.
2. Register **both** daily YubiKeys (Nano and NFC) as **FIDO2 WebAuthn** two-step login keys (not legacy Yubico OTP).
3. Download and seal the Bitwarden 2FA recovery code offline (paper + encrypted backup stick) away from the YubiKeys.
4. Set **Vault timeout** to _On system lock_ and **Vault timeout action** to **Log out** (not _Lock_). Logging out wipes
   local cached keys and forces a full re-authentication with hardware FIDO2 touch on next use.
5. Keep periodic offline encrypted vault exports (`gpg --symmetric --cipher-algo AES256`) on air-gapped storage as a
   symmetric fallback against account lockout or service outage.

## SSH agent and browser/socket hardening (Post-AI posture)

On workstations running autonomous AI agents:

- **Tier-0 SSH keys stay on the YubiKey** (`ed25519-sk`, `verify-required`, `AddKeysToAgent no`). Never offload Tier-0
  GitHub/admin keys to a software vault.
- **Tier-1 software SSH keys loaded from a vault** (multi-host or legacy targets that lack `-sk` support):
  - Require per-use confirmation (`ssh-add -c` / KeePassXC "Require user confirmation when this key is used").
  - Enable "Remove key from agent when database is locked".
  - Disable `ControlPersist` (or cap at 5-10 min only for non-privileged hosts; never enable `ControlPersist` on
    production or admin hosts).
- **Tighten YubiKey OpenPGP touch policy**: use `scripts/b7-touch.sh --post-ai <label>` to set both Signature and
  Decryption touch to `On` (`On On Off`), removing the 15-second `Cached` window, and verify with
  `scripts/c-check.sh --post-ai --check-otp-slot2`.
- **Isolate AI agent sandboxes**: never bind-mount or forward host `SSH_AUTH_SOCK`, `gpg-agent`, KeePassXC native
  messaging sockets, `~/.config/keepassxc`, `~/.config/gcloud`, or `.kdbx` files into AI agent sandboxes or dev
  microVMs.

## Ephemeral SOPS decryption from a vault

Store hybrid PQ `age1pq1...` private keys in `vault-high.kdbx` (or Bitwarden) rather than cleartext files on disk, and
run single SOPS commands via the `sops` skill's `scripts/sops-exec-vault.sh` wrapper. It fetches `SOPS_AGE_KEY` into a
single subshell for `sops` only, never writes the key to disk, and unsets it on exit.

## Loss and recovery runbook

- **One daily YubiKey lost or stolen**:
  - KDBX 4: unlock the vault with your remaining daily key. Rotate the OTP Slot 2 secret on a fresh ceremony if the lost
    key may be paired with a stolen `.kdbx` copy (re-program remaining + replacement keys with a new 40-hex secret,
    update the KDBX 4 composite key, update the offline symmetric backup).
  - Bitwarden: remove the lost key's FIDO2 registration immediately and register the replacement key.
- **All YubiKeys lost or broken**:
  - KDBX 4: buy a fresh YubiKey (`fw >= 5.7.4`), restore the 40-hex secret from your sealed paper or offline `AES256`
    backup into OTP Slot 2 (`b1b-vault-slot2.sh`), and unlock the database.
  - Bitwarden: recover access with your sealed 2FA recovery code or offline encrypted export, register fresh YubiKeys,
    and rotate the recovery code.
