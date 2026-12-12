# Post-Quantum and Post-AI Posture for Offline Private CAs

## 1. Post-Quantum horizon (NIST IR 8547 & FIPS 204)

Under **NIST IR 8547**, classical ECC and RSA signatures are deprecated after 2030 and disallowed after 2035. A
traditional 10-year `P-384` root certificate generated in 2026 remains valid through 2036, past the disallowance window:

- **Path A (YubiKey 5 PIV, `P-384`)**: YubiKey 5 firmware (`5.7.4+` / `5.8`) is immutable and cannot run ML-DSA
  on-card (Yubico's PQC hardware is in beta). Default root lifetime is shortened to **5 years (1825 days)** to force a
  planned pre-2030/2035 re-root once PQC hardware tokens reach general availability.
- **Path B (Offline `ML-DSA-87` root + `ML-DSA-65` intermediate)**: Pure NIST **FIPS 204** lattice signatures via
  OpenSSL 3.5+ (`ca-init-root.sh --algo mldsa87`), supporting a full 10-year (3650-day) root lifetime without classical
  ECC sunset risk.
- **Symmetric AES-256 offline fallback**: Because YubiKey 5 cannot hold `ML-DSA-87`, `ca-backup-mldsa.sh` encrypts the
  offline root key symmetrically (`gpg --symmetric --cipher-algo AES256`, 128-bit Grover-resistant post-quantum security)
  onto two physically separated offline LUKS sticks and runs a blocking restore test before shredding RAM plaintext.

## 2. Post-AI ceremony and custody posture

2025-2026 AI lab findings (Anthropic Claude Mythos Preview / Project Glasswing automated zero-day/LPE discovery, Google
DeepMind Big Sleep & CaMeL prompt-injection boundary research, METR/Redwood containment evaluations, and Yubico 5.8 /
CTAP 2.3 human-in-the-loop intent proofs) reinforce strict physical separation for CA root custody:

- **Never run root operations on an AI-agent workstation**: Generate and sign the root exclusively in offline Tails RAM
  (`ca-check-env.sh --require-offline`), never on a daily OS where autonomous coding agents, MCP servers, or browser
  extensions run.
- **Physical proof of intent**: Path A enforces `--pin-policy always --touch-policy always` on PIV slot 9c so no host
  process can silently sign a rogue intermediate without physical touch and PIN.
- **Blast-radius containment**: Critical `basicConstraints=CA:TRUE,pathlen:0` and critical `nameConstraints` (permitted
  DNS zone(s), all IPv4/IPv6 excluded) bound the damage even if the online issuing intermediate is compromised by an
  automated exploit chain.

## Sources

- NIST IR 8547 (ECC/RSA deprecation 2030, disallowance 2035): https://csrc.nist.gov/pubs/ir/8547/ipd
- NIST FIPS 204 (ML-DSA): https://csrc.nist.gov/pubs/fips/204/final
- OpenSSL 3.5+ native ML-DSA: https://docs.openssl.org/3.5/man7/EVP_SIGNATURE-ML-DSA.html
- Google DeepMind CaMeL (prompt injection external capability boundaries, 2025): https://arxiv.org/abs/2503.18813
- Anthropic threat intelligence & Project Glasswing (2025-2026): https://www.anthropic.com
- Yubico Firmware 5.8 / CTAP 2.3 human-in-the-loop authorization (2026): https://www.yubico.com
