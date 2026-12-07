# appsvc — TODO (open work only)

Open items only. When an item is done, delete it: git keeps the history, and
anything worth keeping as a decision goes to `docs/decisions/` (one file per
decision, indexed in WHITEPAPER §10). Larger plans live in `docs/todos/`; an item
here then only points at its plan.

Status legend: `[ ]` open · `[~]` in progress

---

### [ ] 9. `config_dir` block — render N files into a directory
**Where:** new `blocks/config_dir.py`; dispatched from `lib/dispatch.py`.

**Why:** `config_file` (#6) covers "one or two named files." Provisioning
directories (Grafana `provisioning/datasources/*.yaml` + `dashboards/`,
Prometheus `conf.d/`, etc.) need *N* files into a directory. No app-specific
knowledge — just "render this set of files here."

**What to do:** A block taking a dir + a set of named file entries (reusing the
`config_file` rendering path / `format:` hint from #6), returning the
`changed` contract (§6 of WHITEPAPER) so systemd/reload threads correctly.
Derive state IDs from `prefix` (multi-instance safe).

### [ ] 18. App-management blocks: verification debt

Steps 1-3 of the app-management roadmap (foundations, php-fpm pools + nginx
vhosts, nvm/pyenv/tools/env_sh) are implemented and unit-tested, but parts
were never checked by a real apply:

- `sources` / `cron`: second-run idempotency of `git.latest` / `git.cloned`
  and the cron states.
- php-fpm pool reload, a vhost rendered through Salt, and the `require` of a
  `config` entry on its source.
- nvm/pyenv: `nvm version <v>` printing `N/A` when absent, the pinned tags
  (nvm v0.40.1, pyenv v2.4.0), `file.prepend` / makedirs ownership.

Step 4 (docker) has its own plan: see the `docker` block item below.

### [ ] 20. Gaps left by app-management step 2

- **ACME webroot accounts:** only DNS accounts work (the vhost needs the cert
  files before `nginx -t`; there is no snakeoil first pass for webroot
  validation).
- **php-fpm reload on code change** (opcache) is not done: a pool reloads only
  when its config changes; deploys own reloading after a release.

### [ ] Shared runtime for the checker daemons (redis_check, rabbitmq_check)

Both scripts carry the same notify_devilry transport, restart-loop state and
healthy/clean-stop handling (copied on purpose, 2026-12). Extract a stdlib-only
helper deployed next to each script when a third checker appears or that logic
changes. It must keep event names/state files per checker, standalone running,
and the missing-PyYAML crash alert.

### [ ] rabbitmq_check: paginate or scope `/api/queues` for large brokers

One unpaginated `GET /api/queues?columns=...` per poll is fine for tens or
hundreds of queues. For brokers with many thousands, add pagination or a vhost
scope; reconcile gone queues only after a complete snapshot, so a failed page
can't clear open alerts.

### [ ] Support RabbitMQ checker alert identities for multiple brokers per host

When multi-broker support is needed, give each checker instance its own
default alert resource prefix. Cover queue, API, and restart alerts in the
same-host test case and preserve explicit `alert.resource_prefix` overrides.

### [ ] mysql / rabbitmq resources per instance, `only_on_minion` gate

Plan and decisions: [todos/2026-12-03-mysql-rabbitmq-minion_target.md](todos/2026-12-03-mysql-rabbitmq-minion_target.md).

### [ ] Astral uv next to pyenv + venv

Plan and decisions: [todos/2026-12-04-add-astral-uv.md](todos/2026-12-04-add-astral-uv.md).

### [ ] `docker` block: remaining work

v1 is in (ADR 0027). Open steps, host checks and questions:
[todos/2026-12-04-docker-block.md](todos/2026-12-04-docker-block.md).

### [ ] `systemd.jobs`: timer-driven services

Plan and decisions: [todos/2026-12-04-systemd-timers.md](todos/2026-12-04-systemd-timers.md).

### [ ] `cron`: per-job logs with `{cron_log}`

Plan and decisions: [todos/2026-12-08-cron-logging.md](todos/2026-12-08-cron-logging.md).

### [ ] Root writes into user-owned directories (follow-up to ADR 0023)

[ADR 0023](decisions/0023-root-never-runs-user-controlled-files.md) stops
root from *executing* user-controlled files and from installing program files
into a user-controlled chain (`svc` instances). The same class of bug is still
open where root *writes* into a directory the service user owns: Salt can
follow a symlink the user planted there, so root overwrites or chowns a file
outside it. Instances without `svc` (app-style: sources, config, dirs) keep a
user-owned `install_dir` by design.

Open sites (found while implementing 0023; each runs as root unless noted):

- `config` (`blocks/config_file.py`), `tools` (`blocks/tools.py`), `env_sh`
  (`blocks/env_sh.py`: the file and the `.bashrc` prepend) and `dirs`
  (`blocks/dirs.py`) contents, written into user-owned directories.
- `svc.data_dirs` with `recurse: [user, group]` (`blocks/fetch.py`): a recursive
  chown walks a tree the service user controls.
- `user_ssh` (`blocks/user_ssh.py`): keys, `authorized_keys`, `config` and
  `known_hosts` in the user's `~/.ssh` (the public-key `ssh-keygen` runs as the user).
- `log_dirs` and `install_dir` / home `file.directory` states for app-style
  instances.
- User-scope systemd units: `appsvc_unit` writes into `~/.config/systemd/user`
  as root (`lib/systemd.py`, `blocks/systemd_unit.py`).
- Not affected: `commands`, pyenv/nvm builds and `sources` already run as the
  instance user.

Candidate fixes, per site: `follow_symlinks: False` where the Salt state has
it; write the file as the user (`runas`); or root-owned parents.

### [ ] Mutation-test coverage: zero unexplained survivors

Plan and decisions: [todos/2026-12-06-mutation-coverage.md](todos/2026-12-06-mutation-coverage.md).
