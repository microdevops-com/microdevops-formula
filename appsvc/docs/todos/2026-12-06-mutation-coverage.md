# Mutation-test coverage: zero unexplained survivors

Status: plan, not started. Discussed 2026-12-06.

## Goal

`tools/mutation_test.py` (`just mutants`) is a test of the tests. Make its
result managed like any test: every surviving mutant either gets killed by a
test or is explained in the code, so a run that reports a survivor means a new
gap, and fails.

## Decisions

### Exceptions live on the line, not in a whitelist file

A survivor gets exactly one of two outcomes:

1. **A test that kills it** - the expected case.
2. **A marker on the mutated line**, when the mutant is equivalent or the
   behaviour genuinely does not matter, with a non-empty reason:

   ```python
   if code >= 500:   # mutant-ok: >= vs > - a 500 is retried either way
   ```

Rejected: a separate whitelist keyed by the tool's `file:line:col` labels. Any
edit above the line shifts them, so the list rots within a few commits, and it
hides the reason from the person reading the code.

### When it runs

- **Before each develop -> master merge, changed files only** (`--since
  master`): small and quick; a survivor blocks the merge like a failing test.
- **Full run now and then** (monthly, or before a release): catches tests that
  were weakened or deleted, which a changed-files run cannot see.
- **Not on every commit**: the base suite does that job; mutants multiply its
  cost. No CI is added for this.

### Scope of the claim

The operators are deliberately narrow (flip a comparison, flip a bool, empty a
requisite list). Zero survivors means "every comparison, flag and requisite
matters to some test", not "fully tested".

## Steps

1. Tool:
   - honour `# mutant-ok: <reason>`: skip the mutations on that line, and
     error on an empty reason;
   - error on a stale marker, i.e. one on a line that generates no mutation;
   - `--check-markers`, used on full runs: error when a marked mutant is killed
     (the marker is no longer needed);
   - `--since <ref>`: mutate only files changed since the ref.
2. Triage the survivors, `lib/` and `blocks/` first, then the helper scripts
   (much of rabbitmq_check's are likely logging/message wording). Expect most
   to become tests; a few sessions, not one.
3. An ADR (operators, marker rule, when each run happens), its WHITEPAPER §10
   line, and the pre-merge run in `appsvc/CLAUDE.md`.

## Baseline (2026-12-06, without APPSVC_SALT_IMAGE)

562 mutants: 459 killed, 103 survived, 0 errors, 0 timeouts. Survivors by file:

| File | Survived |
|---|---|
| `files/scripts/rabbitmq_check/rabbitmq_check.py` | 35 |
| `files/scripts/redis_check/redis_check.py` | 23 |
| `files/scripts/appsvc_unit/appsvc_unit.py` | 14 |
| `files/scripts/appsvc_venv/appsvc_venv.py` | 8 |
| `files/scripts/appsvc_activate/appsvc_activate.py` | 6 |
| `init.sls` | 5 (2 with `APPSVC_SALT_IMAGE`: the `saltenv` fallback, `missing_ok=False`) |
| `blocks/venv.py` | 3 |
| `lib/release.py` | 2 |
| `blocks/fetch.py`, `blocks/user_ssh.py`, `lib/build.py`, `lib/core.py`, `lib/runtimes.py`, `lib/systemd.py`, `lib/web.py` | 1 each |

`just mutants <file>` lists the current survivors of one file.
