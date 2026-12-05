# 0009. Operator placeholders are `vars`, and only `vars`

- Status: accepted (moved from WHITEPAPER §10 on 2026-12-05; decided earlier)
- Where: `lib/core.py` (`check_vars`), `lib/build.py`

`appsvc:vars` is the
bottom settings layer, under the preset's and the instance's own `vars`
(deep merge: the later layer silently wins). Values are strings or numbers
and may reference other vars and phase-2 placeholders. Before 0.2 every top-level
settings key was folded into the scope by accident (an instance's `{dev}`, grafana's
`{admin_password}`): a typo matched a stray key, and any placeholder could
collide with a future block name. Unknown top-level keys are now a compat
error. A var that takes a reserved/derived placeholder name (`name`,
`install_dir`, `user_name`, `file`, …) **fails the render** (`check_vars`):
each of those has one meaning, the formula's own value. Reserved names win
by being un-overridable, not by precedence. `{grain_id}` is the minion id
(`grains:id`) — named for the machinery, not "hostname", since the two can
diverge.
