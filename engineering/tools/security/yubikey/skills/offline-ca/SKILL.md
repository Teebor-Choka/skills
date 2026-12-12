---
name: offline-ca
description: >
  Create and verify an offline private certificate authority (CA) root on Tails and sign a name-constrained
  intermediate CA. Supports two root paths: (1) YubiKey 5 PIV slot 9c (P-384, imported into two YubiKeys with
  PIN and touch always required) and (2) post-quantum offline root (OpenSSL 3.5+ ML-DSA-87 root and ML-DSA-65
  intermediate, encrypted symmetrically with AES-256 on air-gapped storage). Use when setting up a private PKI
  root, moving a CA root onto hardware, or building a post-quantum internal CA. Not for OpenPGP, SSH, FIDO2
  or commit signing (use the yubikey skill), not for SOPS repo secrets (use the sops skill), not for online
  issuing CAs, and not for root cross-signing rotation.
license: MIT
compatibility: any
metadata:
  version: "1.0.0"
---

# Offline private CA root (YubiKey PIV or post-quantum ML-DSA)

A private PKI has a root CA that signs one name-constrained intermediate and stays offline. Pick one path (`references/runbook.md` has the full comparison and commands):

- **Path A (YubiKey 5 PIV, `p384`)**: ECDSA P-384 imported into two YubiKeys (slot 9c, PIN + touch always), RAM key
  shredded. Maximum TLS/OS compatibility today; 5-year (1825d) default lifetime for pre-2030/2035 NIST IR 8547 re-root.
- **Path B (Post-Quantum, `mldsa87`)**: FIPS 204 `ML-DSA-87` root / `ML-DSA-65` intermediate (OpenSSL 3.5+), 10-year
  lifetime, backed up symmetrically with AES-256 on two air-gapped sticks (YubiKey 5 cannot run ML-DSA).

The agent coaches and runs read-only checks on the daily machine. The human holds every secret and runs the offline
Tails ceremony.

## Operating contract

- **Privacy, Post-Quantum, and Post-AI notices.** State before starting: relayed serials, subjects, and outputs enter
  session logs (prefer an air-gapped local model); classical P-384 roots face NIST IR 8547 deprecation after 2030 (use
  Path B `ML-DSA-87` with symmetric AES-256 offline fallback for 10-year PQ roots); never touch root custody media from
  workstations running autonomous AI agents.
- **No secrets in chat or argv.** Never ask for, read, log, or pass on the command line any PIN, PUK, management key
  (`--pin`, `-P`, `--puk`, `-p`, `--new-pin`, `-n`, `--new-puk`, `--new-management-key`, `-m`), or backup passphrase.
  If a user pastes one, do not repeat it.
- **Wait before every physical action** (plug, unplug, touch, power off). Ask interactively (Claude Code:
  AskUserQuestion; Antigravity: ask_question). Never chain steps.
- **Confirm before every irreversible command**: signing the intermediate, `ykman piv keys import`,
  `ykman piv keys delete`, `ykman piv reset`, and `shred` of `root.key`.
- **Verify with scripts before advancing.** Run `scripts/ca-check-env.sh`, `scripts/ca-check-csr.sh`, and
  `scripts/ca-verify-chain.sh`; continue only on PASS.
- **RAM-only key material.** `root.key` exists only in RAM (`/tmp/ca`, `umask 077`) on offline Tails, never on the
  plain `PUBLIC` USB stick.

## Decide first

| Input                                        | Why it matters                                                                                                                                              |
| -------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Path: YubiKey PIV (`p384`) or PQ (`mldsa87`) | Picks the root algorithm, custody model, and client OpenSSL/TLS requirements.                                                                               |
| Permitted DNS zone(s)                        | Becomes critical `nameConstraints` on the intermediate (`permitted;DNS:...`, plus `excluded;IP:0.0.0.0/0.0.0.0` and `::/0`). Email/URI are not excluded.    |
| Root and intermediate lifetimes              | Path A (`p384`): 5 years (1825 days) default to plan pre-2030/2035 PQC re-root. Path B (`mldsa87`): 10 years (3650 days). Intermediate: 2 years (730 days). |
| Where `root.crt` is published                | Every client must trust it (repo or trust-store package).                                                                                                   |
| Custody separation                           | Path A: two YubiKeys stored apart (verify PIV is empty; `ykman piv reset` wipes all PIV slots). Path B: two encrypted backup sticks stored apart.           |

