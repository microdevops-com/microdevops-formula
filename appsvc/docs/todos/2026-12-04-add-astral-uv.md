# Astral `uv` as an alternative to pyenv + venv

Status: plan, not started. Discussed 2026-12-04.

## Goal

Install Python interpreters and build venvs with [uv](https://docs.astral.sh/uv/)
and its prebuilt [python-build-standalone](https://github.com/astral-sh/python-build-standalone)
interpreters, instead of compiling CPython with pyenv and building venvs with
the OS `python3 -m venv` + pip.

## Why

- **No compiling:**
  - pyenv builds CPython from source on every host: minutes per version.
  - It needs the 16-package `pyenv.build_pkgs` list (`defaults.yaml`) and
    breaks when build headers differ between distros.
  - `uv python install 3.12.4` downloads a prebuilt interpreter in seconds,
    with no build dependencies.
  - Old versions such as 3.8, which existing instances run, are available.
- **One static binary:** it replaces the pyenv git clone and its `rev` pin,
  and the venv block's `python3-venv` apt dependency.
- **Exact, fast installs:** `uv pip sync` makes a venv match the requirement
  list exactly, removing packages no longer listed, and a no-op takes
  milliseconds. That could replace most of the venv helper's bookkeeping: the
  requirement stamp, `recreate_on_change` and the interpreter checks.
- **Lockfiles:** `uv.lock` / `uv sync` give reproducible installs for apps that
  ship a `pyproject.toml`.

## Costs and risks

- **Security updates no longer come from apt (the biggest change):**
  standalone builds bundle their own OpenSSL, sqlite, zlib, ... An OpenSSL CVE
  is fixed by bumping the Python build in pillar and re-applying, not by
  `apt upgrade`. pyenv builds link the system OpenSSL, so they did get those
  fixes from apt. Patching becomes our job, per instance; it needs a
  documented routine, or a check that flags outdated builds.
- **No pip in uv-created venvs** unless created with `--seed`. Apps or deploy
  scripts that call `venv/bin/pip` break, so seed by default.
- **Standalone-build differences:** libedit instead of readline, tkinter
  missing in some builds, occasional trouble compiling C extensions against
  them. Rare for daemons, but real.
- **uv moves fast:** CLI and defaults change between releases. Pin the uv
  version, like nvm/pyenv `rev`, and bump it deliberately.
- **Downloads from GitHub:** release assets, not the API, so no rate limit or
  token. Hosts without egress need a mirror (`UV_PYTHON_INSTALL_MIRROR`).
- **The existing fleet:** instances on pyenv keep the pyenv block until they
  are migrated, so for a while we maintain both.

## Decisions

- **Add uv next to pyenv; don't swap the implementation under the existing
  keys.** uv behaves differently (no apt security updates, no pip without
  `--seed`, a different interpreter build), so an instance must opt in. No
  existing instance may change because the formula changed.
- **New `uv` block, laid out like `pyenv`:**
  - `versions`: quoted strings, the first is the default;
  - a pinned uv `version`;
  - per user under `{home}` for a non-root user, global for root.
- **Placeholder:** a new interpreter-path placeholder (name TBD, e.g.
  `{uv_python_dir}`) next to `{pyenv_root}`.
- **`venv.installer: pip | uv`, default `pip`.** Explicit, not inferred from
  whether uv is present, so adding a `uv` block never changes an instance's
  venv by itself. With `uv`, the venv is created with `--seed` and installed
  with `uv pip sync`.
- **pyenv stays.** Mark it deprecated in the docs once the fleet's pyenv
  instances have moved; remove it only after that.

## Open questions

- Delivering uv itself: the release is an archive (`uv` + `uvx`), and the
  `tools` block takes single files only. Options: give `tools` archive
  support, fetch it in the `uv` block, or use the official installer script.
  The installer script pipes a remote script into a shell; avoid it.
- `uv pip sync` vs `uv sync` (lockfile) for apps with `pyproject.toml`: support
  both, or start with requirement lists only (what `venv` has today)?
- How the state reports "changed" with uv: compare `uv pip freeze` before and
  after, or parse uv's output?
- Is `env_sh` / PATH integration needed for interactive use (pyenv's `global`
  equivalent), or do instances only ever need the venv?

## Before writing code (measure on a dev host)

- [ ] Apply one pyenv-based instance as it is today and time it: a fresh
      install, then a no-op run.
- [ ] Do the same by hand with uv: `uv python install <ver>`,
      `uv venv --seed --python <ver>`, `uv pip sync requirements.txt`.
- [ ] Run the app's own checks against the standalone interpreter. Check C
      extensions, TLS (`ssl.OPENSSL_VERSION`, CA bundle) and anything that
      uses readline/tkinter.

## Steps

1. WHITEPAPER.md section: the opt-in model, security-update routine, block
   and pillar shape.
2. `uv` block (+ placeholder, filter block name, tests).
3. `venv.installer: uv` in the venv helper (+ tests).
4. Docs: pillar.example, docs/usage/blocks.md, CHANGELOG.
5. Migrate one pyenv instance on a dev host; compare.
6. Later: deprecate pyenv in docs; remove once nothing uses it.
