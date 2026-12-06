# 0013. `store` removed; `version_resolver` added

- Status: accepted (moved from WHITEPAPER §10 on 2026-12-05; decided earlier)
- Where: `lib/release.py`

`store` conflated fetch
strategy with "how does latest resolve?" Once apt/package support was dropped,
fetch became archive-only and the only real variation left was resolver logic.
GitHub's releases URL moved from `defaults.yaml` into `lib/release.py`; it is stable
code, not useful pillar data.
