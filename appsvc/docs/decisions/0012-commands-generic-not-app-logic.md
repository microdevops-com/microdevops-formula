# 0012. `commands` is a generic mechanism, not app logic

- Status: accepted (moved from WHITEPAPER §10 on 2026-12-05; decided earlier)
- Where: `blocks/commands.py`

Entries run in
declaration order and default to `phase: post` (after service start), because
API calls and CLIs often need a live service. Use `phase: pre` only for setup
that must happen before first start and does not need the service's migrated
runtime state. `when_set` includes the command when the named entry in
the merged `vars` is truthy. Use `stdin` for secrets. Commands can use
`unless` or `onlyif` for idempotency. Commands never trigger a systemd
restart: they are not part of the `changed`/`watch` contract, which tracks
deployed resources such as source checkouts and config files. A
`phase: pre` migration does not restart the unit by itself.
