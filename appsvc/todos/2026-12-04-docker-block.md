# `docker` block: containers per instance

Status: plan, not started. Discussed 2026-12-04; revised 2026-12-06 (CI deploys,
Salt 3006.30 code read).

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

## How CI deploys today (legacy)

`ssh_salt_call_app_docker SERVER IMAGE APP [EXEC]` (gitlab-ci-functions
`misc.sh`), as one client's web app calls it, over ssh as root:

1. `docker login` with `CI_JOB_TOKEN`;
2. `docker pull $IMAGE`;
3. `salt-call state.apply app.docker queue=True` with a pillar override of
   `deploy_only`, `image` and `exec_after_deploy` only.

The job then runs `docker exec app-$DEPLOY_APP /app/run-scripts.sh` and, before
the deploy, copies files out of the image with `ssh_copy_from_docker`. The tag
is `app_dev:$CI_COMMIT_REF_SLUG`: per branch, so different environments run
different tags.

Two legacy problems the new design must not repeat:

- The CI's `docker login` overwrites root's registry credentials with a job
  token that expires when the job ends.
- The next operator `app.docker` apply puts the pillar `image` back, silently
  rolling back whatever branch CI deployed.

## What `docker_container.running` does (Salt 3006.30, code read)

- **Arguments:** the state's own: `image`, `networks`, `shutdown_timeout`,
  `force`, `watch_action`, `start`, `skip_translate`, `ignore_collisions`,
  `validate_ip_addrs`, `client_timeout`. Everything else goes through a
  translator with a fixed key list (`salt/utils/dockermod/translate/container.py`):
  `auto_remove binds blkio_weight blkio_weight_device cap_add cap_drop command
  cpu_group cpu_period cpu_shares cpuset_cpus cpuset_mems detach
  device_read_bps device_read_iops device_write_bps device_write_iops devices
  dns dns_opt dns_search domainname entrypoint environment extra_hosts
  group_add host_config hostname ipc_mode isolation labels links log_driver
  log_opt lxc_conf mac_address mem_limit mem_swappiness memswap_limit name
  network_disabled network_mode oom_kill_disable oom_score_adj pid_mode
  pids_limit port_bindings ports privileged publish_all_ports read_only
  restart_policy security_opt shm_size stdin_open stop_signal stop_timeout
  storage_opt sysctls tmpfs tty ulimits user userns_mode volume_driver volumes
  volumes_from working_dir`, plus aliases (`publish` -> `port_bindings`,
  `env` -> `environment`, `cmd` -> `command`, ...).
- **Image:** pulled only when missing locally. The container is recreated when
  the image ID behind the tag differs from the running container's. So an
  explicit pull followed by `running` = "recreate only if the tag moved".
- **Replace:** a temp container is created and compared; if it differs, the
  old one is removed with `docker.rm(stop=True, timeout=shutdown_timeout)`
  (a graceful stop first) and the temp one renamed into place. The old
  container is gone before the new one starts: downtime is the stop (up to
  `shutdown_timeout`) plus the start.
  `stop_timeout` is the new container's own config; `shutdown_timeout` is
  Salt's wait for the old one. A first switch to a longer stop needs both, the
  old container still carries its old timeout.

## Decisions

### Shape

```yaml
appsvc:
  instances:
    shop:
      docker:
        manage: true                     # block convention, like systemd.manage
        defaults:                        # deep-merged under every container (the container wins)
          registry_login:                # one Docker config dir per distinct credential
            registry: gitlab.example.com:5001
            username: salt
            password: "{{ secret('gitlab/shared/registry/salt/password') }}"
          networks: [shop]               # networks are created outside the block
          environment: {APP_ENV: prod}   # not for secrets: Salt prints the Env diff
          log_driver: json-file          # log_opt without log_driver fails loud
          log_opt: {max-size: 10m, max-file: "5"}
          # restart_policy: unless-stopped   (appsvc default)

        containers:
          app:
            # --- appsvc's own keys ---
            name: app-shop               # default "{name}-{container}"; unique on the host
            pull: always                 # always | missing (default missing); done by appsvc_docker
            ci_deploy_only: true         # only _ci_deploy_docker_v1 / ci_deploy_docker_full deploy it
            exec:                        # docker exec, in declaration order
              preload:
                cmd: ["/app/preload.sh"] # required, argv (no shell)
                user: www-data           # optional: docker exec -u; default the container's user
                when: on_change          # required: on_change | always
              reset_cache:
                cmd: ["with-env", "php", "/app/reset_cache.php"]
                user: www-data
                when: always
            watch: [config:nginx_inc]    # recreate when that `config` entry changes
            environment_file:
              source: /etc/appsvc/docker/{container_name}.env   # default
              target: /app/.env          # required; bind-mounted :ro
              target_uid: 33             # required, numeric
              target_mode: "0400"        # default
              vars:
                DB_PASSWORD: "{{ secret('shop/prod/postgresql/shop/password') }}"
            # delete: true               # stop + remove once; image not pruned

            # --- passed through to docker_container.running (Salt's real names) ---
            image: gitlab.example.com:5001/shop/app:master
            stop_timeout: 2100           # container config
            shutdown_timeout: 2100       # Salt's wait when replacing the old one
            port_bindings: ["127.0.0.1:9000:9000"]
            binds: ["{install_dir}/data:/app/data:rw"]
            # registry_login: {...}      # an override gets its own config dir

          db:
            image: postgres:16.4
            binds: ["{install_dir}/pg:/var/lib/postgresql/data"]

          redis:
            image: redis:7.4
```

