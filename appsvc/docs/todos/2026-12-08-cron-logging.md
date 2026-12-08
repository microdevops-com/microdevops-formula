# `cron`: per-job logs with `{cron_log}`, created and rotated by appsvc

Status: plan, not started. Discussed 2026-12-08.

## Goal

A cron job can log to a file appsvc creates the directory for and rotates,
without appsvc touching the command. The operator writes the redirection;
appsvc supplies the path.

```yaml
cron:
  defaults:
    logdir: "/var/log/appsvc/{name}"
  jobs:
    sessions:
      schedule: "0 * * * *"
      cmd: "{ date +\\%F; find /var/lib/php/sessions -name 'sess_*' -mmin +1440 -delete; } >> {cron_log} 2>&1"
```

## Shape

`pillar.example`:

```yaml
      # ── cron jobs ─────────────────────────────────────────────────────────────
      # cron:
      #   manage: true          # optional, default true; false: no jobs (also a preset's)
      #   defaults:             # optional: merged under every job (the job wins).
      #                         # Any job key; in practice user, logdir, disabled
      #     logdir: "/var/log/appsvc/{name}"   # optional, default none
      #   jobs:                 # optional, default none. One crontab line per key,
      #                         # tagged with the Salt identifier appsvc_<instance>_<key>
      #     sessions:
      #       schedule: "0 * * * *"   # required: five fields or @daily/@reboot/...
      #       cmd: "{ date +\\%F; find /var/lib/php/sessions -name 'sess_*' -mmin +1440 -delete; } >> {cron_log} 2>&1"
      #                         # required. Written to the crontab as is: a bare % is
      #                         # a newline to cron, escape it (\%). Placeholders,
      #                         # filled only inside a job:
      #                         #   {cron}       the key (sessions)
      #                         #   {cron_name}  <instance>_<key>
      #                         #   {cron_log}   <logdir>/<key>.log; needs a logdir,
      #                         #                else the render fails
      #       user: "{user_name}"   # optional, default: the instance user
      #       logdir: "{install_dir}/log/cron"   # optional, default cron.defaults.logdir.
      #                         # Only for jobs whose cmd uses {cron_log}: created
      #                         # if missing (owner: the job's user, 755; two users
      #                         # for one new logdir fail the render; an existing
      #                         # dir is not touched), and <logdir>/<key>.log gets
      #                         # a stanza in /etc/logrotate.d/appsvc-<name>
      #                         # (create as the job's user, no postrotate)
      #       comment: ""       # optional
      #       disabled: false   # optional, default false: kept, commented out
      #       absent: false     # optional, default false: true removes it (dropping a
      #                         # key from pillar leaves it in the crontab). With
      #                         # absent, `schedule` is optional and selects only the
      #                         # kind: an @special removes that special job, five
      #                         # fields remove the ordinary job at any time. An
      #                         # absent job's log is neither created nor rotated
```

`defaults.yaml`:

```yaml
cron:
  manage: true
  defaults: {}
```

The old flat shape, which `compat.py` rejects with a pointer to `cron.jobs`:

```yaml
cron:
  sessions:
    schedule: "0 * * * *"
    cmd: "..."
```

Notes on the shape:

- `defaults` takes any job key, like `docker.defaults`. `schedule` / `cmd`
  there are allowed but rarely make sense.
- A logdir's owner is the job's resolved user, so `user` in `defaults`
  decides it unless a job overrides it.
- A `disabled: true` job keeps its logdir and rotation stanza (still
  declared); only `absent: true` drops them.

## Decisions

