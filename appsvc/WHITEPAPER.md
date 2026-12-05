# appsvc — design whitepaper

Short orientation for maintainers (human or model): *why* `appsvc` is shaped the
way it is, plus the non-obvious mechanics you'd otherwise re-derive from scratch.
Read this before touching `init.sls`, `lib/`, or the building-block contract.

- `readme.md` — how to use it. `pillar.example` — the full pillar shape.
- `TODO.md` — *live* open concerns / follow-ups.
- **This file records *settled* decisions** — don't relitigate the ones in §10
  without reading the rationale there first.

## 1. Origin

appsvc began as `binsvc`, a formula for deploying multiple release binaries
under systemd. It now manages application deployments through independent
blocks. The existing `exporter/`, `victoriametrics/`, and `app/` formulas
remain available.

## 2. What it does, in one paragraph

appsvc reads a dict of **instances** from pillar (`appsvc:instances`). Each
instance names an optional **preset** (a bundled type config — "this is a
vlserver") plus per-instance overrides. For each instance, appsvc
merges formula defaults, preset, and instance settings. It expands placeholders
against the instance's identity and paths, then emits states for the applicable
blocks. The [operator reference](readme.md#building-blocks-blockspy) lists the
blocks, their inputs, and their change triggers.

## 3. Core decision: logic is plain Python, Salt is a thin edge

```
init.sls (#!pyobjects, the only Salt-aware code besides utils.sls)
  IN:   ctx = {appsvc pillar subtree, pillar_lookup, grains, load_file, log}
  RUN:  states = build_plan(ctx)        # pure Python (lib/build.py)
  OUT:  emit(states)                    # StateFactory(module).function(id, **kwargs)
```

**`lib/` and `blocks/` never import Salt.** The blocks do not call pyobjects
factories: they add entries to a `Plan` (`lib/plan.py`) and return refs. Only
`init.sls` (the emitter) and `utils.sls` (`get_salt_file`, salt.fileclient) know
Salt, so everything else is importable and pytest-able as plain Python, and the
whole render (`build_plan`) can be run in a test with a fake ctx.

- **ctx** (built by `init.sls`; `lib/build.py` documents it):
  - `appsvc`: the `appsvc` pillar subtree (`{}` when absent);
  - `pillar_lookup(path)`: the value at a `:`-separated path of the whole
    pillar, or `PILLAR_MISSING` (for `when_pillar` and `pillar:` refs);
  - `grains`: `{"id", "osarch", "kernel", "cpuarch"}`;
  - `load_file(salt_url, missing_ok=False)`: the contents of a `salt://` file
    (`defaults.yaml`, presets), `get_salt_file`;
  - `log`: a logger (`debug` for `when_pillar` skips, `warning` for a filter
    that matches nothing).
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
  binary a module's `__virtual__` needs: `crontab`, `git`, `htpasswd`).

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
injection (generic name → cross-formula collision risk). See `TODO.md` item 1.

`DEFAULTS` and presets load via `get_salt_file("salt://appsvc/...")` — a helper
in `appsvc/utils.sls` using `salt.fileclient` directly. This works under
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

`lib/build.py` (called from `init.sls`) runs **two passes** over `appsvc:instances`. Pass 1 merges and
formats *every* instance; pass 2 gathers cross-instance scrape jobs and
dispatches the `selected` subset. The split exists because step 5's gather needs
every producer already formatted — including producers excluded from this apply.
Merge and format are purely per-instance, so they share one pass; only the
gather is cross-instance, so it gets its own.

**Pass 1 — for every instance:**

1. **Load preset** (`load_preset`) — parse `presets/<name>.yaml` once per run
   (`_preset_cache`), deep-merged with any `appsvc:presets:<name>` pillar
   override.
2. **Merge** — `settings = merge_settings(defaults, preset, instance)`. Dicts merge
   recursively; everything else (incl. **lists**) is replaced wholesale by the
   more-specific layer. Directory shorthands merge as mappings and structured
   `svc.args` merge by flag name (§10).
3. **Resolve version/source.** In `lib/release.py`, `expand_release_phase` expands
   the release inputs against the available vars, instance identity, and grains.
   `resolve_latest` dispatches to `svc.version_resolver` (`github` by default)
   and uses the render host's cache (§10). The asset path can reference the
   resulting `{version}`, `{tag}`, or `{tag_vstrip}`.
   GitHub resolvers only resolve `version: latest`, freezing `svc.version`/
   `svc.tag` to the concrete release tag and requiring `svc.source` as the URL
   template. Grafana resolves both `latest` and concrete versions through its
   packages API, filling `svc.source` and `svc.source_hash` because the tarball
   URL contains a build ID that is not derivable from the version alone (§10).
   The render-time network step runs for selected instances; unselected ones still format (so they can
   be gathered) but keep their unresolved `version`/`tag`.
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

`lib/core.py` provides `deep_format(value, scope)`, which replaces simple
`{key}` placeholders in nested values and preserves unknown placeholders,
shell variables, and literal braces. `expand(mapping, scope)` adds the
instance's `install_dir` and `vars` to the phase scope. It resolves each
placeholder after its dependencies, then formats the settings. A cycle
fails the render with the instance name and the chain of placeholder names.

- **Phase 1** supplies grain identity (`osarch`, `kernel_lower`, `cpuarch`,
  `grain_id`), instance identity (`name`, `type`, `version`, `tag`, `tag_vstrip`),
  and the instance's `vars`. This resolves paths and release URLs templated from
  that identity.
- **Phase 2** adds `install_dir`, `exec`, `args`, `user_name`, `user_group`,
  `home`, `svc_target`, `venv_dir`, `nvm_dir`, `pyenv_root`, `tools_dir`,
  and `env_sh`. For example, a unit can set `ExecStart: "{exec} {args}"`.

Block-local expansion fills in values only known while planning or rendering
that block. Examples include `{file}` and `{binary}` for archive fetching,
`{confname}` for config files, and the unit, vhost, and pool placeholders.

## 6. Dispatch & the `changed`/`watch` contract

`dispatch(plan, prefix, settings, blocks)` (`lib/dispatch.py`) runs, per instance, in fixed order
(`blocks` from `appsvc:filter block:`, None = all; see §5):

```
user_and_ssh → install_dir → dirs → pyenv → nvm → tools → env_sh → sources
  → config_files → fetch_source → venv → php_fpm → commands(pre) → systemd_unit(watch=changed) → commands(post) → cron
  → nginx_vhost(php_sockets) → logrotate
```

Order matters: the runtimes (`pyenv`/`nvm`/`tools`/`env_sh`) need only the user and precede `venv` (which may use a pyenv python) and `commands` (which use node/composer); their refs, except `env_sh`, join `changed`. `dirs` precede `sources` so a checkout's parent exists, and
`sources` precede `config_files` so a config entry can write into a checkout;
`sources` returns a `{key: ref}` dict whose values join `changed` and whose
per-key refs gate `commands.onchanges`; `install_dir` runs ahead of `config_files` on purpose — a config
entry with `makedirs: True` would otherwise create the install dir root-owned
before the service user's ownership is applied; `venv` runs after `fetch_source`
because `venv.requirements_files` can point at a `requirements.txt` that arrives
inside the fetched archive, whose contents render time cannot know; `systemd_unit`
requires successful deployment and pre commands before enabling or starting a
unit. Post commands depend on all managed units reaching their running state. `install_dir` is **not** gated on `svc` — a venv-only instance with no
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

appsvc is no longer archive-only: `fetch_source` (`blocks/fetch.py`) picks between two
fetch **kinds** via `lib/release.py`'s `fetch_kind` — `archive` (the original download
→ cache → optional `tar`-extract shape) and `file` (a bare script or binary
fetched and compared in place by `File.managed`, no cache hop, no extract).
Package-manager fetching remains open in TODO.md. A future package fetch
block would use the same `changed` contract.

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
names and managed web resources are checked across instances. Presets can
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
Standalone `victoriametrics/`/`grafana/` formulas already exist and remain the
production path — these presets are not replacements or a migration invitation.

## 9. Testing

Run `python -m pytest tests/` with PyYAML and requests. The suite covers
pure planning, shell guards, the whole `build_plan` with a fake ctx, and the full
emission of `dispatch` (checked for dangling requisites and pinned by the golden
snapshots in `tests/golden/`).
The Redis checker tests also require redis-py.

**Golden snapshots** (`tests/test_golden.py`, `tests/golden/*.json`) record
every emitted state: id, kwargs, kwarg order, requisites and emission order.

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

Newer decisions are recorded one per file in [`docs/decisions/`](docs/decisions/)
(context, decision, rejected alternatives, consequences), listed here:

- [0001](docs/decisions/0001-blocks-as-plans.md): blocks build a plan; pyobjects only emits it.

(For *open* items and follow-ups, see `TODO.md`. These are closed.)

- **GitHub release resolvers read releases, not tags.** GitHub's `/tags` is
  unsorted (repo-internal order, not date/semver) and can include tags never
  published as downloadable releases. The default `github` resolver uses
  `/releases/latest`, which matches GitHub's own latest-release pointer. Repos
  with LTS branches can use `github_versionsort`: it lists releases, filters out
  prereleases/drafts, strips known suffixes like `-cluster`, and picks the
  highest semver-like tag. VictoriaMetrics-family presets use this because
  GitHub's latest pointer can target an LTS branch while a higher current
  release exists.
- **Wholesale list-merge, with one exception.** `merge` replaces lists wholesale
  (append/index/key-merge strategies are ambiguous and formula-specific;
  "more-specific layer wins" is predictable). The exception is **`svc.args`**:
  `merge_args` (tested) merges by flag name so an instance can override just
  `httpListenAddr` without restating the preset's other flags.
  `merge_settings` applies the same rule to bundled presets, preset overrides,
  and instance overrides. An explicitly empty value clears inherited args. Mapping entries render as
  `{args_prefix}key=value`, with `args_prefix` defaulting to `-`; string entries
  inside an args list are passed through as literal tokens for value-less flags.
  A top-level raw string `svc.args` is also passed through unchanged, but
  replaces the previous layer wholesale. Deliberately **not**
  generalized into `merge` — structured args' "ordered list of single-key
  mappings" shape is what makes by-name merging well-defined, and that shape
  isn't universal (cf. `nginx.vhosts.<key>.auth_basic`). `merge_args` also
  falls back to wholesale replace when a layer is a top-level string or repeats
  a flag (e.g. multiple `remoteWrite.url`) rather than guess.
- **ACME in `nginx_vhost` is a cross-formula dependency.** appsvc accepts
  per-vhost `acme_account` values, but never manages accounts; the separate
  `acme` state/pillar must create `/opt/acme/home/<acct>/verify_and_issue.sh`.
  The nginx block derives cert paths internally from the vhost `name` and the first
  domain instead of asking pillar to cross-reference expand placeholders, mirrors
  the acme `verify_and_issue` command inline with `shell="/bin/bash"` and
  `success_retcodes=[2]`, and makes nginx reload require issuance so `nginx -t`
  sees cert files before validating the vhost. ACME renewal-triggered reloads
  remain owned by the acme formula.
- **Two-phase expand, no phase 3.** See §5 — prefer computing a value inside the
  block that needs it over adding a global phase.
- **`appsvc:filter` gates resolution and dispatch, never merge/format.** An
  operator-typed selector string (`"name: vm* *gra*; preset: exporter*"`,
  semicolon clauses, union semantics, `fnmatch` globs) scopes a `state.apply` to
  a subset of instances. It is intentionally a small **string DSL**, not
  structured pillar, because it is typed by hand on the CLI where nested
  `{"":{"":[""]}}` is error-prone; `parse_filter` hardens it (`split(":", 1)`,
  fail loud on unknown key / empty globs). Pass 1 still merges **and formats**
  every instance so `collect_scrape_jobs` sees them all expanded — the filter
  gates only the `latest` resolution (the one network step) and the pass-2
  `dispatch`. This is **manual scoping, not change detection**: filtering to a
  new exporter won't refresh vmagent's scrape config until vmagent is also in
  scope.
- **`block:` filters blocks, with requisites cut at the boundary.** The
  `block:` clause (exact names, not globs) narrows `dispatch` to some blocks.
  A skipped block contributes no refs, never placeholder refs: `changed` only
  carries what this run applies, the php-fpm socket map comes from the pool plan, a config entry inside a skipped source drops its
  `require`, and a command whose `onchanges` only watches skipped blocks is not
  emitted (it could not fire - dropping `onchanges` instead would run it
  unconditionally). `dispatch` lives in `lib/dispatch.py` so
  `tests/test_dispatch.py` can run it into a `Plan` and assert no dangling
  requisite for every selection.
- **Pillar references and `when_pillar`.** An instance often needs a value
  another formula's pillar owns (the RabbitMQ admin password for a queue
  checker). Copying it into appsvc pillar duplicates a secret; `pillar.get` in
  a pillar file only sees what was rendered before it, so the result depends
  on include order. `{pillar:a:b}` resolves at state render, where the whole
  pillar is merged, and first, so no later pass can re-expand the value: a
  value with a `{identifier}` token is refused rather than escaped (there is no
  escape syntax). A missing path fails; `when_pillar` is the explicit opt-out,
  evaluated before settings merge/expand so a skipped instance never resolves
  its references - the instance's own `when_pillar` key if present (null turns
  the preset's off), else the preset's. `preset` and `when_pillar` are read
  before any reference resolves, so both must be literal (`{pillar:...}` in
  either is refused). Only `pillar:` for now - another namespace (`grains:`)
  waits for a second real use.
