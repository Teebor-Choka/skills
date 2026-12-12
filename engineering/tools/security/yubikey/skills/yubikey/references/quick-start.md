# Quick start, steps 2 to 5

2. Phase A, on your online daily machine: plug each key in once so the agent reads its serial and firmware, then confirm each is genuine.
3. Phase B, offline: boot Tails from stick 1, check the scripts against the paper digest, run `sh ~/scripts/go.sh`. It prompts for every PIN and passphrase.
4. Phase C, back on the daily machine: import the public key, run the checks, register the keys on GitHub.
5. Phase E can wait. Do the GitHub 2FA keys, recovery codes and `ykman otp delete 1` on the NFC key later; `references/daily-machine.md` and `references/recovery.md` list the steps.
