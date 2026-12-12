# YubiKey Firmware Upgrade and Hardware Migration

YubiKey firmware (`5.7.4`, `5.8`, and the PQC YubiKey beta) is permanently burned into the secure element at the factory
and **cannot be updated in the field**. Upgrading firmware always means replacing the physical YubiKey and migrating keys
onto the new hardware.

## Contents

- Firmware floor and audit
- Upgrade daily YubiKeys (staggered, zero downtime)
- Upgrade the root YubiKey (same classical identity)
- Migrate across algorithm generations (YubiKey 5 to PQC YubiKey)
- Migrate an offline PIV CA root
- Wipe and retire old hardware

## Firmware floor and audit

Run the read-only audit script on each key (one plugged in at a time, no PIN required):

```sh
sh scripts/fw-check.sh
```

| Firmware range     | Status   | Action                                                                                                                                 |
| ------------------ | -------- | -------------------------------------------------------------------------------------------------------------------------------------- |
| Below `5.7.0`      | **FAIL** | Affected by YSA-2024-03 (EUCLEAK) and YSA-2025-02. Replace the key.                                                                    |
| `5.7.0` to `5.7.3` | **FAIL** | Affected by YSA-2025-02 (FIDO CTAP2 non-conformance). Replace the key.                                                                 |
| `5.7.4` to `5.7.x` | **PASS** | Meets the `5.7.4` floor. Firmware `5.8+` adds CTAP 2.3 human-in-the-loop authorization; upgrade on your next hardware cycle if needed. |
| `5.8.0` or later   | **PASS** | Meets the floor and `5.8+` line. Still classical ECC/RSA only; future PQC hardware requires a full identity migration.                 |

## Upgrade daily YubiKeys (staggered, zero downtime)

Never replace both daily keys in the same change. Upgrade one daily key (for example Nano) while the other (NFC) stays
active, verify every workflow on the replacement, and only then repeat for the second daily key.

1. **Verify the replacement hardware (daily machine).** Plug in ONLY the new key, run `sh scripts/fw-check.sh`, and
   confirm genuineness at https://www.yubico.com/genuine/. Update `devices.tsv` (run `key-read.sh` and `key-genuine.sh`
   for the replacement label, or record the new serial alongside the old label if adding a temporary label).
