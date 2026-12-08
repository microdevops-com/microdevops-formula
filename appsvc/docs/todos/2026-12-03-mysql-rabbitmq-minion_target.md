# mysql / rabbitmq resources in appsvc, and `only_on_minion`

Status: plan, not started. Discussed 2026-12-03.

## Goal

Keep every resource of a project in one pillar place: code, units, vhosts *and*
its RabbitMQ vhosts/users/permissions and MySQL databases/users/grants.

Today, those resources live in the server formulas' pillar:

- `rabbitmq:vhosts` / `rabbitmq:users` are lists. Salt replaces lists wholesale
  on pillar merge, so all of a host's users must sit in one file. The result is
  one monolithic per-host file per app (`pillar/app/mt-crm/<host>.sls` in one
  client repo, ~700 lines each, mixing bootstrap, nginx, php, redis, rabbitmq
  and the app).
- `pxc:users` / `pxc:databases` are keyed dicts. They merge across files, but a
  conflict (same user, two passwords) is silently won by the later file.

Salt has already merged the pillar by the time a formula reads it, so neither
formula can tell which project declared what. appsvc sees each instance's
declarations *before* merging, which is what makes collision detection
possible.

## Decisions

### Ownership and collisions

- Each instance declares its own resources. Before dispatching, appsvc merges
  them across instances, like `scrape_collect` / `check_unit_names`:
  - identical declarations from two instances are fine;
  - different ones (same user, other password/tags) fail the render and name
    both instances;
  - a grant/permission on a vhost or database nobody declares fails.
- One owner per resource: the render fails if an appsvc-declared user/vhost
  also appears in `pillar:rabbitmq:users|vhosts` or `pillar:pxc:users|databases`.
  Migrating a project out of the formula pillar is then one atomic step per
  resource.
- The checks live in `lib/` at render time, not in the helpers: a helper only
  sees one instance.

### Change semantics (same as cron / systemd `delete`)

- Only additions and updates. A resource dropped from pillar stays in place;
  `absent: true` removes it.
- v1 never revokes undeclared grants/permissions. Full reconciliation is where
  a bug turns into a prod outage.
- Passwords come only from `secret(...)` (Vault).
- New filter blocks (`rabbitmq`, `mysql`), so `block: rabbitmq` + `test=True`
  shows exactly what would change.

### Helpers, not Salt's built-in states

Salt's `rabbitmq_*` states call `rabbitmqctl` once *per resource*. One dev host
in another client repo has 256 vhosts plus many users; applying the rabbitmq
state there took 20-30 min, and is still slow after later fixes. pxc's states
are `cmd.run`s that re-run every time without checking whether anything exists.

So we write our own helpers, shaped like `appsvc_unit` / `appsvc_venv`:

- **Calls:** one call per instance; the helper reads the current state once,
  diffs it against the declared state and makes only the necessary calls.
- **Input on stdin:** the declared state as JSON, never on argv, which shows
  up in `ps` and in Salt job output.
- **Reporting:** `changes` name the resources and what changed
  (`password: changed`), never the values.
- **Salt contract:** stateful output, a real `test=True` dry run, and a
  non-zero exit on failure.

#### rabbitmq helper

- **Stdlib only** (`urllib`), like `rabbitmq_check`.
- **Shared code:** admin credentials (`pillar:rabbitmq:admin`) and endpoint
  discovery are the same as `rabbitmq_check.find_endpoint`. Share that code
  instead of copying it, which first needs a decision on how a `cmd.script`
  gets a second file: ship a package next to the script, or inline it at
  render.
- **Reads:** current state from `GET /api/vhosts`, `/api/users` and
  `/api/permissions`; 256 vhosts take seconds.
- **Password check without logging in:** `GET /api/users/<u>` returns
  `password_hash`. With `rabbit_password_hashing_sha256` that is
  base64(4-byte salt + sha256(salt + password)); recompute it with the stored
  salt and compare. No needless updates and no failed-auth noise in the
  broker log.
- **v1 scope:** vhosts, users (password, tags) and permissions. Topic
  permissions, policies and limits wait for a real instance that needs them.

#### mysql helper

- **Driver:** `python3-pymysql` (apt), not SQL strings fed to the `mysql` CLI.
  The driver escapes values; identifiers still need careful backtick escaping.
- **Connection:** local root through the unix socket. No admin password in
  appsvc pillar.
