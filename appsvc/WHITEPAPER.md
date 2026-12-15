# appsvc — design whitepaper

Short orientation for maintainers (human or model): *why* `appsvc` is shaped the
way it is, plus the non-obvious mechanics you'd otherwise re-derive from scratch.
Read this before touching `edge.py`, `*.sls`, `lib/`, or the building-block contract.

- `readme.md` — what appsvc is. `docs/usage/` — how to use it. `pillar.example` — the full pillar shape.
- [GitHub issues](https://github.com/vvrein/appsvc/issues) — *live* open concerns / follow-ups.
- **This file records *settled* decisions** — don't relitigate the ones listed in §10 (`docs/decisions/`)
  without reading the rationale there first.

## 1. Origin

appsvc began as `binsvc`, a formula for deploying multiple release binaries
under systemd. It now manages application deployments through independent
blocks. It grew up inside microdevops-formula, next to the `exporter/`,
`victoriametrics/` and `app/` formulas there, and now lives in its own
repository.

## 2. What it does, in one paragraph

appsvc reads a dict of **instances** from pillar (`appsvc:instances`). Each
instance names an optional **preset** (a bundled type config — "this is a
vlserver") plus per-instance overrides. For each instance, appsvc
merges formula defaults, preset, and instance settings. It expands placeholders
against the instance's identity and paths, then emits states for the applicable
blocks. The [operator reference](docs/usage/blocks.md) lists the
blocks, their inputs, and their change triggers.

## 3. Core decision: logic is plain Python, Salt is a thin edge

```
init.sls / <stage>.sls -> edge.py (#!pyobjects, the only Salt-aware code)
  IN:   ctx = {appsvc pillar subtree, pillar_lookup, grains, load_file, log, stage}
  RUN:  states = build_plan(ctx)        # pure Python (lib/build.py)
  OUT:  emit(states)                    # StateFactory(module).function(id, **kwargs)
```

**`lib/` and `blocks/` never import Salt.** The blocks do not call pyobjects
factories: they add entries to a `Plan` (`lib/plan.py`) and return refs. Only
`edge.py` (called by `init.sls` and the thin stage entrypoints `bootstrap.sls`,
`infra.sls`, `monitoring.sls`, `app.sls`) knows
Salt, so everything else is importable and pytest-able as plain Python, and the
whole render (`build_plan`) can be run in a test with a fake ctx.

A helper used by exactly one block lives in that block; `lib/` keeps what several
blocks share, what `build`/`dispatch` need, and `core` ([ADR 0022](docs/decisions/0022-single-block-helpers-live-in-the-block.md)).

- **ctx** (built by `edge.py`; `lib/build.py` documents it):
  - `appsvc`: the `appsvc` pillar subtree (`{}` when absent);
  - `pillar_lookup(path, missing)`: the value at a `:`-separated path of the
    whole pillar, or `missing` as given (for `when_pillar` and `pillar:` refs);
  - `grains`: `{"id", "osarch", "kernel", "cpuarch"}`;
  - `load_file(salt_url, missing_ok=False)`: the contents of a `salt://` file
    (`defaults.yaml`, presets), `get_salt_file`;
  - `log`: a logger (`debug` for `only_on_minion`/`when_pillar`/empty-stage skips, `warning` for a filter
    that matches nothing);
  - `stage`: optional stage name when called from a stage entrypoint (`appsvc.<stage>`), or `None` for `appsvc` (all stages).
- **Plan entry**: `{"state": "file.managed", "id": "...", "kwargs": {...}}`,
  appended in emission order (which becomes Salt's `order:`), `(module, id)`
  unique (`Plan.add` raises on a duplicate and returns the ref).
- **Requisites are `(module, id)` tuples**, e.g. `("file", "appsvc_x_unit")`,
  in lists under `require`, `watch`, `onchanges`, `onchanges_any`, ... Tuples
  keep refs hashable and comparable (`ref not in resolved`), JSON-friendly after
  `normalize()`, and independent of any Salt class. The emitter turns them into
  the `{module: id}` dicts pyobjects' own `StateRequisite` objects render to;
  this also removes the old special case for `onchanges_any`, which pyobjects
  did not convert itself.
- **Emitter**: one `StateFactory(module)` per module, built explicitly. No
  block depends on the factories pyobjects injects (those exist only for state
  modules that load on the *rendering* host, which under salt-ssh may lack the
  binary a module's `__virtual__` needs: `crontab`, `git`).

### The `lib/` modules

Pure functions over plain dicts, one module per area:

| module | holds |
|---|---|
| `lib/core.py` | placeholder expansion, deep merge, scrape collection, the apply filter, user home, home/install_dir permissions + the isolation check, keyed-map key checks, source containment (`sources_containing`), `svc.args` merge/join |
| `lib/release.py` | fetch targets, `latest` resolvers + resolve cache (the only network code) |
| `lib/runtimes.py` | runtime layout, nvm, pyenv, tools, env_sh |
| `lib/web.py` | php-fpm pool, nginx vhost and logrotate planning |
| `lib/systemd.py` | `systemd.units` planning (incl. `scope`), unit-name checks |
| `lib/docker.py` | `docker.containers` planning, container-name checks, the CI deploy request |
| `lib/rabbitmq.py` | `rabbitmq` validation, the cross-instance merge and one payload per endpoint |
| `lib/plan.py` | `Plan`: the ordered state entries the blocks add (see above) |
| `lib/dispatch.py` | runs the blocks of one instance in order (§6) |
| `lib/build.py` | the whole render: layers, gates, both passes (§4), host-wide checks |

The area modules (`core`, `release`, `runtimes`, `web`, `systemd`, `docker`, `rabbitmq`)
depend only on `core.py`, never the other way round and never on each other;
`dispatch` and `build` sit on top. `compat.py` (old pillar shapes) imports
nothing from `lib/`.

### How files reach each other (no sys.path, no hardcoded paths)

pyobjects' `from salt://path import name` *looks* like a Python import but
isn't: `salt/utils/pyobjects.py` matches it with a regex over the **raw source
text** at template-processing time, *before* the importing file's body runs.
The target is fetched and `exec`'d with **a frozen copy of the importing file's
globals at that moment**. appsvc keeps using it to load its plain-Python
modules (`lib/*.py`, `blocks/*.py`, `compat.py`). **Every file carries its own
top-level `from salt://appsvc/<path>.py import <names>` line** for what it
needs (the preprocessor handles imports recursively); names added to the
importer's globals later are not visible inside the imported file. Keep these
imports on **one line** - the preprocessor is line-based and breaks on
multi-line parenthesized imports. It also has no module cache: every such line
re-executes the whole module, which is one more reason the lib is split by
area. `tests/conftest.py` serves the same files to pytest as the packages
`appsvc_lib` and `appsvc_blocks`, rewriting only those import lines.

*Rejected alternatives (don't reintroduce):* `cp.cache_dir`+`sys.path.insert`
(returned empty under salt-ssh → `IndexError`); a hardcoded `FORMULA_DIR` on
`sys.path` (brittle to deploy path); a process-global `sys.modules["lib"]`
injection (generic name → cross-formula collision risk). (Recorded when the per-file imports replaced the injection, 2026-06-09.)

`DEFAULTS` and presets load via `get_salt_file("salt://appsvc/...")` — a helper
in `edge.py` using `salt.fileclient` directly. This works under
salt-ssh; `__salt__["cp.get_file_str"]` does **not** (different fileclient
plumbing in the salt-ssh render context).

## 4. Resolution pipeline

```
appsvc:
  presets:                 # optional pillar overrides, deep-merged over presets/<name>.yaml
    <preset_name>: {...}
  instances:
    <instance_name>:
      preset: <preset_name>   # optional — omit to drive everything from pillar
      install_dir / user / ssh / svc / config / systemd / nginx: {...}
```

`lib/build.py` (called from `edge.py`) runs **two passes** over `appsvc:instances`. Pass 1 merges and
formats *every* instance; pass 2 gathers cross-instance scrape jobs and
dispatches the `selected` subset. The split exists because step 5's gather needs
every producer already formatted — including producers excluded from this apply.
Merge and format are purely per-instance, so they share one pass; only the
gather is cross-instance, so it gets its own.

**Pass 1 — for every instance:**

1. **Load preset** (`load_preset`) — parse `presets/<name>.yaml` once per run
   (`_preset_cache`), deep-merged with any `appsvc:presets:<name>` pillar
   override.
2. **Merge** — `settings = merge_settings(defaults, {"vars": global_vars}, preset, instance)`
   (omitting `global_vars` when empty). Dicts merge
   recursively; everything else (incl. **lists**) is replaced wholesale by the
   more-specific layer. Directory shorthands merge as mappings and structured
   `svc.args` merge by flag name ([0003](docs/decisions/0003-list-merge-wholesale-svc-args.md)).
3. **Resolve version/source.** In `lib/release.py`, `expand_release_phase` expands
   the release inputs against the available vars, instance identity, and grains.
   `resolve_latest` dispatches to `svc.version_resolver` (`github` by default)
   and uses the render host's cache ([0018](docs/decisions/0018-resolution-cache-and-nat.md)). The asset path can reference the
   resulting `{version}`, `{tag}`, or `{tag_vstrip}`.
   GitHub resolvers only resolve `version: latest`, freezing `svc.version`/
   `svc.tag` to the concrete release tag and requiring `svc.source` as the URL
   template. Grafana resolves both `latest` and concrete versions through its
   packages API, filling `svc.source` and `svc.source_hash` because the tarball
   URL contains a build ID that is not derivable from the version alone ([0014](docs/decisions/0014-grafana-resolves-via-packages-api.md)).
   The render-time network step runs for selected instances; unselected ones still format (so they can
   be gathered) but keep their unresolved `version`/`tag`. A `block:` clause without `svc` skips
   it for every instance: an unresolved `latest` then leaves the release placeholders literal, and
   `check_release_deferred` fails the render if any block of the instance still uses one
   ([0006](docs/decisions/0006-filter-gates-resolution-and-dispatch.md), amendment).
4. **Expand placeholders, two passes** (`expand`, §5). Uniform: scrape stanzas
   are expanded by this same pass, in the producer's own scope — there is no
   separate scrape-formatting step.

Between passes, appsvc checks systemd names, directory isolation, and ownership
of resources managed by the selected web blocks across the host.

**Pass 2 — for every selected instance:**

5. **Inject gathered scrape jobs** when `scrape_collect` is set. `vmagent` uses
   this to append jobs from matching producers' (now-expanded) `scrape` stanzas
   into `config.promscrape.yml.contents.scrape_configs`, reusing the normal
   `config_file` block.
6. **Dispatch** building blocks in fixed order, threading "what changed" into
   systemd's restart trigger (§6).

## 5. Placeholder expansion

The names and what they hold, and what an operator can write:
[docs/usage/placeholders.md](docs/usage/placeholders.md). This section is the
mechanism.

`lib/core.py` provides `deep_format(value, scope)`, which replaces simple
`{key}` placeholders in nested values and preserves unknown placeholders,
shell variables, and literal braces. `expand(mapping, scope)` adds the
instance's `install_dir` and `vars` to the phase scope. It resolves each
placeholder after its dependencies, then formats the settings. A cycle
fails the render with the instance name and the chain of placeholder names.

- **Phase 1** supplies grain identity (`osarch`, `kernel_lower`, `cpuarch`,
  `grain_id`), instance identity (`name`, `type`, `version`, `tag`, `tag_vstrip`,
  `tag_re`, `tag_vstrip_re`),
  and the instance's `vars`. This resolves paths and release URLs templated from
  that identity.
- **Phase 2** adds `install_dir`, `exec`, `args`, `user_name`, `user_group`,
  `home`, `svc_target`, `venv_dir`, `nvm_dir`, `pyenv_root`, `tools_dir`,
  and `env_sh`. For example, a unit can set `ExecStart: "{exec} {args}"`.

Block-local expansion fills in values only known while planning or rendering
that block. Examples include `{file}` and `{binary}` for archive fetching,
`{confname}` for config files, `{container}` and `{container_name}` for docker
containers, and the unit, vhost, and pool placeholders.

## 6. Dispatch & the `changed`/`watch` contract

`dispatch(plan, prefix, settings, blocks)` (`lib/dispatch.py`) runs, per instance, in fixed order
(`blocks` from `appsvc:filter block:`, None = all; see §4):

```
user_and_ssh → install_dir → dirs → pyenv → nvm → tools → env_sh → sources
  → fetch_source → config_files → venv → php_fpm → commands(pre) → systemd_unit(watch=changed) → docker
  → commands(post) → cron
  → nginx_vhost(php_sockets) → logrotate
```

Order matters: the runtimes (`pyenv`/`nvm`/`tools`/`env_sh`) need only the user and precede `venv` (which may use a pyenv python) and `commands` (which use node/composer); their refs, except `env_sh`, join `changed`. `dirs` precede `sources` so a checkout's parent exists, and
`sources` precede `config_files` so a config entry can write into a checkout;
`sources` returns a `{key: ref}` dict whose values join `changed` and whose
per-key refs gate `commands.onchanges`; `install_dir` runs ahead of `config_files` on purpose — a config
entry with `makedirs: True` would otherwise create the install dir root-owned
before the service user's ownership is applied; `fetch_source` precedes
`config_files`, and a config entry inside `install_dir` requires the fetch, so
an extraction can't restore the vendor's copy over it; `venv` runs after `fetch_source`
because `venv.requirements_files` can point at a `requirements.txt` that arrives
inside the fetched archive, whose contents render time cannot know; `systemd_unit`
requires successful deployment and pre commands before enabling or starting a
unit. Post commands depend on all managed units reaching their running state, or, without a kept unit, on everything prepared and changed, and on every container and its `exec` commands. `install_dir` is **not** gated on `svc` — a venv-only instance with no
`svc` block at all still needs its install dir owned.

**The contract.** Source, config, fetch, runtime and venv state references
feed `changed`. The source block returns a keyed map whose values join the
list. These are plan refs (`[("file", id)]`,
`[("cmd", id)]`, ...) meaning "if these change, the service should restart".
`dispatch` concatenates them and passes them as `systemd_unit`'s `watch=`, folded
into the restart marker's `onchanges` alongside the unit file. If activation
fails after the marker is written, the next apply retries the restart. **No block hardcodes another
block's state IDs** — adding a config mechanism never requires touching
`systemd_unit`; it only honors the contract (return the list, or
`None`/`[]` if nothing changed).

The same decoupling pattern handles post-systemd ordering: `systemd_unit`
returns the "running" requisites of all its units (`systemd.units`, since 0.2;
every unit restarts on `watch`) and `dispatch` passes them as
`commands(post)`'s `require`. With no units, or systemd management disabled,
post commands still render, just without a service-running requisite. Commands deliberately
do **not** feed the `changed` list; setup commands are not "new binary/config"
events and should carry their own `unless`/`onlyif` if they need idempotency.

Containers (`docker`, [0027](docs/decisions/0027-docker-block.md)) require
what the instance prepared and changed, but do not take part in `changed`:
containers and units don't restart each other. A container is recreated by
Salt's own diff (image ID, settings) or by the `appsvc_docker` pending
marker, which `environment_file` and `watch: [config:<key>]` set and which
survives a failed apply. For `watch`, `config_files` returns `{key: ref}`.

### Independent blocks (`rabbitmq`)

Some resources belong to the host rather than to an instance: broker vhosts
and users, later database users. An **independent block** is merged across
all instances (collision checks as for unit names), planned once per host
(or once per target, e.g. per broker endpoint:
`appsvc_rabbitmq_<host>_<port>`), and placed in the plan before
every instance's states: `lib/build.py` emits it between the cross-instance
checks and pass 2, and `dispatch` never sees it. It takes **no requisites and gives none**: whether
an app needs its broker user before migrations or start is business logic
appsvc can't see at the state level (an instance declaring `rabbitmq` may
only grant a reporting user). Its position in the plan only orders it; its
failure blocks nothing else. The `name:` and `preset:` filters narrow what
it receives (safe, as it only adds and updates); `block: <name>` selects it
alone. `rabbitmq`: [0030](docs/decisions/0030-rabbitmq-block.md),
[how-rabbitmq.md](docs/usage/how-rabbitmq.md).

appsvc is no longer archive-only: `fetch_source` (`blocks/fetch.py`) picks between two
fetch **kinds** via `blocks/fetch.py`'s `fetch_kind` — `archive` (the original download
→ cache → optional `tar`-extract shape) and `file` (a bare script or binary
fetched and compared in place by `File.managed`, no cache hop, no extract).
Package-manager fetching was dropped, not deferred
([0013](docs/decisions/0013-store-removed-version-resolver.md)). A new fetch
kind would use the same `changed` contract.

appsvc also runs Python daemons via `venv` (`blocks/venv.py`), driven by a
top-level `venv:` key (not `svc.venv` — a PyPI-distributed daemon with no
`svc` block at all is a valid instance). `{venv_dir}` is a phase-2 placeholder
(`venv` itself is a settings key, not a placeholder) resolving
`venv.dir` (default `{install_dir}/venv`). The work is done on the minion by
`files/scripts/appsvc_venv` (run from `salt://` by `cmd.script`, like the
unit script): it compares the installed interpreter version and the stamp
against the current digest of the configured interpreter version, pip options,
and each requirements file. An unreadable input fails the build. It
invalidates the previous stamp before changing the venv and writes a new one
after pip succeeds. The inline
requirements file lives in `install_dir` so it survives a `--clear` rebuild.


## 7. Multi-instance

A first-class requirement (the ecosystem usually assumes one instance per host).
Blocks use the instance key in their state IDs and default names. Unit
names, managed web resources and the host paths of `config`, `dirs` and
docker environment files (`check_path_claims`) are checked across instances,
and instances sharing an nvm/pyenv directory must agree on its repo, rev,
owner and default version (`check_runtime_sharing`).
Presets can
still share accounts or use conflicting ports if configured that way.
`pillar.example` shows how to set distinct users, ports, and paths for two
instances of the vlserver preset.

## 8. Presets

A preset (`presets/<name>.yaml`) is a bundled, ready-to-use type config, loaded
lazily and cached per run (`load_preset`/`_preset_cache`). Presets are **not**
meant to be copied into pillar — `appsvc:presets:<name>` exists only for
*targeted overrides* (pin a version, change a port), deep-merged over the bundled
file. An instance needing something a preset lacks just sets the key directly
(see `custom_exporter` in `pillar.example` — no preset at all).

Archive presets exercise more than one version and source resolver.
VictoriaMetrics-family presets use
GitHub release tags and source templates; `grafana` uses Grafana's version and
packages APIs because the tarball URL is API data, not a stable format string.

## 9. Testing

Run `python -m pytest tests/` with PyYAML and requests. The suite covers
pure planning, shell guards, the whole `build_plan` with a fake ctx, and the
plan `dispatch` builds (checked for dangling requisites and pinned by the golden
snapshots in `tests/golden/`).
The Redis checker tests also require redis-py.

**Golden snapshots** (`tests/test_golden.py`, `tests/golden/*.json`) record
every planned state: id, kwargs, kwarg order, requisites and plan order. They
stop at the plan; `edge.py:emit` is not in them.

**The emitter** is checked by `tests/test_emit.py`: it runs
`state.show_low_sls appsvc` in a Salt container (no network) and requires
every low chunk to match the plan `build_plan` makes from the same pillar:
order, ids, functions, kwargs, and `(module, id)` requisites converted to
`{module: id}`. It needs docker and an image with `salt-call`
(`APPSVC_SALT_IMAGE=<image>`) and is
skipped without one. Run it when changing `edge.py` or a `*.sls` entrypoint.

- **A refactor must leave them untouched.** A diff is a bug.
- **A deliberate behaviour change regenerates them in the same commit**
  (`APPSVC_GOLDEN_WRITE=1`, see the test's docstring). The JSON diff is then
  the review of what changed.
- **A new block adds a case.**
- **Before release, a refactor is also checked on a real host:**
  `state.show_sls appsvc` before and after must be byte-identical. This is how
  [ADR 0001](docs/decisions/0001-blocks-as-plans.md) was verified.

For loader and requisite behavior, render with
`salt-call --local state.show_low_sls appsvc` and apply representative fixtures
on a disposable minion. Test salt-ssh rendering separately when changing
fileserver access, since it uses a different file client.

## 10. Settled decisions — do not relitigate

One file per decision in [`docs/decisions/`](docs/decisions/). Read the one
for the area you are changing; open items live in [GitHub issues](https://github.com/vvrein/appsvc/issues).

- [0001](docs/decisions/0001-blocks-as-plans.md): blocks build a plan; pyobjects only emits it.
- [0002](docs/decisions/0002-github-releases-not-tags.md): GitHub release resolvers read releases, not tags.
- [0003](docs/decisions/0003-list-merge-wholesale-svc-args.md): Wholesale list-merge, with one exception.
- [0004](docs/decisions/0004-acme-cross-formula-contract.md): ACME in `nginx_vhost` is a cross-formula dependency.
- [0005](docs/decisions/0005-two-phase-expand.md): Two-phase expand, no phase 3.
- [0006](docs/decisions/0006-filter-gates-resolution-and-dispatch.md): `appsvc:filter` gates resolution and dispatch, never merge/format; a block clause without `svc` skips resolution.
- [0007](docs/decisions/0007-block-filter-cuts-requisites.md): `block:` filters blocks, with requisites cut at the boundary.
- [0008](docs/decisions/0008-pillar-refs-and-when-pillar.md): Pillar references and `when_pillar`.
- [0009](docs/decisions/0009-operator-placeholders-are-vars.md): Operator placeholders are `vars`, and only `vars`.
- [0010](docs/decisions/0010-scope-services-and-applications.md): Scope: services and applications (renamed binsvc -> appsvc).
- [0011](docs/decisions/0011-config-file-is-narrow.md): `config_file` is intentionally narrow.
- [0012](docs/decisions/0012-commands-generic-not-app-logic.md): `commands` is a generic mechanism, not app logic.
- [0013](docs/decisions/0013-store-removed-version-resolver.md): `store` removed; `version_resolver` added.
- [0014](docs/decisions/0014-grafana-resolves-via-packages-api.md): Grafana resolves package source through the API, even for pinned versions.
- [0015](docs/decisions/0015-cross-instance-scrape-sharing.md): Cross-instance scrape sharing is the first intentional non-local read.
- [0016](docs/decisions/0016-ownership-of-fetched-files.md): Ownership of fetched files.
- [0017](docs/decisions/0017-archive-extraction-guards-optional.md): Archive extraction guards are optional.
- [0018](docs/decisions/0018-resolution-cache-and-nat.md): Version resolution is cached on disk at render time, with a NAT caveat.
- [0019](docs/decisions/0019-fetch-kinds-archive-and-file.md): Fetch has two kinds, `archive` and `file`; `install_dir` is its own block.
- [0020](docs/decisions/0020-downloads-verified-by-default.md): Downloads are verified by default.
- [0021](docs/decisions/0021-pillar-compat-by-shape-detection.md): Old pillar formats are detected by shape, not by a schema version.
- [0022](docs/decisions/0022-single-block-helpers-live-in-the-block.md): A helper used by one block lives in that block, not in `lib/`.
- [0023](docs/decisions/0023-root-never-runs-user-controlled-files.md): Root never runs, or writes into, what a service user controls.
- [0024](docs/decisions/0024-htpasswd-hashed-at-render.md): `auth_basic` manages the whole htpasswd file, hashed (`$6$`) at render.
- [0025](docs/decisions/0025-web-configs-staged-and-rolled-back.md): nginx vhosts and php-fpm pools are staged, swapped in, tested and rolled back on failure. A persistent record makes an interrupted activation or a changed reload command retest (amendment).
- [0026](docs/decisions/0026-filtered-apply-assumes-the-checkout-exists.md): a filtered apply assumes the checkout exists; writes inside a skipped source are not guarded (won't fix, for now).
- [0027](docs/decisions/0027-docker-block.md): Docker containers via `docker_container.running`; pulls, credentials and pending replacements by the `appsvc_docker` helper; `ci_deploy_only` containers deploy only by request. The replacement marker lives in /var/lib, surviving a reboot (amendment).
- [0028](docs/decisions/0028-acme-issued-by-appsvc-acme.md): ACME certificates via the `appsvc_acme` helper and the account's `acme_local.sh`; renewals reload nginx; certs issued elsewhere are installed to appsvc's paths; acme.sh 3.1.8+, `ec-384`, an RSA record fails.
- [0029](docs/decisions/0029-only-on-minion-gate.md): `only_on_minion` is an instance gate, evaluated first, not a per-block placement key.
- [0030](docs/decisions/0030-rabbitmq-block.md): RabbitMQ resources are an independent block: merged across instances, one helper call per endpoint, no requisites.
- [0031](docs/decisions/0031-stages-and-stage-entrypoints.md): Fixed `stage` classification (`bootstrap`, `infra`, `monitoring`, `app`) with `stage:` filter and `appsvc.<stage>` entrypoints; plain `state.apply appsvc` applies all stages.

## 11. Where to look for what

| Question | Look at |
|---|---|
| What pillar keys does an instance support? | `pillar.example` (inline docs), `docs/usage/placeholders.md` |
| What does the merged/expanded settings dict look like for instance X? | `state.show_sls appsvc` on a minion |
| Why can `lib/` functions be called inside block functions? | §3 — each file has its own top-level `from salt://appsvc/lib/<module>.py import ...` |
| How do I add a version resolver? | Add a pure helper in `lib/release.py`, register it in `VERSION_RESOLVERS`, and have it return a settings patch for `resolve_latest` |
| How do I add a building block (cron, logrotate)? | New `blocks/<name>.py` exporting `<name>(plan, prefix, settings)` that adds its states with `plan.add("module.function", id, **kwargs)` and returns `(module, id)` refs; wire into `lib/dispatch.py` behind `on("<key>")`, add the key to `BLOCKS` (`lib/core.py`) and an instance using it to `tests/test_dispatch.py`, guarded by its settings key / `manage: true` |
| How do I add app-specific management (Grafana datasources, etc.)? | `docs/extending-with-app-blocks.md` — generic gap → generic block; app knowledge → preset data; irreducible app logic → a thin app block |
| Why is `{install_dir}` sometimes a real path, sometimes a template? | §5 — depends which expansion phase |
| Is it safe to run twice / does it restart unnecessarily? | §6 — restarts are `onchanges`-based off the `changed`/`watch` contract |
| What's still open / planned? | [GitHub issues](https://github.com/vvrein/appsvc/issues) |
