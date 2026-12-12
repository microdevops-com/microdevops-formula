# appsvc: agent map

Keep this file short. It says where things are, not how they work.

## Where to read

| Need | Read |
|---|---|
| Pillar keys, defaults, examples | `pillar.example` (every key), `docs/usage/` (`readme.md` there is the index) |
| How the code works now | `WHITEPAPER.md` (§3 edge/plan/emit, §4 pipeline, §6 dispatch contract) |
| Why something is the way it is | `docs/decisions/NNNN-*.md`, one per decision, indexed in WHITEPAPER §10. Read the one for the area you change; don't relitigate without it |
| Open work | GitHub issues of vvrein/appsvc (`gh issue list`); a plan lives in its issue |
| Operator-facing changes, migrations | `CHANGELOG.md` |
| Adding a block or app-specific logic | `docs/extending-with-app-blocks.md` |
| Touching `edge.py`, a `*.sls` entrypoint, a `salt://` import, or anything shared between imported files | `docs/pitfalls.md` (traps pytest can't see; add an entry when a bug teaches one) |
| Writing or changing blocks, `lib/`, helpers, or docs | `docs/coding-rules.md` (shared helpers, validation, path/requisite/helper invariants) |

Don't read every document up front. Open the one the task needs.

## Rules

- `lib/` and `blocks/` never import Salt. Blocks take `plan` first, add states
  with `plan.add(...)`, return `(module, id)` refs. Only `edge.py` and the thin
  `*.sls` entrypoints touch Salt (ADR 0001, ADR 0031).
- A helper used by one block lives in that block, not in `lib/` (ADR 0022).
- `from salt://appsvc/... import` lines stay on one line (pyobjects parses them
  with a regex).
- Golden snapshots (`tests/golden/`): a refactor leaves them untouched. A
  deliberate behaviour change regenerates them in the same commit (WHITEPAPER
  §9).
- Python for anything appsvc (tests, `tools/`): `.venv/bin/python`,
  never another interpreter. `justfile` creates or refreshes the venv
  from `requirements.txt` before each recipe (`just venv` alone does only
  that). The venv is git-ignored; a new dependency goes into `requirements.txt`.
- Tests: `just` (or `just test [pytest args]`).
- Real Salt before `master`: a change to `edge.py` / `*.sls`, or to what blocks hand it
  (a new requisite kind, a new kind of kwarg value), does not reach `master`
  until it has rendered through real Salt: the test suite with
  `APPSVC_SALT_IMAGE=<docker image with salt-call>` (so `tests/test_emit.py`
  runs, not skips), or an apply on a dev host. Say which one ran before the
  merge; golden snapshots stop at the plan and don't cover this.
- Mutation tests: `just mutants [file[:function]]` (usage in
  `tools/mutation_test.py`).
- Every new pillar key goes into `pillar.example` (a test checks it).
- A finished issue is closed. A decision worth keeping becomes a new ADR
  (context, decision, rejected alternatives, consequences) plus one index line
  in WHITEPAPER §10.
