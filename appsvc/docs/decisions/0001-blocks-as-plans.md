# 0001. Blocks build a plan; pyobjects only emits it

- Status: accepted, 2026-12-05
- Where: `init.sls`, `lib/build.py`, `lib/plan.py`, `lib/dispatch.py`,
  `blocks/*.py`. How it works now: WHITEPAPER §3.

## Context

- **Before:** blocks were `#!pyobjects` files. They called the factories
  pyobjects injects (`File.managed(...)`) and passed pyobjects requisite
  objects to each other.
  - `init.sls` mixed reading pillar, grains and files with the
    merge/expand/dispatch logic.
  - `lib/` was already plain Python. The blocks and the main loop were not.
- **Consequences:**
  - **Tests** needed a fake-factory shim (`fake_pyobjects.py`).
  - **Workarounds:** pyobjects injects factories only for state modules that
    load on the *rendering* host. Under salt-ssh that is the master, the
    container, which has no `git`, `crontab` or `htpasswd`. So `Git`, `Cron`
    and `Webutil` had to be built by hand.
  - **Coupling:** changing the renderer would have meant rewriting every
    block.

## Decision

- **Blocks are plain Python** (`blocks/*.py`). They add entries
  `{state, id, kwargs}` to a `Plan` and return `(module, id)` tuples as refs.
- **`lib/build.py:build_plan(ctx)`** holds the whole render: merge, expand,
  checks and dispatch. Salt reaches it only through `ctx`: the pillar
  subtree, `pillar_lookup`, `grains`, `load_file` and `log`.
- **`init.sls` is the edge:** it builds `ctx`, then `emit()`s the plan,
  creating every module through `StateFactory(module)` and turning tuples
  into `{module: id}` requisites.
- **pyobjects stays the renderer.** It is still in Salt 3008 and maintained.
  The decision limits how much of appsvc depends on it; it does not replace
  it.

## Rejected alternatives

- **`#!py` renderer:**
  - Importing sibling files needs `cp.cache_dir` plus `sys.path` at render
    time. `cp.cache_dir` returned empty under salt-ssh (WHITEPAPER §3, rejected alternatives).
  - `sys.modules` keeps stale modules in a long-running master, or the wrong
    ones with several saltenvs.
  - States are built as raw dicts.
- **Custom renderer (`_renderers/`):**
  - It must be synced into `extension_modules` where rendering happens: a
    change to the template-owned Dockerfile/entrypoint of every client
    repo.
  - Minion-mode clients would also need it synced on every minion.
- **Converting blocks one at a time, each when touched:** this was the first
  proposal. With the snapshot test as a safety net, all blocks were converted
  in one pass instead, so the code never has two block styles side by side.
- **Remote rendering** (send pillar/grains to an endpoint, get states back):
  out of scope. Today's ctx design would not block it later; it would need a
  pre-pass that collects the referenced pillar paths, so secrets aren't sent
  wholesale.

## Consequences

- **Testing:** `build_plan` and every block run in pytest without Salt or
  fakes.
- **Snapshot test:** `tests/test_golden.py` pins the plan (ids, kwargs,
  kwarg order, requisites, order) for 43 cases (WHITEPAPER §9). It stops
  before `init.sls:emit`; `tests/test_emit.py` checks the emitter against a
  real Salt render (added later, codex item 34).
- **Proof of no behaviour change:**
  - the snapshots were committed on their own, from the old code, before the
    refactor;
  - mmo1's `state.show_sls appsvc` (90 states) was byte-identical before and
    after, `order:` numbers included.
- **Changing renderer** would now mean rewriting `init.sls` (about 60 lines)
  and the `from salt://` import lines, not the blocks.
- **Limits:**
  - `ctx["appsvc"]` is walked by `_cfg`: dict steps only, no list indexes.
    `{pillar:...}` refs still use Salt's own `traverse_dict_and_list`.
  - Only `require`, `watch`, `onchanges` and `onchanges_any` are used. The
    emitter knows more requisite keys, but they are untested.
  - git, cron, webutil, pkg and ssh_known_hosts are covered by the snapshot
    test, not yet by a real render.
- **Cleanup still due:** comments in the shipped scripts
  (`files/scripts/appsvc_unit`, `appsvc_venv`) still say
  `blocks/script.sls`. They were left alone so the scripts' content on hosts
  doesn't change; fix them the next time those scripts change.
