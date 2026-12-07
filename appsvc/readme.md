# appsvc

Run multiple services and applications on one host from a shared formula.
appsvc can fetch released binaries and scripts, manage Python daemons under
systemd, and deploy web applications using Git checkouts, language runtimes,
PHP-FPM pools, nginx vhosts, cron, and log rotation. See [TODO.md](docs/TODO.md)
for planned work, including Docker management.

Formerly `binsvc`. appsvc does not include other formulas. The web blocks
expect nginx and PHP-FPM to be installed, DNS certificate issuance uses the
separately configured ACME formula, and the Redis checker uses notify_devilry.

## Usage

```bash
salt 'minion-id' state.apply appsvc
salt 'minion-id' state.apply appsvc test=True
```

See `pillar.example` for every setting (default, required or optional) and the
placeholders, with two complete instances without a preset. Usage of a bundled
preset is at the end of `presets/<preset>.yaml`.

## How an instance is resolved

For every entry under `appsvc:instances`:

0. **Gate** (optional): `when_pillar: <path>` (or a list of paths), set on the
   instance or in its preset, skips the instance unless every `:`-separated
   pillar path exists and is non-empty (not `""`, `0`, `false`, `{}`, `[]`).
   The instance's own `when_pillar` replaces the preset's; `null` turns it off.
   A skipped instance is treated as if it weren't in pillar: no states, no
   unit-name or scrape participation, and nothing it deployed earlier is
   removed. Use it for an instance that only makes sense next to another
   formula's pillar, e.g. a RabbitMQ checker with `when_pillar: rabbitmq`.

1. **Merge**: `defaults.yaml` -> `presets/<preset>.yaml` (deep-merged with any
   `appsvc:presets:<preset>` pillar override) -> the instance's own pillar.
   Later layers win, mappings merge recursively, and lists replace wholesale
   except for structured `svc.args`, which merge by flag name at each layer.
   Set `svc.args` to an empty list, mapping, string, or null to clear inherited
   flags. Raw argument strings and layers with repeated flags replace the
   preceding args. A mapping entry renders as `{args_prefix}key=value`, or as
   `{args_prefix}key` for a null value. Strings in an args list are literal
   tokens. The default prefix is `-`. Set `args_prefix: ""` for no prefix.
2. **Resolve version/source**: `svc.version_resolver` selects resolver logic
   for the app. The requested version, resolver name, and GitHub repository
   can use `vars`, instance identity, and grain placeholders. For example,
   `svc.version: "{release}"` with `vars.release: v1.9.0` pins that release.
   With `vars.release: latest`, appsvc looks up the release before filling
   `{version}`, `{tag}`, and `{tag_vstrip}` in asset URLs and other settings.
   A lookup input that still contains a placeholder such as `{home}` fails the render.
   The default `github` resolver turns `version: latest` into a
   concrete GitHub release tag using `/releases/latest` (NOT `/tags` - the
   tags endpoint isn't sorted by date/semver and can return tags that were
   never published as releases). `github_versionsort` instead lists GitHub
   releases and picks the highest semver-like tag, for repos whose
   `/releases/latest` can point at an LTS branch. The `grafana` resolver uses
   Grafana's API to resolve both latest/concrete versions and the real package
   URL, because Grafana archive names contain build IDs that are not derivable
   from the version alone. This network step runs only for instances **selected**
   by `appsvc:filter` (all of them when no filter is given).
