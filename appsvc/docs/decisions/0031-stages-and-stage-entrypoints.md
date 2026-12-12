# 0031. Stages (`stage`) and stage entrypoints (`appsvc.<stage>`)

- Status: accepted, 2026-12-12
- Where: `lib/core.py` (`STAGES`, `DEFAULT_STAGE`, `check_stage`, `parse_filter`,
  `select_instances`, `check_layer_keys`), `lib/build.py`, `lib/rabbitmq.py`,
  `edge.py`, `init.sls`, `bootstrap.sls`, `infra.sls`, `monitoring.sls`, `app.sls`,
  `presets/*.yaml`

## Context

As `appsvc` manages both host-level components (monitoring agents/exporters,
shared infrastructure, bootstrap setup) and applications on the same minion,
running `state.apply appsvc` during an app deploy touches unrelated instances
(even when they are no-ops, or triggers `version: latest` checks on exporters).
Manual `name:`/`preset:` globs do not scale when a host holds several apps and
a full monitoring stack.

## Decision

- **Closed stage vocabulary:** `STAGES = ("bootstrap", "infra", "monitoring", "app")`,
  validated fail-loud in `check_layer_keys`, `build_plan`, and `parse_filter`.
  Omitted or `stage: null` defaults to `"app"`.
- **Layering:** A preset may set `stage:` (all bundled monitoring presets —
  `vm*`, `vl*`, `vmauth`, `grafana`, `exporter_*`, `redis_check`,
  `rabbitmq_check` — ship with `stage: monitoring`); `appsvc:presets:<name>` or
  the instance overrides it (`stage: null` resets to `"app"`). Literal only:
  no `{pillar:...}`, no `{placeholders}`.
- **Filter dimension, not a pre-pass gate:** Unlike `only_on_minion` and
  `when_pillar`, unselected stages still run through Pass 1 (merge, expand,
  host-wide collision checks, and `scrape_collect`). Only release resolution
  and Pass 2 dispatch are scoped to the selected instances (ADR 0006).
- **Boolean filter semantics:** `stage AND (name OR preset) AND block`. Each
  omitted axis matches all; multiple values inside `stage:` are OR (exact names
  from `STAGES`, no globs).
- **Plain `state.apply appsvc` keeps applying everything:** Highstate and full
  host convergence stay unchanged and backwards-compatible. Thin pyobjects
  entrypoints (`appsvc.bootstrap`, `appsvc.infra`, `appsvc.monitoring`,
  `appsvc.app`) share the Salt edge in `edge.py` and pass a fixed `stage` into
  `build_plan`. Combining `appsvc.<stage>` with a `stage:` clause in
  `appsvc:filter`, or with `_ci_deploy_docker_v1`, fails loud; combining it with
  `name:`/`preset:`/`block:` intersects cleanly.
- **Multi-SLS safety for `rabbitmq`:** When invoked from `appsvc.<stage>`,
  `rabbitmq` endpoint state IDs are qualified with the stage
  (`appsvc_rabbitmq_<stage>_<host>_<port>`), so applying several stage SLS
  files in one Salt run (`state.apply appsvc.bootstrap,appsvc.app` or in
  `top.sls`) never collides on a shared broker. Plain `state.apply appsvc`
  keeps `appsvc_rabbitmq_<host>_<port>`.

## Rejected alternatives

- **Making plain `state.apply appsvc` imply `stage: app`:** Breaks Salt's full
  convergence / `highstate` contract, silently hides monitoring drift, breaks
  existing hosts once presets carry `stage: monitoring`, and creates special
  precedence rules when combined with `name:`/`block:` filters. Thin
  `appsvc.<stage>` entrypoints give short CLI ergonomics without changing what
  `state.apply appsvc` means.
- **Free-form stage/tag strings:** Drift quickly (`mon` vs `monitoring` vs
  `obs`), prevent bundled presets from shipping sensible defaults, and let
  typos silently match nothing.

## Consequences

- `edge.py` holds the Salt edge previously in `init.sls`; `init.sls` and the
  four stage `.sls` files are thin pyobjects wrappers. `lib/` and `blocks/`
  still never import Salt (ADR 0001).
- An operator running `state.apply appsvc.bootstrap` on a minion with no
  `bootstrap` instances gets a debug log and one `test.nop`
  (`appsvc_stage_bootstrap_empty`): Salt exits non-zero for an SLS with no
  states (20 under salt-ssh), which would make an empty stage look failed to a
  deploy script. With an explicit `appsvc:filter` that matched nothing the plan
  stays empty: a warning and a non-zero exit, as for plain `appsvc`.
