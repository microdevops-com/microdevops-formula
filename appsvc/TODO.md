# appsvc — TODO (open work only)

Open items only. When an item is done, delete it: git keeps the history, and
anything worth keeping as a decision goes to `docs/decisions/` (one file per
decision, indexed in WHITEPAPER §10). Larger plans live in `todos/`; an item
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
- **php-fpm reload on code change** (opcache) is not done: pool reload is
  `onchanges` of the pool file only; deploys own reloading after a release.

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

### [ ] `docker` block: containers per instance

Plan and decisions: [todos/2026-12-04-docker-block.md](todos/2026-12-04-docker-block.md).

### [ ] `systemd.jobs`: timer-driven services

Plan and decisions: [todos/2026-12-04-systemd-timers.md](todos/2026-12-04-systemd-timers.md).

### [ ] `auth_basic`: hash at render (`$6$`), manage the whole htpasswd file

Plan, decisions and tested code: [todos/2026-12-04-htpasswd-render-hashing.md](todos/2026-12-04-htpasswd-render-hashing.md).
