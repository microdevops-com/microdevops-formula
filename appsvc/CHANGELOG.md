# appsvc changelog

Pillar-format changes, newest first. A **breaking** entry changes the shape of
existing pillar. `compat.py` recognises the old shape and fails the render with
a pointer to the entry's anchor, e.g.
`[0.2, appsvc/CHANGELOG.md#0.2-systemd-units]`. Additive changes (new keys, new
blocks) are listed briefly and need nothing from existing pillar.

The version exists only here; there is no version field in pillar. A check
recognises the old shape itself, which says more than a version number could.

## 0.2

### Changed: path canonicalization, stricter validation, requisites and helper fixes

- **Normalized path checks:** `check_svc_root_owned`, `check_path_claims`,
  `dir_perms`, `runtime_paths` and docker bind targets all canonicalize POSIX
  paths (collapsing leading `//`, `/./`, `..` and trailing `/`) before
  comparing or checking containment.
- **Whole-value `{pillar:...}` booleans:** a whole-value `{pillar:...}`
  reference outside `vars` may now resolve to a boolean, matching
  `docs/usage/compatibility.md`.
- **Stricter block validation:**
  - `logrotate` is validated against its allowed keys even when `manage: false`
    or wrong-typed; `config`, `user`, `ssh`, `svc`, `venv`, `sources`,
    `commands` and `logrotate.skip` raise clear `ValueError`s on `null` or
    wrong types.
  - `mode` values in `config`, `svc`, `dirs`, `tools` and `php_fpm` are
    validated as 3- or 4-digit octal modes at render time.
  - `svc.target` and `svc.mode` are rejected on `kind: archive` instances
    (file-only keys).
  - Duplicate domain names (case-insensitive) within `nginx.vhosts.<k>.names`
    and unknown keys in `nginx.vhosts.<k>.auth_basic` entries are rejected.
  - `systemd.units.<k>` with `scope: user` and `delete: true` no longer fails
    on inherited `Service.User`/`Group` or `Install.WantedBy: multi-user.target`.
- **Owner & requisite fixes:** `user.group: null` consistently falls back to
  `user.name` across every block. `config`, `tools`, `shell_env`, `log_dirs`,
  `cron` (for the instance user) and user-scope systemd unit files now require
  `account` (and `install_dir` / parent `dirs` where paths lie inside them),
  and `venv`'s inline requirements file requires `install_dir`.
- **Preset secret defaults:** `presets/vmauth.yaml` sets `mode: "600"` and
  `show_changes: false` on `auth.config.yml`; `presets/redis_check.yaml` sets
  `show_changes: false` on `redis_check.yaml`.
- **Target helpers:** `appsvc-docker` raises on daemon/permission errors during
  `image inspect` and reports marker removal in `delete`; `appsvc-activate`
  restores the prior state record on rollback and avoids saying `"old config
  restored"` when a pending retest fails; `appsvc-acme --dry-run` compares
  domains as a set; `appsvc-rabbitmq --dry-run` prefixes planned actions with
  `"would: "`; all six `appsvc_*` helpers print their full summary in `--help`.
- **Runtime checkout fetch:** the `nvm`/`pyenv` `git.latest` checkout sets
  `force_fetch: true`, so an upstream branch rewritten by force-push (nvm's
  `head`) no longer fails the fetch and every state after it. `force_reset`
  stays `false`: local changes in the checkout are still never discarded.

### New: `stage` and `appsvc.<stage>` entrypoints

