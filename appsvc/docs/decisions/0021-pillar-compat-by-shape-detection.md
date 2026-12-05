# 0021. Old pillar formats are detected by shape, not by a schema version

- Status: accepted (moved from TODO.md item 21 on 2026-12-05; decided for 0.2)
- Where: `compat.py`, `CHANGELOG.md`

- When a pillar format changes, `compat.py` recognises the old shape (e.g. the
  0.1 single-vhost `nginx.{vhost_name,upstream,...}`, the pre-0.2 systemd
  keys) and fails the render, all problems at once, each pointing at its
  `CHANGELOG.md` entry.
- **No schema version in pillar.** Shape detection is more precise: it
  pinpoints the key that has to change, and there is no version number for
  operators to bump or forget.
- Renames that would otherwise restart services are avoided where possible:
  bundled presets pin `name: "appsvc_{name}"` on their main unit, so 0.2
  rendered byte-identical units to 0.1 and the fleet didn't restart.
