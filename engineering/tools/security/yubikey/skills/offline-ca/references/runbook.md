# Runbook: Offline Private CA Root (YubiKey 5 PIV or Post-Quantum ML-DSA)

Replace `example.com` with the DNS zone(s) the intermediate may sign for. Default ceremony host is **Tails**
(offline); commands are written in portable POSIX `sh` so they also run on Linux or macOS by setting `STICK`
(`/media/amnesia/PUBLIC` on Tails, `/Volumes/PUBLIC` on macOS).

## Choose the path first

- **Path A (`p384`, YubiKey 5 PIV)**: Root key lives on two YubiKey 5 keys (firmware 5.7.4+, PIV slot 9c, PIN + touch
  always). Universal TLS/browser compatibility today, but classical ECC is deprecated after 2030 and disallowed after
  2035 under NIST IR 8547: default root lifetime is **5 years (1825 days)** with a planned migration when PQC YubiKeys
  are generally available.
- **Path B (`mldsa87`, Post-Quantum Offline Root)**: Pure FIPS 204 `ML-DSA-87` root signing an `ML-DSA-65`
  name-constrained intermediate (requires OpenSSL 3.5+ on Tails and ML-DSA-capable verifiers). Since YubiKey 5 cannot run
  ML-DSA, the root key is backed up symmetrically encrypted (`gpg --symmetric --cipher-algo AES256`) onto two offline
  LUKS sticks and shredded from RAM.

## 1. Daily machine, online (prepare)

1. Verify the intermediate CSR before going offline:

```sh
sh scripts/ca-check-csr.sh int.csr
```

2. Copy `int.csr` and `scripts/` to the plain USB stick (`PUBLIC`). Eject it.
3. Boot Tails from its stick, unlock Persistent Storage, set an Administration Password under Additional Settings, and
   choose **Offline Mode, Disable all networking**.

## 2. Tails, offline: environment gate

Copy `scripts/` off the stick into RAM (`~/ca-scripts`) and check offline mode + tools:

```sh
# Path A (YubiKey PIV):
sh ~/ca-scripts/ca-check-env.sh --require-offline --mode p384

# Path B (Post-Quantum ML-DSA):
sh ~/ca-scripts/ca-check-env.sh --require-offline --mode mldsa87
```

Stop immediately if a default network route exists, if `ykman` lacks `--verify` (Path A), or if OpenSSL lacks
`ML-DSA-87` (Path B: use a newer Tails ISO or offline Nix/OpenSSL 3.5+ bundle).

## 3. Tails, offline: generate root and sign intermediate (RAM only)

Work in `/tmp/ca` (`umask 077`):

```sh
# Path A (P-384, 5-year default lifetime):
sh ~/ca-scripts/ca-init-root.sh --algo p384 --cn "Example Root CA" --outdir /tmp/ca --days 1825

# Path B (ML-DSA-87, 10-year lifetime; omits external digest flags for pure ML-DSA):
sh ~/ca-scripts/ca-init-root.sh --algo mldsa87 --cn "Example PQ Root CA" --outdir /tmp/ca --days 3650
```

Copy `int.csr` from the plain stick into `/tmp/ca`, check it again (`ca-check-csr.sh /tmp/ca/int.csr`), confirm the
subject, then sign the intermediate with critical `pathlen:0` and DNS `nameConstraints` (IPv4 and IPv6 excluded):

```sh
sh ~/ca-scripts/ca-sign-intermediate.sh \
  --root-dir /tmp/ca \
  --csr /tmp/ca/int.csr \
  --dns example.com \
  --days 730
```

Verify the resulting chain and extensions before loading custody media:

```sh
sh ~/ca-scripts/ca-verify-chain.sh /tmp/ca/root.crt /tmp/ca/int.crt
```

## 4A. Custody for Path A: load two YubiKeys (PIV slot 9c)

Repeat for YubiKey #1, then YubiKey #2 (only one plugged in at a time). Never pass PINs/PUKs on the command line.

```sh
env -u PYTHONPATH -u PYTHONHOME ykman list --serials
env -u PYTHONPATH -u PYTHONHOME ykman info
env -u PYTHONPATH -u PYTHONHOME ykman piv info
```

Expect one serial, firmware 5.7.4 or later, and slot 9C empty. Stop if 9C is occupied. Change factory credentials
(factory PIN `123456`, PUK `12345678`):