Additive: `stage: bootstrap | infra | monitoring | app` (default `app`) on an
instance or preset, a `stage:` clause in `appsvc:filter`, and the SLS files
`appsvc.bootstrap`, `appsvc.infra`, `appsvc.monitoring` and `appsvc.app`, each
applying one stage. Plain `state.apply appsvc` still applies every stage. The
bundled monitoring presets (`vm*`, `vl*`, `vmauth`, `grafana`, `exporter_*`,
`redis_check`, `rabbitmq_check`) now set `stage: monitoring`, which matters
only to a stage entrypoint or a `stage:` filter. Under a stage entrypoint the
rabbitmq endpoint state ID carries the stage
(`appsvc_rabbitmq_<stage>_<host>_<port>`), and a stage with no instances on
the minion applies one `test.nop` (`appsvc_stage_<stage>_empty`) so the run
exits 0; see
[`stage`](docs/usage/readme.md#stage-and-appsvcstage) and
[0031](docs/decisions/0031-stages-and-stage-entrypoints.md).

### Changed: stricter render checks from review #1

Nothing to change in a pillar that renders today unless it does one of the
following; each now fails the render (or the apply, for the guard) naming the
key and the fix. No known pillar does.

- A docker container `name` ending in `.appsvc-old` (reserved for the copy a
  replacement keeps).
- For an archive `svc`: `executable` (default: `exec`'s first word) outside
  `install_dir`; set `svc.executable: false` when `exec` runs a venv's
  interpreter. A `svc.data_dirs` entry containing `install_dir` (or a
  `kind: file` target).
- The root-chain guard also checks the download cache (`cache_dir`) and
  `svc.move.dst`'s directory, and the download waits for it.
- For a non-root instance: `shell_env.path` or `shell_env.profile` outside its
  home.
- An unknown key in `svc` (and `svc.tar`, `svc.move`), `venv`, `nginx`,
  `php_fpm` or `ssh` (and `ssh.known_hosts`): a typo such as `source_hahs`
  used to be dropped silently, here turning off download verification.
- rabbitmq: `api_url` with `user:password@` was already rejected; the error
  no longer shows the password. The `rabbitmq_check` checker rejects
  credentials in `rabbitmq.url` / `auto_urls`, checks certificates of
  non-loopback auto-discovery URLs, and doesn't follow redirects.
- Boolean keys (`manage`, `absent`, `recurse`, `once`, `delete`, `reload`,
  `show_changes`, ...) accept only `true` / `false`. A quoted `"false"` used
  to count as true; a `{var}` placeholder expands to a string, so use a
  `{pillar:...}` whole-value reference to pass a bool. `svc.executable` is a
  non-empty path or `false`, not `true`.
- A pillar section of the wrong type (the `appsvc` root, `instances`,
  `presets`, an instance, `docker`, `systemd` or their `containers`/`units`/
  `defaults`) is an error; only null still means empty. Before, `docker: []`
  or a scalar root rendered as nothing.
- One host path claimed twice: two `config` entries, `dirs` entries or docker
  environment files (in one instance or two, `/opt/b` and `/opt/b/` alike).
- Two vhosts on the built-in template serving one name. nginx's "conflicting
  server name" warning (now kept) is shown in a passing activation's comment.
- Instances sharing an nvm or pyenv directory (all root instances do) with a
  different repo, rev, owner or first version.
- `systemd.units`: `Type: oneshot` without `RemainAfterExit: "yes"` (it was
  started, i.e. run, on every apply).
- A trailing newline in keys, modes, runtime paths and versions, unit names
  and PHP versions/durations.

Also changed, no action needed: post commands wait for a requested docker or
systemd deletion; a venv waits for the account, directories, pyenv and
checkouts it builds on, and its digest covers files included with `-r`/`-c`
(a venv using such includes rebuilds once); deleting a unit finishes what a
cut-off run left (stop, daemon-reload, marker, dangling links); a unit that
stops between reconcile's two checks fails; docker `config.json` and its
directory get their modes back even when the content matches; a malformed
release cache entry is refetched; `rabbitmq_check` retries an alert whose
delivery failed. Golden snapshots changed for the new requisites.

Also changed, no action needed: vhost and pool activation keeps a record in
`/var/lib/appsvc/activate/`, so a run killed mid-activation, or a pool's
`reload: false` -> `true`, tests and reloads on the next apply (the first
apply after this update records the live files without reloading); a docker
container's pending replacement is recorded in `/var/lib/appsvc/docker`
instead of `/run`, so a reboot no longer forgets it; SSH private keys and the `rabbitmq_check`
config no longer print diffs; a dropped `auth_basic` file is removed only
after the vhost without it is live; the docker helper fails (keeping its
marker) when it can't reach the daemon instead of treating that as "no
container". Golden snapshots changed for these; no restart follows.

### Changed: a `block:` filter without `svc` skips the `latest` lookup

Nothing to change in pillar. `filter: "block: rabbitmq"` (or any block clause
that doesn't name `svc`) no longer asks GitHub for the release of instances
with `version: latest`. If any block of such an instance (run in this apply
or not) uses `{version}`, `{tag}` & co., or `{svc_target}` of a source its
resolver fills, the render fails and names the paths: add `svc` to the block
clause. See the amendment in
[0006](docs/decisions/0006-filter-gates-resolution-and-dispatch.md).

### New: `rabbitmq` block (vhosts, users, permissions)

Additive: `rabbitmq.users` and `rabbitmq.vhosts` declare broker resources
next to the project that uses them; see `pillar.example`,
[how-rabbitmq.md](docs/usage/how-rabbitmq.md) and
[0030](docs/decisions/0030-rabbitmq-block.md). Nothing changes for an
instance without `rabbitmq`.

- One state per management API endpoint, merged across instances, placed
  before every instance, with no requisites. `block: rabbitmq` selects it.
- Only additions and updates; `absent: true` deletes. Resources declared in
  the rabbitmq formula's pillar aren't looked at: move a user and its vhosts
  over in one edit, and remove them from the formula's pillar yourself.
- The first apply rewrites any managed user whose stored hash isn't SHA-256
  (reported as a rehash; the password stays the same).

### New: `only_on_minion`

Additive: `only_on_minion: <minion id>` (or a list) applies an instance only
on those minions, so a project spread over several hosts keeps one pillar
file; see [gating & targeting](docs/usage/readme.md#only_on_minion) and
[0029](docs/decisions/0029-only-on-minion-gate.md). A CI deploy request for an
instance dropped by a gate now names the gate (`only_on_minion` or
`when_pillar`).

### New: `docker` block (containers)

Additive: `docker.containers.<key>` runs containers with Salt's
`docker_container.running`; see `pillar.example` and
[0027](docs/decisions/0027-docker-block.md). Nothing changes for an instance
without `docker`. Not yet a replacement for every `app.docker` setup: no
health check, and the gitlab-ci-functions wrapper for `_ci_deploy_docker_v1`
is still to come.

- Registry credentials live in appsvc's own Docker config directories
  (`/root/.docker/appsvc/...`), not in `/root/.docker/config.json`; no
  `docker login` runs.
- `ci_deploy_only: true` containers are left alone by a normal apply. CI
  deploys one with `appsvc:_ci_deploy_docker_v1`; an operator returns all of
  them to the pillar image with `appsvc:ci_deploy_docker_full: true`.
- Secrets go into `environment_file`, never `environment` (Salt prints the
  container's environment diff).
- A replacement for a changed env file or watched config keeps the old
  container (stopped, `<name>.appsvc-old`) until the new one runs, and starts
  it again if Salt can't create the new one.

### `appsvc-activate` tests the current config first

Additive, no pillar change. Before activating a vhost or pool config, the
helper runs the test (`nginx -t`, `php-fpm<v> -t`) once on the current
config. A failure that was already there no longer reads as caused by this
config: the error says so and shows both outputs. A new config that fixes such
a failure is activated, with a note. nginx's `[warn]` lines are dropped from
the reported output. See
[0025](docs/decisions/0025-web-configs-staged-and-rolled-back.md).

### ACME certificates: `appsvc-acme`, renewals reload nginx

No pillar change. A vhost's `<key>_acme` state is now the `appsvc-acme`
helper, calling the account's `/opt/acme/<acct>/home/acme_local.sh` instead of
`verify_and_issue.sh` (the acme state must have written it). Cert paths are
unchanged. See [0028](docs/decisions/0028-acme-issued-by-appsvc-acme.md).

- **Migration:** apply the acme state (it installs acme.sh `master`) before
  appsvc on every host with ACME vhosts: the helper needs acme.sh 3.1.8 or
  newer. An older one fails the vhost, `test=True` included: "acme.sh vX is
  older than v3.1.8: upgrade your acme".

- A cert that isn't due reports no change (it used to on every apply), and
  `test=True` says whether it would issue, renew or install.
- acme.sh stores `nginx -s reload` as the cert's reload command, so the
  nightly renewal reloads nginx; before, it reloaded nothing.
- A cert acme.sh already holds under other paths (a vhost moved from the
  legacy `app` formula) is installed to appsvc's paths instead of failing
  `nginx -t`.
- Certificates are ECC (`ec-384`), whatever the account's `args` say.
  Existing `ec-256` ones keep working and move to `ec-384` at their next
  renewal (acme.sh's cron); until then a `names` change on one fails with
  acme.sh's "Domain key exists ... --force" (renew it once by hand with
  `--renew --force`).
- An RSA certificate of a vhost's first name (acme.sh before 3.0) fails the
  vhost with the `acme_local.sh --remove -d <name>` that clears it.
- Two vhosts on a host with the same `acme_account` and the same first name
  fail the render: acme.sh keeps one certificate record for them.
- **Once per ACME vhost:** the first apply reports "installed the
  certificate" (stores the reload command) and reloads nginx.

### Unknown top-level `appsvc` keys fail the render

`appsvc:` accepts only `instances`, `presets`, `vars`, `filter`,
`github_token`, `_ci_deploy_docker_v1` and `ci_deploy_docker_full`. Any other
key (a typo, a leftover) now fails with the list of allowed keys, where it was
silently ignored. A deploy request with a misspelled key would otherwise
deploy nothing and report success. Migration: remove or rename the key
(`globals` is reported earlier, with its own entry below).

### Internal

- The blocks no longer call pyobjects: they build a plan (`lib/plan.py`) that
  `init.sls` emits, and the merge/expand/dispatch loop moved from `init.sls`
  to `lib/build.py`. No pillar or behaviour change: the rendered states
  (ids, kwargs, requisites, order) are identical.
- Helpers used by a single block moved from `lib/` into that block
  (`lib/app.py` is gone), with their tests. No pillar or behaviour change.
- `utils.sls` is merged into `init.sls`, its only user; `salt://appsvc/utils.sls`
  no longer exists. No pillar or behaviour change.

### Reference

- `pillar.example` is now the key reference: every setting with its default
  and whether it is required, plus two complete instances without a preset.
  Each bundled preset ends with an "Expected usage" section.
- `presets/generic.yaml` is gone. It only documented keys (inert as a preset)
  and duplicated `pillar.example`. An instance with `preset: generic` renders
  the same as before: a preset with no bundled file is empty, and `{type}`
  still defaults to the preset name.

### State and rendering corrections

- `appsvc-activate` restores the old config on any error after writing the
  live file, not only on a failed test or reload, and decodes command output
  with replacement. Before, a test printing non-UTF-8 bytes made the helper
  crash after the live write: the new file stayed live untested and the next
  apply reported it up to date. A restore that fails is now reported as
  leaving an untested live file.
- nginx vhosts and php-fpm pools are staged, tested live and rolled back on
  failure ([ADR 0025](docs/decisions/0025-web-configs-staged-and-rolled-back.md)).
  The config is rendered to `/etc/appsvc/staged/<live path>`; the
  `appsvc-activate` script (`cmd.script`, always runs) copies it live, links
  `sites-enabled` (nginx), runs `nginx -t` / `php-fpm<ver> -t` and reloads. If the
  test or reload fails, the old file (or absence) and the new link are restored,
  the apply fails with the command output, and the next apply retries. Before, a
  failed test left the broken file live (the next reload or a reboot broke every
  site) and a second apply reported success. Reloads are now per vhost/pool, not
  per instance/version; `reload: false` on a pool keeps the test and skips the
  reload. Migration: the first apply finds live == staged and the link present
  and does nothing (no reload). State ids: removed `<prefix>_nginx_reload`,
  `<prefix>_nginx_<key>_enabled` and `<prefix>_php_fpm_reload_<ver>`; added
  `<prefix>_nginx_<key>_activate` and `<prefix>_php_fpm_<key>_activate` (`cmd.script`).
  `<prefix>_nginx_<key>_vhost` and `<prefix>_php_fpm_<key>` now manage the staged
  file: outside requisites that meant "vhost/pool is live" or "nginx reloaded"
  must point to the `_activate` ids.
- `nginx.vhosts.<key>.auth_basic` manages the whole htpasswd file
  (`/etc/nginx/htpasswd/<name>`) with one `file.managed`
  (`<prefix>_nginx_<key>_htpasswd`), hashed at render ([ADR 0024](docs/decisions/0024-htpasswd-hashed-at-render.md)).
  Users added by hand are removed, and a user dropped from pillar loses access.
  Hashes are `$6$` (SHA-512-crypt) instead of apr1; the `htpasswd` binary is no
  longer needed on the target, and the `webutil` states are gone. Mode is
  `0640 root:www-data`. An empty or missing `auth_basic` removes the file
  (`file.absent`). Duplicate usernames, `:` or a newline in a username, and an
  empty or non-string password fail the render. No client used `auth_basic`
  with appsvc at the time of the change.
- The built-in nginx vhost template gets only the fields it reads. It used to
  get the whole vhost mapping, so the vhost's `file.managed` state carried the
  `auth_basic` plaintext passwords (visible in `state.show_sls`, job returns
  and the master's job cache). The rendered vhost file does not change.
- `redis_check` shows `redis.uri` in its startup log, the alert's `redis-uri`
  attribute and `--check-config` as a label built from an allowlist: scheme,
  username, `***` for a password, host, port, path and the `db` query option.
  Before, only a password in `user:pass@` was masked, so `?password=` (the
  only way to pass one for `unix://`) leaked, and an IPv6 host lost its
  brackets. The script changes, so the first apply restarts `redis_check`.
- The directory isolation check also counts `user.gid` (which must now be a
  group name; a number fails the render), and no longer skips a lock whose
  group is the instance's default group: two users sharing primary group
  `www-data` with `750` directories now fail the render. A lock is still
  allowed for its owner and for its own instance's user (`750 root:svc`).
- Keys that become state IDs or file paths are checked for every instance,
  before `when_pillar` and the filter: instance keys, `preset`, `type`, and
  the keys of `config`, `commands` and `ssh.keys` (new), on top of the maps
  already checked. Allowed: `[A-Za-z0-9_.-]`, but not `.` or `..`, which the
  old check let through (e.g. a vhost `name: ".."` made `file.absent
  /etc/nginx/htpasswd/..`, i.e. `/etc/nginx`).
- `phase: post` commands in an instance without a kept systemd unit (no
  units, only `delete: true`, or `systemd` filtered out) now `require`
  everything prepared and changed: user, dirs, checkouts, config, fetch, pre
  commands. Before they had no requisite, so e.g. a migration could run after
  a failed checkout, against the previous code.
- `svc.data_dirs` states gate startup: the units' `_reconcile` and pre
  commands `require` them, so a failed ownership fix of e.g. Grafana's data
  dir no longer lets the service start. They are still not restart triggers.
- Downloaded archives are cached per instance:
  `<cache_dir>/<type>/<instance>/<basename>` instead of
  `<cache_dir>/<type>/<basename>`, so two instances whose different sources
  share a file name (`release.tar.gz`) no longer overwrite each other's
  download. The first apply downloads once more per instance; a guarded
  extract (`version_check` / `version_stamp`) does not re-run, so nothing
  restarts. The old flat files stay: remove them with
  `find /var/cache/salt/appsvc -mindepth 2 -maxdepth 2 -type f -delete`
  (it also empties the `resolve/` cache of `latest` lookups, which refills).
- `fetch` runs before `config`, and a `config` entry inside `install_dir`
  `require`s the fetch states: an archive that ships a file appsvc also
  manages can no longer overwrite the managed copy after it was written. The
  first apply only changes the order; nothing is re-extracted.
- `rabbitmq_check` judges a queue with some counts missing by the counts it
  has: a breach they show is alerted (and heartbeated) as usual. Partial
  counts never recover an open alert or lower its severity; it keeps its
  heartbeat with the last alert sent, so Alerta no longer expires it while
  the statistics are incomplete. Before, any missing count skipped the queue.
  The script changes, so the first apply restarts `rabbitmq_check`.
- `rabbitmq_check` sends one `rabbitmq_check_stats_ok` after start, on the
  first poll in which every queue has its counts. A statistics warning left
  open in Alerta by an earlier run is cleared, instead of staying until it
  expires.
- `appsvc-unit reconcile` removes the restart marker only after the unit
  settled healthy. Before, it was removed right after `systemctl restart`
  returned, so a unit that then failed `settle` was only checked, not
  restarted, by the next apply. `appsvc-unit` runs from `salt://`, so the
  update itself restarts nothing.
- The keys of `appsvc:presets` are checked like instance keys. An unquoted
  numeric override key (`123:`, a YAML number) never matched `preset: "123"`
  and its override was silently skipped; it now fails the render with a hint
  to quote it. A number or boolean anywhere a keyed-map name is expected
  gets the same hint.
- Two instances whose cron entries get the same Salt `identifier` in one
  crontab fail the render, naming both (instance `a_b` entry `c` and instance
  `a` entry `b_c` are both `appsvc_a_b_c`; each apply would rewrite, and
  `absent: true` remove, the other's job). Checked across all instances,
  filtered-out ones included. Identifiers are unchanged.
- `install_dir` and the `dirs` entries require the managed user (and its
  home); `sources` checkouts require the user and its SSH identity (`.ssh`,
  private keys, `ssh.config`, `known_hosts`). Before, they ran on declaration
  order alone: a failed `user.present` or key update still let them run as an
  account with stale groups or an old key. Requisites only; with `user`
  filtered out nothing changes.
- `rabbitmq_check` config validation (`--check-config` and start-up) rejects
  an API URL with no hostname or an unusable port (`https://localhost:abc`,
  `:99999`), naming the exact key (`rabbitmq.url`, `rabbitmq.auto_urls[2]`).
  Before, only scheme and a non-empty authority were checked, and the bad URL
  surfaced at run time as an API error alert.
- `rabbitmq_check` auto discovery prefers a candidate that verifies
  (`management_version` in `/api/overview`) over one that refused the
  credentials. The first 401/403 is used only when no candidate verifies.
  Before, the first 401/403 ended discovery and later candidates were never
  tried. The script changes, so the first apply restarts `rabbitmq_check`.
- A php-fpm/nginx log directory matches a `dirs` entry or a checkout however
  either path is spelled (`//`, `/./`, `x/..`, trailing `/`). Before, a `dirs`
  name starting with `//` got a second, create-if-missing state for the same
  directory. Each instance's systemd plan is built once per render.
- `redis_check` sets the `reason` and `rtt-ms` attributes on every alert,
  `null` on ok. Before, only the error alert had them, and Alerta's attribute
  merge on correlation kept the failure's values on the recovered alert.
- Malformed `commands` and `config` entries fail the render, naming the
  instance and the entry (`appsvc:instances:<name>: commands:<key>: ...`).
  Before, they silently vanished from a successful apply: a command without
  `cmd` or with a `phase` other than `pre`/`post`, a config entry without
  `name`, and any unknown key (a typo such as `unles:` dropped the guard). A
  config entry now needs exactly one of `contents` and `source`; a `null`
  entry is rejected too. Every entry is checked, whatever its phase,
  `when_set` gate or `onchanges`. Errors from any block now name the instance.
- `venv`: switching `venv.python` to another build of the same release (same
  `python -V`, e.g. the system 3.12.4 and a pyenv 3.12.4) rebuilds the venv.
  Before, the venv stayed on the old interpreter. The resolved base
  interpreter is asked live from the venv and from `venv.python`, not
  stamped: existing stamps stay valid, and an unchanged venv is not rebuilt.
- New placeholders `{tag_re}` and `{tag_vstrip_re}`: the tag as an exact-match
  bash regex (dots escaped, bounded by anything but a digit or a dot). The
  bundled presets' `svc.version_check` use them. Before, `=~ {tag}` was
  unanchored: a requested 1.2.3 matched an installed 1.2.30, so a downgrade
  skipped the extraction. Installed binaries still match their own version,
  so the update re-extracts nothing (checked on a host with vmagent and the
  exporters). An own `version_check` with `=~ {tag}` keeps working but has
  the same flaw: switch it to `{tag_re}`. Versions are matched exactly; a
  prefix pin such as `1.2` no longer matches 1.2.x.
- `ssh.keys`: `<key>.pub` is derived again whenever it doesn't match the
  private key (`type base64` compared, comment ignored), not only when it is
  missing or empty. Before, rotating a private key left the old public key in
  place. A stale `.pub` is rewritten on the next apply; the write goes through
  a temp file and the paths are quoted. A passphrase-protected key now fails
  this state on every apply instead of being skipped once a `.pub` exists.
- Each php-fpm pool and nginx vhost requires the directories of its own logs,
  and only those. Before, every pool and vhost of an instance required every
  implicitly created log directory (a failed nginx one blocked the php pools),
  and a log directory declared in `dirs` was no requisite at all. A log
  directory created under a `dirs` entry now waits for that entry. Requisites
  only: no state is added or removed.
- `appsvc-unit delete` of a user unit acts on whether the user manager is
  running (`systemctl is-active user@<uid>.service`), not on the linger file.
  Before, linger off meant "manager not running": the unit file was removed
  without `disable --now`, so a login session that kept the manager up left
  the process running. Now a running manager gets `disable --now` and
  `daemon-reload`; a stopped one gets offline cleanup of the file, the restart
  marker and the unit's `*.wants`/`*.requires` links. With linger on but the
  manager down, delete no longer fails. `appsvc-unit status` shows
  `user_manager=active|inactive`.
- Units are activated by the `appsvc-unit` script, run from `salt://` by
  `cmd.script` (nothing installed on the host). Per unit the states are now `<prefix>_systemd_<key>_unit`,
  `_mark` and `_reconcile` (`_delete` for `delete: true`). The old
  `_restart_pending`, `_enabled`, `_restart` and `_running` state IDs are gone:
  change any `require: cmd: appsvc_<x>_systemd_main_running` from outside to
  `..._systemd_main_reconcile`. A restart intent now survives a failed sibling
  state, a changed `WantedBy=` is applied, and `test=True` shows what would run.
- `commands` run as the instance user (`user.name`) unless `runas` says
  otherwise; before, a command without `runas` ran as root. Add `runas: root`
  to a command that needs root (e.g. `install -o`, `chown`, `systemctl`). Every
  known pillar and bundled preset already set `runas: "{user_name}"`, which can
  now go. Instances whose user is root are unaffected.
- The directory of every php-fpm pool and nginx vhost log is created when
  missing (instance user, `755`), before the pools and vhosts that need it, so
  `dirs` entries just for log dirs can go. An existing directory is never
  touched; an explicit `dirs` entry for the same path wins. State IDs:
  `<prefix>_log_dir_<path>`. `blocks/install_dir.sls` moved into
  `blocks/dirs.sls` (state ID and filter name `install_dir` unchanged).
- `_reconcile` fails when the unit is not healthy: after a restart/start it is
  watched for `systemd.units.<key>.settle` seconds (additive, default 5) and a
  unit that failed, exited or waits to auto-restart fails the state, with
  `systemctl status` in the comment. Before, `systemctl start` returning (it
  does as soon as a Type=simple process is forked) counted as success, and a
  crash-looping unit (`activating`) counted as running.
- `redis_check` restarts forever (`StartLimitIntervalSec=0`) and detects its own
  crash loop instead: more than `reporting.restart_loop_max` (5) unclean restarts
  within `restart_loop_window` (15m) send a `redis_check_restart_loop` alert
  (`alert.restart_loop_severity`, default `critical`), repeated at most every
  `restart_loop_resend` (15m); `restart_loop_healthy` (15m) of uptime clears it
  with `redis_check_restart_loop_ok`. State lives in `StateDirectory=appsvc/<name>`
  (`ops.state_file` overrides). Clean stops (SIGTERM) don't count.
- New `systemd.units.<key>.scope: user` (additive; default `system`): a user unit
  of the instance's non-root `user.name`, driven with `systemctl --user
  --machine=<user>@` (needs systemd >= 248, `Install.WantedBy: default.target`,
  no `Service.User/Group`; linger is enabled automatically).

- Pyobjects reads the render context's pillar directly for compatibility with
  Salt 3008 pillar masking.
- Systemd enablement is reconciled on every apply. Activation requires
  successful deployment and pre-commands. A pending restart is retried if
  the watched inputs changed before a failed pre-command or restart.
- The archive cache file name drops a URL's `?query`/`#fragment` (a signed
  URL's token no longer lands in the file name); the path is still
  `<cache_dir>/<type>/<basename>`.
- The venv digest changed from the original format to ordered per-file
  checksums. A venv stamped with the original format rebuilds once.
- The `appsvc_venv` helper uses the per-file digest introduced by the shell
  guard. A matching per-file stamp can be reused. The state ID remains
  `<prefix>_venv` and now runs as `cmd.script`.
- `venv.python` defaults to `/usr/bin/python3` (was `python3` from `PATH`), the
  interpreter the default `pkgs: [python3-venv]` belongs to. A host whose
  `PATH` put another `python3` first (a salt-ssh roster `set_path` with a static
  build) rebuilds its venvs once with the OS Python; elsewhere nothing changes,
  since the venv check compares interpreter versions, not paths. Set
  `venv.python: python3` to keep the old lookup.
- Keys that used to be silently ignored now fail the render: `name` or
  `resolve_cache_ttl` on an instance or a pillar preset (the instance key is the
  name; the release cache is formula-wide), and `preset` inside a pillar preset
  (presets don't chain). So does a non-mapping `appsvc:vars`, or a var name with
  a trailing newline.
- If omitted, `user.group` follows `user.name`. Specify the old group explicitly
  when existing directory ownership must be preserved. To manage an existing
  account's primary group, use Salt's `user.gid` and `user.allow_gid_change`.
- Explicit empty `svc.args` clears inherited flags. Structured args also merge
  between the bundled preset and its pillar override.
- Placeholder expansion preserves literal braces and shell variables. Review
  strings which used doubled braces solely to escape the old Python formatter.
- `config.<key>.name` must be an absolute path after expansion (render error
  otherwise), like `dirs`, `sources.target` and `tools` already were: build it
  from `{install_dir}`, `{home}`, ... rather than relying on a working
  directory. Containment checks (a config file or dir inside a checkout)
  normalize `..`, `.` and repeated slashes on both sides.
- Cron removal by identifier now includes special schedules. Selected web
  blocks reject duplicate resource ownership.
- The `exporter_ping` preset tracks the installed release tag with a version
  stamp. Existing installs extract once to create the stamp. A missing
  executable triggers extraction even when the stamp matches.

<a id="0.2-root-owned-program-files"></a>
### Breaking: program files of an `svc` instance live in a root-owned directory

An instance with `svc` now fails to render when its `install_dir` is not owned
by root, or is (or lies inside) a managed home the service user owns. The user
could rename or replace anything below a directory it owns, and root runs and
installs what is there. Root also no longer runs code from such a path:
`svc.version_check` runs as the instance user (`runuser -u <user> -- bash -c`),
and the venv helper runs with `runas: <user>`.

```yaml
# before: install_dir (and the home) owned by the service user
install_dir: /opt/services/my_exporter/{name}
user: {manage: true, name: my_exporter}

# after
install_dir: {name: "/opt/services/my_exporter/{name}", user: root, group: root, mode: "755"}
user:
  manage: true
  name: my_exporter
  home: {name: /opt/services/my_exporter, user: root, group: root, mode: "755"}   # new key `user`
svc:
  data_dirs: ["{install_dir}/data"]      # whatever the service writes, service-owned
```

- **Bundled presets** (exporter_node, exporter_redis, exporter_ping,
  exporter_mysqld, vlserver, vlagent, vmserver, vmagent, vmauth, grafana,
  redis_check, rabbitmq_check) already carry this, paths unchanged. Pillar that
  only sets `preset:` needs nothing. An override of `install_dir` or `user.home`
  in an `svc` instance must keep root ownership.
- `vmserver` and `vlserver` declare their storage (`{install_dir}/data`) as the
  new `dirs` entry `storage`, service-owned and non-recursive.
- `user.home` accepts `user` (default: the instance user).
- A managed venv of a non-root service needs a writable `venv.dir`: add it to
  `dirs`.
- **First apply on an existing host:** `install_dir` and the home change owner
  to root and mode to 755, non-recursively; the storage and data directories
  stay the service's. Nothing is re-downloaded; units restart only if their
  own content changed. A new `<prefix>_root_chain` state fails the apply when
  any directory from the program files up to `/` is not root-owned or is
  group/world-writable (e.g. made by hand) and is silent otherwise.
- `svc.version_check` now runs as the instance user: it must work for that
  user (e.g. no `/root/...` paths).

<a id="0.2-vars"></a>
### Breaking: operator placeholders are `vars` (`appsvc:globals` and top-level keys)

Your own `{placeholder}` values now live under `vars`, at three levels that
deep-merge: `appsvc:vars` (every instance; was `appsvc:globals`), a preset's
`vars:` and an instance's `vars:`. The later layer silently wins. Values are
strings or numbers and may use placeholders, including other vars and phase-2
names such as `{install_dir}` or `{home}`.

Before, every top-level settings key also worked as a placeholder, by
accident: an instance's `dev: helium` made `{dev}` work. A typo then matched
a stray key, and a placeholder could collide with a future block name. Only
the formula's own placeholders, `install_dir` and `vars` count now; an unknown
top-level key fails the render.

```yaml
# before
appsvc:
  globals:
    dc: eu-west-1
  instances:
    mt-helium:
      dev: helium
      install_dir: "/var/www/{dev}/crm"
    grafana:
      preset: grafana
      admin_password: "..."

# after
appsvc:
  vars:
    dc: eu-west-1
  instances:
    mt-helium:
      vars:
        dev: helium
      install_dir: "/var/www/{dev}/crm"
    grafana:
      preset: grafana
      vars:
        admin_password: "..."      # commands' when_set now names a var
```

A var can't take a reserved placeholder name (`name`, `type`, `version`,
`tag`, `install_dir`, `exec`, `args`, `user_name`, `user_group`, `home`,
`unit`, `vhost`, `pool`, `file`, ... - see `RESERVED_PLACEHOLDERS` in
`lib/build.py`): set the setting itself, e.g. top-level `install_dir:`. A cycle
between vars fails the render.

Detected by: `appsvc:globals`, or a top-level key of an instance or a pillar
preset that is not a settings key.

<a id="0.2-install-dir"></a>
### Breaking: `install_dir` has no default

`defaults.yaml` no longer sets `install_dir: "/opt/services/{type}/{name}"`. A
forgotten `install_dir` (most web apps live in `/var/www/{name}/app`) used to
land there silently. Every deployable bundled preset now sets it explicitly, so
preset-based instances render as before. An instance without a preset must set
it, and the render fails if neither the preset nor the instance does.

```yaml
# before: no install_dir, got /opt/services/{type}/{name}
mt-argon:
  user: {manage: true, name: argon}

# after
mt-argon:
  install_dir: /var/www/{name}/app           # or the old path, to keep it
  user: {manage: true, name: argon}

# an instance with no directory of its own (cron-only, nginx-only, ...)
cleanup:
  install_dir: null
```

With `install_dir: null`, the render fails where an applied setting still
uses `{install_dir}`: a systemd unit's `WorkingDirectory` (the default is
`{install_dir}`, so set your own), `venv.manage`, a `kind: archive` `svc` or
a `kind: file` one without `svc.target`, or any of your own values.

<a id="0.2-systemd-units"></a>
### Breaking: one instance, several systemd units (`systemd.units`)

An instance now owns a keyed map of units instead of exactly one.
`systemd.{Unit,Service,Install}` moved under `systemd.units.<unit>`, and
`systemd.unit` (the unit-name override) became `systemd.units.<unit>.name`.

- The key (`<unit>`) identifies the unit for merging and is the `{unit}`
  placeholder. `name` is the systemd unit name, with or without `.service`. It
  defaults to `systemd.defaults.name: "appsvc_{name}_{unit}"`.
- `systemd.defaults.{Unit,Service,Install}` (from `defaults.yaml`) are merged
  under every unit. `{unit_name}` is the resolved name, usable inside the
  unit's sections.
- **Bundled presets** define one unit, `main`, with `name: "appsvc_{name}"`, so
  this shape migration keeps their unit names and file contents.
- Every kept unit restarts when the instance's code, binary, config or
  runtimes change (the `changed` contract), as the single unit did.
- `delete: true` stops, disables and removes a unit once. A unit that is only
  dropped from pillar is left alone (not managed).
- An instance with no units does nothing. `systemd.manage: false` is no longer
  required for a daemon-less app, but still works and turns off all of the
  instance's units.
- Fails the render: two instances (or two keys of one instance) resolving to
  the same unit name; a name with another unit suffix (`.timer`, ...), an
  `@`, or braces from an unresolved placeholder; a distro service name
  (`nginx`, `php*-fpm`, `redis-server`, ...) that a file in
  `/etc/systemd/system` would override.

Before:

```yaml
appsvc:
  instances:
    vmagent_main:
      preset: vmagent
      systemd:
        Service:
          LimitNOFILE: 65536
    worker:
      systemd:
        unit: my-worker
        Service:
          ExecStart: /opt/worker/bin/run
```

After:

```yaml
appsvc:
  instances:
    vmagent_main:
      preset: vmagent
      systemd:
        units:
          main:                   # the bundled preset's unit key
            Service:
              LimitNOFILE: 65536
    worker:
      install_dir: /opt/worker
      systemd:
        units:
          main:
            name: my-worker       # was systemd.unit (without it, the old name was "appsvc_{name}")
            Service:
              ExecStart: /opt/worker/bin/run
          consumer:               # -> appsvc_worker_consumer.service
            Service:
              ExecStart: /opt/worker/bin/consume
```

Detected by: `systemd.Unit`, `systemd.Service`, `systemd.Install` or
`systemd.unit` in an instance or a pillar preset.

Also in 0.2:

- `{pillar:a:b:c}` placeholders read the pillar value at `a:b:c` in any
  settings string, resolved first, against the full pillar of the render. A
  missing path, a non-scalar value, or a value holding a `{identifier}` token
  fails the render.
- `when_pillar: <path>` (or a list), on an instance or a preset, skips the
  instance unless each pillar path exists and is non-empty.
- New preset `rabbitmq_check`: a queue checker polling the RabbitMQ management
  API (`/api/queues`, every vhost) with first-match rules per vhost/queue regex
  (`ready_`, `unacked_`, `no_consumers_<severity>` buckets, `ignore`), one
  alert per offending queue plus an API/liveness alert, and the same
  restart-loop detection as `redis_check`. Credentials come from the rabbitmq
  formula's pillar. The preset requires both the admin name and password. The API
  endpoint is probed on start (https://127.0.0.1:15672 without TLS
  verification, then HTTP). Auto discovery selects the first authenticated
  `/api/overview` response containing `management_version`, else the first
  one refusing the credentials (reported by the API alert). If every probe fails,
  the checker sends a `fatal` alert and exits after 5 minutes so systemd can
  restart it. Queue alerts carry live counts and the time the queue was first
  seen breaking a rule; open ones survive a restart. Queues listed without
  message counts raise one `statistics` alert per checker. The config is
  validated as a whole on start and by `--check-config`.
- RabbitMQ queue alerts now use `v(<vhost>)/q(<queue>)` in their resource.
  Alerts using the old resource stay open until cleared or expired.
- New preset `binwave`: MySQL -> ClickHouse replication from the binary log
  (github.com/thealexjo/binwave), pinned release binary verified against its
  `checksums.txt`, a `binwave` system user and a hardened `Type=notify` unit.
  Paths follow binwave's own (`/usr/local/bin/binwave`,
  `/etc/binwave/config.yaml`) so its CLI needs no `--config` on the host. One
  configuration file with the passwords in it (0640 root:binwave, no diff in
  salt's output), replaced only after `binwave check` passed on the new
  contents. A full apply fetches the binary first, including on first install.
  A failed fetch blocks the write. The installed binary checks the file on disk
  before restart, including when only the binary changed. Both checks run as
  the service user with its state and runtime directory variables.
  Usage: `presets/binwave.md`, the first preset with its own page.
- A `config` entry takes `show_changes`, `check_cmd` and `tmp_dir` (passed to
  `file.managed`), and `require`: `show_changes: false` keeps a file's diff, e.g. passwords,
  out of salt's output (a boolean only: a string such as `"false"` fails the
  render, as `file.managed` would take it for true); `check_cmd` validates the new contents in a temporary
  file (in `tmp_dir`) and the file is replaced only if it passes.
  `require: [svc]` makes the entry wait for the fetch when the `svc` block runs
  in the same apply, so a check done by the program that apply installs uses
  the new release, and a failed download leaves the file as it is (a `block:`
  filter without `svc` drops the requisite, ADR 0007). `check_cmd` alone adds
  no requisite. The `binwave` preset uses all four.

- `appsvc:filter` takes a `block:` clause (`"name: mt-argon; block: cron"`)
  that applies only those blocks. Without `name`/`preset` it covers every
  instance.
- `nvm.build_pkgs` (default `[git, curl]`). `pyenv.build_pkgs` gained `git`,
  `curl` and `libzstd-dev`.
- Logs moved under `log:` - `nginx.vhosts.<key>.log.{access,error}` (was
  `access_log`/`error_log`) and `php_fpm.pools.<key>.log.error` (was
  `error_log`). New: `log.slow` (php-fpm slowlog) with `log.slow_timeout`
  (default 10 s) and `log.slow_trace_depth` (default 0); slow logs join the
  logrotate file. The old keys now fail as unknown keys.
- `nginx.defaults` / `php_fpm.defaults`: merged under every vhost / pool,
  like `systemd.defaults`, so a preset can set logs (or a version, a
  template, ...) for all of them. Placeholders `{vhost}`/`{vhost_name}`,
  `{pool}`/`{pool_name}`/`{php_version}`. A pool may be empty (`back:`).
  `{version}` in a pool `listen` is now `{php_version}` (`{version}` is
  `svc.version` and was already expanded away before the pool saw it).
- `install_dir` and `user.home` also take a mapping, `{name, group, mode}`
  (`install_dir` also takes `user`). A plain path string still works and
  behaves as before. Use it for per-site isolation: `750 <user>:www-data` on
  the site's top directory lets nginx in and keeps other site users out. The
  render fails if a managed user is in the group guarding another instance's
  directory (see docs/usage/directory-isolation.md). Layers merge key by key (a
  path string counts as `{name: <path>}`), so a preset's `{group, mode}`
  survives an instance's plain path.

## 0.1

The first settled format: `binsvc` renamed to `appsvc` and widened to app
management (sources, dirs, cron, php-fpm pools, nvm/pyenv/tools, env_sh,
nginx vhosts, logrotate). Commit `f5801f2`.

<a id="0.1-nginx-vhosts"></a>
### Breaking: nginx vhosts are a keyed map (`nginx.vhosts`)

The single-vhost `nginx.{vhost_name,upstream,servers,auth_basic}` became
`nginx.vhosts.<key>`, one entry per server group.

Before:

```yaml
nginx:
  manage: true
  vhost_name: grafana
  upstream: 127.0.0.1:3000
  servers:
    - names: [grafana.example.com]
      acme_account: example_com
```

After:

```yaml
nginx:
  manage: true
  vhosts:
    grafana:
      name: grafana               # keeps the sites-available file and the ACME cert
      upstream: 127.0.0.1:3000
      names: [grafana.example.com]
      acme_account: example_com
```

Detected by: `nginx.upstream`, `nginx.servers`, `nginx.vhost_name` or
`nginx.auth_basic` in an instance or a pillar preset.
