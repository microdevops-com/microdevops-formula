# How broker resources are managed: `rabbitmq` and `appsvc-rabbitmq`

The `rabbitmq` block keeps a project's vhosts, users and permissions in its own
pillar, next to its code. RabbitMQ itself, its plugins and its admin account
come from elsewhere (the rabbitmq formula); appsvc talks to the management API.
Every key: [`pillar.example`](../../pillar.example).

```yaml
rabbitmq:
  defaults:
    api_url: http://127.0.0.1:15672
    api_user: admin
    api_password: "{pillar:rabbitmq:admin:password}"
  users:
    shop:
      password: "{{ secret('shop/prod/rabbitmq/shop/password') }}"
      tags: [management]
      vhosts:                          # creates each vhost and grants on it
        shop_orders: [".*", ".*", ".*"]
        shop_mail: [".*", ".*", ".*"]
      perms:                           # grants only
        events: ["^$", "^shop\\.", ".*"]
  vhosts:
    events:                            # declared, no user owns it
    legacy: {absent: true}
```

## Permissions

A permission is `[configure, write, read]`, the order `rabbitmqctl
set_permissions` uses; `""` denies. A user's `vhosts` create the vhost and
grant; `perms` only grant, and their vhost must be declared present on the
same endpoint by some instance on this minion (`/` too). A vhost that exists
only on the broker, or in another formula's pillar, doesn't count: move a
user to appsvc together with the vhosts it uses.

## Endpoints

`api_url`, `api_user` and `api_password` come from `defaults` or the entry
itself. An endpoint is its exact `api_url`, with an explicit port; one state
per endpoint, `appsvc_rabbitmq_<host>_<port>`. One URL can't have two logins,
two URLs can't share a host and port, and appsvc never manages its own login
(`api_user`). There is no endpoint default: a host without a broker gets none.

## One state per broker, before everything

All instances on the minion are merged first: the same user or vhost declared
twice is fine when the declarations agree, and fails the render (naming the
instances, never a password) when they don't. Then each endpoint gets one
state, placed before every instance's states, with **no requisites** either
way: whether an app needs its broker user before it starts is not something
appsvc can see. A broker that is down fails its own state and nothing else.

Filters: `name:`/`preset:` narrow what is sent to the broker (the checks
still see every instance), `block: rabbitmq` runs only these states.

## What the helper does

`appsvc-rabbitmq` gets the declared state on stdin and reads the broker once
(`GET /api/definitions`; on RabbitMQ 4 that's the only place the password
hashes are). It makes only the calls needed, in order: create vhosts, create
or update users, set permissions, delete absent users, delete absent vhosts.

- Passwords are compared against the stored SHA-256 hash, without logging
  in. A user stored with another algorithm (SHA-512, MD5) is rewritten once
  as SHA-256 and reported as rehashed; the password itself stays the same.
- Passwords are written as hashes, never in plaintext over the API.
- `test=True` makes the same read and reports the same changes, with no
  writes.

## Removing

Only additions and updates. A user, vhost or permission dropped from pillar
stays on the broker; `absent: true` deletes a user or a vhost (never `/`).
Deleting a vhost deletes its queues and messages. Permissions appsvc never
declared are never revoked.

## Secrets

Passwords travel on the state's stdin, never in its arguments or output.
They are still plaintext in Salt's rendered state data (`state.show_sls`, the
job cache), and they go through placeholder expansion like any other value.

Why it works this way: [ADR 0030](../decisions/0030-rabbitmq-block.md).
