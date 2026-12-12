# How containers are managed: `docker` and `appsvc-docker`

Each `docker.containers.<key>` is one Salt `docker_container.running`. Docker
itself and its networks come from elsewhere: a missing network fails the
container's state. Every key: [`pillar.example`](../../pillar.example).

## Pulls and registry credentials

The `appsvc-docker` helper pulls images, one call per Docker config
directory. It writes that directory's `config.json` itself; no `docker login`
runs, and `/root/.docker/config.json` is not touched.

- A login in `docker.defaults.registry_login` is shared:
  `/root/.docker/appsvc/<instance>/shared`.
- A container with its own login gets
  `/root/.docker/appsvc/<instance>/containers/<key>`.
- `pull: missing` (default) pulls when the image is absent; `pull: always`
  pulls on every apply and recreates the container only when the image ID
  moved.

## Secrets: `environment_file`, never `environment`

Salt prints a container's environment diff in its output. Secrets go in
`environment_file.vars`: a `KEY=VALUE` file on the host (not shown in diffs),
bind-mounted read-only at `target`. The image reads it at start; its
entrypoint loads the file literally (never `source` it) and `exec`s the app.
Values are still plaintext in Salt's rendered state data (`state.show_sls`,
the job cache).

## When a container is replaced

Salt recreates a container when its image or settings differ. A change Salt
can't see, an `environment_file` or a watched `config` entry
(`watch: [config:<key>]`), records a pending replacement on the host
(`/var/lib/appsvc/docker`), which survives a failed apply and a reboot. Then:

1. The running container is stopped and kept, renamed `<name>.appsvc-old`.
2. Salt creates and starts the new one.
3. Success: the kept container is removed, and the pending mark with it.
4. Failure (Salt can't create or start it): the failed one is removed and
   the old one renamed back and started. The mark stays, so the next apply
   tries again.

`exec` commands run `docker exec` after the container state, in order:
`when: on_change` (whenever Salt reports a change for the container) or
`always`.

An `on_change` command gets one attempt: nothing records that it failed. If
it fails, the commands after it in the list don't run in that apply; the next
apply sees an unchanged container, skips the failed command, and runs only
the `always` ones after it. To rerun it, recreate the container (remove it
by hand, or change anything Salt compares), or run the `docker exec`
yourself. A command that must eventually succeed
should be idempotent and use `when: always`.

## Who deploys: normal apply, CI, full

| Run | What it does with `ci_deploy_only: true` containers |
|---|---|
| normal apply | leaves them alone (a note says so); other containers are applied |
| `appsvc:_ci_deploy_docker_v1` (written by CI) | deploys **one** of them with CI's image, always pulled, and nothing else |
| `appsvc:ci_deploy_docker_full: true` | a normal apply that also deploys them with their pillar `image`: the way back to the baseline |

Details and the rules a CI request must meet:
[readme.md, "Gating & targeting"](readme.md#gating--targeting).

## Removing

`delete: true` stops and removes a container once (images aren't pruned).
Dropping its key from pillar leaves it running.

Why it works this way: [ADR 0027](../decisions/0027-docker-block.md).