```sh
env -u PYTHONPATH -u PYTHONHOME ykman piv access change-pin
env -u PYTHONPATH -u PYTHONHOME ykman piv access change-puk
env -u PYTHONPATH -u PYTHONHOME ykman piv access change-management-key --generate --protect
env -u PYTHONPATH -u PYTHONHOME ykman piv info
```

Confirm before importing:

```sh
env -u PYTHONPATH -u PYTHONHOME ykman piv keys import --pin-policy always --touch-policy always 9c /tmp/ca/root.key
env -u PYTHONPATH -u PYTHONHOME ykman piv certificates import --verify 9c /tmp/ca/root.crt
env -u PYTHONPATH -u PYTHONHOME ykman piv info
```

`--verify` signs with the hardware key and validates against `root.crt` (requires PIN + touch). Expect slot 9C,
`ECCP384`, and the root subject. Do not proceed to key destruction until `--verify` passed on **both** YubiKeys.

## 4B. Custody for Path B: AES-256 encrypted offline root backups (`ML-DSA-87`)

Back up `/tmp/ca/root.key` (symmetric `AES256` with a strong independent passphrase) and run the blocking restore test
into two separate offline LUKS sticks before shredding `/tmp/ca/root.key`:

```sh
sh ~/ca-scripts/ca-backup-mldsa.sh /tmp/ca/root.key /media/amnesia/BACKUP1/root-mldsa.key.gpg
sh ~/ca-scripts/ca-backup-mldsa.sh /tmp/ca/root.key /media/amnesia/BACKUP2/root-mldsa.key.gpg
```

## 5. Tails, offline: export public files and destroy `root.key`

Copy **only** public files (`root.crt`, `int.crt`, `chain.pem`, `SHA256SUMS`) to the plain USB stick, verify checksums,
then confirm and shred `/tmp/ca/root.key`:

```sh
STICK=${STICK:-/media/amnesia/PUBLIC} # Tails default; on macOS set STICK=/Volumes/PUBLIC
cp /tmp/ca/root.crt /tmp/ca/int.crt /tmp/ca/chain.pem /tmp/ca/SHA256SUMS "$STICK/"
sync
( cd "$STICK" && if command -v sha256sum >/dev/null 2>&1; then sha256sum -c SHA256SUMS; else shasum -a 256 -c SHA256SUMS; fi )
shred -u /tmp/ca/root.key 2>/dev/null || rm -P /tmp/ca/root.key 2>/dev/null || rm -f /tmp/ca/root.key
ls /tmp/ca
```

Expect no `root.key`. Eject the stick and power off Tails.

## 6. Daily machine: verify and ship

```sh
STICK=${STICK:-/Volumes/PUBLIC} # macOS default; on Linux/Tails set STICK=/media/amnesia/PUBLIC
sh scripts/ca-verify-chain.sh "$STICK/root.crt" "$STICK/int.crt" "" "$STICK/SHA256SUMS"
```

Publish `root.crt` to client trust stores, load `chain.pem` into the online issuing CA, issue one test leaf certificate
(`leaf.crt`), and verify it:

```sh
sh scripts/ca-verify-chain.sh root.crt int.crt leaf.crt
```

Store the two YubiKeys (Path A) or two encrypted backup sticks (Path B) in physically separate places.

## Failures and recovery

- **9C already in use**: stop. Do not import over it.
- **`--verify` fails**: do not continue to the second YubiKey. Confirm `root.key` and `root.crt` came from the same run.
- **PIN blocked (3 wrong tries)**: `ykman piv access unblock-pin` resets it using the PUK without affecting the key.
- **Both PIN and PUK blocked**: only `ykman piv reset` remains (wipes ALL PIV slots on that YubiKey; the other YubiKey
  now holds the sole copy).
- **Both custody copies lost**: rotate to a new root CA and update every client trust store.
- **YubiKey firmware upgrade or P-384 to ML-DSA migration**: YubiKey firmware is immutable and `root.key` cannot be
  exported from PIV slot 9c. Create a new root CA on the new hardware (or Path B `ML-DSA-87`), distribute the new
  `root.crt` to all trust stores, roll leaves onto the new chain, and wipe the old PIV keys (`ykman piv reset`) only
  after the old root is retired.
