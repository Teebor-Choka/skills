# Known gaps

Solved gotchas are written into the step they affect (`ceremony.md`, `daily-machine.md`, the scripts). What stays here is
unverified. Update it during a real run with the exact command, tool version and result.

## Verified in a real run

Tails 7.17 with `ykman` 5.6.1 and GnuPG 2.4.x; YubiKey 5C, 5C Nano, 5C NFC on firmware 5.7.4; macOS with nixpkgs OpenSSH 10.4p1/10.5.
FIDO2 `ssh-keygen -t ed25519-sk` works on Tails. `ykman openpgp access set-signature-policy once` exists and works.

## Unverified

| Area                                      | Gap                                                                                                                                                                | How to check                                                                                              |
| ----------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------ | --------------------------------------------------------------------------------------------------------- |
| `card_fprs`                               | Reads the `fpr:` line of `gpg --card-status --with-colons` as sign, encrypt, authenticate. Not run against a card yet.                                             | `gpg --card-status --with-colons \| grep ^fpr`. `b3-subkeys.sh` stops if it does not return three values. |
| gpg menu automation                       | `key-attr`, `addcardkey` and `keytocard` stay manual: scripting menus is brittle across GnuPG versions and was not tested on a card. The scripts check the result. | Compare against a real run before automating.                                                             |
| Why `addcardkey` wants the User PIN       | Seen twice. The reason is not confirmed.                                                                                                                           | Read the pinentry title each time.                                                                        |
| PIN cache lifetime                        | Whether `gpg-agent`'s `default-cache-ttl` affects card PINs is unmeasured. The card session (`Once`) is what holds the PIN.                                        | After a replug, count PIN windows over a work session.                                                    |
| `ControlPersist`                          | GitHub's server-side idle timeout is unknown.                                                                                                                      | Run two `git` commands 10 minutes apart and count prompts.                                                |
| `quick-set-expire` on card-backed subkeys | Tested on software subkeys only.                                                                                                                                   | Run it on the real identity and list.                                                                     |
| Firmware 5.8                              | Released July 2026 (CTAP 2.3, persistent UV tokens); not tested against `c-check.sh` on physical 5.8 hardware yet.                                                 | Run `YKHK_ALLOW_HARDWARE_TESTS=1 sh tests/hardware-yubikey.sh` on a 5.8 key.                              |
| Phone flows                               | NFC for GitHub 2FA and OpenPGP over NFC on Android untested. iOS OpenPGP on this card is unsupported.                                                              | Test on the actual phone and browser.                                                                     |
| Windows                                   | Unsupported.                                                                                                                                                       | A candidate build must pass the full set in `team.md`.                                                    |

- **ykman cache.** `nix_bin` caches the store path of `ykman` in the state dir until it is garbage collected or the file
  `nixbin.ykman` is deleted, so the version can lag nixpkgs.

## Design limits and post-quantum posture to state to users

- **YubiKey 5 is classical-only and immutable.** Firmware 5.7.4+ and 5.8 run classical ECC/RSA only and cannot run ML-KEM or ML-DSA on-card. Yubico's next-generation PQC YubiKey (ML-DSA/ML-KEM for FIDO2 and PIV) is in beta, not general retail availability.
- **What is already post-quantum safe today:** SSH transport uses hybrid PQ KEX (`mlkem768x25519-sha256`, default in OpenSSH 10.0+); encrypted primary-key backups use symmetric AES-256 (`gpg --symmetric --cipher-algo AES256`, 128-bit PQ security against Grover's algorithm).
- **What must NOT rely on classical ECC alone:** Long-lived Git-committed secrets (SOPS) are Harvest-Now-Decrypt-Later targets under NIST IR 8547 (ECC/RSA deprecated after 2030, disallowed after 2035). Never encrypt SOPS files solely to a YubiKey OpenPGP subkey: use the `sops` skill (KMS/OpenBao, hybrid PQ `age1pq1...`, or Shamir `key_groups` pairing a PQ group with the YubiKey).
- GitHub cannot tell hardware keys from software keys. The control is discipline.
- A live attacker on an unlocked machine can still ask the card to sign. The touch policy limits silent use.
- `ssh` with `verify-required` cannot cache the PIN. A reused connection trades the touch for convenience.
- A cached OpenPGP touch stays valid for about 15 seconds.
- Nothing closes the GnuPG PIN cache automatically.
- A handle made from the card is useless without the key, PIN and touch, but it exposes a credential ID. A file that only
  looks like a handle is a different matter: check the key type (`ED25519-SK`) and the fingerprint against the paper from B8.

## Version floors

- YubiKey firmware 5.7.4 or later (fixes YSA-2024-03 / EUCLEAK and YSA-2025-02; see `sources.md`).
- GnuPG 2.4 or later; GPGME 2.3.1 or later for any app linking GPGME (fixes CVE-2026-129975).
- OpenSSH 10.0 or later (hybrid PQ KEX `mlkem768x25519-sha256` + FIDO2 `verify-required`; minimum 8.4 for FIDO2 alone).
- `ykman` 5.x syntax; `pam-u2f` 1.3.1 or later if PAM U2F is used (YSA-2025-01).
