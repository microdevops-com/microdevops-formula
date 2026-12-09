# Preset `binwave`

[binwave](https://github.com/thealexjo/binwave) replicates MySQL to ClickHouse
from the binary log. This preset installs it as an appsvc instance: the release
binary, a system user, one configuration file and a hardened systemd unit.

## On the host

| Path | What | Owner, mode |
|---|---|---|
| `/usr/local/bin/binwave` | release binary for the host's architecture (grain `osarch`), verified against the release's `checksums.txt` | root, 0755 |
| `/etc/binwave/config.yaml` | the binwave configuration with its passwords, from `config.yaml.contents` | root:binwave, 0640 |
| `/run/binwave/binwave.sock` | control socket (binwave's default) | binwave, directory 0750 |
| `/var/lib/binwave` | state directory, used only by the file checkpoint store | binwave, 0750 |
| `appsvc_binwave.service` | `Type=notify` unit, enabled | |

The paths are binwave's own (`deploy/systemd/binwave.service` in its
repository), so the CLI on the host needs no flags: `binwave replica
status`, `binwave replica issues`. There is no env file: the passwords are in
`config.yaml`, which only root and the `binwave` group can read (in an env
file they would end up in the service's environment, readable by the same
user).

## The instance

Name the instance `binwave`: the unit is `appsvc_<instance>`. One instance per
host.

The instance sets:

- `config.yaml.contents` (required): the binwave configuration, see
  `deploy/config.example.yaml` in the binwave repository. A string (a `|`
  block) keeps its comments in the file; a mapping works too. Render the
  passwords in from the secret store with Jinja in the pillar, never as
  literal values, and quote them: `password: "{{ secret('...') }}"`. Letters
  and digits only: appsvc replaces a `{name}` it knows in any value, and a
  quote or backslash would need YAML escaping. No `${NAME}` references: the
  service has no environment to expand them from.
- `svc.version` (optional): the release tag. The preset pins one (`v0.2.0`);
  set it in the instance to move a host on its own.

Everything else comes from the preset.

```yaml
appsvc:
  instances:
    binwave:
      preset: binwave
      svc:
        version: v0.2.0
      config:
        config.yaml:
          # passwords rendered from the secret store (here: a Vault helper macro)
          contents: |
            source:
              mysql:
                host: 10.0.0.10
                user: binwave
                password: "{{ secret('binwave/prod/mysql/binwave/password') }}"
            # ... target, replication, tables
```

The full example is at the end of `presets/binwave.yaml` ("Expected usage").

## What an apply does

A full apply installs and verifies the binary first. If fetch fails, Salt skips
both configuration checks, the write and the restart.

- **Checked write.** Before replacing `config.yaml`, Salt runs the installed
  binary's `binwave check` on a temporary file in `/run`. This also applies
  on first install. A failed check leaves the previous file in place.
- **Check before restart.** The pre command validates the file on disk even
  when only the binary changed. Both checks run as the service user with
  `STATE_DIRECTORY` and `RUNTIME_DIRECTORY` set. They validate configuration
  locally. The service checks database connectivity at startup.
- **Restart.** A changed binary, configuration or unit restarts the service.
  The restart waits for READY (both databases connected, source requirements
  and rights checked), up to `TimeoutStartSec` (15 minutes).
- **Secrets.** `config.yaml` has `show_changes: false`: salt prints
  `<show_changes=False>` instead of its diff, also with `test=True`. Review
  the change in the pillar's history.
- With `filter: "block: config"`, the fetch dependency is omitted according to
  [ADR 0007](../docs/decisions/0007-block-filter-cuts-requisites.md). Changes
  are validated with the binary already on the host. A missing binary prevents
  the write. Restart the service yourself after a config-only change.
- **Paused start.** With `replication.autostart: false` the service starts
  paused, and comes back paused after every restart, until `binwave replica
  start`. Use it for the first start; once the initial load is done, set
  `autostart: true`. The initial load's position is taken when the service
  starts: do not keep it paused longer than the source keeps its binary logs.

## The ClickHouse user

The preset does not create it. Make it a file in `users.d`, e.g. with the
`clickhouse_users` formula, with these grants (`repl_<db>` stands for each
target database of `database_map`):

```yaml
clickhouse_users:
  profiles:
    binwave_writer:
      inherits: default
      settings:
        async_insert: 0
  users:
    regular:
      binwave:
        password_hash: "{{ secret('binwave/prod/clickhouse/binwave/password_double_sha1_hex') }}"
        profile: binwave_writer
        grants:
          - 'GRANT CREATE DATABASE, CREATE TABLE, ALTER ADD COLUMN, INSERT, SELECT ON binwave.*'
          - 'GRANT CREATE DATABASE, CREATE TABLE, ALTER TABLE, DROP TABLE, TRUNCATE, INSERT, SELECT ON repl_<db>.*'
          - 'GRANT SELECT ON system.processes'
```

- **`system.processes`**: binwave reads it to tell whether its own queries
  still run (initial load, table swaps). ClickHouse with
  `select_from_system_db_requires_grant` (26.x) refuses it without the grant,
  and binwave stops at start with 78. `binwave check --connect` does not test
  this grant.
- **`async_insert: 0`**: binwave batches its inserts itself and waits for
  each. ClickHouse 26.x turns `async_insert` on by default; the profile turns
  it off for this user only. A new profile reaches binwave's open
  connections when they reconnect (within an hour), without a restart.
- `DROP TABLE` and `TRUNCATE` are for `ddl.mode: full`, which mirrors the
  source's DDL; the state database needs neither.

## Table keys

Binlog replication needs a key to identify each row. Binwave uses the primary
key or a usable unique key over `NOT NULL` columns. If both are missing
(TBL101), supply a suitable `tables.overrides.<table>.order_by` or exclude
the table from replication.

The initial snapshot and `snapshot resync` also need a primary key that can
resume a chunked read. A key on a column prefix, or a key column whose type
does not compare exactly (`ENUM`, `SET`, `FLOAT`, `DOUBLE`, `BIT`, `JSON`,
`GEOMETRY`), prevents that read; v0.2.0 quarantines such a table at the
start of an initial load with TBL106, the prefix key included (its error
reference also lists TBL105 for a prefix key, which v0.2.0 never reports).
An `order_by` override does not supply a chunk key. When planning an initial
load with no existing copy, exclude tables that Binwave cannot load this
way. For an existing synchronized copy with a usable replication key, keep
the table included to continue streaming changes. Adding it to
`tables.exclude` stops those updates.

## Initial load

Settled on production, 2026-12 (sources of 1 to 8.5 TB, ClickHouse 26.8):

```yaml
replication:
  snapshot:
    parallelism: 32          # tables read at once; 8 on a primary that serves users
    max_rows_per_second: 0   # no limit; changes live: binwave snapshot rate N|unlimited
    chunk_size: 10000
    adaptive_chunks: false
    chunk_max_bytes: 128MiB
buffer:
  insert_parallelism: 64
  max_memory: 4GiB
  max_rows: 500000
  max_bytes: 256MiB
```

- The load runs alongside the binlog stream: only the stream's lag has to stay
  within the source's binlog retention, not the whole load.
- `parallelism` takes a restart (a configuration change), the rate does not.
  A restart leaves the chunk query that was running on the source until it
  finishes there; on a slow first chunk that is minutes of load for nothing.
- One table is read by one reader, a partition at a time: the last large
  table runs at one core's speed (about 80 000 rows a second), however high
  `parallelism` is.

## Upgrade

Set `svc.version` and any configuration changes required by the release in
the same apply. Salt installs the verified binary, checks the proposed
configuration with it, then checks the file on disk before restarting.

If the new binary rejects the configuration, fix the configuration or restore
the previous version and its compatible configuration, then apply again.
The failed check blocks the managed restart. The new executable is already on
disk, so a manual restart or reboot will use it with the configuration left on
disk. If that pair is incompatible, the service can exit with status 78.

With `replication.autostart: false`, run `binwave replica start` after the
upgrade to resume replication.

## Removal

`systemd: {units: {main: {delete: true}}}` in the instance stops, disables and
removes the unit on the next apply. The binary, `/etc/binwave`, the state
directory and the user stay; remove them by hand.
