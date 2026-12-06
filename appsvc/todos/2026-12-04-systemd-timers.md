# `systemd.jobs`: timer-driven services

Status: plan, not started. Discussed 2026-12-04.

## Goal

Run an instance's periodic jobs as systemd timers: a `.service` plus a
`.timer`, both managed by appsvc. Timers are an alternative to the `cron`
block, with these advantages:

- **No overlap:** a timer doesn't start its service while the previous run is
  still going.
- **Logs:** every run is in the journal.
- **Catch-up:** `Persistent=` runs a job that was missed while the host was
  down.
- **Jitter:** `RandomizedDelaySec=` spreads the runs out.
- **Failure state:** a failed run is visible in `systemctl --failed`.

## Shape: a separate keyed map, service and timer coupled

```yaml
systemd:
  jobs:
    disc_cleaner:
      Timer:
        OnCalendar: minutely
        RandomizedDelaySec: 30s
      Service:
        ExecStart: "{install_dir}/bin/disc_cleaner"
```

renders `appsvc_<name>_disc_cleaner.service` and
`appsvc_<name>_disc_cleaner.timer`:

```ini
# .service
[Unit]
Description=appsvc: <type> (<name>) disc_cleaner

[Service]
Type=oneshot
TimeoutStartSec=...
ExecStart=...

# .timer
[Unit]
Description=appsvc: <type> (<name>) disc_cleaner

[Timer]
OnCalendar=minutely
RandomizedDelaySec=30s

[Install]
WantedBy=timers.target
```

- **Keys per entry:** `name`, `scope`, `delete`, `Unit`, `Service`, `Timer`.
  Unknown keys fail loud.
- **Sections:**
  - `Unit` and `Service` go into the `.service`.
  - `Timer` goes into the `.timer`.
  - The timer's `[Unit]` gets only the service's `Description`.
  - The timer's `[Install]` is fixed: `WantedBy=timers.target`.
- **Same name for both files**, so the timer needs no `Unit=` line.
- **Own defaults:** `systemd.job_defaults` is merged under every entry. It is
  separate from `systemd.defaults`, so jobs don't inherit service settings:

  ```yaml
  systemd:
    job_defaults:
      name: "appsvc_{name}_{unit}"
      Unit:
        Description: "appsvc: {type} ({name}) {unit}"
      Service:
        Type: oneshot
        TimeoutStartSec: ...   # value TBD, see below
  ```

- **Placeholders:** `{unit}` and `{unit_name}` work as they do in
  `systemd.units`.
- **Filter:** block name, e.g. `systemd` (shared with units) or a separate
  `jobs`. Decide when implementing.

### Rejected: `systemd.units.<key>.Timer`

A timer-driven service needs nearly the opposite of what `systemd.units` does:

| | `systemd.units` | Timer-driven service |
| --- | --- | --- |
| Defaults | `Type=simple`, `Restart=on-failure`, `WantedBy=multi-user.target` | `Type=oneshot`, no `[Install]` (it would also run at boot) |
| On apply | enable + start | never start it (starting it runs the job) |
| Unit file changed | restart | `daemon-reload` only (a restart would run the job during the apply) |
| `settle` | fails if the unit exited | a oneshot always exits |

Option 1 would therefore branch on "has `Timer`" in planning, defaults and
reconcile. It would also need inherited defaults (`Install`, `Restart`) to be
unset, which the merge can't do.

### Rejected: free-standing `systemd.timers` pointing at any unit

- No real case for it:
  - starting a service that's already running does nothing;
  - "restart X nightly" is a job whose `ExecStart` is `systemctl restart X`.
- It would need extra checks: does the target unit exist, who owns it? The
  target service would still have to know it's timer-driven.
- `Timer.Unit` therefore fails loud in v1. Generalize on a second real case.

### Not in v1: editing the timer's `[Unit]` / `[Install]`

