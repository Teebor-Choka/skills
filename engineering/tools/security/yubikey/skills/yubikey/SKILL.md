---
name: yubikey
description: >
  Set up, verify, repair, or migrate (firmware upgrade) YubiKey-backed SSH, GPG, FIDO2, commit
  signing, and KDBX 4 / Bitwarden vault unlock (OTP Slot 2 --touch). Use only when the user asks.
  Not for legacy Yubico OTP, PIV smart-card login, other tokens, or generic SSH key rotation. For
  repository secrets with SOPS, use the sops skill. For an offline CA root (PIV or ML-DSA), use
  the offline-ca skill.
license: MIT
compatibility: any
metadata:
  version: "1.0.0"
---

# YubiKey hardware keys

Set up one identity so that no private key exists in cleartext on any disk. Each daily YubiKey generates its own
signing, encryption, and authentication subkeys on the card. A third YubiKey holds the certify-only primary key and
stays offline. SSH uses separate FIDO2 resident keys. The only secret that touches storage is a passphrase-encrypted
backup of the primary key.

The agent coaches and verifies. The human holds every secret. This split is the main design constraint.

**Privacy, Post-Quantum, and Post-AI notices.** State before the first step: (1) prefer an air-gapped local model,
because serials, fingerprints, identity, paths, and outputs stay in session context; (2) YubiKey 5 is classical
ECC/RSA only, so pair it with symmetric AES-256 backups, a symmetric password vault (KDBX 4 with OTP Slot 2 `--touch`,
or Bitwarden with FIDO2), or SOPS `shamir_threshold: 2` for post-quantum confidentiality at rest; (3) on AI-agent
workstations, avoid ambient authority (`b7-touch.sh --post-ai` for `Touch: On`, no `ControlPersist` on privileged
hosts, isolate agent sandboxes from credential sockets). Details: `references/post-quantum-post-ai.md`.

## Operating contract

- Never ask for, read, log, or store a PIN, Admin PIN, Reset Code, passphrase, or recovery code. The user types them at
  the prompt. If a user pastes one anyway, do not repeat it.
- Scripts that prompt run in the user's terminal or on Tails. In session, ask each physical confirmation interactively
  (Claude Code: AskUserQuestion; Antigravity: ask_question) and run only non-interactive scripts.
- Before every physical action (plug, unplug, touch, format, flash, write), wait for the user's answer. Never chain steps.
- Ask for explicit confirmation immediately before each irreversible command: `keytocard`, `revkey`,
  `ykman openpgp reset`, `ykman fido reset`, `ykman piv reset`, `ykman otp delete`, overwriting OTP Slot 2, key-attribute
  changes on a card holding keys, primary-key revocation, or destroying a backup.
- Follow every step with a scripted, read-only check: `scripts/verify.sh` (plan/markers), `scripts/fw-check.sh`
  (firmware floor), and `scripts/c-check.sh` (plugged-in key; pass `--post-ai` / `--check-otp-slot2` when enabled).
  Continue only on PASS.
- Use full 40-character fingerprints. Treat stray `cccccd...` strings as accidental OTP Slot 1 touches and re-ask.
- A prompt that names no secret is a guess: ask for the window title or a photo before typing.
- Format each step: a short explainer, numbered physical steps, then `scripts/progress.sh`.

## Who runs what

| Where                          | Who                       | Scripts                                                                                                                                      |
| ------------------------------ | ------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------- |
| Daily machine, in session      | agent, after confirmation | `init-plan.sh`, `fw-check.sh`, `key-read.sh`, `key-genuine.sh`, `tails-fetch.sh`, `usb-prepare.sh`, `c-import.sh`, `c-check.sh`, `verify.sh` |
| Daily machine, user's terminal | user                      | `00-init.sh`, `10-verify-keys.sh`, `b1b-vault-slot2.sh`                                                                                      |
| Tails, offline                 | user, no agent            | `go.sh` (`b0`-`b9` in order), optional `b1b-vault-slot2.sh` (OTP Slot 2), `b7-touch.sh --post-ai`                                            |

