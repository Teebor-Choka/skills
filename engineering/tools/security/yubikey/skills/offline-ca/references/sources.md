# Sources

Re-check time-sensitive details here before relying on them.

- RFC 5280 (X.509 `basicConstraints` §4.2.1.9 and `nameConstraints` §4.2.1.10): https://www.rfc-editor.org/rfc/rfc5280
- NIST FIPS 204 (ML-DSA: `ML-DSA-65`, `ML-DSA-87`): https://csrc.nist.gov/pubs/fips/204/final
- NIST IR 8547 (Transition to Post-Quantum Cryptography Standards; ECC/RSA deprecated 2030, disallowed 2035): https://csrc.nist.gov/pubs/ir/8547/ipd
- OpenSSL 3.5+ native ML-DSA documentation: https://docs.openssl.org/3.5/man7/EVP_SIGNATURE-ML-DSA.html
- `ykman` 5.9.1 PIV commands and certificate slots: https://docs.yubico.com/software/yubikey/tools/ykman/PIV_Commands.html and https://developers.yubico.com/PIV/Introduction/Certificate_slots.html
- Yubico genuineness check and advisories (YSA-2024-03, YSA-2025-02): https://www.yubico.com/genuine/
- Tails installation, Persistent Storage, and memory erasure design: https://tails.net and https://tails.net/contribute/design/memory_erasure/
- Google DeepMind CaMeL (prompt injection external capability boundaries, 2025): https://arxiv.org/abs/2503.18813
- Anthropic threat intelligence & Project Glasswing (2025-2026): https://www.anthropic.com
- Yubico Firmware 5.8 / CTAP 2.3 human-in-the-loop authorization (2026): https://www.yubico.com
