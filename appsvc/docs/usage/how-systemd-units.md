# How systemd units are managed: `appsvc-unit`

Plain Salt would manage a unit with `service.running` plus `watch`: a restart
is lost when the apply fails after the unit file changed, and the next apply
sees nothing to react to. appsvc records the pending restart on the host
instead and lets a helper act on it.

## Activation

Salt stages `files/scripts/appsvc_unit/appsvc_unit.py` in `/var/tmp` and runs it
with the rendered shebang. Each managed unit has three states:

| State ID (`<prefix>_systemd_<key>_...`) | What it does |
| --- | --- |
| `_unit` | the unit file (`File.managed`) |
| `_mark` | `appsvc-unit mark`: records "restart pending" in `/run/appsvc/...` when the unit file or any watched input changed (`onchanges_any`) |
| `_reconcile` | `appsvc-unit reconcile`: daemon-reload if needed, enable (or `reenable` when a restart is pending, so a changed `WantedBy=` gets its symlink), then `restart` (marker present, removed only after the unit settled healthy; a failed or unhealthy restart keeps it, so the next run restarts again) or `start` when inactive. After its own restart/start it watches the unit for `settle` seconds (`systemd.units.<key>.settle`, default 5 from `systemd.defaults`, 0..300) and **fails** if the unit failed, exited, restarted or is waiting to auto-restart, or is not `active` at the end (a oneshot may have exited successfully); the comment carries `systemctl status`. A unit found waiting to auto-restart (crash loop) fails without being touched; one found live but gone by the health check (it stopped in between, even cleanly) fails too. A service that dies later than `settle` is not caught. Requires every preparation state |

`delete: true` is one state, `_delete` (`appsvc-unit delete`: disable --now, remove the
file and marker, daemon-reload). Each leftover is handled on its own, so a run cut off
half-way is finished by the next: with the file already gone it still stops a unit the
manager has loaded from that path and daemon-reloads, and removes a left marker and
dangling enablement links. A unit of the same name loaded from another file (a
package's) is left alone. Nothing to do: no change. A masked unit
fails the run: unmask it by hand.

`Type: oneshot` needs `RemainAfterExit: "yes"`, or the render fails: reconcile starts any
unit that isn't active, so a oneshot that ends inactive would run again on every apply.
For a job that should run on a schedule, use cron (timer-driven jobs are planned in
[issue #13](https://github.com/vvrein/appsvc/issues/13)). `static`/`indirect` units are not enabled.

Salt's `stateful` mode parses the script's stdout, one JSON object (`{"changed": true|false, "comment": "..."}`);
step logs go to stderr. Under `test=True`, `_mark` shows *would mark restart pending* and
`_reconcile` shows what it would do on the current state (`--dry-run`: read-only queries only).
Its `status` subcommand (LoadState, ActiveState, UnitFileState, NeedDaemonReload, marker,
linger and systemd version) is for debugging from a formula checkout:
`python3 appsvc_unit.py [--user USER] status UNIT.service`.

## User units (`scope: user`)

`systemd.units.<key>.scope: user` (also allowed in `systemd.defaults`; default `system`)
puts the unit in `<user.home>/.config/systemd/user/` owned by the instance user and drives
it with `systemctl --user --machine=<user>@` as root. Requirements, each checked at render
or run time:

- systemd >= 248 on the host (`--machine=<user>@` arrived there); older hosts fail with
  exit code 2 naming the version (Debian 11 and Ubuntu 20.04 are EOL: upgrade the OS);
- a non-root `user.name`;
- no `Service.User` / `Service.Group` (meaningless in a user manager);
- `Install.WantedBy` naming a target of the user manager, usually `default.target`.
  `multi-user.target`, as the whole value or as a list item, fails the render, with no
  automatic translation, so an instance relying on `defaults.yaml`'s value must override
  it. Nothing else is checked: a space-separated string holding `multi-user.target`, or
  another system-only target, renders and the unit never starts at login or boot;
- linger is enabled automatically (`loginctl enable-linger`) on `reconcile`, never by `delete`.
  `delete` acts on whether the user manager is running, not on linger: it stops and disables
  the unit through a running manager, and removes the file and its enablement links offline
  when the manager is down.

Unit names are unique per `(scope, user, name)`; distro-name checks are skipped for user units.
