# 0027. Docker containers: `docker_container.running`, an appsvc helper for pulls and replacements, CI deploys by request

- Status: accepted, 2026-12-07
- Where: `lib/docker.py`, `blocks/docker.py`, `files/scripts/appsvc_docker/appsvc_docker.py`, `lib/build.py` (run types), `lib/dispatch.py`

## Context

The legacy `app/docker.sls` runs one container per app with `docker
login` + `docker pull` + `docker_container.running` on every apply, and CI
deploys by calling that state with an image override. Problems found:

- One `docker login` slot per registry host in `/root/.docker/config.json`: a
  host with many per-project deploy tokens works only because each login runs
  right before its own pull; CI's job-token login overwrites the same slot.
- `cmd.run` login/pull report a change on every apply.
- An operator apply puts a CI-deployed container back on the pillar image.
- A container env file changed in a run whose replacement then failed is never
  applied: Salt's `watch` sees only changes of the same run, and a single-file
  bind mount keeps showing the old inode.

## Decision

- **Shape:** `docker.containers` is a keyed map (`systemd.units` pattern),
  `docker.defaults` deep-merged under every entry. Keys are Salt 3006's own
  names (no aliases), pinned as a literal list; appsvc's own keys are `name`,
  `registry_login`, `pull`, `ci_deploy_only`, `exec`, `watch`,
  `environment_file`, `delete`. Anything else fails. `name` defaults to
  `{name}-{container}` and is unique on the host. `user` has no default (the
  image's `USER`). `log_opt` without `log_driver` fails (Salt 3006 would set
  the driver to `none`).
- **Engine:** Salt's `docker_container.running` creates and replaces the
  container. It never pulls: the image is present by then.
- **`appsvc_docker` helper** (`cmd.script`, stateful, stdlib), like
  `appsvc_unit`:
  - `pull --config DIR`: one call per Docker config directory, credentials
    and images on stdin. It writes `DIR/config.json` itself (only `auths`,
    0600/0700), never runs `docker login`, and refuses a file with
    `credsStore` / `credHelpers`. `pull: missing` pulls when absent; `always`
    pulls and reports a change only when the image ID moved.
  - `mark` / `replace` / `clear`: a pending-replacement marker in
    `/var/lib/appsvc/docker` (`/run/appsvc/docker` until the amendment
    below). The env file
    and `watch: [config:<key>]` sources mark; `replace` stops the container
    while the marker exists and keeps it, renamed `<name>.appsvc-old`; Salt
    then creates `<name>`; `clear` removes the kept container and the marker
    after that succeeded. If Salt fails to create or start it, `restore`
    (`onfail`) removes the failed one, renames the kept one back and starts
    it. A failed apply keeps the marker, so the next one retries.
  - `delete`: graceful stop and removal for `delete: true`.
  - Stop timeouts: `shutdown_timeout` when set, else Docker's own (the
    container's `stop_timeout`), as Salt does.
- **Registry credentials:** one Docker config directory per credential:
  `/root/.docker/appsvc/<instance>/shared` for the one from
  `docker.defaults`, `/root/.docker/appsvc/<instance>/containers/<key>` for an
  override.
- **Secrets:** `environment` is not for secrets (Salt prints the `Env` diff).
  `environment_file` writes a `KEY=VALUE` file (sorted, `show_changes:
  False`, owner `target_uid`) bind-mounted read-only at `target`. v1 keeps
  plaintext out of CI logs; out of Salt's rendered state data it is not.
- **Run types:**
  - A normal apply skips `ci_deploy_only: true` containers with a note (they
    still record a pending replacement for watched config).
  - `appsvc:ci_deploy_docker_full: true` also deploys them with their pillar
    image.
  - `appsvc:_ci_deploy_docker_v1: {instance, container, image, environment,
    environment_file: {vars}}` deploys one `ci_deploy_only` container with
    CI's image, always pulled, nothing else. CI variables merge under the
    pillar's (the pillar wins; ignored names are reported). Every way it
    could deploy nothing fails the render instead (unknown instance, instance
    gated off by `when_pillar` on this minion, `docker.manage: false`,
    container missing / not `ci_deploy_only` / `delete: true`, combined with
    `filter` or `ci_deploy_docker_full`).
  - Unknown top-level `appsvc` keys fail, so a misspelled or future request
    key never deploys nothing silently.
