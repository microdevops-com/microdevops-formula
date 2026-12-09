# 0029. `only_on_minion`: an instance gate, not a per-block placement key

- Status: accepted, 2026-12-09
- Where: `lib/core.py` (`minion_gate`, `check_layer_keys`), `lib/build.py` (the gate loop)

## Context

One project can span hosts: the app on a web host, its database or broker
resources on another. Its pillar should stay in one file, so the file is
included on both minions and each must apply only its own part.

## Decision

- `only_on_minion: <id>` or a list of ids, on the instance or its preset,
  next to `when_pillar`. The instance's own key wins, `null` included (turns
  the preset's off).
- Exact, case-sensitive comparison with `grains:id`. No globs until a real
  case needs them.
- Evaluated first, before `when_pillar` and before any merge, reference or
  expansion: on another minion the instance is dropped as if it weren't in
  pillar. Nothing it deployed earlier is removed; it takes no part in name
  checks, scrape collection or version resolution.
- Literal only: `{pillar:...}` and `{placeholders}` are refused (the gate
  runs before both are resolved).
- A CI request for an instance dropped here names the gate that dropped it.

## Rejected

- **A placement key per block or per entry.** Keyed-map blocks (`cron`,
  `dirs`, `sources`, `config`, `commands`) have no free key for it, and every
  cross-instance check (unit names, scrape collection, logrotate paths,
  version resolution) would have to know about placement; a missed one fails
  silently. Splitting the project into two instances in one file costs one
  extra key.

## Consequences

- The pillar file must reach both minions' pillar top. If it misses one, that
  part is silently never applied, and the other host can't tell. A
  repo-level check (render every roster minion's pillar, assert each
  `only_on_minion: X` instance appears in X's) belongs upstream, in the
  project template; it is open work.
- Salt still renders the whole file on every minion that includes it, Vault
  lookups included: the gate limits appsvc's work, not pillar rendering.