## Phases

1. **Prepare (online).** Verify the intermediate CSR (`scripts/ca-check-csr.sh`), prepare the Tails stick (`yubikey-manager`
   and `pcscd` kept for Path A; OpenSSL 3.5+ verified for Path B), and copy `int.csr` + `scripts/` to the plain USB stick.
2. **Ceremony (Tails, offline).** Run `scripts/ca-check-env.sh --require-offline`, generate root (`scripts/ca-init-root.sh`),
   sign intermediate (`scripts/ca-sign-intermediate.sh`), then either load + `--verify` both YubiKeys (Path A) or create
   and restore-test two AES-256 encrypted root backups (`scripts/ca-backup-mldsa.sh`, Path B), copy only public files +
   `SHA256SUMS` out, shred `root.key`, and power off.
3. **Ship (daily machine).** Run `scripts/ca-verify-chain.sh`, publish `root.crt`, load `chain.pem` into the issuing CA,
   issue one test leaf, and verify both an allowed leaf (PASS) and a foreign-zone leaf (REJECTED by `nameConstraints`).
4. **Recovery readiness.** Confirm custody separation, PIN/PUK or passphrase recording, and loss/re-root rules.

## One YubiKey, many keys

PIV, OpenPGP, and FIDO2 keep separate keys, PINs, and slots. Putting a CA root in PIV slot 9c does not touch OpenPGP
or FIDO2 credentials. `ykman piv reset` clears PIV only, but wipes _every_ PIV slot (9a, 9c, 9d, 9e, and retired slots).

## Verified and not verified

State both lists honestly to the user:

- **Verified locally** (`tests/rehearse-ca.sh`): OpenSSL 3.6.3 end-to-end for **both** `p384` and `mldsa87`/`mldsa65`
  chains (root `CA:TRUE, pathlen:1`, intermediate `CA:TRUE, pathlen:0` + critical `nameConstraints`, valid leaf PASS,
  foreign DNS and IP SAN leaves REJECTED, sub-CA signing blocked by `pathlen:0`), `ca-backup-mldsa.sh` AES-256 encrypt
  - restore verification, and `ca-check-env.sh` against stubbed `ykman`.
- **Not verified in CI**: physical YubiKey PIV import/verify (`ykman piv keys import` / `certificates import --verify`);
  future intermediate re-signing from a YubiKey via PKCS#11 (`libykcs11` + OpenSSL PKCS#11 provider on Tails); OpenSSL
  version bundled in a specific Tails ISO (`ca-check-env.sh` checks `ML-DSA-87` availability live before starting). Run
  `YKHK_ALLOW_HARDWARE_TESTS=1 sh tests/hardware-piv-ca.sh` for a read-only check on a plugged-in YubiKey.

## References

| File                                 | Read when                                                                      |
| ------------------------------------ | ------------------------------------------------------------------------------ |
| `references/runbook.md`              | Running Path A (YubiKey PIV) or Path B (ML-DSA-87) step by step.               |
| `references/post-quantum-post-ai.md` | Post-quantum NIST IR 8547/FIPS 204 horizon, AES-256 fallback, post-AI air-gap. |
| `references/sources.md`              | Citing or re-checking RFC 5280, FIPS 204, NIST IR 8547, or `ykman` claims.     |
| `tests/rehearse-ca.sh`               | Re-running local OpenSSL + stubbed-`ykman` tests (no card needed).             |
| `tests/hardware-piv-ca.sh`           | Opt-in read-only PIV slot & firmware check on a plugged-in YubiKey.            |
