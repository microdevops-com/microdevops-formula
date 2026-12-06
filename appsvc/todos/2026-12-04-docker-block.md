# `docker` block: containers per instance

Status: plan, not started. Discussed 2026-12-04.

## Goal

Run an instance's Docker containers from appsvc, so a project that is "host
nginx vhost + its container(s) + its user (+ later its DB and broker
resources)" is one instance instead of an `app:static_apps` entry plus an
`app:docker:apps` entry of the same name.

The driving case is one client's dev host. Its pillar has 29 static apps
(user + nginx vhost) and 34 docker apps (php-fpm or HTTP containers,
consumers, workers, postgres/redis/manticore sidecars). Most are pairs that
share a name. Every other part of that pillar maps onto existing or already
planned appsvc blocks (see the analysis at the end); containers are the one
blocker.

## What the legacy `app/docker.sls` does today

Per app (`app:docker:apps:<name>`):

- **Home:** `file.directory` for `home`, then `files` through
  `_include/file_manager` (dirs and managed files, `__APP_NAME__`
  substitution).
- **Registry login:** `docker login` on **every** apply (credentials through
  env and stdin).
- **Pull:** `docker pull <image>` on **every** apply.
- **Optional `pre_start`:** a one-shot container (migrations) with the app's
  env/networks/binds/user and its own image; a non-zero exit stops the app
  container from being touched.
- **The container:** `docker_container.running` as `app-<name>` with:
  - `restart_policy: unless-stopped`, `user` (default root), `publish`,
    `environment` (passed as JSON), `binds`;
  - `networks`, `privileged`, `command`, `volumes`, `volumes_from`;
  - `read_only`, `tmpfs`, `cap_drop`, `security_opt`, `log_driver`,
    `log_opt`;
  - `retries_docker_running` / `retries_interval_docker_running`.
- **`exec_after_deploy`:** `docker exec app-<name> <cmd>` on **every**
  apply.
- **`cron`:** `cron.present` entries running `docker exec app-<name> <cmd>`
  as root.

Per host (`app:docker`):

- **Docker itself:** `version` / `docker-ce_version` and `daemon_json`
  (includes `docker-ce`).
- **`networks`:** created once with `docker network create`, never replaced.
  It deliberately doesn't use `docker_network.present`, which replaced live
  networks on Docker 29.
- **`deploy_only`:** apply a single app.

## Decisions

### Shape

- **A keyed map, one container per key:**
  - Several containers per instance (app + worker + consumer + sidecars),
    like `systemd.units`.
  - The key is `{container}` inside its entry, and the resolved name is
    `{container_name}`.
  - `docker.defaults` is merged under every entry (`systemd.defaults` /
    `nginx.defaults` pattern): one image, env and registry for an app and its
    worker.
- **Default container name: `app-<instance>_<key>`.** Bundled-preset-style
  pinning (`name: "app-{name}"`) keeps the legacy `app-<name>`, so adopting an
  existing container doesn't rename it. Like units, the name must be unique on
  the host, checked across instances.
- **Keys mirror `docker_container.running`, not invented ones:** `image`,
  `command`, `user`, `environment` (mapping), `binds`, `publish`, `networks`,
  `privileged`, `restart_policy` (default `unless-stopped`), `volumes`,
  `volumes_from`, `read_only`, `tmpfs`, `cap_drop`, `security_opt`,
  `log_driver`, `log_opt`.
- **Unknown keys fail loud** (key whitelist, as for every other block).
- **Placeholders work in every value**, so binds use `{install_dir}` /
  `{home}`.

### Engine: Salt's `docker_container.running`

- It already runs on the hosts that use `app/docker.sls`, so the Python
  docker library is present there, and its diff and replace logic is proven
  on our fleet.
- A custom helper (like `appsvc_unit`) only if `docker_container.running`
  shows a concrete problem. It might, given the `docker_network.present`
  history; record it here if it does.

### Image updates

- Pull explicitly, then let `docker_container.running` decide: recreate when
  the image ID behind the tag changed (verify, see below), otherwise no
  change.
- **No unconditional pull-and-restart every apply.** A moving tag
  (`:master`) updates when the tag moves, not on every run.
- CI deploys that pull and restart on their own keep working: appsvc then
  just reports no change.

### Registry login

- Per host, not per project: 30 apps on the driving host share one account.
- One `docker.registry_login: {registry, username, password}` per entry or
  in defaults. appsvc runs `docker login` **once per distinct registry** per
  apply, not once per container, and only when
  `~/.docker/config.json` has no entry for that registry (an `unless`).
- The password comes from Vault: `secret('gitlab/shared/registry/salt/password')`.
- A rotated password needs a forced login. Open question below.

### Networks: stay outside the block

- A network is shared by every project's containers on the host: a host
  resource, not a project one.
- It stays in the docker formula pillar (`app:docker:networks`, created
  once, never replaced) or moves to the `docker-ce` formula.
- appsvc only **attaches** containers to networks by name.
- A missing network fails the container state loudly. appsvc does not
  create it.

### `exec_after_deploy` -> `commands`

- Expressed as a post-phase `commands` entry:
  `cmd: "docker exec {container_name} /app/migrate.sh"` (`runas: root`, or
  the docker group).
