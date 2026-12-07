# `docker` block: remaining work

Status: v1 implemented 2026-12-07; decisions in
[ADR 0027](../decisions/0027-docker-block.md). The full design discussion
is in git history (commit "docs(appsvc): docker block plan"). Delete this file
once everything below is done or decided.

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
- [ ] The vhost's `_acme` state reports a change on every apply (cmd.run
      with `success_retcodes: [2]`), so no apply of an ACME vhost is a
      no-op. Make it stateful or `unless` the cert files exist.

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
