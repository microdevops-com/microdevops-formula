# 0010. Scope: services and applications (renamed binsvc -> appsvc)

- Status: accepted (moved from WHITEPAPER §10 on 2026-12-05; decided earlier)
- Where: whole formula

Originally
prebuilt-binary service management only, with PHP-FPM/LEMP left to `app/`.
Widened because real apps are multi-runtime (php-fpm + node, python + node,
+ docker, + a daemon) and `app/`'s one-type-per-app shape can't describe them
as one unit. The original warning still governs the *how*: app features are
sibling blocks (pools, sources, runtimes, and planned Docker support), never forced through the
binary-service `svc`/`systemd_unit` path. Agreed shape: below.

## Agreed shape (from TODO.md "decisions on record")

Supersedes the kickoff decision "service-mgmt of prebuilt binaries, NOT
app-mgmt; PHP-FPM/LEMP out of scope". Key-presence block dispatch can express a
multi-runtime app as one unit; `app.*`'s one-type-per-app shape can't.

- One instance = one unix user and everything it owns; `svc` stays optional
  (apps usually omit it).
- Every multi-valued app key is a **keyed map**, not a list (php pools, nginx
  vhosts, git sources, tools, cron): `merge` replaces lists wholesale, so only
  maps let a preset ship a default the pillar tweaks.
- **Portable:** no includes of / dependencies on other formulas.
  Installing nginx, php-fpm, docker is their own states' job; external
  contracts (the acme formula's `acme_local.sh` path) are documented, not imported.
- php-fpm: appsvc manages **pools only**, never PHP installation. Reload
  `php{ver}-fpm` only on pool changes (superseded in detail by ADR 0025:
  staged write + `appsvc-activate` test/reload/rollback).
- pyenv/nvm: per-user when `user.name` isn't root, global when it is.
- composer etc.: a generic `tools:` map of single-file downloads (implemented
  in `lib/runtimes.py` and `blocks/tools.py`, owned by the instance user), not
  per-tool blocks.
- Queue workers stay under supervisor (dozens of processes, numprocs).
  Superseded in part (0.2): an instance may run a few systemd units
  (`systemd.units`, e.g. a main daemon + a consumer); large numproc worker
  pools still belong to supervisor.
- No migration from `app.*` is planned; both live indefinitely.
