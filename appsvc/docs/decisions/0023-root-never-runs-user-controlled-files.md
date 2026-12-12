# 0023. Root never runs, or writes into, what a service user controls

- Status: accepted, 2026-12-05
- Where: `blocks/fetch.py`, `blocks/venv.py`, `lib/core.py` (`check_svc_root_owned`, `HOME_KEYS`), `presets/*.yaml`
- Fixes: a finding of an earlier external review, not kept in the repo; the
  defect is described under Context

## Context

Salt runs as root. A user that owns a directory can replace or rename anything
inside it, even root-owned files. So whatever root executes from such a place,
or installs into it, is code the service user chooses.

| What | Where | Owner of the path | Who ran it |
|---|---|---|---|
| install_dir | `/opt/services/<type>/<name>` | the instance user | |
| its parent (the user's home) | `/opt/services/<type>` in every bundled `svc` preset | the instance user | |
| program files | extracted into install_dir | root (`--no-same-owner`) | |
| extraction guard `svc.version_check` (`unless` of the extract) | `{binary} --version` | | **root**, every apply |
| `appsvc_venv` (`blocks/venv.py`) | the venv's python and pip, per-user pyenv interpreters | | **root** |

One compromised service account therefore meant a compromised host at the next
apply, and with it every other instance. [ADR 0016](0016-ownership-of-fetched-files.md)
claimed that keeping `data_dirs` apart from the program files stops a
compromised service rewriting its own binary; that was not true while the
parent directory was the service's.

## Decision

**Root never executes, and never writes into, a path a less-privileged account
can modify.**

- **Tools run as the account that owns what they touch.**
  - `svc.version_check` runs as `runuser -u <user> -- /bin/bash -c <check>`,
    with shell quoting, so the wrapper is visible in the rendered state and
    does not depend on how Salt's `runas` treats `unless`. A root instance user
    gets no wrapper. `runuser -u` exists since util-linux 2.27 (Ubuntu 16.04).
    The extract state also gets `cwd: /`: runuser keeps the caller's cwd, which
    under salt-ssh is a root-only directory, and grafana's `-version` fails
    there (found by a `test=True` run on mmo1).
  - The `version_stamp` check only reads a file and stays as root.
  - `appsvc_venv` runs with `runas: <user>` (none for root). The venv directory
    must be writable by that user.
  - The extraction itself stays root.
- **Program files that root installs** (an `svc` instance's fetched archives and
  files) live in a root-owned directory whose **every ancestor** is root-owned
  and not group- or world-writable.
  - Render rule (`check_svc_root_owned`): an instance with `svc` fails the
    render when its effective `install_dir` owner is not root, or when
    install_dir is, or lies inside, a managed home the service user owns. The
    message names the instance and the fix.
  - Apply guard (`chain_guard`, `blocks/fetch.py`): a `cmd.run` that only
    fails. Its `onlyif` stats each existing component from the directory up to
    `/` and succeeds when one is not owned by root or is group/world-writable
    (symlinks by owner only). On a correct host it is skipped and reports
    nothing. It gates the extract, move, executable and `kind: file` states, and
    waits for the home and install_dir states so a first apply that fixes
    ownership passes. It catches what render cannot see: directories made by
    hand or by another formula. (Amended later: `chain_guard` also checks
    `cache_dir` and `svc.move.dst`'s directory, and `svc.executable` must lie
    inside `install_dir` or be set to `false`.)
- **What a service writes** goes to explicitly declared service-owned
  directories: `svc.data_dirs` (recursive ownership) or `dirs` (a single
  directory, non-recursive; for storage with millions of files).
- **Bundled presets** set `install_dir: {name: "/opt/services/{type}/{name}",
  user: root, group: root, mode: "755"}` and, for a managed user,
  `user.home: {name: "/opt/services/{type}", user: root, group: root, mode:
  "755"}`. `user.home` takes the new key `user` for this. Paths do not move.
  `vmserver` and `vlserver` declare their storage as a `dirs` entry
  (`storage: "{install_dir}/data"`); vmagent, vlagent and grafana already had
  `data_dirs`.
- App-style instances (sources, config, no `svc`) keep a user-owned
  `install_dir`: after this change root executes nothing there. Root *writes*
  into such directories remain open ([issue #9](https://github.com/vvrein/appsvc/issues/9)).

## Rejected alternatives

- **Make only the binary root-owned.** The parent stays writable, so the user
  renames the directory and plants its own.
- **Move install_dir out of the home.** A fleet-wide re-download and restart
  for no gain over making the home root-owned in place.
- **Run the extraction itself as the user.** The program files would then be
  service-writable.
- **A recursive chown of VM/VL storage on every apply.** `data_dirs` uses
  `recurse`; with millions of files that is minutes per apply. Storage is a
  non-recursive `dirs` entry instead.

## Consequences

- **Breaking.** An `svc` instance with a custom or user-owned `install_dir` fails
  to render until it sets `install_dir: {name: ..., user: root, group: root}`,
  moves what it writes into `svc.data_dirs` / `dirs`, and, if install_dir lies
  in its managed home, sets `user.home.user: root`. See CHANGELOG.
- On existing hosts the first apply makes install_dir and the home root-owned
  (non-recursive). The service can then write only the declared paths:
  nothing is re-downloaded and, unless a unit changed, nothing restarts.
- A venv for a non-root service must live in a directory the service can write,
  so with a root-owned install_dir declare it: `dirs: {venv: "{venv_dir}"}`.
  The bundled venv presets (`redis_check`, `rabbitmq_check`) run as root.
- With `runas`, pip's cache lives under the service user's home; if that home
  is root-owned pip only warns that the cache is not writable.
- The guard is one more state per `svc` instance; its `test=True` result on a
  bad host is "would run", on a good host nothing.