3. **Expand placeholders**, in two passes (`expand` in `lib/core.py`):
   - *Phase 1* against grain-derived identity (`osarch`, `kernel_lower`,
     `cpuarch`, `grain_id` = the minion id) plus the instance's own static keys
     (`name`, `type`, `version`, `tag`, `tag_vstrip`) and the operator's `vars`
     (`appsvc:vars` for all instances, then the preset's and the instance's
     own `vars:`, the later layer winning; values may use placeholders, other
     vars included; a reserved name fails loud) - enough to resolve `install_dir`,
     `svc.source`, `svc.exec`, etc.
   - *Phase 2* adds `install_dir`, `exec`, `args` (top-level raw string, or args
     list joined from `{args_prefix}key=value` mappings and literal string
     tokens; default prefix `-`), `user_name`,
     `user_group`, `home` (`user.home`, else `/root` for root, else
     `/home/<user.name>`), `svc_target`, `venv_dir`, and the runtime paths `nvm_dir`, `pyenv_root`, `tools_dir`, `env_sh` (per-user under `{home}` for a non-root `user.name`, global under `/usr/local` + `/etc/profile.d` for root; an explicit `nvm.dir` / `pyenv.root` / `shell_env.path` wins) - keys only knowable once phase 1 has run - so e.g.
     `systemd.units.main.Service.ExecStart: "{exec} {args}"` just works, without resorting
     to fragile nested-placeholder syntax like `{svc[exec]}`.
   **What gets expanded.** Only a bare `{name}`: one identifier (letters, digits,
   `_`, `-`) in single braces, whose name is in the scope. Everything else is
   left byte for byte, with no escaping needed and none available:
   - an unknown name: `{nosuch}` stays `{nosuch}`, so a typo shows up verbatim
     in the rendered file rather than failing the render;
   - a shell variable: `${VAR}`, `${VAR:-x}`;
   - doubled braces: `{{name}}`, `{{ jinja }}`, `{name}}`, `{{name}`. Before 0.2,
     `{{`/`}}` were Python format escapes and came out single. Now they stay
     double, so drop any doubling that was only there to escape;
   - Python format syntax: `{x[key]}`, `{x.attr}`, `{x:>10}`, `{x!r}`. Use a
     phase-2 placeholder (`{exec}`, not `{svc[exec]}`) or Salt's Jinja in the
     pillar;
   - other braces: JSON, `awk '{print $1}'`, nginx blocks, a lone `{` or `}`.

   **Pillar references.** `{pillar:a:b:c}` is the pillar value at `a:b:c`
   (`:`-separated, as `pillar.get`), e.g. `vars: {rmq_pass:
   "{pillar:rabbitmq:admin:password}"}` reuses a password another formula's
   pillar already holds. References in merged settings, including `vars`,
   resolve against the full pillar before other placeholders. Appsvc reads
   `preset` and `when_pillar` earlier and requires literal values in both.
   A string that is exactly one reference takes
   the value's type (a port stays a number). The render fails if the path is
   missing (gate the instance with `when_pillar` instead), if the value is not
   a string or a number, or if it contains a `{identifier}` token that a later
   pass would expand. The value lands wherever you use it: in a config file
   with `mode: "0600"` it stays private; in a command it shows in state output.
4. **Dispatch** the building blocks that apply, in a fixed order:
   `user_ssh` -> `install_dir` -> `dirs` -> `pyenv` -> `nvm` -> `tools` -> `env_sh` ->
   `sources` -> `fetch` -> `config_file` -> `venv` -> log dirs -> `php_fpm` -> `commands(pre)` -> `systemd_unit` ->
   `commands(post)` -> `cron` -> `nginx_vhost` (which receives `php_fpm`'s
   `{pool_key: socket}` map) -> `logrotate`.
   `install_dir` runs ahead of `config_file` on purpose: a config entry with
   `makedirs: True` would otherwise create the install dir root-owned before
   the service user's ownership is applied. `dirs` runs before `sources` so a
   checkout's parent exists; `sources` runs before `config_file` so a config
   entry can write into a checkout (e.g. a `.env.local`); such an entry (its `name`
   inside a source `target`) also `require`s that source, so a failed clone skips it
   instead of leaving a makedirs-created target behind, and a `dirs` entry inside a
   source target fails loud at render. `fetch` runs before `config_file`, and a
   config entry inside `install_dir` `require`s it, so an archive extracted
   later can't put the vendor's copy back over a managed config. `venv` runs after `fetch`: its
   `venv.requirements_files` may point at a `requirements.txt` that arrives
   inside the fetched archive. All three directory steps (`install_dir`,
   `dirs`, log dirs) live in `blocks/dirs.py`.
   An optional `appsvc:filter` (usually typed on the CLI, e.g.
   `pillar='{appsvc: {filter: "name: vm* *gra*; preset: exporter*"}}'`) scopes
   the apply to a subset: semicolon-separated `name`/`preset` glob clauses, union
   semantics. Steps 1 and 3 (merge + expand) still run for **every** instance so
   a selected vmagent can gather any producer's scrape jobs; the filter gates
   only the **resolution** (step 2) and **dispatch** (step 4). Manual scoping,
   not change detection: a new exporter's job reaches vmagent only when vmagent
   is also in scope.
   A `block:` clause limits which **blocks** run for the selected instances, e.g.
   `filter: "name: mt-argon; block: cron"` or, for every instance,
   `filter: "block: cron nginx"`. Values are exact block names: `user` (user + ssh), `install_dir`, `dirs`, `pyenv`, `nvm`, `tools`, `shell_env`, `sources`, `config`, `svc` (the fetch), `venv`, `php_fpm`, `commands`, `systemd`, `cron`, `nginx`, `logrotate`
   (anything else fails loud). A skipped block contributes no requisites, so the
   rest still renders: `changed` holds only what this run applies (`block:
   systemd` restarts on a unit-file change or retries a pending restart), nginx gets the php-fpm
   sockets computed from pillar, a config entry or log dir inside a skipped source drops its
   `require` (the checkout is assumed to exist, ADR 0026: deploy an instance unfiltered
   first), and a command whose `onchanges`
   only watches skipped sources is not run at all - it has nothing to react to.
   `tests/test_dispatch.py` renders every single-block selection against fake
   states and checks that no requisite points at a missing state.
   Systemd activation requires successful preparation, including emitted pre
   commands. Fetch, config, source, runtime and venv changes also trigger
   restarts. Post commands require successful activation of the managed units.
   Selected web blocks check vhost names, pool files, pool socket paths, and
   rotation paths for collisions with other pillar instances.