- **Better than legacy:** `onchanges` on the container, so a migration runs
  when the container was (re)created, not on every apply.
- That needs `commands.onchanges` to accept `docker:<key>`, as it accepts
  `sources:<key>` today: a small extension of the existing requisite
  mechanism.

### `cron` -> existing `cron` block

- `cmd: "docker exec {container_name} /app/bin/console ..."`. Inside a cron
  entry `{container_name}` isn't available, so the operator writes the
  container name, or uses a var.
- No new mechanism needed.

### `files` -> existing `dirs` / `config`

- Container-owned data dirs need numeric owners (`user: 999`). Check that
  `dirs` and `config` accept a numeric uid/gid (Salt does); allow it if our
  validation rejects it.

### `pre_start` (one-shot container)

- Not used on the driving host. **Not in v1**; add it when a real instance
  needs it (generalize on the second case).
- Until then, a `pre` command with `docker run --rm ...` covers migrations.

### Removal

- Same as units: dropping an entry leaves the container running.
- `delete: true` stops and removes it once; images are not pruned.

### What a container change triggers

- A container change does **not** restart the instance's systemd units, and
  a units change does not recreate containers. The two are independent.
- Only `config` entries a container actually reads (bind-mounted) should
  recreate it: opt-in per entry, e.g. `docker.<key>.watch: [config:<key>]`.
  Without it, a config change restarting every container would be the
  surprising default.

### Health

- Equivalent of `settle` for units: after (re)creating a container, wait N
  seconds and fail if it is not `running`, or is restarting
  (`State.Restarting` / restart count increased).
- Optional in v1 if `docker_container.running` makes it awkward. Record the
  decision.

## Open questions

- Does `docker_container.running` recreate a container when the tag's image
  ID changed after a `docker pull` (our Salt version)? Our image-update
  semantics depend on it.
- Registry password rotation: force `docker login` when the secret changes.
  A stamp of a hash of the credentials? Or always log in, accepting one
  "changed" per registry per run?
- `environment` with secrets: `docker_container.running` puts them in the
  state output on change. Check what it shows, and whether `output_loglevel`
  / `hide_output` style masking is needed.
- Ownership of the docker daemon (`docker-ce`): stays a host formula. appsvc
  should fail loud when docker is missing rather than install it.
- `user`: legacy entries run as root or `www-data`. Should the default be the
  instance user (`{user_name}`), like commands now? Explicit over implicit
  says: no default, root unless set, as Docker does. Decide with the first
  migrated project.

## Before writing code

- [ ] On the driving dev host: confirm `docker_container.running` recreates
      after a tag moves, and that a no-op apply reports no changes for an
      unchanged container (env ordering, published-port format, binds
      normalisation).
- [ ] Count the hosts and client repos that use `app:docker:apps`
      (migration scope; not only the driving host).

## Steps

1. WHITEPAPER.md section: shape, engine, image-update semantics, ownership of
   networks and registry login, the change/restart rules.
2. `docker` block + `lib/` planning (key whitelist, defaults merge, name
   uniqueness, `{container}` / `{container_name}`), filter block name
   `docker`, tests.
3. `commands.onchanges: [docker:<key>]`.
4. Optional health/settle check.
5. Docs: pillar.example (every key, defaults, required/optional), readme
   block table, CHANGELOG.
6. Migrate one project on the dev host (user + vhost + container in one
   instance); compare `test=True` against the legacy state; then the rest.

## Appendix: mapping the driving host's pillar

| Legacy | appsvc |
| --- | --- |
| `static_apps.<x>.user/group/shell/app_root/pass` | `user` (`password` passes through to `user.present`) |
| `app_auth_keys` (multi-line string) | `ssh.authorized_keys` (list) |
| `nginx.vhost_config` + `vhost_defaults` | `nginx.vhosts.<k>.template` + `vars`; templates need porting (they use `server_name`, `nginx_root`, `auth_basic_block`, ...). A shipped fastcgi template would cover most apps; the proxy apps may fit the built-in `upstream` |
| `nginx.ssl.acme_account` | `acme_account` (DNS account: compatible). Certificate path changes (`<app>_fullchain.cer` -> `<name>_<first-name>_*`): reissue once |
| `nginx.ssl.ssl_cert/ssl_key` | `ssl_cert` / `ssl_key` |
| `nginx.auth_basic` | `auth_basic` |
| `saltfuncs.cp.get_file` (jinja base template) | `config` entry with `source`; needs `template: null` so it is copied, not rendered (verify) |
| `docker.apps.<x>` | **this block** |
| `docker.apps.<x>.exec_after_deploy` | `commands` (post, `onchanges: [docker:<key>]`) |
| `docker.apps.<x>.cron` | `cron` |
| `docker.apps.<x>.files` | `dirs` / `config` |
| `docker.networks`, `docker-ce_version` | stay in host formulas |
| `percona.databases/users` | planned `mysql` block (todos/2026-12-03-...) |
| `rabbitmq.vhosts/users` | planned `rabbitmq` block (todos/2026-12-03-...) |
| `app.pkg` | not covered; small `pkgs` block or leave to bootstrap |
| `memcached`, `nginx`, ufw vars | stay in host formulas |