- **Operator placeholders are `vars`, and only `vars`.** `appsvc:vars` is the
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
- **Scope: services and applications (renamed binsvc -> appsvc).** Originally
  prebuilt-binary service management only, with PHP-FPM/LEMP left to `app/`.
  Widened because real apps are multi-runtime (php-fpm + node, python + node,
  + docker, + a daemon) and `app/`'s one-type-per-app shape can't describe them
  as one unit. The original warning still governs the *how*: app features are
  sibling blocks (pools, sources, runtimes, and planned Docker support), never forced through the
  binary-service `svc`/`systemd_unit` path. Agreed shape: TODO.md "decisions on
  record" and item 18.
- **`config_file` is intentionally narrow** — one or two managed files per
  instance. `contents` renders through `render_config` as yaml/ini/json, or an
  entry can use `source`+`template`. It is still not a replacement for
  `_include/file_manager`; provisioning directories remain a separate
  `config_dir` gap (TODO #9).
- **`commands` is a generic mechanism, not app logic.** Entries run in
  declaration order and default to `phase: post` (after service start), because
  API calls and CLIs often need a live service. Use `phase: pre` only for setup
  that must happen before first start and does not need the service's migrated
  runtime state. `when_set` includes the command when the named entry in
  the merged `vars` is truthy. Use `stdin` for secrets. Commands can use
  `unless` or `onlyif` for idempotency. Commands never trigger a systemd
  restart: they are not part of the `changed`/`watch` contract, which tracks
  deployed resources such as source checkouts and config files. A
  `phase: pre` migration does not restart the unit by itself.
- **`store` removed; `version_resolver` added.** `store` conflated fetch
  strategy with "how does latest resolve?" Once apt/package support was dropped,
  fetch became archive-only and the only real variation left was resolver logic.
  GitHub's releases URL moved from `defaults.yaml` into `lib/release.py`; it is stable
  code, not useful pillar data.
- **Grafana resolves package source through the API, even for pinned versions.**
  Grafana's versions API exposes stable versions (`13.0.2`), but the package
  URL contains an extra build ID segment (`..._26816849631_...`) that is only
  present in `/versions/<version>/packages`. Therefore `version_resolver:
  grafana` is a package resolver: for `latest`, first pick the newest stable
  version; for both `latest` and concrete versions, select the Linux package
  matching normalized `osarch`, then fill `source` and `source_hash`. Requiring
  users to guess or copy the full URL for pinned versions would make the preset
  less correct than the API.
- **Cross-instance scrape sharing is the first intentional non-local read.**
  `vmagent`'s rendered promscrape config may include jobs declared on exporter
  instances, so it cannot always be understood from the vmagent pillar alone.
  This Puppet-exported-resources-style non-locality is contained deliberately:
  producers use an explicit `scrape.vmagent` selector, jobs are literal
  operator-authored data, collection is host-local, and duplicate `job_name`
  values fail the render instead of being renamed silently. A scrape job is
  declared by the producer but rendered into the consumer's config, so it is
  expanded **in the producer's scope, in pass 1** (before collection), not the
  consumer's — by the *same* two-phase `expand` as every other config, with no
  scrape-specific formatting step. That uniformity (no separate "kind" of
  expansion to grow) is why the pipeline went to two passes (§4): the gather had
  to move after formatting, which in turn freed scrape to be formatted normally.
  The one wrinkle is the filter: since the `latest` resolution is gated to
  selected instances, `version`/`tag` of a producer *not* in the selected subset
  stay unresolved in its gathered jobs until a full apply — an accepted, narrow,
  self-healing caveat; everything else (`name`/`grain_id`/`install_dir`/…)
  resolves regardless. For values outside the placeholder set, use Salt jinja in
  pillar.
- **Ownership of fetched files.** The fetch block extracts archives as root,
  manages downloaded files as root, and assigns writable `svc.data_dirs` to
  the configured user and group. Directory ownership and mode also matter
  because they control who can replace entries within a directory.
- **Archive extraction guards are optional.** Set `svc.version_check` to a
  command returning zero when the install is current. Alternatively, use
  `svc.version_stamp: true` to check `{install_dir}/.appsvc_version`. The fetch
  block writes the stamp after a successful extraction, move, and executable
  setup. With neither guard, the extract runs on every apply.
- **Version resolution is cached on disk at render time, with a NAT caveat.**
  Resolution runs during rendering, so a many-minion highstate (or repeated
  salt-ssh runs) would otherwise hit a fresh API request each time and blow the
  unauthenticated GitHub limit (60 req/hr/IP). `cached_get_json` (`lib/release.py`) keeps
  a TTL cache under `{cache_dir}/resolve/` (`resolve_cache_ttl`, default
  1h, `0` disables). Both settings come from `defaults.yaml`. Render processes
  on the same host share the cache. Fresh entries use lock-free reads; an `flock`-guarded, double-checked single refresh on a
  cold/expired one; atomic temp+rename writes; and **serve-stale-on-error** so a
  GitHub blip or rate-limit serves the last-known value instead of failing the
  render. It also makes a whole highstate resolve `latest` to one consistent
  version. **Known, accepted unhappy path:** minions that render *locally* behind
  a shared NAT egress IP share the rate-limit budget but **not** this filesystem,
  so the cache can't help them — use a GitHub token (TODO #2) there. (Whether
  rendering is host-shared depends on your setup; the cache is best-effort and a
  harmless no-op for any render that doesn't share the cache dir.) An optional
  top-level `appsvc:github_token` pillar lifts GitHub to 5000 req/hr (sent as a
  Bearer header by the github resolver only, never to grafana.com, and kept out
  of the cache key) — this is the mitigation for the NAT path.

## 11. Where to look for what

| Question | Look at |
|---|---|
| What pillar keys does an instance support? | `pillar.example` (inline docs), `readme.md` placeholder table |
| What does the merged/expanded settings dict look like for instance X? | `state.show_sls appsvc` on a minion |
| Why can `lib/` functions be called inside block functions? | §3 — each file has its own top-level `from salt://appsvc/lib/<module>.py import ...` |
| How do I add a version resolver? | Add a pure helper in `lib/release.py`, register it in `VERSION_RESOLVERS`, and have it return a settings patch for `resolve_latest` |
| How do I add a building block (cron, logrotate)? | New `blocks/<name>.py` exporting `<name>(plan, prefix, settings)` that adds its states with `plan.add("module.function", id, **kwargs)` and returns `(module, id)` refs; wire into `lib/dispatch.py` behind `on("<key>")`, add the key to `BLOCKS` (`lib/core.py`) and an instance using it to `tests/test_dispatch.py`, guarded by its settings key / `manage: true` |
| How do I add app-specific management (Grafana datasources, etc.)? | `docs/extending-with-app-blocks.md` — generic gap → generic block; app knowledge → preset data; irreducible app logic → a thin app block |
| Why is `{install_dir}` sometimes a real path, sometimes a template? | §5 — depends which expansion phase |
| Is it safe to run twice / does it restart unnecessarily? | §6 — restarts are `onchanges`-based off the `changed`/`watch` contract |
| What's still open / planned? | `TODO.md` |
