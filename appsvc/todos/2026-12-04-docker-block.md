# `docker` block: remaining work

Status: v1 implemented 2026-12-07; decisions in
[ADR 0027](../docs/decisions/0027-docker-block.md). The full design discussion
is in git history (commit `0f622a32`). Delete this file once everything below
is done or decided.

## Steps

- [ ] Health check after (re)creating, like `settle` for units: wait N
      seconds, fail if not `running` or restarting (`State.Restarting`,
      restart count increased). Build it, or record why not.
- [ ] readme: the block table and a short `docker` section.
- [ ] gitlab-ci-functions (upstream): `ssh_salt_call_appsvc_deploy SERVER
      INSTANCE CONTAINER IMAGE [--environment VAR]... [--environment-file
      VAR]...`; `VAR`s are CI variable names, JSON built with `jq`; no
      host-side `docker login`; never echo the command, no `set -x`; job
      timeout fits `shutdown_timeout` + pull + start.
- [ ] Migrate one project on the driving dev host (user + vhost + containers
      in one instance), compare `test=True` with the legacy state, then the
      rest (2026-12-07: 35 pillar files in 11 client repos use
      `app:docker:apps`). Mapping in the appendix. One container is already
      migrated on a dev host (container only, user and vhost still legacy).

## Checks on a real host

- [ ] `docker_container.running` on Salt 3008 (an external review couldn't
      run it on its 3008.5 test image). Needed before a 3008 host uses the
      block.

## Acceptance

- [ ] After the gitlab-ci-functions step: a CI deploy with a dummy secret in
      `environment_file`, once succeeding and once failing; the value
      appears in neither job log.
- [ ] One container keyed `defaults` (its config dir must not clash with
      the shared one).

## Open questions

- `pull: always` under `test=True` reports "checked on a real run only".
  Worth a remote-digest check (registry token auth) later?
- Deploying by digest (`image@sha256:...`, also for `ssh_copy_from_docker`):
  deferred 2026-12-07 as an operator/CI workflow concern. Check that
  `docker_container.running` accepts a digest reference before CI passes one.
- `environment_file` values are plaintext in Salt's state data
  (`state.show_sls`, failure output, job cache). Deferred 2026-12-07 (v1 keeps
  them out of CI logs only). A template reading pillar on the target would
  avoid it, but merged settings (`docker.defaults`, placeholders) aren't at
  one pillar path.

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
| `docker.apps.<x>` | `docker.containers.<k>` |
| `docker.apps.<x>.user` (default root) | `user` has no default now: set `user: root` where the image declares another `USER` but the app relied on root |
| `docker.apps.<x>.publish` / `env` | `port_bindings` / `environment` (Salt's canonical names; secrets into `environment_file`) |
| `docker.apps.<x>.exec_after_deploy` | `docker.containers.<k>.exec.<name>` (`when: always` keeps legacy's every-apply behaviour) |
| `docker.apps.<x>.cron` | `cron` |
| `docker.apps.<x>.files` | `dirs` / `config` |
| `docker.networks`, `docker-ce_version` | stay in host formulas |
| `percona.databases/users` | planned `mysql` block (todos/2026-12-03-...) |
| `rabbitmq.vhosts/users` | planned `rabbitmq` block (todos/2026-12-03-...) |
| `app.pkg` | not covered; small `pkgs` block or leave to bootstrap |
| `memcached`, `nginx`, ufw vars | stay in host formulas |
