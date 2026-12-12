# When the pillar format changes

appsvc tries to grow without reshaping existing pillar: a new feature is a new
block or a new key. When a shape does have to change, an old pillar fails the
render instead of being silently misread.

## What you see

Before anything else, `compat.py` checks the raw pillar, every
`appsvc:instances:<name>` and every `appsvc:presets:<name>` as written (before
the merge, which would hide an old shape under the defaults). It fails the
render listing **every** old shape it found, each with its pillar path, a
one-line fix and a pointer to the CHANGELOG entry, e.g.
`[0.2, appsvc/CHANGELOG.md#0.2-systemd-units]`.

The checks stay forever: they are cheap, and a pillar frozen for a long time
is exactly what they exist for.

## Where changes are written down

[CHANGELOG.md](../../CHANGELOG.md), newest first. An entry headed
**Breaking** changes the shape of existing pillar and says how to migrate;
other entries are additive and need nothing from existing pillar. Read the
entries between the version you last deployed and now before applying.

There is no version field in pillar: the version exists only in the
CHANGELOG. A check recognises the old shape itself, which says more than a
version number could.

## Unknown keys fail too

A key appsvc doesn't know fails the render rather than being ignored:

- a top-level `appsvc:` key (allowed: `instances`, `presets`, `vars`,
  `filter`, `github_token`, `_ci_deploy_docker_v1`, `ci_deploy_docker_full`);
- a top-level key of an instance or preset (a misspelled block, or a value
  that used to be a placeholder before 0.2 and now belongs under `vars`);
- a key of a block's own settings (`svc`, `svc.tar`, `svc.move`, `venv`,
  `nginx`, `php_fpm`, `ssh`, `docker`, `systemd`, `logrotate`, `rabbitmq`, ...);
- a key inside a block's entry (a unit, container, vhost, pool, cron job, ...).

One place passes extra keys through to Salt instead, so a typo there is Salt's
to catch: `user` (any other `user.present` argument). Docker container keys are
checked against the allowed `docker_container.running` pass-through set at
render time.

## Boolean keys take only true/false

Every on/off key (`manage`, `absent`, `recurse`, `once`, `delete`, `reload`,
`show_changes`, ...) must be a YAML boolean. A quoted `"false"` or a `{var}`
placeholder (which expands to a string) fails the render naming the key,
instead of counting as true. To pass a bool through, use a `{pillar:...}`
whole-value reference.

## Changes that keep the shape

A changed default or behaviour doesn't fail the render. Those are in the
CHANGELOG too, with what the first apply after the upgrade will do (e.g. a
restart, a reinstalled certificate).