Resolution runs in two passes over `appsvc:instances`: **pass 1** merges and
expands (steps 1-3) *every* instance into a fully formatted map; **pass 2**
gathers cross-instance scrape jobs and dispatches (step 4) the selected subset.
The split exists so a consumer can gather producers that were already formatted —
including producers excluded from this apply.

Before dispatch, an instance with `scrape_collect` gathers scrape jobs from all
instances with a matching `scrape.vmagent` selector and appends them to the
configured colon path, for example `config:promscrape.yml:contents:scrape_configs`.
This is host-local by design: producers declare
`scrape: {vmagent: <glob-or-list>, config: [...]}`, consumers opt in with
`scrape_collect`, and duplicate `job_name` values fail the render.

`scrape.config` is expanded by the **same two-phase pass as every other config**,
in the **producer's** scope (a job is declared by the producer but rendered into
the consumer's config, so it resolves against the producer) — `{name}`,
`{grain_id}`, `{install_dir}`, etc. all work. One caveat from the filter: since
the `latest` resolution is gated to selected instances, `{version}`/`{tag}` of a
producer *not* in the selected subset stay unresolved until a full apply. For
values outside the placeholder set, use Salt's own jinja in the **pillar**
(`instance: {{ grains["fqdn"] }}`), which renders before appsvc sees it — pillar
only, not a bundled `presets/*.yaml` (loaded with `yaml.safe_load`, no jinja).

## Root-owned program files

Salt runs as root, and whoever owns a directory can replace anything in it. So
an instance with `svc` (root fetches and installs its program files) must keep
them in a **root-owned chain**: `install_dir` owned by root, and no directory
above it owned by the service user. The render fails otherwise:

```
appsvc: root must not run or write into paths the service user controls (...):
  shop: install_dir /opt/services/shop/a is owned by shop but holds program files that root installs
```

Fix, in the instance or its preset:

```yaml
install_dir: {name: /opt/services/mytype/{name}, user: root, group: root, mode: "755"}
user:
  manage: true
  home: {name: /opt/services/mytype, user: root, group: root, mode: "755"}   # when install_dir lies in the home
svc:
  data_dirs: ["{install_dir}/data"]     # what the service writes: service-owned
dirs:
  storage: "{install_dir}/big-data"     # or a non-recursive directory, for huge storage
```

Every bundled `svc` preset already does this (paths unchanged); `vmserver` and
`vlserver` declare their storage as the `dirs` entry `storage`. On an existing
host the first apply makes `install_dir` and the home root-owned (non-
recursive; nothing is re-downloaded or restarted for that). Programs the
service user could replace are never run by root: `svc.version_check` and the
venv helper run as that user. Instances without `svc` (sources, config) keep a
user-owned `install_dir`. Rationale: [ADR 0023](docs/decisions/0023-root-never-runs-user-controlled-files.md).

## Directory isolation

Several sites on one host, each with its own user: a compromised site runs as
its user and can read every other site's world-readable files (a fresh file is
`644`). Lock each site's **top** directory - the home, when everything of the
site lives under it - with `750 <user>:www-data`:

```yaml
user:
  manage: true
  name: helium
  home: {name: /var/www/helium, group: www-data, mode: "750"}
install_dir: /var/www/helium/app     # under the locked home: nothing more needed
```

The user owns it (ssh, sftp and `StrictModes` work: the group gets no write);
nginx (www-data) traverses it via the group; every other user is stopped at
the door, whatever the modes inside. An `install_dir` outside such a home
needs its own lock: `install_dir: {name: ..., group: www-data, mode: "750"}`. When
`install_dir` is the home itself, it takes the home's permissions.

The layers (defaults -> preset -> instance) merge these key by key, a plain
path counting as `{name: <path>}`. So a php-fpm preset can carry the policy and
the instance just the path:

```yaml
# preset                                         # instance
user: {home: {group: www-data, mode: "750"}}     user: {home: "/var/www/{name}"}
```

`mode: null` (or `group: null`) in a later layer drops it back to unmanaged.

What still breaks it, so check:

