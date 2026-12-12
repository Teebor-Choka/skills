# Sources

Re-check time-sensitive details here before relying on them.

- SOPS releases and verification artifacts: https://github.com/getsops/sops/releases
- SOPS documentation (`key_groups`, `shamir_threshold`, `hc_vault_transit_uri`, `age` plugin support): https://github.com/getsops/sops
- `age` encryption specification and post-quantum hybrid recipients (`age1pq1...`, ML-KEM-768 + X25519, `age` 1.3+): https://age-encryption.org and https://github.com/FiloSottile/age
- `age-plugin-yubikey` (PIV recipients; 0.5.x classical P-256, 0.6.0+ hybrid PQ `age1tagpq1...`): https://github.com/str4d/age-plugin-yubikey
- C2SP post-quantum / tagged age specifications: https://c2sp.org
- NIST FIPS 203 (ML-KEM): https://csrc.nist.gov/pubs/fips/203/final
- NIST IR 8547 (Transition to Post-Quantum Cryptography Standards; ECC/RSA deprecated 2030, disallowed 2035): https://csrc.nist.gov/pubs/ir/8547/ipd
- Google Cloud KMS symmetric encryption keys & PQC roadmap: https://docs.cloud.google.com/kms/docs/create-encryption-keys
- Google Cloud local ADC & IAM propagation: https://docs.cloud.google.com/docs/authentication/set-up-adc-local-dev-environment and https://docs.cloud.google.com/iam/docs/access-change-propagation
- OpenBao transit secrets engine (`aes256-gcm96`, `chacha20-poly1305`) and policies: https://openbao.org/docs/secrets/transit/ and https://openbao.org/docs/concepts/policies/
- Origin of the baseline KMS flow: "SSH, GPG, and SOPS with hardware-backed keys: HOPR minimum security baseline (v7)" by tolbrino (HOPR), https://gist.github.com/tolbrino/e6b86f2d2e0f163c4c714421208aeffa.
- Google DeepMind CaMeL (prompt injection external capability boundaries, 2025): https://arxiv.org/abs/2503.18813
- Anthropic threat intelligence & Project Glasswing (2025-2026): https://www.anthropic.com
- Yubico Firmware 5.8 / CTAP 2.3 human-in-the-loop authorization (2026): https://www.yubico.com
