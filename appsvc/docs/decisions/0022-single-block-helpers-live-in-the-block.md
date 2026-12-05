# 0022. A helper used by one block lives in that block

- Status: accepted, 2026-12-05
- Where: `blocks/*.py`, `lib/*.py`, `tests/test_block_*.py`

## Context

- `lib/` was kept apart from the blocks because the blocks were pyobjects
  files and `lib/` was plain Python that tests could import.
- [ADR 0001](0001-blocks-as-plans.md) made the blocks plain Python too, so
  that reason is gone. What was left was a `lib/app.py` and parts of
  `lib/web.py`, `lib/release.py`, `lib/systemd.py` and `lib/core.py` holding
  helpers that exactly one block calls, away from that block.

## Decision

- **A helper used by exactly one block, and by nothing else in `lib/`,
  `init.sls` or `compat.py`, lives in that block.** Tests don't count as users.
- **`lib/` keeps:**
  - what several blocks share (`dir_perms`, `absolute_path`,
    `sources_containing`, ...);
  - what `build` and `dispatch` need: the cross-instance plans and checks
    (`web_plan`, `systemd_plan`, `runtime_plans`, `check_*`);
  - `core`.
- `lib/app.py` is gone. What two blocks shared moved to `lib/core.py`.
- Tests follow the code: `tests/test_block_<block>.py`, importing from
  `appsvc_blocks.<block>`.
- A pure move: no logic, name or message changed.

## Rejected alternatives

- **Keep everything in `lib/`:** the reason for it was pyobjects, and ADR 0001
  removed that.
- **Move the cross-instance plans (`web_plan`, `systemd_plan`) into the
  blocks:** `build` would import from `blocks/`, and a block would mix planning
  with emitting.

## Consequences

- A block file shows the whole of what it does, helpers included.
- pyobjects re-executes an imported file per import line; blocks now import
  fewer `lib/` modules, but `lib/core.py` is still imported by most.
- A second user of a moved helper means moving it back to `lib/core.py`
  (as happened with `absolute_path` and `sources_containing`, used by both
  `config_file` and `dirs`).
