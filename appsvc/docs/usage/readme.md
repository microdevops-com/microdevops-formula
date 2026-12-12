# Using appsvc

How to write appsvc pillar and run the state. Every key, with its default and
whether it is required: [`pillar.example`](../../pillar.example). How the
formula works inside: [WHITEPAPER.md](../../WHITEPAPER.md).

On this page: [applying](#applying), [gating & targeting](#gating--targeting),
[how layers merge](#how-layers-merge), [dispatch order](#dispatch-order),
[pillar references](#pillar-references),
[`manage` inconsistency](#manage-inconsistency), [presets](#presets).

Reference:

- [placeholders.md](placeholders.md): every built-in placeholder and its
  meaning, `vars`, what gets expanded and what stays literal.
- [blocks.md](blocks.md): what each block manages.
- [root-owned-program-files.md](root-owned-program-files.md): why an `svc`
  instance's program files live in a root-owned directory, and how to set it
  up.
- [directory-isolation.md](directory-isolation.md): several sites on one host,
  each locked away from the others.
- [compatibility.md](compatibility.md): what happens when the pillar format
  changes, and where migrations are written down.

How appsvc does things that plain Salt states don't:

- [how-systemd-units.md](how-systemd-units.md): units, restarts that survive
  a failed apply, user units (`appsvc-unit`).
- [how-venv.md](how-venv.md): Python venvs, rebuilt only when their inputs
  change (`appsvc_venv`).
- [how-web-configs.md](how-web-configs.md): nginx vhosts and php-fpm pools
  tested before they go live, rolled back on failure (`appsvc-activate`).
- [how-acme.md](how-acme.md): vhost certificates and renewals
  (`appsvc-acme`).
- [how-docker.md](how-docker.md): containers, pulls, credentials, safe
  replacement, CI deploys (`appsvc-docker`).
- [how-rabbitmq.md](how-rabbitmq.md): broker vhosts, users and permissions,
  once per broker before every instance (`appsvc-rabbitmq`).
- [how-version-resolution.md](how-version-resolution.md): `version: latest`
  and the release resolvers.
- [how-scrape-collection.md](how-scrape-collection.md): exporters' scrape jobs
  gathered by vmagent.

## Applying

```bash
salt '<minion>' state.apply appsvc test=True     # what would change (all stages)
salt '<minion>' state.apply appsvc               # every stage on this minion
salt '<minion>' state.apply appsvc.app           # only `app` stage (default stage)
salt '<minion>' state.apply appsvc.monitoring    # only `monitoring` stage
salt '<minion>' state.apply appsvc.infra         # only `infra` stage
salt '<minion>' state.apply appsvc.bootstrap     # only `bootstrap` stage
```

Pillar lives under `appsvc:`; each `appsvc:instances:<name>` is one instance
(an application or a service), and several can share a host.

## Gating & targeting

Which instances, blocks and entries an apply touches.

| Key | Where | Decides | Typical use |
|---|---|---|---|
| `stage` | instance or preset | which stage entrypoint / `stage:` filter selects the instance | separate `bootstrap`, `infra`, `monitoring`, `app` applies |
| `filter` | `appsvc:filter`, usually on the CLI | which instances and blocks this apply runs | deploy one app, or only its cron |
| `when_pillar` | instance or preset | whether the instance exists on this minion | an instance that needs another formula's pillar |
| `only_on_minion` | instance or preset | which minion the instance belongs to | one project split over a web and a db host |
| `when_set` | `commands.<key>` | whether one command is emitted | a setup command run only when a var is set |
| `ci_deploy_only` | `docker.containers.<key>` | whether a normal apply deploys the container | images built and deployed by CI |
| `ci_deploy_docker_full` | `appsvc:`, on the CLI | a normal apply that also deploys `ci_deploy_only` containers | back to the pillar baseline after CI deploys |
| `_ci_deploy_docker_v1` | `appsvc:`, written by CI | deploy one container with CI's image, nothing else | a CI deploy job |

### `stage` and `appsvc.<stage>`

`stage: <name>`, on an instance or its preset, classifies the instance into one
of four fixed stages: `bootstrap`, `infra`, `monitoring`, `app` (default `app`).
Bundled monitoring presets (`vm*`, `vl*`, `vmauth`, `grafana`, `exporter_*`,
`redis_check`, `rabbitmq_check`) ship with `stage: monitoring`; an instance (or
`appsvc:presets:<name>`) overrides it, and `stage: null` resets it to `app`.
Must be literal (no `{pillar:...}`, no `{placeholders}`).

- Plain `state.apply appsvc` applies **every** stage (full host convergence /
  highstate).
- `state.apply appsvc.app`, `appsvc.monitoring`, `appsvc.infra`, and
  `appsvc.bootstrap` apply only that stage. They can be combined in one Salt
  run (`state.apply appsvc.bootstrap,appsvc.app` or in `top.sls`) and narrowed
  further with `appsvc:filter` (`name:`, `preset:`, `block:`). Combining
  `appsvc.<stage>` with a `stage:` clause in `appsvc:filter` or with
  `_ci_deploy_docker_v1` fails the render.
- A stage with no instances on the minion applies one no-op state
  (`appsvc_stage_<stage>_empty`), so the run succeeds; Salt treats an SLS with
  no states as a failure.
- Unselected stages still run through Pass 1 (merge, expand, host-wide
  collision checks and `scrape_collect`), so applying `appsvc.monitoring` still
  gathers `scrape` jobs from `app` instances.

Why: [ADR 0031](../decisions/0031-stages-and-stage-entrypoints.md).

### `filter`

```bash
salt '<minion>' state.apply appsvc pillar='{appsvc: {filter: "stage: monitoring; name: vm* *gra*"}}'
salt '<minion>' state.apply appsvc pillar='{appsvc: {filter: "name: vm* *gra*; preset: exporter*"}}'
salt '<minion>' state.apply appsvc pillar='{appsvc: {filter: "name: mt-argon; block: cron"}}'
salt '<minion>' state.apply appsvc pillar='{appsvc: {filter: "block: cron nginx"}}'
```

Semicolon-separated clauses, combined as `stage AND (name OR preset) AND block`
(each omitted axis matches all):

- `stage: <names>` narrows to those exact stages (`bootstrap`, `infra`,
  `monitoring`, `app`; union within the clause, no globs). Anything else fails
  the render.
- `name: <globs>` and `preset: <globs>` select instances; a union: an
  instance matching any clause is in.
- `block: <names>` runs only those blocks for the selected instances. Names
  are exact: `rabbitmq`, `user` (user + ssh), `install_dir`, `dirs`, `pyenv`, `nvm`,
  `tools`, `shell_env`, `sources`, `config`, `svc` (the fetch), `venv`,
  `php_fpm`, `commands`, `systemd`, `docker`, `cron`, `nginx`, `logrotate`.
  Anything else fails the render.

Every instance is still merged and expanded, selected or not, so a selected
vmagent gathers any producer's scrape jobs and name checks see every
instance; only version resolution and the states are limited to the
selection. A `block:` clause without `svc` skips the `latest` lookup
altogether. If any block of the instance then uses `{version}`, `{tag}` &
co. of an unresolved `latest` (in its settings, whether that block runs in
this apply or not), the render fails and asks you to add `svc` to the
clause ([ADR 0006](../decisions/0006-filter-gates-resolution-and-dispatch.md)). It's manual scoping, not change detection: a new exporter's job
reaches vmagent only when vmagent is in the apply too.

A skipped block contributes no requisites, so the rest still renders:

- only what this run applies counts as changed: `block: systemd` restarts on
  a unit-file change, or retries a pending restart;
- nginx still gets the php-fpm sockets, computed from pillar;
- a config entry or log dir inside a skipped source drops its `require`: the
  checkout is assumed to exist, so deploy an instance unfiltered first
  ([ADR 0026](../decisions/0026-filtered-apply-assumes-the-checkout-exists.md));
- a command whose `onchanges` only watches skipped sources doesn't run: it
  has nothing to react to.

A filter that matches nothing logs a warning.

### `when_pillar`

`when_pillar: <path>` (or a list of paths), on the instance or in its preset,
skips the instance unless every `:`-separated pillar path exists and is
non-empty (not `""`, `0`, `false`, `{}`, `[]`). The instance's own value
replaces the preset's; `null` turns the preset's off. It must be literal (no
`{pillar:...}`).

A skipped instance is as if it weren't in pillar: no states, no part in
name checks or scrape collection, and nothing it deployed earlier is
removed. Example: a RabbitMQ checker with `when_pillar: rabbitmq` sits in a
pillar shared by many hosts and only exists where `rabbitmq` pillar does.

### `only_on_minion`

`only_on_minion: <minion id>` (or a list of them), on the instance or in its
preset, applies the instance only on those minions. So one project's pillar
can live in one file, included on every host it spans, with one instance per
host:

```yaml
appsvc:
  instances:
    shop_app:
      only_on_minion: web1.example.com
      # code, units, vhosts ...
    shop_broker:
      only_on_minion: mq1.example.com
      install_dir: null
      # rabbitmq: ...
```

- Ids are compared exactly with `grains:id`: case-sensitive, no globs.
- It is checked first, before `when_pillar` and before anything is merged or
  resolved; on another minion the instance is dropped like a failed
  `when_pillar` (no states, no part in name checks, nothing removed).
- The instance's own value replaces the preset's; `null` turns the preset's
  off. Literal only: no `{pillar:...}`, no `{placeholders}`.
- The file must be in the pillar top of every minion it names: appsvc can't
  see that a host never got it. Salt still renders the whole file there,
  Vault lookups included.

Why: [ADR 0029](../decisions/0029-only-on-minion-gate.md).

### `when_set`

`commands.<key>.when_set: <var>` emits the command only when `vars.<var>` is
set and truthy, e.g. a command that sets an admin password only when the
password var is given. It is decided at render; a command left out has no
state at all.

### CI deploys: `ci_deploy_only`, `ci_deploy_docker_full`, `_ci_deploy_docker_v1`

A container with `ci_deploy_only: true` is left alone by a normal apply (a
note says so): CI deploys it with the image it built.

- **`_ci_deploy_docker_v1`** (written by CI, never by hand):
  `{instance, container, image, environment, environment_file: {vars}}`
  deploys that one container with that image, always pulled, and nothing
  else. CI's `environment` and `environment_file.vars` merge under the
  pillar's (the pillar wins; ignored names are reported). Every way it could
  deploy nothing fails the render instead: an unknown instance, one gated off
  on this minion, `docker.manage: false`, a container that is missing, not
  `ci_deploy_only` or `delete: true`, or a request combined with `filter` or
  `ci_deploy_docker_full`.
- **`ci_deploy_docker_full: true`**: a normal apply that also deploys every
  `ci_deploy_only` container in scope with its pillar `image`; the way back to
  the baseline. Combine it with `filter` to scope it.

More: [how-docker.md](how-docker.md).

### Per-entry conditions

These decide whether a single entry acts, on the minion at run time:

- `commands.<key>`: `onchanges` (only when listed sources changed),
  `unless`, `onlyif`;
- `sources.<key>.once: true`: clone when missing, never update;
- `docker.containers.<key>.exec.<key>.when`: `on_change` or `always`.

## How layers merge

Each instance is built from layers, the later winning:

```
defaults.yaml -> presets/<preset>.yaml -> appsvc:presets:<preset> -> appsvc:instances:<name>
```

- Mappings merge key by key, recursively.
- Lists and strings replace the earlier layer's value wholesale.
- Exception: structured `svc.args` merge by flag name at each layer. Set
  `svc.args` to an empty list, mapping, string or `null` to clear inherited
  flags. A raw argument string, or a layer with a repeated flag, replaces the
  earlier args. A mapping entry renders as `{args_prefix}key=value`, or
  `{args_prefix}key` for a null value; strings in an args list are literal
  tokens. The default prefix is `-`; `args_prefix: ""` for none.
- Directory settings (`install_dir`, `user.home`) merge key by key too, a
  plain path counting as `{name: <path>}`
  ([directory-isolation.md](directory-isolation.md)).
- `null` in a later layer drops a value back to its default or to unmanaged,
  where the key's description in `pillar.example` says so.

`vars` merge the same way: `appsvc:vars` (every instance), then the preset's,
then the instance's ([placeholders.md](placeholders.md#your-own-vars)).

## Dispatch order

The `rabbitmq` block merges endpoints across all selected instances and runs
first (before per-instance blocks). Then, per instance, blocks run in this
order:

`user_ssh` -> `install_dir` -> `dirs` -> `pyenv` -> `nvm` -> `tools` ->
`env_sh` -> `sources` -> `fetch` -> `config_file` -> `venv` -> log dirs ->
`php_fpm` -> `commands(pre)` -> `systemd_unit` -> `docker` ->
`commands(post)` -> `cron` -> `nginx_vhost` -> `logrotate`

What that means for pillar:

- `install_dir` is created and owned before any config entry, so a
  `makedirs: true` entry can't create it root-owned first.
- `dirs` run before `sources`, so a checkout's parent exists.
- A config entry inside a source's `target` (e.g. a `.env.local` in a
  checkout) waits for that source: a failed clone skips it rather than
  leaving a makedirs-created target behind. A `dirs` entry inside a source
  target fails the render.
- A config entry inside `install_dir` waits for the fetch, so an archive
  extracted later can't put the vendor's file back over it.
- `venv` runs after the fetch: `venv.requirements_files` may come inside the
  archive.
- Units start only after everything prepared succeeded, pre commands
  included. A change to fetched files, config, sources, runtimes or the venv
  restarts them.
- Post commands wait for the units to be running, and for the containers.
- nginx vhosts come after php-fpm pools, whose sockets they use.
- Vhost names, pool files, pool sockets and rotated log paths are checked
  for collisions with other instances on the host.

Why each step is where it is:
[WHITEPAPER §6](../../WHITEPAPER.md#6-dispatch--the-changedwatch-contract).

## Pillar references

`{pillar:a:b:c}` is the pillar value at `a:b:c` (`:`-separated, as
`pillar.get`), e.g. `vars: {rmq_pass: "{pillar:rabbitmq:admin:password}"}`
reuses a password another formula's pillar already holds.

- References anywhere in the merged settings, `vars` included, resolve
  against the full pillar before any other placeholder.
- A string that is exactly one reference takes the value's type (a port
  stays a number; outside `vars`, a boolean stays a bool).
- The render fails if the path is missing (gate the instance with
  `when_pillar` instead), if the value is not a string or a number (or a bool
  for a whole-value reference outside `vars`), or if it contains a
  `{identifier}` that a later pass would expand.
- Not in `preset`, `only_on_minion`, and `when_pillar`: appsvc reads those
  before references are resolved, so they must be literal.
- The value lands wherever you use it: in a config file with `mode: "0600"`
  it stays private; in a command it shows in the state output.

## `manage` inconsistency

Every instance is `merge(defaults.yaml, vars, preset, instance)`, one shape:
after the merge the code can't tell a key the operator wrote from a default.
So `manage` doesn't mean "this block is in pillar". Its default differs by
kind of block:

- **Blocks driven by a list**: `systemd.units`, `docker.containers`,
  `nginx.vhosts`, `php_fpm.pools`, `rabbitmq`. The entries decide; no entries,
  nothing is rendered. `manage` defaults to `true` and `manage: false` only
  means "hands off": nothing is rendered even with entries (also a preset's).
  `nvm`/`pyenv` (`versions`), `sources`, `tools`, `config`, `commands`, `cron`,
  `dirs` have no `manage` at all, only their entries.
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

## Presets

A preset is a bundled instance template (`presets/<name>.yaml`): `vlserver`,
`vlagent`, `vmserver`, `vmagent`, `vmauth`, `exporter_node`,
`exporter_mysqld`, `exporter_ping`, `exporter_redis`, `grafana`,
`redis_check`, `rabbitmq_check`, [`binwave`](../../presets/binwave.md). An
instance names one with `preset:` and sets only what differs, typically
`install_dir`, `user`, `svc.version` and `nginx`. Each preset ends with an
"Expected usage" section: the pillar a typical instance needs. A preset's
usage page, when it has one, is `presets/<name>.md`.

`appsvc:presets:<name>` overrides a bundled preset for every instance using
it (pin a version, change a port); it is deep-merged over the file. Don't copy
a whole preset into pillar: an instance that needs something a preset lacks
sets that key itself, or uses no preset at all (`pillar.example` ends with
complete instances without one).
