# Coding rules and invariants

Concrete rules for writing and changing code in `appsvc`, distilled from real
bugs found in this repository. Keep this file short and practical: every rule
exists to prevent a class of bug that actually happened. If the architecture
changes and a rule stops making sense, update or delete it — rules serve the
code, not the other way around.

For Salt/pyobjects traps that pytest cannot see, also read
[pitfalls.md](pitfalls.md).

## 1. Paths

- **One canonicalizer everywhere.** Never compare, deduplicate, or check
  containment on raw paths (`.rstrip("/")`, bare `posixpath.normpath`, or
  `startswith`). Always go through `lib/core.py:absolute_path` /
  `path_inside`. POSIX `posixpath.normpath("//a")` keeps the leading `//`,
  which silently defeats collision and root-ownership checks.
- **Normalize both sides of every containment or collision check.** Applies to
  `dir_perms`, `check_svc_root_owned`, `check_path_claims`,
  `check_runtime_sharing`, Docker bind targets vs `environment_file.target`,
  and any new host-path check.

## 2. Validation and shared helpers

- **One helper per cross-cutting concern in `lib/core.py`.** Do not roll
  ad-hoc copies inside individual modules or blocks:
  - `block_settings(value, where, allowed)` for block mappings and unknown-key
    checks. Run it **before** checking `manage: false` so a typo cannot hide
    behind a disabled block.
  - `flag(mapping, key, default, where)` for every boolean key (no truthiness
    on strings or numbers).
  - A shared owner helper (`user_owner`) for resolving `(user_name,
    user_group)`: YAML `user.group: null` must fall back to `user_name`, never
    leak `None` into Salt states or `{user_group}`.
  - A shared octal mode validator (`check_mode`: `0?[0-7]{3}` for files and
    sockets, `[0-7]?[0-7]{3}` with `allow_special=True` for directories such as
    `install_dir`, `user.home`, and `dirs`) on **every** `mode` / `listen_mode`
    / `target_mode` key. Unquoted YAML `0600` is the integer `384`, and an
    unchecked string can inject lines into INI configs.
  - `check_map_key()` for any key that becomes part of a state ID or file
    path.
- **Handle `null` and wrong container types explicitly.** In YAML, `key:` is
  `None`, and an operator typo can supply a list, string, or boolean where a
  mapping is expected. Never rely on `d.get("k", {})` or `d.get("k", [])`
  (both return `None` when `k: null`), and never fail with raw
  `AttributeError`, `TypeError`, or `KeyError` — raise `ValueError` naming
  the pillar path.
- **Check list-of-strings fields before iterating or joining.** A Python `str`
  is iterable: `"\n".join("PyYAML")` silently writes one character per line.
- **Never alias input layers in merge helpers.** Every return path (including
  fallback paths) must return a fresh copy so later mutations cannot corrupt a
  cached preset or caller dict.

## 3. State graph and lifecycle symmetry

- **Requisites follow ownership and `makedirs`.** Any state that runs as the
  instance user, sets `user=`/`group=` to that user, or uses `makedirs=True`
  inside `install_dir` or `home` must `require` `account` (and `install_dir`
  when inside it) whenever those blocks are in scope. Without it, a failed
  `user.present` causes cascading errors and a failed `install_dir` (e.g.
  `mode: "750"`) lets `makedirs=True` recreate it `root:root 755`. Under a
  `block:` filter, skipped blocks still contribute no requisites (ADR 0007).
- **`delete: true` and `absent: true` skip create-only validation.** Merged
  `defaults` (such as `systemd.defaults.Install.WantedBy: multi-user.target`)
  must never block deleting a resource (`scope: user` units, containers,
  etc.).
- **Reject mutually exclusive mode keys symmetrically.** If a block has modes
  (e.g. `svc.kind: archive` vs `file`), reject keys that belong only to the
  other mode instead of silently ignoring them.
- **Protect secrets by default in presets.** Any config entry that holds
  passwords or tokens must default to a restrictive mode (`"600"` or `"640"`)
  and `show_changes: false`.

## 4. Target helper scripts (`files/scripts/appsvc_*`)

- **Non-zero exit ≠ "not found".** When calling external tools (`docker`,
  `systemctl`, `acme.sh`), treat a resource as absent only when stderr/status
  specifically says so (e.g. `"No such container"`, `"No such image"`). Daemon
  down, permission denied, and parse errors must raise `Failure` — including
  under `--dry-run`.
- **Keep persistent state honest across rollback and retry.** On rollback to a
  previously working state, restore or update the state record accurately so
  reverting a broken edit does not trigger needless reloads, while an
  interrupted run still retries.
- **Keep the helper CLI contract uniform.** Every `appsvc_*` script:
  - takes its `ArgumentParser(description=...)` from `__doc__.splitlines()[0]`
    (not `[1]`, which is blank or mid-sentence);
  - outputs one JSON object on stdout (`{"changed": ..., "comment": "..."}`)
    and logs to stderr;
  - describes `--dry-run` actions in future tense (`"would ..."`), never past
    tense;
  - keeps Jinja syntax out of everything except line 1 (checked by
    `tests/test_scripts.py`).

## 5. Maintenance, tests, and documentation

- **Fix every sibling.** When fixing a bug pattern in one function or block
  (e.g. `exists()` vs `image_id()`, `install_dir` requisites vs `config` /
  `venv`, `nginx` vs `logrotate`), grep the repository for every sibling doing
  the same thing and fix them in the same pass.
- **Pin bug classes with cross-block contract tests.** Do not test only the
  one block that broke. Add the check to a table-driven test over all blocks
  (like `tests/test_boolean_keys.py`, `tests/test_block_settings_keys.py`, and
  `tests/test_compat.py`) so future blocks inherit the guarantee
  automatically.
- **Verify documentation against code.** Never document a default, error
  condition, or workaround from memory — verify it against the implementation
  (and pin example files with tests where practical).
- **Keep comments self-contained and non-redundant.**
  - Explain *why*, not *what* the next line already says.
  - Do not copy `pillar.example` YAML blocks into source comments; point to
    `pillar.example`.
  - Never cite transient review/ticket IDs (`H2 of #1`, `codex item N`),
    deleted files (`TODO.md`), or formulas from other repositories
    (`victoriametrics/`, `grafana/`, `app.*`, `_include/file_manager`).
  - When code moves (e.g. `init.sls` → `lib/build.py`), update the comments
    that name the old location in the same commit.