- **A site user in `www-data`** (`user.group`, `user.gid` or `user.groups`):
  it can read every directory locked that way. The render fails for managed
  users, unless the lock belongs to their own instance. `user.gid` must be a
  group name, not a number. Not seen, so check on the host: users added to
  the group outside appsvc, and the primary group an existing account keeps
  when `user.gid` is omitted.
- **Anything running as www-data** reads every site: the distro's default
  php-fpm `www` pool, or a pool whose `user` is www-data.
- **nginx's path**: every directory down to a vhost's `root` must let www-data
  through (group www-data, or `o+x`). A `750 <user>:<user>` directory on that
  path gives 403s.

Without a mapping, appsvc leaves the directory mode unmanaged.

## `manage` inconsistency

Every instance is `merge(defaults.yaml, vars, preset, instance)`, one shape:
after the merge the code can't tell a key the operator wrote from a default.
So `manage` doesn't mean "this block is in pillar". Its default differs by
kind of block:

- **Blocks driven by a list**: `systemd.units`, `docker.containers`,
  `nginx.vhosts`, `php_fpm.pools`. The entries decide; no entries, nothing is
  rendered. `manage` defaults to `true` and `manage: false` only means "hands
  off": nothing is rendered even with entries (also a preset's). `nvm`/`pyenv`
  (`versions`), `config`, `commands`, `cron`, `dirs` have no `manage` at all,
  only their entries.
- **Single-resource blocks**: `user`, `venv`. Their defaults alone describe a
  real resource (`user.name: root`, `venv.dir: {install_dir}/venv`), so only
  an explicit `manage: true` creates or changes it. Default `false`.
- **`logrotate`**: `manage` defaults to `true` with nothing to list: every
  instance gets `/etc/logrotate.d/appsvc-<name>` composed from its pool and
  vhost logs, or a `file.absent` that removes a stale one. `manage: false`
  drops both.

Rejected: "the block is managed when the instance (or its preset) has the
key", with `defaults.yaml` holding only the block's default behavior.
Recording which layer set a key is cheap; the rule itself is not:

- A preset is a layer too. A preset with a `user:` section would manage a user
  for every instance using it, and opting out would need `manage: false`
  again.
- It is implicit: `venv: {pip_args: ...}` would build a venv, and `venv: {}`
  would be the way to ask for one.
- `logrotate` needs to run without being mentioned, to remove a stale file.

## Building blocks (`blocks/*.py`)

