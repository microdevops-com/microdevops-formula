# 0030. RabbitMQ resources: an independent block, one helper call per endpoint

- Status: accepted, 2026-12-09
- Where: `lib/rabbitmq.py`, `blocks/rabbitmq.py`, `files/scripts/appsvc_rabbitmq/appsvc_rabbitmq.py`, `lib/build.py`
- Plan and the full discussion: [todos/2026-12-03-mysql-rabbitmq-minion_target.md](../todos/2026-12-03-mysql-rabbitmq-minion_target.md)

## Context

A project's vhosts, users and permissions lived in the rabbitmq formula's
pillar: lists, replaced wholesale on merge, so every user of a host sat in
one file. Salt's `rabbitmq_*` states call `rabbitmqctl` once per resource; on
a 256-vhost host an apply took 20-30 minutes.

## Decision

- **Shape:** `rabbitmq.users.<u>` (`password`, `tags`, `vhosts`: create and
  grant, `perms`: grant only, `absent`) and `rabbitmq.vhosts.<v>` (null = present,
  `{absent: true}`). Permissions are `[configure, write, read]`. No implied
  names or default permissions. `rabbitmq.vhosts` stays a dict so creation
  options can be added later.
- **Endpoints:** `api_url`/`api_user`/`api_password` from `defaults` or the
  entry. An endpoint is its exact `api_url` (explicit port); one login per
  URL, one URL per host and port, and the `api_user` is never managed.
- **Merge across instances, structural checks only:** agreeing declarations
  merge, disagreeing ones fail naming the instances. Accounts and grants are
  compared separately. A grant needs a vhost declared present in appsvc on
  the same endpoint. Typos are deployed as written. appsvc doesn't look for
  the same resources managed elsewhere (other formulas, by hand).
- **Independent block:** one `cmd.script` per endpoint, before every
  instance, with no requisites in or out (WHITEPAPER §6). Whether an app
  needs its user before it starts is business logic.
- **Only additions and updates:** dropped means left alone, `absent: true`
  deletes, undeclared permissions are never revoked.
- **The helper** (stdlib only, no code shared with `rabbitmq_check`, which
  moves to its own repo): one `GET /api/definitions`, a full diff, then only
  the needed calls. Passwords are compared by recomputing the stored SHA-256
  hash and written as SHA-256 hashes; any other algorithm is rehashed once.

## Rejected

- **Salt's `rabbitmq_*` states:** one `rabbitmqctl` per resource, too slow.
- **Per-instance helper calls:** N full reads of the broker.
- **Requisites from the app's states to the broker state:** appsvc can't
  tell which instance needs which user (a reporting user, a shared vhost).
- **A check against the rabbitmq formula's pillar for double ownership:**
  appsvc would have to read and interpret another formula's pillar.
- **Login checks for the password** (RabbitMQ 4 hides `password_hash` from
  `/api/users`): a user without a management tag can't log in to the API, so
  it would be rewritten on every apply. `/api/definitions` still has the
  hash, on 3.x and 4.x.
- **Failing when a stored hash can't be compared:** the helper has the
  plaintext, so a rewrite always reaches the declared state.
- **Opaque password fields** (exempt from placeholders): no other block has
  them; that would be a cross-block change of its own.

## Consequences

- The admin login must be able to read `/api/definitions` (the
  `administrator` tag). That read also returns queues, exchanges and
  bindings, so it grows with the broker.
- A permission on a vhost declared only by a filtered-out instance isn't
  checked against the broker: if the vhost is missing, the broker refuses it
  and the state fails.
- Passwords are in Salt's rendered state data, like every appsvc secret.
- Measured on the 256-vhost host: the formula's state took ~2 minutes, the
  helper ~60 ms (the plan has the numbers). Open: the mysql block.
