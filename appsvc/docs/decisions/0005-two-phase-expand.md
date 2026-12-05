# 0005. Two-phase expand, no phase 3

- Status: accepted (moved from WHITEPAPER §10 on 2026-12-05; decided earlier)
- Where: `lib/build.py`, `lib/core.py` (`expand`); WHITEPAPER §5

See §5 — prefer computing a value inside the
block that needs it over adding a global phase.