| block | settings key | does |
|---|---|---|
| `install_dir` | `install_dir` | create/own `install_dir` ahead of `config_file`/`fetch` - no-op with `install_dir: null`. Required: no default since 0.2 (bundled presets set it; the render fails if neither preset nor instance does); runs even without a `svc` block (e.g. a venv-only instance still needs somewhere to live). A path string, or `{name, user, group, mode}` (mode of the directory itself, never recursive; unset = unmanaged) - see [Directory isolation](#directory-isolation) |
| `fetch` | `svc` | fetch `svc.source` per its detected **kind**: `archive` (download, cache, optionally `tar`-extract and/or `move` it into `install_dir`, ensure it's executable) or `file` (a single script/bare binary compared as-is via `File.managed` - no cache hop, no extract). Kind is `svc.kind` if set, else inferred: `svc.tar` present or a recognized archive suffix (`.tar.gz`, `.tgz`, `.tar.bz2`, `.tbz2`, `.tar.xz`, `.txz`, `.tar.zst`, `.tar`) -> `archive`; an unsupported archive suffix (`.zip`, `.7z`, `.rar`, `.gz`, `.bz2`, `.xz`) raises rather than silently mis-fetching; otherwise -> `file`. Either kind: make any `svc.data_dirs` service-user-owned for writable state; they gate the unit's start and the pre commands, but never restart it (program files stay root-owned, in a root-owned directory chain: see "Root-owned program files"). A guard state `<prefix>_root_chain` fails the apply when a component of that chain is not root-owned or is group/world-writable, and does nothing otherwise. Archive re-extract is guarded by an optional `svc.version_check` `unless` command (run as the instance user via `runuser`, never as root), or by `svc.version_stamp` (writes `.appsvc_version` into `install_dir` after extraction, any move, and executable setup succeed) as a generic fallback guard — **no default**, so with neither set the archive re-extracts (and the service restarts) every run. The `file` kind needs no guard at all: `File.managed` reports `changed` only when the fetched content actually differs |
| `venv` | `venv` | create/maintain a Python venv (`venv.dir`, default `{install_dir}/venv`) matching `venv.requirements`/`venv.requirements_files` when `venv.manage` is true. It requires a successful fetch when that block is selected, so archived requirements are available. The `<prefix>_venv` state runs the `appsvc_venv` script (`files/scripts/appsvc_venv`, run from `salt://` by `cmd.script` like `appsvc-unit`), which compares the venv's interpreter and a stamp inside `venv.dir` with a sha256 digest of the inputs (interpreter version, pip options and each requirements file) on the minion at runtime. It reports no change when current, otherwise rebuilds and says why (`new venv`, `interpreter … -> …`, `requirements or pip options changed`, `no stamp`). The stamp is removed first and written only after a successful install, so a failed run retries; `test=True` previews the build and can defer the check until `venv.python` is runnable. `venv.recreate_on_change` (default true) rebuilds with `--clear` whenever the requirement set changes; false only forces a fresh venv on a missing or different interpreter (another version, or another build of the same version: the venv's base interpreter path is compared) and otherwise reuses it. The helper runs as the instance user (`runas`; none for root), never as root, so `venv.dir` must be writable by that user: with a root-owned `install_dir` declare it in `dirs`. Use `svc.data_dirs` for service-writable data |
| `user_ssh` | `user`, `ssh` | system user/group + `.ssh` (keys, authorized_keys, config, known_hosts) - no-op unless `user.manage`. `user.home` may be `{name, user, group, mode}` (name optional = default home; `user` defaults to the instance user): a `File.directory` on the home itself, after the user |
| `config_file` | `config` | render named config file(s) from `contents` using optional `format: yaml\|ini\|json` (default yaml), or `source`+`template` |
| `dirs` | `dirs` | create writable/working directories from a keyed map (string shorthand = path; `user`/`group` default to the instance user, `mode` default `"755"`, `makedirs` default true, `recurse: true` -> ownership only). Does not replace `svc.data_dirs` |
| log dirs | `php_fpm` / `nginx` logs | the directory of every php pool `log.error`/`log.slow` and vhost `log.access`/`log.error` is created **if missing** (instance user, `755`, parents too; an existing one is never touched, so `/var/log/nginx` stays the distro's) - no `dirs` entry needed for logs. A missing log dir fails `nginx -t` / the php-fpm config test for every site on the host, so each pool and vhost `require`s the directories of its own logs (and only those), whether created here or by a `dirs` entry. Runs with `php_fpm`/`nginx` (also in a filtered apply), after `sources` (a log dir inside a checkout waits for its clone). A path a `dirs` entry declares is left to `dirs` (owner/mode enforced); one created under a `dirs` entry waits for it |
| `pyenv` | `pyenv` | pyenv from git at `rev` + each `versions` entry built (`pyenv install -s`) and the first set as `pyenv global`; build packages from `pyenv.build_pkgs` (defaults.yaml). Per-user under `{home}/.pyenv` for a non-root user, `/usr/local/pyenv` for root (`pyenv.root` overrides). `versions` is a list of **quoted** strings (`3.10` unquoted is the float 3.1). No-op without `versions`. Refs join `changed` |
| `nvm` | `nvm` | Packages from `nvm.build_pkgs` (defaults.yaml: git, curl; `[]` skips), then nvm from git at `rev` + each `versions` entry installed and the first set as the `default` alias. `{home}/.nvm` for a non-root user, `/usr/local/nvm` for root (`nvm.dir` overrides). `versions` is a list of quoted strings. No-op without `versions`. Refs join `changed` |
| `tools` | `tools` | single-file downloads (composer & co.) from a keyed map: `source`, optional `source_hash` (else no verification), `target` (default `{tools_dir}/<key>`), `mode` (quoted string, default `"755"`). Owned by the instance user. Refs join `changed` |
| `env_sh` | `shell_env` (optional overrides) | one generated file putting active nvm / pyenv / tools on PATH (`{env_sh}`: `{home}/.appsvc/<instance>.sh`, or `/etc/profile.d/appsvc-<instance>.sh` for root). For a non-root user a source line is **prepended** to `{home}/.bashrc` (`shell_env.profile` overrides, `false` disables) - prepended because Ubuntu's `.bashrc` returns early for non-interactive shells, which is how CI deploys over ssh run. Written only when nvm/pyenv/tools is active; not in `changed` |
| `sources` | `sources` | git checkouts from a keyed map: `git.latest` by default, `git.cloned` (clone if missing, never update) with `once: true`. `target` must be absolute after expansion (use `{home}`, not `~`). `force_reset` is **not** defaulted: a dirty tree fails loud instead of being discarded. Returns per-key refs; a change restarts the service (`changed` contract) and gates `commands.onchanges` |
| `commands` | `commands` | run ordered one-shot commands; `phase: pre\|post` controls before/after service start (default post; a post command waits for the units' activation, or, in an instance without a kept unit, for the checkouts, config and pre commands, so a failed one stops it), `when_set` gates on a truthy value in the merged `vars`, `stdin` supports secrets, `onchanges: [sources:<key>]` (or `[sources]`) runs the command only when that source changed (see the trap in `pillar.example`). Commands run as the instance user (`user.name`, like `sources`); `runas: root` or another account overrides it |
| `cron` | `cron` | crontab entries from a keyed map (`schedule` = five fields or one `@special`, `cmd`, `user` default the instance user, `comment`, `disabled`, `absent`), tagged with identifier `appsvc_<instance>_<key>`. Removing an entry from pillar does NOT remove it from the crontab. Set `absent: true` to remove by identifier, including special schedules. A `schedule` on an absent entry selects only the kind of job: an `@special` removes just that special job, five fields remove the ordinary job whatever its time fields (Salt's `cron.absent` matches by identifier, not by time) |
| `php_fpm` | `php_fpm` | php-fpm **pools only** (never installs PHP) from the keyed map `php_fpm.pools`: one `/etc/php/<ver>/fpm/pool.d/<name>.conf` per pool (`version` is required and must be a quoted string; `name`, `user`/`group`, `listen`, `listen_*`, `log.error` (`php_admin_value[error_log]`), `log.slow` (php-fpm `slowlog`, with `log.slow_timeout` default 10 seconds - or a `"5s"`/`"1m"` string - and `log.slow_trace_depth` default 0; both used only with `log.slow`), raw `config` lines). `php_fpm.defaults` is merged under every pool (the pool wins), with `{pool}` (key), `{pool_name}` (resolved name, default `<instance>_<key>`) and `{php_version}` filled in; `defaults.yaml` carries the slowlog tuning there. The pool is rendered to `/etc/appsvc/staged/<live path>`, then `appsvc-activate` (`<key>_activate`) copies it live, runs `php-fpm<ver> -t` and `systemctl reload php<ver>-fpm`, and restores the old file if either fails (`reload: false` keeps the test and skips the reload; [ADR 0025](docs/decisions/0025-web-configs-staged-and-rolled-back.md)). Removing a pool from pillar does NOT delete its file. The pool plan supplies `{pool_key: socket}` to nginx templates. No pools, or `php_fpm.manage: false`, renders nothing |
| `systemd_unit` | `systemd` | one `/etc/systemd/system/<name>.service` per key of the keyed map `systemd.units`, each merged over `systemd.defaults` (`{Unit,Service,Install}` + `name`, default `"appsvc_{name}_{unit}"`; bundled presets pin `name: "appsvc_{name}"` on their `main` unit). Every kept unit is enabled & (re)started by `appsvc-unit` (see below) and restarts on `watch` changes; `delete: true` stops, disables and removes a unit once, while a unit dropped from pillar is left alone. `{unit}` (key) and `{unit_name}` (resolved name) work inside a unit. Unit names must be unique across all instances, `.service` only, no `@`, no distro names (`nginx`, `php*-fpm`, ...). `scope: user` makes it a user unit (see below). No units, or `systemd.manage: false`, renders nothing |
| `logrotate` | `logrotate` (optional tunables) | one `/etc/logrotate.d/appsvc-<instance>` composed from the logs the pillar already declares: every php pool `log.error`/`log.slow` (one stanza per PHP version, `postrotate` php-fpm's `reopenlogs` helper) and every vhost `log.access`/`log.error` (`postrotate nginx -s reopen`). Paths matching `logrotate.skip` (default `/var/log/nginx/*.log`, which the distro's nginx config already rotates) are left out, because logrotate aborts on a log listed by two configs; a path declared twice in managed appsvc rotation files fails the render. Validated with `logrotate -d` before install; removed when no log remains. Defaults: daily, rotate 31, compress + delaycompress, `create 640 <user> <group>`. `logrotate.manage: false` disables |
| `nginx_vhost` | `nginx` | one vhost per key of `nginx.vhosts` (keyed map): built-in reverse proxy (`upstream`) or a custom jinja `template` (+ `vars`, and `php_fpm_sockets` in its context), optional per-vhost TLS and basic auth (`auth_basic` makes `/etc/nginx/htpasswd/<name>` hold exactly the listed users, hashed `$6$` at render; removing the list removes the file); `nginx.defaults` is merged under every vhost (the vhost wins), with `{vhost}` (key) and `{vhost_name}` (resolved name) filled in; logs under `log.access`/`log.error` (default `nginx.defaults.log` in `defaults.yaml`: `/var/log/nginx/{vhost_name}.{access,error}.log`; a template still sees them as `access_log`/`error_log`); ACME issuance per vhost (`appsvc-acme`, `<key>_acme`, [ADR 0028](docs/decisions/0028-acme-issued-by-appsvc-acme.md)); each vhost is rendered to `/etc/appsvc/staged/<live path>`, then `appsvc-activate` (`<key>_activate`) copies it live, links `sites-enabled`, runs `nginx -t` and `nginx -s reload`, and restores the old file and link if either fails ([ADR 0025](docs/decisions/0025-web-configs-staged-and-rolled-back.md)). No vhosts, or `nginx.manage: false`, renders nothing |

#### Python for managed venvs

The `appsvc_venv` and `appsvc_unit` helpers run with the target's Salt interpreter,
identified by the `pythonexecutable` grain. Salt renders its path into the
helpers' shebangs, so the path must be free of whitespace. To run a helper
from a checkout, invoke it with `python3`.

The application venv uses `venv.python`, default `/usr/bin/python3`: the OS
Python, which the default `venv.pkgs: [python3-venv]` completes. It is an
absolute path on purpose, so a salt-ssh roster `set_path` that puts a static
tooling Python first on `PATH` doesn't become the app's interpreter. To use
another interpreter, set `venv.python` to its path (a deadsnakes `python3.11`,
`{pyenv_root}/versions/<v>/bin/python`, ...), and `venv.pkgs: []` when that
interpreter already provides `venv` and `ensurepip`.

#### How units are activated: `appsvc-unit`

Salt stages `files/scripts/appsvc_unit/appsvc_unit.py` in `/var/tmp` and runs it
with the rendered shebang. Each managed unit has three states:

| State ID (`<prefix>_systemd_<key>_...`) | What it does |
| --- | --- |
| `_unit` | the unit file (`File.managed`) |
| `_mark` | `appsvc-unit mark`: records "restart pending" in `/run/appsvc/...` when the unit file or any watched input changed (`onchanges_any`) |
| `_reconcile` | `appsvc-unit reconcile`: daemon-reload if needed, enable (or `reenable` when a restart is pending, so a changed `WantedBy=` gets its symlink), then `restart` (marker present, removed only after the unit settled healthy; a failed or unhealthy restart keeps it, so the next run restarts again) or `start` when inactive. After its own restart/start it watches the unit for `settle` seconds (`systemd.units.<key>.settle`, default 5 from `systemd.defaults`, 0..300) and **fails** if the unit failed, exited, restarted or is waiting to auto-restart, or is not `active` at the end (a oneshot may have exited successfully); the comment carries `systemctl status`. A unit found waiting to auto-restart (crash loop) fails without being touched. A service that dies later than `settle` is not caught. Requires every preparation state |

`delete: true` is one state, `_delete` (`appsvc-unit delete`: disable --now, remove the
file and marker, daemon-reload; nothing when the file is already gone). A masked unit
fails the run: unmask it by hand. `static`/`indirect` units are not enabled.

Salt's `stateful` mode parses the script's stdout, one JSON object (`{"changed": true|false, "comment": "..."}`);
step logs go to stderr. Under `test=True`, `_mark` shows *would mark restart pending* and
`_reconcile` shows what it would do on the current state (`--dry-run`: read-only queries only).
Its `status` subcommand (LoadState, ActiveState, UnitFileState, NeedDaemonReload, marker,
linger and systemd version) is for debugging from a formula checkout:
`python3 appsvc_unit.py [--user USER] status UNIT.service`.

#### User units (`scope: user`)

`systemd.units.<key>.scope: user` (also allowed in `systemd.defaults`; default `system`)
puts the unit in `<user.home>/.config/systemd/user/` owned by the instance user and drives
it with `systemctl --user --machine=<user>@` as root. Requirements, each checked at render
or run time:

- systemd >= 248 on the host (`--machine=<user>@` arrived there); older hosts fail with
  exit code 2 naming the version (Debian 11 and Ubuntu 20.04 are EOL: upgrade the OS);
- a non-root `user.name`;
- no `Service.User` / `Service.Group` (meaningless in a user manager);
- `Install.WantedBy: default.target`: `multi-user.target` is rejected, with no automatic
  translation, so an instance relying on `defaults.yaml`'s value must override it;
- linger is enabled automatically (`loginctl enable-linger`) on `reconcile`, never by `delete`.
  `delete` acts on whether the user manager is running, not on linger: it stops and disables
  the unit through a running manager, and removes the file and its enablement links offline
  when the manager is down.

Unit names are unique per `(scope, user, name)`; distro-name checks are skipped for user units.

`svc`/`systemd`/`nginx`/`php_fpm`/`config`/`commands`/`user`/`ssh`/`dirs`/`sources`/`cron`/`nvm`/`pyenv`/`tools`/`shell_env` are all
optional; an instance that doesn't set a block's key simply skips it. An instance
with no daemon (a pure app checkout) just has no `systemd.units`. A unit
without `Service.ExecStart` (and not `delete: true`) fails the render.

The default `user.group` is the value of `user.name`. New managed accounts
use that group as their primary group, unless `user.gid` is set. Existing
accounts retain their primary group when `user.gid` is omitted. For a custom
systemd unit running as the instance account, set `Service.User: "{user_name}"`
and, if needed, `Service.Group: "{user_group}"`.

**Format changes** are listed in [CHANGELOG.md](CHANGELOG.md). Before anything
else, `compat.py` checks the raw pillar (every instance and pillar preset) for
shapes a later version changed, and fails the render listing all of them, each
with a one-line fix and its changelog anchor. There is no version field in
pillar.

`nginx.vhosts.<key>` entries declare `names` (required list), exactly one of
`upstream` / `template`, and at most one TLS source: `acme_account`,
`ssl_cert`+`ssl_key`, or neither. `name` defaults to `<instance>_<key>` and names
the sites-available file, upstream, ACME cert and logs. `acme_account` issues DNS
ACME certs (DNS accounts only - webroot accounts are not supported yet) through
the separately managed `acme` state/pillar; appsvc derives the
`/opt/acme/cert/<name>_<first-name>_*` paths and does not manage accounts. It
issues through the account's `acme_local.sh` and stores `nginx -s reload` as
acme.sh's reload command, so renewals reload nginx.

**Migration (breaking):** the old single-vhost shape
`nginx: {manage, vhost_name: X, upstream: U, servers: [{names, acme_account}], auth_basic}`
now fails loud. Write it as
`nginx: {manage, vhosts: {X: {name: X, upstream: U, names: [...], acme_account: ..., auth_basic: [...]}}}`;
`name: X` keeps the same file and ACME cert path (the old default was the instance
name). One old `servers[]` entry becomes one vhost.

## The `lib/` layer

`lib/*.py` are plain Python modules with **zero Salt directives** — pure
functions over plain dicts, one module per area:

| module | holds |
|---|---|
| `lib/core.py` | placeholder expansion, deep merge, scrape collection, the apply filter, user home, home/install_dir permissions + the isolation check, keyed-map key checks, source containment (`sources_containing`), `svc.args` merge/join |
| `lib/release.py` | fetch targets, `latest` resolvers + resolve cache (the only network code) |
| `lib/runtimes.py` | runtime layout, nvm, pyenv, tools, env_sh |
| `lib/web.py` | php-fpm pool, nginx vhost and logrotate planning |
| `lib/systemd.py` | `systemd.units` planning (incl. `scope`), unit-name checks |

A helper used by exactly one block lives in that block (`blocks/<name>.py`), not in
`lib/` ([ADR 0022](docs/decisions/0022-single-block-helpers-live-in-the-block.md)).

Every module depends only on `core.py` (never the other way round, never on
each other). `compat.py` (old pillar shapes, see CHANGELOG.md) imports nothing
from `lib/`.

Unit-tested with pytest with PyYAML and requests (run `python -m pytest tests/`).
Install redis-py to also run the standalone Redis checker tests.

`init.sls`, `lib/build.py`, `lib/dispatch.py` and the blocks load them with
one-line `from salt://appsvc/lib/<module>.py import ...` statements - the
pyobjects renderer resolves those over the source text, no hardcoded path or
`sys.path` manipulation needed. Plain Python cannot parse them, so
`tests/conftest.py` serves `lib/` and `blocks/` to pytest as the packages
`appsvc_lib` (`from appsvc_lib.web import ...`) and `appsvc_blocks`, rewriting
just those import lines. Because pyobjects gives each imported file a frozen
snapshot of the importer's globals at exec time, every file imports the helpers
it needs in its own source, with its own top-level `from salt://appsvc/... import ...`
line. None of these modules imports Salt: the blocks add entries to a `Plan`
(`lib/plan.py`) and `init.sls` emits it (WHITEPAPER.md §3).

## Presets (`presets/*.yaml`)

Bundled, ready-to-use type configs (`vlserver`, `vlagent`, `vmserver`,
`vmagent`, `vmauth`, `exporter_node`, `exporter_mysqld`, `exporter_ping`, `exporter_redis`,
`grafana`, `redis_check`, `rabbitmq_check`) loaded lazily and cached per Salt run, deep-merged with optional
`appsvc:presets:<name>` pillar overrides - so instances only need to specify
what differs from the bundled defaults (typically just `install_dir`, `user`,
`svc.version`, and `nginx`).

`pillar.example` lists every setting with its default and whether it is
required, plus complete instances without a preset. Each bundled preset ends
with an "Expected usage" section: the pillar a typical instance of it needs.
