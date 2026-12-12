# Sources

## Origin

Derived from "SSH, GPG, and SOPS with hardware-backed keys: HOPR minimum security baseline (v7)" by tolbrino (HOPR):
https://gist.github.com/tolbrino/e6b86f2d2e0f163c4c714421208aeffa. The guide's review date is 2026-07-31, and it is marked
draft until its controlled rehearsal passes. HOPR-specific names and the registry layout are generalized in this skill.

## Primary references

Re-check time-sensitive details here before relying on them.

- YSA-2024-03 (EUCLEAK, fixed in firmware 5.7.0+): https://www.yubico.com/support/security-advisories/ysa-2024-03/
- YSA-2025-01 (`pam-u2f` < 1.3.1, CVE-2025-23013): https://www.yubico.com/support/security-advisories/ysa-2025-01/
- YSA-2025-02 (FIDO CTAP2 non-conformance, fixed in firmware 5.7.4+): https://www.yubico.com/support/security-advisories/ysa-2025-02/
- GPGME CVE-2026-129975 (double-free in GPGME < 2.3.1): https://gnupg.org
- NIST IR 8547 (Transition to Post-Quantum Cryptography Standards; ECC/RSA deprecated 2030, disallowed 2035): https://csrc.nist.gov/pubs/ir/8547/ipd
- Yubico genuineness check: https://www.yubico.com/genuine/
- Tails installation and verification: https://tails.net
- Tails Persistent Storage: https://tails.net/doc/persistent_storage/configure/index.en.html
- OpenSSH release notes (`-sk` in 8.2, `verify-required` in 8.4, `mlkem768x25519-sha256` default in 10.0, `WarnWeakCrypto` in 10.1): https://www.openssh.com/releasenotes.html
- GnuPG manual: https://www.gnupg.org/documentation/manuals/gnupg/
- Bitwarden SSH agent: https://bitwarden.com/help/about-ssh/
- Bitwarden vault timeout: https://bitwarden.com/help/vault-timeout/
- Bitwarden login and unlock: https://bitwarden.com/help/understand-log-in-vs-unlock/
- GitHub passkeys: https://docs.github.com/en/authentication/authenticating-with-a-passkey/about-passkeys
- GitHub 2FA: https://docs.github.com/en/authentication/securing-your-account-with-two-factor-authentication-2fa/configuring-two-factor-authentication
- GitHub commit verification: https://docs.github.com/en/authentication/managing-commit-signature-verification/about-commit-signature-verification
- KeePassXC YubiKey OTP Slot 2 Challenge-Response & KDBX 4 (Argon2id + AES-256/ChaCha20): https://keepassxc.org/docs/
- Google DeepMind CaMeL (defeating prompt injection via external capability boundaries, 2025): https://arxiv.org/abs/2503.18813
- Anthropic threat intelligence & Project Glasswing / Claude Mythos cyber disclosures (2025-2026): https://www.anthropic.com
- Yubico Firmware 5.8 / CTAP 2.3 human-in-the-loop authorization (2026): https://www.yubico.com
