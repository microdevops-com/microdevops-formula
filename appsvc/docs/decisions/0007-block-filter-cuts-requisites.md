# 0007. `block:` filters blocks, with requisites cut at the boundary

- Status: accepted (moved from WHITEPAPER §10 on 2026-12-05; decided earlier)
- Where: `lib/dispatch.py`, `tests/test_dispatch.py`

The
`block:` clause (exact names, not globs) narrows `dispatch` to some blocks.
A skipped block contributes no refs, never placeholder refs: `changed` only
carries what this run applies, the php-fpm socket map comes from the pool plan, a config entry inside a skipped source drops its
`require`, and a command whose `onchanges` only watches skipped blocks is not
emitted (it could not fire - dropping `onchanges` instead would run it
unconditionally). `dispatch` lives in `lib/dispatch.py` so
`tests/test_dispatch.py` can run it into a `Plan` and assert no dangling
requisite for every selection.

Known limitation (from TODO.md item 23): `latest` resolution is not skipped
when `svc` is filtered out, because other blocks may use `{version}`/`{tag}`.