Nobody edits a timer's `[Install]`. In its `[Unit]`, `Description` is the only
key people touch. `Condition*=` belongs on the service: on the timer, a failed
condition stops the timer itself, which is a common mistake. If a real case
needs more, add a nested `timer: {Unit: ..., Install: ...}`.

## What operators edit (document in pillar.example)

- **`Timer`:**
  - `OnCalendar`: a string or a list. A list renders one line per item;
    `render_unit` already does this.
  - `OnBootSec`, `OnUnitActiveSec`, `OnUnitInactiveSec`: "every N after
    boot or after the last run".
  - `RandomizedDelaySec`, `FixedRandomDelay`.
  - `Persistent: true`: run a missed job after downtime. Works with
    `OnCalendar` only.
  - `AccuracySec`: the default is 1min, so sub-minute schedules need
    `AccuracySec=1s`.
- **`Service`:**
  - `ExecStart`, `User` / `Group`, `WorkingDirectory`, `Environment*`;
  - `Nice`, `IOSchedulingClass`;
  - the timeout.
- **`Unit`:** `Description`, `Condition*`, `OnFailure=` (alerting).

### Timeout

For `Type=oneshot` the start timeout is disabled by default. A hung run then
blocks every later run forever, because the timer won't start a service that
is still running. `job_defaults` sets an explicit `TimeoutStartSec`, or
`RuntimeMaxSec`. Pick the value, and which of the two, when implementing.

## Behaviour

- **Apply:**
  - render both files, then `daemon-reload`;
  - enable and start the `.timer`;
  - never start the `.service`.
- **Changes:**
  - timer file changed: restart the timer, which recomputes the next
    elapse;
  - service file changed: `daemon-reload` only; the next run uses the new
    file.
- **Health:** after apply, the timer is `active (waiting)`; otherwise the
  state fails. The service's run result is not checked: a failed last run is
  for monitoring, through `systemctl --failed` / `OnFailure=`, not for the
  apply.
- **Removal:** dropping an entry leaves both files in place, the same as
  units. `delete: true` stops and disables the timer and removes both files.
  A run in progress is left to finish.
- **Unit names:**
  - jobs share the name namespace with `systemd.units`, so the
    cross-instance name check covers both;
  - two entries can't resolve to the same name;
  - reserved distro names are rejected, as for units.
- **`scope: user`:**
  - works: `timers.target` exists in the user manager. Checked on Debian 12
    (systemd 252): `/usr/lib/systemd/user/timers.target` ships, and the user
    `basic.target` (required by `default.target`) has
    `Wants=timers.target`, so it is active in every user session. The
    timer's `WantedBy=timers.target` is the same in both scopes;
  - timers fire only while the user manager runs, so linger is needed, the
    same as user units, which `appsvc_unit` already handles;
  - user scope also has the same forbidden `Service` keys as units (`User`,
    `Group`, ...).

## Open questions

- Should `appsvc_unit` (mark / reconcile) learn a "timer" mode, or should jobs
  get their own small helper? Prefer extending `appsvc_unit` if the diff
  stays readable.
- Filter: does `block: systemd` cover jobs too, or is there a separate
  `jobs` name?
- Run once on change (`run_on_change: true`, e.g. for a cache warm-up after
  deploy)? Not in v1; `commands` covers it.
- `cron` vs `jobs`: write guidance for which to use. Should `cron` be
  deprecated eventually? Not decided; it depends on how much the fleet uses
  `cron`.

## Steps

1. WHITEPAPER.md section: shape, the rejected options, apply/change/delete
   rules.
2. `lib/systemd.py`:
   - jobs planning: key whitelist, `job_defaults` merge, name checks shared
     with units;
   - `Timer.Unit` rejected;
   - timer section rendering;
   - tests.
3. Block / helper: render files; enable+start the timer; restart on timer
   change, reload only on service change; health check; `delete`; tests.
4. Docs: pillar.example (every key, defaults, required/optional), readme
   block table, CHANGELOG.
5. Migrate one real job (the `disc_cleaner` timer) on a dev host; compare
   with the hand-written units.