Read `references/state.md` for state layout, `YKHK_*` overrides, tool resolution, and the full done-means list.
Read `references/inputs.md` before step 1 and ask only for missing inputs. Read `references/quick-start.md` for the
per-phase overview when asked.

## Phases

Each phase has an exit check. Do not start the next phase until it passes.

1. **A. Prepare** (`references/ceremony.md` part A): keys genuine (`fw-check.sh` >= 5.7.4), Tails verified and flashed
   (Persistent Storage: Additional Software + Persistent Folder only, `ykman` installed), sticks 2-3 formatted,
   `usb-prepare.sh` digest written on paper.
2. **B. Ceremony** (Tails, offline; part B): verify `~/scripts` against paper `SHA256SUMS`, run `sh ~/scripts/go.sh`
   (plus optional `b1b-vault-slot2.sh` for KDBX 4 OTP Slot 2 `--touch`). Exit: both backups restored (B5) before
   `keytocard` (B6), 6 expiring subkeys, touch read back, SSH handles on stick 3.
3. **C. Daily machine** (`references/daily-machine.md`, `references/vault.md`): `c-import.sh` (paper fingerprint) and
   `c-check.sh` pass per key; `ssh -T` greets with each key; GitHub keys + 2FA + recovery codes saved; signed commit
   shows `Good signature`; optional vault offload configured.
4. **D. SOPS secrets** (optional; handled by the `sops` skill). Phase E does not wait for D.
5. **E. Recovery & upgrades** (`references/recovery.md`, `references/firmware-upgrade.md`): root key, sticks 1-2, and
   recovery codes stored apart; loss and firmware-migration runbooks reviewed.

## Failure handling

- Restore test fails (B5): stop. Do not run `keytocard`; RAM keyring is the only copy of the primary key.
- PIN counter dropped: stop and read counters (`ykman openpgp info`, `ykman fido info`, no PIN needed) before retrying
  (FIDO2: 8 tries; OpenPGP User/Admin PIN: 3).
- Subkey has no expiry before B4: B4 refuses. Fix with `subkey-expiry.sh PERIOD FPR...`.
- Firmware below 5.7.4 (or planned upgrade to 5.8 / PQC hardware): firmware is immutable; follow
  `references/firmware-upgrade.md` to replace hardware and migrate keys.
- Tool or output differs from references: check `references/known-gaps.md` and `--help`, then record the difference.

## References

| File                                 | Read when                                                                                  |
| ------------------------------------ | ------------------------------------------------------------------------------------------ |
| `references/ceremony.md`             | Preparing or running the ceremony, or identifying which prompt wants which secret.         |
| `references/daily-machine.md`        | After the ceremony: tools, import, SSH, GitHub, Git signing, daily habits.                 |
| `references/vault.md`                | Pairing KDBX 4 (OTP Slot 2 `--touch`) or Bitwarden (FIDO2) with YubiKey; two-vault split.  |
| `references/firmware-upgrade.md`     | Auditing firmware (`fw-check.sh`), upgrading daily/root/PQC/PIV hardware, wiping old keys. |
| `references/recovery.md`             | A key is lost, broken, or stolen, or a subkey expires or needs renewal.                    |
| `references/post-quantum-post-ai.md` | Post-quantum and post-AI posture, symmetric fallbacks, blast-radius isolation.             |
| `references/team.md`                 | Scope is a team: registry, release gate, offboarding, rehearsal.                           |
| `references/known-gaps.md`           | A step behaves differently than written, or before publishing changes.                     |
| `references/sources.md`              | Citing or re-checking a claim.                                                             |

Rehearsal tests (no card): `tests/rehearse-ceremony.sh`, `tests/rehearse-steps.sh`. Opt-in read-only hardware check:
`YKHK_ALLOW_HARDWARE_TESTS=1 sh tests/hardware-yubikey.sh` (add `YKHK_CHECK_OTP_SLOT2=1` when using Slot 2).
