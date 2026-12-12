# 0026. A filtered apply assumes the checkout exists

- Status: accepted (won't fix, for now), 2026-12-05
- Where: `lib/dispatch.py` (`source_refs` is `{}` when `sources` is filtered
  out), `blocks/config_file.py`, `blocks/dirs.py:log_dirs`
- Answers: a finding of an earlier external review, not kept in the repo; the
  defect is described under Context

## Context

A write inside a `sources` target (a `config` entry, a php-fpm or nginx log
directory) requires the source's git state, so a failed clone stops it. When
`block:` filters `sources` out, no git state is emitted and the write runs
unconditionally. On a host where the checkout does not exist yet, `block:
config` or `block: nginx` then creates the target directory. The next full
apply finds a non-empty, non-repository target, and `git.latest` /
`git.cloned` refuse it until someone cleans it up by hand.

## Decision

Won't fix. A filtered apply is an operator's tool for an instance that is
already deployed. Running `config`, `nginx` or `php_fpm` alone before the
first full apply has cloned the repository is an operator error, and
avoiding it is the operator's job, not the formula's. The usage docs already
say this ([gating & targeting](../usage/readme.md#gating--targeting)): a config entry inside a skipped source drops its `require`, and
the checkout is assumed to exist.

## Rejected

- **A guard per checkout in filtered applies:** a `cmd.run` that fails unless
  `<target>/.git` exists, required by every write inside it. It works, but it
  adds a state kind and a requisite path for a case that a correct first
  deploy never hits.
- **Skipping the write when the checkout is missing (`onlyif`):** a silent
  success that wrote nothing, against fail loud.

## Consequences

- First deploy of an instance with configs or logs inside a checkout: run it
  unfiltered (or include `sources` in `block:`).
- If a filtered apply did create the target, remove the directory and run
  the full apply.
- Revisit if this happens in practice. The guard above is the planned fix.
- `venv` now also requires `sources` in a full apply (`lib/dispatch.py`), while
  dropping that requisite when `sources` is filtered out. Defaults keep
  `venv.dir` in `{install_dir}/venv`.