- **No detection, no wrapping.** appsvc doesn't parse `cmd` for redirections
  and doesn't wrap it (`sh -c`, `{ ...; }`). Detecting a redirection can't
  be reliable: it may live in a called script, `exec >>`, `sh -c '...'`, and a
  redirection isn't logging (`>/dev/null`). The operator writes `> {cron_log}
  2>&1` where it's wanted. Escaping `%` (cron reads a bare `%` as a newline)
  and timestamps are the operator's too.
- **Shape: `cron: {manage, defaults, jobs}`**, like `systemd.units`,
  `docker.containers`, `nginx.vhosts`, `php_fpm.pools`. Today `cron` is a
  flat map of entries, so `cron.defaults` would be a job named `defaults`.
  No client pillar or bundled preset uses appsvc `cron` (checked 2026-12-08),
  so the reshape is cheap now. `manage` defaults to true; no jobs, nothing
  (docs/usage/readme.md, "`manage` inconsistency").
- **`logdir`** in `cron.defaults` or per job (the job wins), merged like the
  other `defaults`. No default in `defaults.yaml`: required only by a job
  that uses `{cron_log}`.
- **Placeholders, filled only inside `cron.jobs.<key>`:**
  - `{cron}`: the key;
  - `{cron_name}`: `<instance>_<key>`, like `{pool_name}` (the Salt cron
    identifier without its `appsvc_` prefix);
  - `{cron_log}`: `<logdir>/<key>.log` (`.log`: the file is a log; the key is
    enough, a logdir belongs to one instance - two instances sharing one
    fail on the duplicate path, below).

  Names carry the block (`cron_*`), like `{unit_name}`: `log` alone already
  means `nginx.vhosts.<k>.log` / `php_fpm.pools.<k>.log`. All three become
  reserved in `vars`. `{cron_log}` in a job without a resolved `logdir`
  fails the render: an unknown placeholder stays literal by design, and the
  shell would write a file named `{cron_log}`. `{cron}` / `{cron_name}` let
  an operator log elsewhere (`/var/log/x/{cron_name}.log`); appsvc neither
  creates nor rotates such a path.
- **Which logs appsvc manages:** only `{cron_log}` of jobs whose `cmd` uses
  it (checked before expansion) and that are not `absent`. A `logdir` no such
  job references creates and rotates nothing.
- **Log directory:** each such job's `logdir`, created if missing (parents
  too), owned by the job's user (`cron.jobs.<key>.user`, default the instance
  user) and its primary group, mode 755. Not group-writable: logrotate
  refuses to rotate in a directory writable by a non-root group or world
  ("insecure permissions") without `su`. Same rules as the pool/vhost log
  dirs: an existing directory is never touched, a directory a `dirs` entry
  declares is left to `dirs`. Two jobs sharing a logdir with different users
  fail the render (one directory, two owners). Whether the job's user can
  write into an existing directory is the operator's concern.
- **Rotation: one literal path per job**, not `<logdir>/*.log`. A glob also
  catches foreign files (an app's own logs already rotated elsewhere:
  logrotate aborts on a file listed twice) and needs glob-vs-path conflict
  checks. Literal paths go through the existing checks: `logrotate.skip`,
  duplicates within the instance (`logrotate_plan`) and host-wide
  (`check_web_ownership`, "logrotate path"). Stanza in the instance's
  `/etc/logrotate.d/appsvc-<name>`, no `postrotate` (a cron job reopens its
  log every run), `create <mode> <job user> <job group>`.
- **Removed job:** its log stays on disk, no longer rotated. Same as a
  removed pool or vhost; documented, not handled.

## Steps

- [ ] `compat.py`: recognise the flat `cron: {<key>: {schedule, cmd, ...}}`
      shape (a value with `schedule`/`cmd`/`absent` directly under `cron`)
      and point at `cron.jobs`. CHANGELOG entry for the anchor.
- [ ] `blocks/cron.py` (`normalize_cron`): `CRON_KEYS` gains `logdir`;
      top-level keys `manage`, `defaults`, `jobs`; merge `defaults` under
      each job; fill `{cron}`, `{cron_name}`, `{cron_log}`; fail on
      `{cron_log}` without `logdir`. Return per job also `log`
      (path | None) and its user/group.
- [ ] `lib/core.py`: reserve `cron`, `cron_name`, `cron_log` in `vars`.
- [ ] Log dirs: the cron logdirs go through the log-dirs step
      (`blocks/dirs.py:log_dirs`), which today runs only with `php_fpm` /
      `nginx` and always creates as the instance user. Needs a per-path owner
      and to run with `cron` too; each cron state requires its logdir's ref.
      Fail on two owners for one logdir.
- [ ] Rotation: `logrotate_plan` takes the cron logs; `web_plan` needs them
      when `logrotate` runs alone (as it already does for pools/vhosts).
      Stanzas carry their own `create` owner (today one `create` from the
      instance user for the whole file).
- [ ] `defaults.yaml`: as in Shape.
- [ ] `pillar.example`, docs/usage/blocks.md (`cron` and `logrotate` rows),
      docs/usage/placeholders.md,
      the `manage` section's list of list blocks.
- [ ] Tests: shape and compat, placeholders, missing `logdir`, logdir owner
      conflict, absent jobs ignored, rotation stanza and owner, host-wide
      duplicate (two instances, same logdir and key), `logrotate.skip`.
      Golden snapshots regenerate for the cron fixtures.
- [ ] Verify on a dev host: a job writes `{cron_log}`, `logrotate -d` on the
      file passes before the first run (`missingok`), a forced rotation
      (`logrotate -f`) recreates the file as the job's user.