- **Password check depends on the auth plugin:**
  - `mysql_native_password`: compare `'*' + SHA1(SHA1(pw))` with
    `authentication_string`.
  - `caching_sha2_password` (MySQL 8 default): salted sha256-crypt.
    Recomputing it is possible but more code; the fallback is a test login.
  - Check which plugin our PXC hosts actually use first.
- **Grants:** parse `SHOW GRANTS FOR` into privilege sets per `db.*`, so
  "changed" is accurate. Re-running `GRANT` every time is idempotent but
  reports a change on every apply, which is pxc's problem today.
- **Galera:** users and grants replicate. Run on one node (see
  `only_on_minion`); concurrent DDL on several nodes can hit certification
  conflicts.

### Locality: `only_on_minion` (an instance gate, not a block gate)

Some apps have their database on a separate server. Rejected: a per-block or
per-resource placement key.

- **No room for the key:** keyed-map blocks (`cron`, `dirs`, `sources`,
  `config`, `commands`) have no free key name for it.
- **Every check would need to know about placement:** unit-name uniqueness,
  scrape collection (db1's vmagent must not collect the app's jobs),
  logrotate/log dirs, version resolution (db1 must not call GitHub for an
  `svc` it never fetches). A missed one fails silently.

Chosen: an instance-level gate, next to `when_pillar`. The project is split
into two instances **in the same pillar file**:

```yaml
appsvc:
  instances:
    shop_app:
      only_on_minion: web1.example.com
      ...
    shop_db:
      only_on_minion: db1.example.com
      mysql:
        users:
          shop: {password: "{{ secret('shop/prod/mysql/shop/password') }}", ...}
```

- **On any other minion** the instance is dropped before the merge, exactly
  like a failed `when_pillar`. Nothing downstream changes: unit checks,
  scrape, resolution and the filter only ever see the instances that apply
  here.
- **Value:** a string or a list of **exact** minion ids, compared with
  `grains:id`. No globs until a real case needs them.
- **One project, one file:** the file, not the instance, is the unit of "one
  project". A shared password is the same `secret()` reference in both
  instances.
- **PXC:** this also covers "apply on one Galera node only".
- **Not derivable:** the `user@host` of a grant needs the app host's address
  literally (or from a var). appsvc can't derive another minion's address.

Known gap: the project file must be in the pillar top of **both** minions. If
db1's top misses it, the database user is silently never created, and the app
host can't detect it. Fix at repo level: a check that renders the pillar for
every roster minion and asserts each `only_on_minion: X` instance appears in
X's pillar. It belongs next to `check_pillar.sh` / `.check_pillar_for_roster.sh`,
which are template-owned, so the change goes upstream. Follow-up; not blocking.

## Before writing code (verify on a dev host)

- [x] Does `cmd.script` pass `stdin` on our Salt version (`appsvc_unit` runs
      through `cmd.script`)? **Yes:** `cmd.run` and `cmd.script` both take a
      `stdin` argument in Salt 3006, 3007 and 3008, in the execution module and
      in the state. Salt drops stdin silently in two cases, so the helper's
      state must use neither:
      - `use_vt=True`: the VT terminal path never receives stdin.
      - `bg=True`: when Salt doesn't wait for the process, it sets stdin to
        `None`.

      A third trap: unless `stdin_raw_newlines=True`, Salt replaces every
      literal `\n` (backslash, n) in stdin with a real newline. That would break
      a JSON string holding an escaped newline. So the state passes
      `stdin_raw_newlines: True` (`salt/utils/timed_subprocess.py`, checked on
      3006.30).
- [ ] Which auth plugin do the PXC users use (`SELECT user, plugin FROM mysql.user`)?
- [ ] Do all brokers use `rabbit_password_hashing_sha256` (`GET /api/users`,
      field `hashing_algorithm`)?
- [ ] Inventory: which client repos declare rabbitmq/pxc users today, and in
      what shape (migration effort).

## Steps

1. Write a WHITEPAPER.md section: ownership rule, collisions, change semantics,
   `only_on_minion`, the pillar shape of the `rabbitmq` / `mysql` blocks.
2. `only_on_minion` gate in `init.sls` + `lib/core.py` (with tests).
3. rabbitmq: render-time merge/collision/ownership checks, helper script, block,
   filter name, docs (pillar.example, docs/usage/blocks.md, CHANGELOG).
4. Measure on the 256-vhost dev host against the formula's state.
5. mysql: the same, after the plugin check.
6. Upstream: the roster check for `only_on_minion` targeting.