- **Our own images and `environment_file`** (the images' side, not appsvc):
  the entrypoint loads the file through a `with-env` helper, so the app sees
  ordinary env vars. Contract for that helper:
  - read the file literally (`while IFS= read -r line; ... export "$line"`),
    never `source` it (`$(...)`, backticks and quotes would be interpreted);
  - `exec "$@"`, so the app is PID 1 and gets `docker stop`'s signal;
  - `docker exec` skips the entrypoint: exec'd commands (CI scripts, cron
    `docker exec`, appsvc's `exec`) run as `with-env <cmd>`.
- **Whom the secret handling protects from:** log readers (CI job logs, Salt
  output) and local host users (`ps`, file modes, `docker inspect`). Not from
  whoever can get code into production: the app reads its secrets at runtime.
  That boundary is GitLab's (protected branches, variables, environments and
  runners for runners holding deploy credentials) and review, not appsvc's.
- **`exec`:** keyed commands run with `docker exec [-u user]` after the
  container state, in order; `when: on_change` (any change Salt reports for
  the container) or `always`.
- **Order:** the block runs after `systemd`, before post `commands`, which
  require the containers and their `exec` states. Containers require what the
  instance prepared and changed (dirs, config, pre commands).

## Rejected alternatives

- **Render-time lookup of the running image** (keep a CI-deployed image on
  operator applies): makes the plan depend on host state; under salt-ssh a
  missing container comes back as `_error` instead of an exception.
- **A local tag moved by each deploy:** `docker ps` would show the tag, not
  the image deployed.
- **One login per registry host:** breaks hosts with per-project tokens.
- **`docker login` per config directory:** with a Docker credential helper
  installed, the token goes into the helper's store keyed only by registry
  host (verified locally with Docker CLI 28.5.1).
- **Salt `watch` with `watch_action: force`** for env files and config: lost
  after a failed apply.
- **A versioned env-file path** (content hash in the path): a hash of secrets
  in a path, plus cleanup of old files.
- **`replace` removing the old container** (v1 as first built): Salt checks
  networks, the image and options only when it creates the successor, so a
  missing network left no container running (found in review, reproduced on
  a live apply). Salt's own recreation is safe (it creates the new container
  under a temporary name first), but a pending replacement is ours.
- **Pre-checking networks and image in `replace`:** covers only the failures
  we can predict; a port conflict or a bad option would still leave none.
- **A hash probe inside the container:** needs tools in the image; a probe
  failure would fail deploys.
- **appsvc fetching secrets itself** (Vault / GitLab API at state render): no
  credentials where salt-call renders; CI or pillar `secret()` supply them.

## Consequences

- New top-level-key check: a stray key in `appsvc:` (e.g. a typo) now fails
  every render of that host. The only stray key found in client repos is
  `globals`, already reported by `compat.py`.
- `blocks/config_file.config_files` returns `{key: ref}` (for `watch`).
- During a pending replacement the old container stays stopped until the new
  one runs (no overlap: ports and names are free for it). If both `<name>`
  and `<name>.appsvc-old` exist (a restore or clear that itself failed),
  `replace` fails and asks the operator to remove the wrong one. A kept
  container keeps its restart policy: a Docker daemon restart in that window
  can start it.
  Verified on the dev host: a missing network and a port conflict (created,
  not started) both restore the old container; the retry replaces it.
- Verified by an external review: the env file with a numeric `target_uid`
  applies on Salt 3006.25 and 3008.5. Verified on a dev host (Salt 3006,
  Docker 29.1): CI deploys, a moved tag recreates the container, no-op applies
  report no changes, the pending-replacement marker survives a failed run,
  per-credential config directories with project-scoped tokens. Not yet
  verified: `docker_container.running` on Salt 3008. Health checks, the
  gitlab-ci-functions wrapper and migrating legacy `app.docker` users are
  open.

## Amendment (2026-12-10): the replacement marker survives a reboot

The marker lived in `/run`, like `appsvc_unit`'s restart marker. For a
restart that is right: a reboot starts every unit with its current config.
For a replacement it is not: after a reboot docker restarts the *old*
container, and the next apply sees the env file and image already current,
so nothing marks again and the container keeps its old config silently (a
kept `<name>.appsvc-old` also stays behind and blocks the next replacement).
The marker now lives in `/var/lib/appsvc/docker`. A marker pending in `/run`
at the moment of the upgrade is lost once, as it was before; no fallback to
the old location.
