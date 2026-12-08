# How vhost and pool configs go live: `appsvc-activate`

Plain Salt would write an nginx vhost or a php-fpm pool straight to its live
path, and test it afterwards. A broken file is then already live: the next
reload or restart of nginx or php-fpm, by anyone, fails for every site on the
host. appsvc never leaves an untested config live.

Per vhost (`nginx.vhosts.<key>`) and per pool (`php_fpm.pools.<key>`):

1. Salt renders the config to a staging path, `/etc/appsvc/staged/<live
   path>`. Nothing reads it there.
2. The `appsvc-activate` helper (state `<...>_<key>_activate`) compares the
   staged file with the live one (and, for a vhost, the `sites-enabled`
   link). Equal: no change, no test, no reload.
3. Otherwise it tests the **current** config first (`nginx -t`,
   `php-fpm<ver> -t`), copies the staged file live, creates the link, tests
   again and reloads (`nginx -s reload`, `systemctl reload php<ver>-fpm`;
   `reload: false` on a pool skips the reload).
4. A failing test or reload puts the old file back (or removes a new one and
   its link) and fails the state with the command's output. No reload after
   that: the daemon still runs the old config. The next apply tries again.

## Reading a failure

- If the config already failed before this change (another vhost, a missing
  certificate, a hand edit), the error says so and shows both test outputs,
  so the failure isn't blamed on this file.
- If the new config fixes such a failure, it goes live with a note.
- nginx's `[warn]` lines are dropped from the reported output.

## `test=True`

Reports "would activate" or "up to date". Nothing is run or touched, not even
the test.

## What gates going live

A vhost goes live only after its log directories, its htpasswd file and its
ACME certificate ([how-acme.md](how-acme.md)) are in place; a pool after its
log directories. Removing a vhost or pool from pillar doesn't delete its
file.

Why it works this way: [ADR 0025](../decisions/0025-web-configs-staged-and-rolled-back.md).
