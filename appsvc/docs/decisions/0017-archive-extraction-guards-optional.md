# 0017. Archive extraction guards are optional

- Status: accepted (moved from WHITEPAPER §10 on 2026-12-05; decided earlier)
- Where: `blocks/fetch.py`

Set `svc.version_check` to a
command returning zero when the install is current. Alternatively, use
`svc.version_stamp: true` to check `{install_dir}/.appsvc_version`. The fetch
block writes the stamp after a successful extraction, move, and executable
setup. With neither guard, the extract runs on every apply.

No default guard, on purpose (from TODO.md item 14): the old hardcoded
`binary -version` check assumed every binary supports it. Without a guard the
archive re-extracts and the service restarts on every apply, so every bundled
archive preset declares its guard explicitly.
