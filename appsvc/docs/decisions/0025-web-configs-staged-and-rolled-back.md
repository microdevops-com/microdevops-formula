# 0025. Web configs are staged, swapped in, tested and rolled back on failure

- Status: accepted, 2026-12-05
- Where: `files/scripts/appsvc_activate/appsvc_activate.py`, `blocks/script.py` (`activate_staged`), `blocks/nginx_vhost.py`, `blocks/php_fpm.py`
- Fixes: a finding of an earlier external review, not kept in the repo; the
  defect is described under Context

## Context

`nginx_vhost` and `php_fpm` wrote the live config (`file.managed`, plus
`file.symlink` into `sites-enabled` for nginx), then ran `nginx -t && nginx -s
reload` / `php-fpm<v> -t && systemctl reload php<v>-fpm` with `onchanges` on
those files.

- A config that fails the test stays live on disk. The running daemon keeps its
  old config, but the next reload by anyone fails, and after a reboot
  nginx/php-fpm does not start: every site on the host is down.
- A second identical apply sees no file change, so `onchanges` does not fire:
  the apply succeeds while the broken config sits there. The same holds for a
  reload that failed after a passing test.

## Decision

Per vhost and per pool:

1. `file.managed` renders the config to a staging path, `/etc/appsvc/staged` +
   the live path (`root:root`, `644`, `makedirs`). Nothing reads it, so writing
   it can break nothing. It keeps the old state id (`<prefix>_nginx_<key>_vhost`,
   `<prefix>_php_fpm_<key>`): the staged file is what "changed" means.
2. The `appsvc-activate` helper (`cmd.script`, stateful, like `appsvc-unit`)
   always runs and decides itself, with `--staged S --live L [--link E] --test
   CMD --reload CMD [--dry-run]`:
   - live bytes equal staged bytes and the link (if any) is a symlink to L:
     `changed: false`, no test, no reload;
   - otherwise it runs `--test` once on the current config (the pre-check,
     added 2026-12-07, see below), remembers the old bytes (or "absent"),
     writes the staged
     bytes to L atomically (temp file, `644`, `root:root`, `os.replace`),
     creates the link if missing (an existing `E` that is not that symlink
     fails the run before anything is touched), runs `--test`, then
     `--reload` (both via `/bin/sh -c`);
   - a failing test or reload restores the old bytes (L is removed if it was
     absent), removes a link this run created, and fails with the command
     output in the comment. No reload after a restore: the daemon still runs the
     old config. The next apply finds live != staged and tries again. Any
     other error once L may have been written (an exception, an interrupt)
     restores the same way, so a run never leaves an untested L that the next
     run would take as up to date. A restore that fails itself is reported
     as such. Command output is decoded with replacement, so non-UTF-8 bytes
     cannot raise, and nginx's `[warn]` lines are dropped from it (they
     would fill the trimmed output and hide the error);
   - `--dry-run` (`test=True`) reports "would activate" or "up to date" and
     touches and runs nothing.
3. **Pre-check** (2026-12-07): a failing pre-check does not stop the run.
   If the test of the new config fails too, the error says the config
   already failed before this change and shows both outputs, so a failure
   that another vhost, a missing cert or a hand edit caused is not blamed on
   this file. If the new config passes, it is activated and the comment says
   it fixed a failure that was there before. `--dry-run` still runs nothing.
4. The activation state requires the staged file plus what gates going live
   (log directories, htpasswd, ACME issuance), not the rendering.

`php_fpm` pools with `reload: false` keep the test but pass `--reload true`: the
file goes live and is validated, nothing is reloaded (as before).

## Rejected alternatives

- **A pending marker retried until the reload succeeds** (as `appsvc-unit` does
  for restarts): fixes the forgotten reload but leaves an invalid config live,
  so a reboot still takes nginx down.
- **Salt's `check_cmd` on `file.managed`:** tests the temp file alone, and
  `nginx -t` cannot validate a lone vhost outside the full config.
- **Validating in a copy of the whole config tree:** more code, and it does not
  prove the live tree.
- **`onchanges` / `unless: cmp` on the activation:** the helper deciding itself
  also covers the link and reports correctly under `test=True`.

- **Stopping untouched when the pre-check fails:** blames nothing wrongly,
  but a broken live file that the new config would fix (a cert that went
  missing, a path that moved) could then never be fixed by appsvc, only by
  hand.

## Consequences

- One more test run per activation (the pre-check); none for an up-to-date
  file.

- Per-file test and reload: a few extra reloads when several configs change at
  once (before, one per instance for nginx, one per version for php-fpm).
- A staging copy of every config lives under `/etc/appsvc/staged`.
- Breaking for outside requisites on the removed state ids (see CHANGELOG).
- The pattern is reusable by other config blocks (`activate_staged`).
- Removing a vhost or pool from pillar still leaves its files (out of scope).

## Amendment (2026-12-10): a persistent activation record

Review #1 (H6, M13) found two ways live == staged was not proof of a
finished activation: a run killed (or a host restart) between the live write
and the reload, and a pool whose `reload: false` became `true` (bytes
unchanged, the real reload never ran). The helper now keeps one record per
live file in `/var/lib/appsvc/activate/` (persistent, unlike `/run`):
`pending` before the first write, `{sha256, reload}` after the reload, kept
pending on any failure. Up to date needs equal bytes *and* a done record for
those bytes with this reload command.

- A missing record (the first run of this version) is written as done
  without a reload: an upgrade must not reload every site and pool. The
  narrow cost: a pool switched `reload: false` -> `true` in the same apply as
  the upgrade is not reloaded.
- Rejected: a marker next to the live file (`pool.d` and `sites-available`
  are read by the daemons' include globs and by operators); a record in
  `/run` (lost on exactly the restart H6 is about).