- **A keyed map, one container per key** (`systemd.units` pattern), with
  `docker.defaults` merged under every entry. `{container}` / `{container_name}`
  placeholders inside an entry.
- **Name:** default `{name}-{container}`; `name:` pins it (`app-shop` keeps the
  legacy name, which CI's `docker exec app-$DEPLOY_APP` relies on). Unique on
  the host, checked across instances.
- **Keys are Salt's real names, no aliases:** the state's `image`, `networks`,
  `shutdown_timeout`, plus the 3006 translator keys, pinned as a literal list in
  appsvc (literal over derived: no import of Salt's list). So `port_bindings`,
  not `publish`; `environment` is a mapping. Not passed through: `detach` (always
  true, set by appsvc), `auto_remove` (would destroy a long-running container), `host_config`,
  `lxc_conf` (raw escape hatches). Any other key fails loud.
- **`name`** is appsvc's key, not the pass-through one: appsvc resolves it
  (default `{name}-{container}`, placeholders, host-wide uniqueness) and gives
  the result to Salt as the state's `name`.
- **appsvc's own keys:** `name`, `registry_login`, `pull`, `ci_deploy_only`, `exec`,
  `watch`, `environment_file`, `delete`. Everything else is passed to
  `docker_container.running`.
- **`user`** (pass-through, Docker's `--user`) has **no default**: the
  image's `USER` applies. Legacy forced root (`app.get("user", "root")`),
  which overrode the image's `USER` and made every `docker exec` root.
  Migration: a legacy container that relied on implicit root while its image
  declares another `USER` sets `user: root` explicitly.
- **`restart_policy`** defaults to `unless-stopped` (documented, visible in
  pillar.example).
- **Placeholders work in every value**, so binds use `{install_dir}` / `{home}`.

### Engine: Salt's `docker_container.running`

- It already runs where `app/docker.sls` runs (the docker Python library is
  there), and its diff/replace logic is proven on our fleet.
- A custom helper (like `appsvc_unit`) only if it shows a concrete problem (it
  might, given the `docker_network.present` history; record it here if so).

### Image updates: `pull: always | missing`

- `missing` (default, Docker's own): pull only when the image is absent. For
  pinned tags (`postgres:16.4`): no network on a normal apply.
- `always`: for moving tags. Pull, and report a change only when the image ID
  behind the tag moved.
- Both done by the `appsvc_docker` helper (below), never by
  `docker_container.running`: the container state `require`s the helper, finds
  the image present, and recreates on its own when the ID changed.
- No unconditional restart on every apply.
- **A CI deploy always pulls** its image, whatever `pull` says: the request's
  image is by definition what CI just built, and branch tags are reused, so
  `missing` would silently keep the previous build of the same branch. `pull`
  applies to operator runs (normal applies, `ci_deploy_docker_full`).

### Registry login: one Docker config directory per credential

**Why not one login per registry.** `/root/.docker/config.json` has **one
slot per registry host**: every `docker login` to the same `host:port`
overwrites the previous one. One client's dev pillar has 30 legacy logins to
the same registry as the same user with **17 different passwords** (per-project
deploy tokens): "one login per distinct registry" would keep one token and
break every pull it can't read. Legacy `app/docker.sls` works only because each
app's login runs right before its own pull. CI's `docker login` with the job
token overwrites the same slot too (and leaves an expired token behind).

**Decision.**

- `registry_login: {registry, username, password}`, normally in
  `docker.defaults`, overridable per container. `docker.defaults` is merged
  (deep merge, the container wins), so every container ends up with its own
  effective `registry_login`.
- Each distinct credential gets its own Docker config directory, used for both
  its login and its pulls (`docker --config <dir>`):
  - containers whose merged `registry_login` equals `docker.defaults`'s share
    `/root/.docker/appsvc/<instance>/shared/`: one login for all of them;
  - a container that overrides it gets
    `/root/.docker/appsvc/<instance>/containers/<key>/`.
  The comparison is literal, and the directory name says where the credential
  was declared: no hash of a secret in a path. The `containers/` level keeps a
  container keyed `shared` or `defaults` out of the shared directory (an
  earlier `<instance>/defaults/` + `<instance>/<key>/` layout collided for a
  container keyed `defaults`).
- Nothing else can overwrite these directories: not another container, not
  CI's job-token login, not an operator's manual `docker login` (those use
  `/root/.docker/config.json`).
- Not shared across instances: two instances with the same token log in twice,
  each in its own directory. Cheap, and sharing would need a host-wide login
  registry (cross-instance coupling). A pillar var referenced from each
  instance's `defaults` avoids repeating the credential.
- The password comes from Vault, e.g.
  `secret('gitlab/shared/registry/salt/password')`.
- A GitLab **group** deploy token (`read_registry`) would let one credential
  serve all of a group's projects: an ops option, not something appsvc relies on.
- **File-backed only, no Docker credential helpers** (`docker-credential-*`,
  e.g. `pass`, `secretservice`). If one is installed and used, Docker stores
  the token in it keyed only by registry host, so two config directories
  would share one slot again, and `config.json` would not show which token
  is held. So the `appsvc_docker` helper writes `config.json` itself (below)
  with only `auths`, and fails loud if it finds `credsStore` or `credHelpers`
  there. Support for credential helpers would be a separate decision.
- Credentials are only sent to their own registry: Docker picks them by the
  image's `host:port`, so a Docker Hub pull is anonymous whatever `defaults`
  holds. A host written differently (no `:5001`) finds no credentials and fails
  loud.

### `appsvc_docker` helper: credentials, pull, pending replacement

"Helper" in this plan means this script, never Docker's credential helpers.

`cmd.run` for `docker login` / `docker pull` reports a change on every apply,
hiding the one that matters (a moved tag). A new script built like
`appsvc_unit` (same pattern, its own file:
`files/scripts/appsvc_docker/appsvc_docker.py`, `cmd.script`, stateful,
stdlib only). Subcommands:

- `pull`: credentials + images, one call per Docker config directory;
- `mark`, `replace`, `clear`: the pending-replacement marker, one call each
  per container (see "Pending replacement survives failed applies").

```
appsvc-docker pull --config /root/.docker/appsvc/shop/shared [--dry-run]
stdin (JSON): {"registry": "...", "username": "...", "password": "...",
               "images": [{"image": "...:master", "pull": "always"},
                          {"image": "postgres:16.4", "pull": "missing"}]}
stdout: {"changed": true, "comment": "...:master: new image sha256:ab12... (was sha256:9f3e...); postgres:16.4 present"}
```

- **Credentials without `docker login`:** the helper writes the directory's
  `config.json` itself: only `auths` (`{"<host:port>": {"auth":
  base64("user:password")}}`), file mode 0600, directory 0700, written
  atomically. Unchanged content, no change; new or rotated credentials, a
  change. No password on argv or in a child process, no network call, and
  `credsStore` / `credHelpers` in the file fail loud. Bad or revoked
  credentials surface as a failed pull. To verify: with `auths` present the
  Docker CLI doesn't switch to an installed credential helper (acceptance
  test below).
- **Pull** per image: `missing` only when absent (a change); `always` pull and
  compare the image ID before/after (a change only when the tag moved).
- **Comment** names images and IDs, never credentials.
- **Secrets:** the credentials go in on stdin, the state with
  `stdin_raw_newlines: True` and never `bg` / `use_vt` (both drop stdin
  silently, confirmed for Salt 3006-3008; see todos/2026-12-03-...).
- **Wiring:** each container state `require`s its directory's helper call.
- **CI deploys:** a `_ci_deploy_docker_v1` run calls it for the target
  container's directory with that one image (the CI image), always `pull:
  always`.
- **`--dry-run` (`test=True`):** exact for `missing` (present or not). For
  `always`, whether the tag moved can't be known without pulling (asking the
  registry for the remote digest means speaking its token-auth API: not in
  v1), so it reports "checked on a real run only", not a predicted change.
- Tests: its own `tests/test_appsvc_docker.py`, the Jinja check of
  `tests/test_scripts.py`, a mutation target for free.

### `ci_deploy_only: true` containers: deployed only on request

A container marked `ci_deploy_only: true` belongs to a deploy pipeline (usually CI).
`state.apply appsvc` does not create, change or recreate it; only two explicit
requests do:

| Request | What it deploys |
| --- | --- |
| `_ci_deploy_docker_v1` (CI) | one container, with the image CI passes |
| `ci_deploy_docker_full: true` (operator) | every `ci_deploy_only: true` container in scope, with its pillar `image` |

If something is deployed from CI, deploy it from CI. Salt by hand is for the
baseline.

**Normal apply (`state.apply appsvc`):**

- Skips the container's states, but emits a no-op state with a comment, so the
  output says it was left as is and how to deploy it (CI, or
  `ci_deploy_docker_full`). A pillar change to such a container (`environment`,
  `binds`, ...) reaches it with the next deploy: image and config go out
  together.
- On a fresh host the container is not created; it appears with the first CI
  deploy or `ci_deploy_docker_full`.
- `delete: true` still applies: removing a container is an operator decision,
  not a deploy.
- Everything around it (`dirs`, `config`, `cron`, `nginx`, the other
  containers) applies as usual.

**CI: `_ci_deploy_docker_v1`**

```
salt-call state.apply appsvc queue=True pillar='{"appsvc": {"_ci_deploy_docker_v1":
  {"instance": "shop", "container": "app", "image": "gitlab.example.com:5001/shop/app_dev:feature-x",
   "environment": {"SENTRY_RELEASE": "feature-x"},
   "environment_file": {"vars": {"PAYMENT_API_KEY": "..."}}}}}'
```

- The `_` prefix marks a machine interface (written by CI, not by hand); `_v1`
  lets gitlab-ci-functions pin the contract and a v2 live beside it. An unknown
  top-level `appsvc` key (e.g. `_ci_deploy_docker_v2` before it exists) fails loud.
- **Validated, fail loud:** the instance exists in pillar **and applies on
  this minion** (passes `when_pillar` / `only_on_minion`); `docker.manage` is
  true; the container exists and has `ci_deploy_only: true`; `image` is
  required. Not combinable with `filter` or `ci_deploy_docker_full`. Without
  the minion/manage checks, a request for an instance dropped on this host
  would render nothing and CI would show a green job that deployed nothing.
- **Touches only that container:** registry login, pull, the container and its
  `exec` commands. Not `user`, `dirs`, `config`, nginx, nor the other containers
  (db, redis, ...).
- **`environment` and `environment_file` (both optional): variables from
  CI, pillar wins.** Each is the base its pillar counterpart is merged onto:
  - `environment` (a mapping) under the pillar's `environment`: container
    env, so **not for secrets** (Salt prints its diff into the job log).
  - `environment_file` takes only `vars`, merged under the pillar's
    `environment_file.vars`; `source`, `target`, `target_uid`, `target_mode`
    stay pillar's, and any other key fails loud. A request with
    `environment_file` for a container whose pillar has none fails loud
    (nowhere to mount it). This is the one for CI secrets.
  - Pillar wins per key: CI adds optional variables but can't override one
    pillar sets. On a clash the pillar value is used and the state comment
    names the CI keys that were ignored (names, not values). Each merges
    only with its own counterpart: no check across `environment` and
    `environment_file`.
    Rejected: failing the deploy on a clash. CI variables are optional
    extras, and an operator adding the same key to pillar would break every
    deploy that sets it.
  - Same rules as pillar's: keys match `[A-Za-z_][A-Za-z0-9_]*`, values are
    strings (`environment_file` values without newlines); anything else
    fails loud.
  - Not kept between deploys: each CI deploy builds the container and the
    file from its own request + pillar. `ci_deploy_docker_full` and a CI
    deploy without them use pillar values only, so CI's variables are gone
    until the next CI deploy with them.
  - Exposure: the values are in the `pillar=` argument, so in the process
    list on the host (salt-call) or the drun host (salt-ssh) during the run,
    and in Salt's job cache. The gitlab-ci-functions wrapper must not echo
    the command and runs it without `set -x`; GitLab masking covers only the
    job log. v1 scope (decided 2026-12-07): plaintext stays out of CI logs;
    keeping it out of Salt's rendered state and job data is deferred (the
    DevOps team, the only group with runner/host access, is the
    highest-trust group).
- **The image is a field of the request**, not a raw pillar override of
  `instances.<x>.docker...`: a typo in a raw override would silently create a
  new one-container instance.
- Not a `filter` extension (`block: docker:app`): the filter is the operator's
  scoping tool; a deploy needs validation and the image, which the filter
  grammar doesn't carry.
- **salt-ssh** works the same: `drun salt-ssh <host> state.apply appsvc pillar='...'`.
- **gitlab-ci-functions** (upstream repo): new
  `ssh_salt_call_appsvc_deploy SERVER INSTANCE CONTAINER IMAGE
  [--environment VAR]... [--environment-file VAR]...` (`VAR`s are names of
  CI variables; the function builds the JSON from their values with `jq`,
  so no quoting by hand), with **no**
  host-side `docker login` (appsvc pulls with its own credentials, in its own
  Docker config directory).
  `ssh_copy_from_docker` and app scripts like `run-scripts.sh` stay in CI.
  The job timeout must fit `shutdown_timeout` + pull + start.

**Operator: `ci_deploy_docker_full: true`**

- A normal apply that also deploys every `ci_deploy_only: true` container in scope with
  its pillar `image` (pulled per `pull`). With `filter: "name: shop"` it covers
  one instance.
- The explicit way back to the pillar's baseline image, e.g. after a branch
  deploy.
- No lookups: it deploys exactly what pillar says.

**Rejected:**

- *Operator runs keep the image the container runs*, read at render by
  `init.sls` (`docker.inspect_container`). Checked 2026-12-06 under salt-ssh
  (drun, Salt 3006.30): `__salt__` calls made while rendering run on the target
  (the render itself runs in the drun container), so the lookup works. But a
  missing container comes back as a dict with `_error` instead of salt-call's
  `CommandExecutionError`, so any render-time lookup needs a wrapper for both
  shapes. Rejected anyway: the plan would depend on host state, and an
  operator run would still recreate a CI container on config changes.
- *A fixed local tag* (`appsvc/<container>:deployed`, moved by the deploy):
  keeps the render pure, but `docker ps` then shows the local tag instead of
  the image actually deployed.

### `exec`: commands inside the container (was `exec_after_deploy`)

```yaml
exec:
  preload:
    cmd: ["/app/preload.sh"]
    user: www-data
    when: on_change
  reset_cache:
    cmd: ["with-env", "php", "/app/reset_cache.php"]
    user: www-data
    when: always
```

- A keyed map on the container, run with `docker exec [-u <user>]
  <container_name> <cmd...>`, in declaration order (each requires the
  previous, like `commands`).
- **Keys** (anything else fails loud):
  - `cmd`: required, a list of strings: argv, no shell. A shell is explicit:
    `["sh", "-c", "..."]`.
  - `user`: optional, `docker exec -u` (name or uid, resolved inside the
    container). Absent: no `-u`, so Docker's default, the container's user.
    This is the fix for exec'd commands writing root-owned caches/dirs in
    images that start as root and drop privileges themselves (php-fpm,
    `gosu` entrypoints): setting the container's `user` would change PID 1
    too and break those entrypoints.
  - `when`: required, `on_change` (`onchanges` the container state: any
    change Salt reports, i.e. created or recreated, but also a stopped
    container started or its networks changed) or `always` (every run in
    which the container's state runs; use it for commands that must run on
    every deploy). No default: legacy ran every time, and the right choice
    depends on the command. `on_change` is for skipping an idempotent command
    on an unchanged apply.
- **TRAP (`on_change`):** a failed run is not retried until the container
  changes again, same as `commands.onchanges`.
- Exec needs a running container, nothing more. Application readiness or
  retries (migrations, queue setup, cache purge) belong to the command.
- **Env:** `docker exec` skips the entrypoint, so `environment_file` values
  reach the command only through the image's `with-env` (see "Container env").
  `environment` values are there anyway.
- On the container, not in `commands` (the 12-04 idea of
  `commands.onchanges: [docker:<key>]` is dropped): it follows the container
  into a deploy run with no special case, and a `ci_deploy_only` container's
  `exec` is skipped with it on normal applies.
- No `workdir`/`env` keys until a real case needs them.

### Stop timeouts

- `stop_timeout` and `shutdown_timeout` are plain keys, passed through. Long
  graceful stops (queue workers: 2100 s / supervisor `stopwaitsecs=1800`) set
  both; see "What `docker_container.running` does" for why both.

### Container env: `environment` and `environment_file`

Two ways, both from pillar (secrets via `secret()`, so Vault is read at pillar
compile, centrally, in both salt-ssh and salt-call runs). appsvc itself fetches
nothing: no Vault or GitLab code in the formula.

```yaml
containers:
  app:
    environment: {APP_ENV: prod, LOG_LEVEL: info}     # container env, not for secrets
    environment_file:
      source: /etc/appsvc/docker/{container_name}.env  # host side, default
      target: /app/.env                                # in the container, required
      target_uid: 33                                   # numeric owner uid, required
      target_mode: "0400"                              # optional, this default
      vars:
        DB_PASSWORD: "{{ secret('shop/prod/postgresql/shop/password') }}"
```

- **`environment`** (Salt's own key; `env` is its alias, so not used) sets the
  container's environment. **Not for secrets:** on a change,
  `docker.compare_containers` puts the whole `Env` list, every `KEY=VALUE`,
  old and new, into the state output (Salt 3006.30, code read), so into a CI
  job log; values are also visible in `docker inspect`.
- **`environment_file`** writes a file on the host at `source` and
  bind-mounts it read-only at `target` (`source:target:ro`, Docker's own
  mount terms; appended to `binds`, and a `binds` entry with the same target
  fails loud).
  - Format: Docker's `--env-file` (`KEY=VALUE` per line, no quoting, no
    multi-line values). Keys must match `[A-Za-z_][A-Za-z0-9_]*`; a value with
    a newline fails loud (a certificate goes into its own file via `config`).
  - Owner `target_uid` (numeric: appsvc can't know `www-data`'s uid inside an
    image; named apart from the container's own `user`, the process user),
    group 0, mode `target_mode` (default `0400`), `show_changes: False`.
  - `target` is required: apps read different places (`/app/.env`, an
    entrypoint's `/run/appsvc/env`).
  - A changed file recreates the container, through the pending-replacement
    marker (not a Salt `watch`; see "Pending replacement survives failed
    applies"), graceful stop with `shutdown_timeout`.
  - For a `ci_deploy_only: true` container the file is written only in deploy runs
    (`_ci_deploy_docker_v1`, `ci_deploy_docker_full`), so env and image go out
    together; otherwise an app that re-reads `.env` per request (PHP) would see
    new values before the deploy.
  - A CI deploy can add variables with `_ci_deploy_docker_v1.environment` /
    `.environment_file.vars`; pillar values win (see the CI section).
- **Our own images** load the file in the entrypoint and for exec'd commands
  (a `with-env` helper), so the app sees ordinary env vars. Contract for that
  helper (the images' side, not appsvc):
  - read the file literally (`while IFS= read -r line; ... export "$line"`),
    never `source` it (`$(...)`, backticks and quotes would be interpreted);
  - `exec "$@"`, so the app is PID 1 and gets `docker stop`'s signal;
  - `docker exec` skips the entrypoint: exec'd commands (CI scripts, cron
    `docker exec`, `exec`) run as `with-env <cmd>`.
- Rejected: appsvc fetching values itself (Vault/GitLab API at state render).
  State render runs on the app host in salt-call deploys (minion connected to
  a master), where no Vault credentials are, unlike pillar, which compiles on
  the master / in drun. GitLab CI variables as a source need a Maintainer-level
  token per project that sees every variable; if ever needed, it belongs in an
  sdb driver next to `vault_salt_sdb` (template-owned: upstream change).

Whom this protects from: log readers (job logs, Salt output) and local host
users (`ps`, file modes, `docker inspect`). Not from whoever can get code into
production: the app reads its secrets at runtime. That boundary is GitLab's
(protected branches and variables, protected environments, protected runners
for runners holding deploy credentials) and review, not appsvc's.

### Logging: `log_driver` + `log_opt`

- Per-container logging is real Docker (`--log-driver` / `--log-opt`,
  overriding `daemon.json`), passed through as `log_driver` / `log_opt`.
- **Trap in Salt 3006:** `_merge_keys` in
  `salt/utils/dockermod/translate/container.py` builds Docker's log config
  as `{"Type": log_driver or "none", "Config": log_opt}`. `log_opt` without
  `log_driver` therefore sets the driver to **`none`**, not the daemon default:
  logging silently off, `docker logs` empty.
- **appsvc fails loud** when a container's merged entry has `log_opt` but no
  `log_driver`; the message names the trap. No logs on purpose is written
  `log_driver: none`. The check runs on the merged entry, so `log_driver` from
  `docker.defaults` satisfies it.
- Log config is fixed at create: a change recreates the container
  (`docker_container.running` sees the diff). A container without either key
  follows the daemon default, and picks up a `daemon.json` change only when it
  is recreated.
- `docker logs` reads `json-file`, `local`, `journald` directly; other drivers
  through Docker's dual logging (on by default since 20.10).

### Networks: stay outside the block

- Host resources shared by every project: they stay in the docker formula
  pillar (`app:docker:networks`, created once, never replaced) or move to
  `docker-ce`. appsvc only **attaches** containers by name; a missing network
  fails the container state loudly.

### `cron` -> existing `cron` block

- `cmd: "docker exec app-shop /app/bin/console ..."`. `{container_name}` isn't
  available in a cron entry: write the name, or use a var.

### `files` -> existing `dirs` / `config`

- Container-owned data dirs need numeric owners (`user: 999`). Check that
  `dirs` and `config` accept a numeric uid/gid (Salt does); allow it if our
  validation rejects it.

### `pre_start` (one-shot container)

- Not used on the driving host. **Not in v1**; add it with a real case. Until
  then, a `pre` command with `docker run --rm ...`.

### Removal

- Dropping an entry leaves the container running (same as units).
- `delete: true` stops and removes it once; images are not pruned.

### What a container change triggers

- Containers and systemd units don't restart each other.
- A `config` entry a container reads (bind-mounted) recreates it only when
  asked: `docker.containers.<key>.watch: [config:<key>]`, through the same
  marker as `environment_file`.
- **Single-file binds go stale.** Salt replaces a changed file with a new
  inode; a single-file bind mount keeps showing the old one (confirmed in a
  local Docker test). A file the app re-reads live is bind-mounted as its
  directory, or `watch`ed so the container is recreated.

### Pending replacement survives failed applies

A Salt `watch` sees only changes made in the same run. If the env file changes
but the container is not replaced in that run (the pull failed, so the
container state was skipped by its `require`; or the replacement itself
failed), the next apply finds the file unchanged and never replaces the
container, which keeps running with the old values.

So the `environment_file` and `watch` sources use appsvc's systemd restart
marker pattern (`blocks/systemd_unit.py`: `_mark` / `_reconcile`) instead of
`watch` / `watch_action`:

1. `appsvc-docker mark --container <name>`: `onchanges_any` the env file and
   every `watch` source; writes `/var/lib/appsvc/docker/<container_name>.replace`
   (persistent, unlike systemd's `/run`: after a reboot the restarted
   container would still carry its old config).
2. `appsvc-docker replace --container <name> --timeout <shutdown_timeout>`:
   requires the mark step, the pull, the env file and the watched sources
   (all succeeded). If the marker exists and the container exists: graceful
   stop + remove, a change. Under `test=True`: "would replace".
3. `docker_container.running` requires it and creates the container afresh.
4. `appsvc-docker clear --container <name>`: requires the container state;
   removes the marker (a change only when there was one).

Any failure leaves the marker in place, so the next apply retries the
replacement. A container `docker_container.running` replaces on its own (image
ID, `environment`, ports) needs no marker: that diff is still there on a retry.

Rejected (from an external review of this plan):

- *A versioned bind source* (the env file path carries a content hash): the
  changed path survives a retry, but it puts a hash of secret contents in a
  path, which the registry layout avoids too, and needs cleanup of old files.
- *A hash probe inside the container* (compare the mounted file's hash with
  the host's on every deploy): needs `cat` / `sha256sum` in the image (fails
  on minimal images) and makes a probe failure a deploy failure.

### Health

- Like `settle` for units: after (re)creating, wait N seconds and fail if not
  `running` or restarting (`State.Restarting`, restart count increased).
  Optional in v1 if awkward with `docker_container.running`; record the decision.

## Open questions

- `pull: always` under `test=True`: "checked on a real run only" for v1.
  Worth a remote-digest check (registry token auth) later?
- `environment_file` contents in the state data: passed as the `file.managed`
  `contents`, the values are in `state.show_sls` / `show_low_sls` and failure
  output (the plaintext problem fixed for htpasswd, ADR 0024). A template that
  reads the values from pillar on the target would keep them out, but merged
  settings (`docker.defaults`, placeholders) aren't at one pillar path. Decide
  before implementing.
- Deploying by digest (`image@sha256:...`, also for `ssh_copy_from_docker`):
  deferred (2026-12-07), an operator/CI workflow concern. Check that
  `docker_container.running` accepts a digest reference in 3006 before CI
  starts passing one.
- The docker daemon (`docker-ce`) stays a host formula; appsvc fails loud when
  docker is missing rather than installing it.

## Before writing code

- [ ] On the driving dev host: a moved tag + `pull: always` recreates; a no-op
      apply reports no changes for an unchanged container (env ordering,
      port format, binds normalisation).
- [ ] Count the hosts and client repos that use `app:docker:apps` (migration
      scope).
- [x] Credential helpers: with `auths` already in a config directory's
      `config.json`, the Docker CLI uses the file and never calls an installed
      `docker-credential-*` helper. **Confirmed 2026-12-07** (Docker CLI
      28.5.1; local `registry:2` with htpasswd; fake `pass` and
      `docker-credential-pass` / `-secretservice` on `PATH` logging calls):
      - control, `docker login` into an empty config dir: the CLI picked
        `pass`, called `docker-credential-pass store`, and wrote
        `"credsStore": "pass"` with an empty `auths` entry. So `docker login`
        on a host with a credential helper installed would put appsvc's
        tokens into the shared store: writing `auths` ourselves is required,
        not just tidier;
      - test, `docker pull` with a pre-written `auths`-only `config.json`:
        pull succeeded, no helper call, `config.json` unchanged.
      Older Docker CLIs on the fleet are not checked; the helper's fail-loud
      on `credsStore` / `credHelpers` covers a CLI that writes them.

## Acceptance (after the steps named)

- [ ] After Step 3, on the dev host: two CI deploys of the same branch tag
      (the second build is deployed); a forced failed replacement after an
      env change, then an identical retry (the container is recreated with
      the new env).
- [ ] After Step 6: a CI deploy with a dummy secret in `environment_file`,
      once succeeding and once failing; the value appears in neither job log.
- [ ] Step 7, on the dev host: two project-scoped tokens on one registry, each
      able to pull only its own project's private image; pull A, B, A with
      the matching config directories, both A pulls succeed without
      rewriting credentials; one container keyed `defaults` (path layout).

## Steps

1. WHITEPAPER section + ADR: shape, engine, image updates, registry login,
   `ci_deploy_only: true` containers (`_ci_deploy_docker_v1`, `ci_deploy_docker_full`),
   change/restart rules.
2. `appsvc_docker` helper (`pull` with file-backed credentials; `mark` /
   `replace` / `clear`; stateful, dry run) and its tests.
   Then the `docker` block + `lib/` planning (key whitelist, defaults merge,
   per-credential config directories, name
   uniqueness, placeholders, `log_opt` without `log_driver` fails,
   `environment_file`, the pending-replacement wiring), filter block name
   `docker`, tests.
3. `ci_deploy_only: true`: skipped (with a note) on normal applies; `_ci_deploy_docker_v1`
   (validation incl. the instance applying on this minion and
   `docker.manage`, scoping to one container, image always pulled,
   `environment` / `environment_file` merged under pillar) and
   `ci_deploy_docker_full`;
   tests incl. `test_emit`.
4. Optional health/settle check.
5. Docs: pillar.example (every key), readme block table, CHANGELOG.
6. gitlab-ci-functions: `ssh_salt_call_appsvc_deploy` (upstream).
7. Migrate one project on the dev host (user + vhost + containers in one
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
| `docker.apps.<x>.exec_after_deploy` | `docker.containers.<k>.exec.<name>` (`when: always` keeps legacy's every-apply behaviour) |
| `docker.apps.<x>.cron` | `cron` |
| `docker.apps.<x>.files` | `dirs` / `config` |
| `docker.networks`, `docker-ce_version` | stay in host formulas |
| `percona.databases/users` | planned `mysql` block (todos/2026-12-03-...) |
| `rabbitmq.vhosts/users` | planned `rabbitmq` block (todos/2026-12-03-...) |
| `app.pkg` | not covered; small `pkgs` block or leave to bootstrap |
| `memcached`, `nginx`, ufw vars | stay in host formulas |