2. **Start an offline Tails session with the root card.** Follow `recovery.md` ("Start every offline session with the
   root card"): verify `SHA256SUMS` against your paper digest, run `renew-start.sh` with your paper B2 fingerprint and
   `public.asc` digest, then plug in the root card and run `gpg --card-status`.
3. **Provision the new daily key (offline Tails).** Never copy private keys from the retiring key. Generate fresh
   credentials on the new hardware:
   - `sh ~/scripts/b1-pins.sh <label>` (set OpenPGP PINs, FIDO2 PIN, delete factory OTP Slot 1).
   - If you unlock a KDBX 4 vault with OTP Slot 2: `sh ~/scripts/b1b-vault-slot2.sh <label>` using your existing 40-hex
     secret from the sealed offline backup (`vault.md`).
   - `sh ~/scripts/b3-subkeys.sh <label>` (generate three fresh expiring subkeys on the new card).
   - `sh ~/scripts/b7-touch.sh <label>` (or `--post-ai` for `Touch: On` on signing and decryption).
   - `sh ~/scripts/b8-ssh.sh <label>` (generate a fresh FIDO2 resident SSH key; write its fingerprint on paper).
4. **Export updated public state to stick 3.** Export `public.asc`, update `ceremony-record.txt` (keep the old card's
   subkeys listed until revoked), and write the new `sha256sum public.asc` digest on paper.
5. **Register and verify on the daily machine.**
   - Run `c-import.sh` with your paper primary fingerprint, stick path, and new paper digest (set `YKHK_SUBKEYS` to the
     total subkey count in `public.asc`, including old and new subkeys).
   - Fetch the new SSH handle with `ssh-keygen -K` (verify type `ED25519-SK` and paper fingerprint) and install it at
     `~/.ssh/id_ed25519_sk_<label>` (mode `0600`).
   - Upload the new SSH Authentication Key, updated GPG key, and new FIDO2 2FA security key to GitHub and any IdPs or
     vaults (for Bitwarden, register the new key as a FIDO2 2FA key).
   - If SOPS uses a hardware group (`sops` skill), add the new key's OpenPGP fingerprint or `age-plugin-yubikey`
     recipient to `.sops.yaml`, run `scripts/sops-validate-config.sh .sops.yaml`, and run `sops updatekeys`.
   - Prove the replacement works end to end: `c-check.sh` (with `--post-ai` / `--check-otp-slot2` if used), `ssh -T`,
     one signed Git commit (`Good signature`), vault unlock, and SOPS decrypt.
6. **Revoke and remove the retiring daily key.** Only after step 5 passes completely:
   - Start an offline Tails session with the root card (`recovery.md`) and revoke the retiring key's three subkeys
     (`revkey`), export `public.asc`, write the new paper digest, and update GitHub + daily machine keyring.
   - Remove the retiring key's SSH key, 2FA security key, and passkey from GitHub and IdPs.
   - Remove the retiring key from `.sops.yaml` and run `sops updatekeys`.
   - Wipe and retire the old key (below).
7. **Repeat for the second daily key** after running on the first replacement for at least one normal work cycle.

## Upgrade the root YubiKey (same classical identity)

When replacing a working root YubiKey (for example, moving from firmware `< 5.7.4` to `5.7.4+` or `5.8`) while keeping
the same primary identity, daily keys do not change.

1. Verify the new root YubiKey on the daily machine (`sh scripts/fw-check.sh` and https://www.yubico.com/genuine/).
2. Boot Tails offline and restore the tested symmetric `AES256` backup bundle (`identity-backup.tar.gpg`) into RAM
   (`recovery.md`, "Root card fails, still in your possession").
3. Compare the primary fingerprint against your paper B2 record (never against the USB stick) and certify a throwaway
   identity as in `ceremony.md` B5 to prove the restored key signs cleanly.
4. Plug in ONLY the new root YubiKey:
   - Change factory PINs (`b1-pins.sh`).
   - Move the primary key onto the new card (`b6-keytocard.sh`, after explicit confirmation).
   - Set `Touch: On` (`b7-touch.sh`).
   - Verify with `assert-card.sh B6` and `assert-card.sh B7.<root>`.
5. Wipe and retire the old root YubiKey (below). Store the new root YubiKey apart from the backup sticks and daily keys.

## Migrate across algorithm generations (YubiKey 5 to PQC YubiKey)

Classical Ed25519 / Curve25519 / P-256 / P-384 keys cannot be converted in place into post-quantum ML-DSA or ML-KEM
hardware slots. When migrating from YubiKey 5 to future post-quantum YubiKey hardware:

1. Run a fresh offline ceremony on the PQC hardware to create a new primary identity and daily credentials.
2. Add the new PQ recipients to `.sops.yaml`, validate with `sops-validate-config.sh`, and re-encrypt every secret file
   with `sops updatekeys` (keep existing symmetric/PQ Layer 1 coverage throughout the transition).
3. Dual-register the new SSH, GPG, and FIDO2 credentials on GitHub, IdPs, and vaults; verify every workflow end to end.
4. Switch Git `user.signingkey` and SSH config to the new hardware.
5. Revoke the legacy classical primary identity (or subkeys), remove legacy entries from `.sops.yaml` + `sops updatekeys`,
   and wipe the retiring hardware.

## Migrate an offline PIV CA root

In the `offline-ca` skill (Path A, YubiKey 5 PIV slot `9c`), `root.key` was shredded after the ceremony and **cannot be
exported** from the old YubiKey. Upgrading PIV hardware (or migrating from P-384 to FIPS 204 `ML-DSA-87` before the
NIST IR 8547 2030/2035 deadline) always requires a new root CA:

1. Run the `offline-ca` ceremony on the new hardware (or Path B `ML-DSA-87` offline root) to create a new `root.crt` and
   name-constrained intermediate.
2. Roll out the new `root.crt` to every client trust store while the old root remains trusted.
3. Switch the online issuing CA to the new intermediate and re-issue active leaf certificates.
4. Remove the old `root.crt` from trust stores only after all active leaves chain to the new root, then wipe the old
   PIV YubiKeys (`ykman piv reset`, after explicit confirmation).

## Wipe and retire old hardware

Before disposing of, storing as cold spare, or reassigning any retired YubiKey, confirm every replacement check passed,
then ask for explicit confirmation before each reset command (one key plugged in at a time):

```sh
env -u PYTHONPATH -u PYTHONHOME ykman openpgp reset
env -u PYTHONPATH -u PYTHONHOME ykman fido reset     # requires touch within 5 seconds of replug
env -u PYTHONPATH -u PYTHONHOME ykman piv reset
env -u PYTHONPATH -u PYTHONHOME ykman otp delete 1   # ignore error if already empty
env -u PYTHONPATH -u PYTHONHOME ykman otp delete 2   # ignore error if already empty
```

Read back every applet to confirm no keys or slots remain:

```sh
env -u PYTHONPATH -u PYTHONHOME ykman openpgp info
env -u PYTHONPATH -u PYTHONHOME ykman fido info
env -u PYTHONPATH -u PYTHONHOME ykman piv info
env -u PYTHONPATH -u PYTHONHOME ykman otp info
```
