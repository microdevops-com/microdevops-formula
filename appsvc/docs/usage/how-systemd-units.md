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
| `_reconcile` | `appsvc-unit reconcile`: daemon-reload if needed, enable (or `reenable` when a restart is pending, so a changed `WantedBy=` gets its symlink), then `restart` (marker present, removed only after the unit settled healthy; a failed or unhealthy restart keeps it, so the next run restarts again) or `start` when inactive. After its own restart/start it watches the unit for `settle` seconds (`systemd.units.<key>.settle`, default 5 from `systemd.defaults`, 0..300) and **fails** if the unit failed, exited, restarted or is waiting to auto-restart, or is not `active` at the end (a oneshot may have exited successfully); the comment carries `systemctl status`. A unit found waiting to auto-restart (crash loop) fails without being touched. A service that dies later than `settle` is not caught. Requires every preparation state |

`delete: true` is one state, `_delete` (`appsvc-unit delete`: disable --now, remove the
file and marker, daemon-reload; nothing when the file is already gone). A masked unit
fails the run: unmask it by hand. `static`/`indirect` units are not enabled.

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
- `Install.WantedBy: default.target`: `multi-user.target` is rejected, with no automatic
  translation, so an instance relying on `defaults.yaml`'s value must override it;
- linger is enabled automatically (`loginctl enable-linger`) on `reconcile`, never by `delete`.
  `delete` acts on whether the user manager is running, not on linger: it stops and disables
  the unit through a running manager, and removes the file and its enablement links offline
  when the manager is down.

Unit names are unique per `(scope, user, name)`; distro-name checks are skipped for user units.
