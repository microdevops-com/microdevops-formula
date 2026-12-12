# 0024. `auth_basic` manages the whole htpasswd file, hashed at render

- Status: accepted, 2026-12-05
- Where: `blocks/nginx_vhost.py` (`sha512_crypt`, `htpasswd_salt`, `htpasswd_contents`), `lib/web.py` (validation)
- Fixes: two findings of an earlier external review, not kept in the repo; the
  defects are described under Context

## Context

- `auth_basic` ran one `webutil.user_exists` per user. It only added and
  updated users: a user removed from pillar kept access.
- `webutil` needs the `htpasswd` binary (apache2-utils) on the target, and its
  `__virtual__` forced a `StateFactory("webutil")` workaround because
  pyobjects injects factories only for modules that load on the rendering host.
- It sent plaintext passwords to the target, which hashed them there.

## Decision

Hash at render time in pure Python and manage each vhost's file with one
`file.managed` holding its full contents.

- **State:** `<prefix>_nginx_<key>_htpasswd`, `/etc/nginx/htpasswd/<name>`,
  `root:www-data`, `0640`, `show_changes: False`, requires the htpasswd
  directory. It is a requirement of the vhost file, not a reload trigger:
  nginx reads the file on every request.
- **Hash `$6$` (SHA-512-crypt).** nginx implements only apr1 and the RFC 2307
  `{SCHEME}` formats itself and hands everything else to the system `crypt()`,
  which has known `$6$` since glibc 2.7. The code is `hashlib` only, in the
  block (ADR 0022). Verified against Drepper's spec vectors, glibc `crypt()`
  and `openssl passwd -6`.
- **Rounds: fixed 5000**, the default. nginx checks on every request, so more
  rounds cost CPU per request.
- **Deterministic salt** from `htpasswd_file` + `username`, so the file does
  not change on every render. Never from the password: the salt is stored in
  clear text and would publish a fast unsalted hash of it.
- **Removal:** a vhost with an empty or missing `auth_basic` gets `file.absent`
  for `/etc/nginx/htpasswd/<vhost name>`. It requires the vhost's `_activate`
  state (so a failed activation that rolls back the old config does not lose
  the htpasswd file that config still reads), does not require the htpasswd
  directory (possibly unmanaged), is not required by the vhost (a failed
  removal must not block the site) and is not a reload trigger.
- **Validation (render time, `lib/web.py`):** duplicate username within a
  vhost; `:`, newline or carriage return in a username; a password that is not
  a non-empty string. Messages name the vhost key and username, never the
  password.

## Rejected alternatives

- **`$apr1$`** (what `htpasswd` makes): MD5 based, no gain over `$6$`.
- **`{SSHA}`:** one round of SHA-1, weak if the file leaks.
- **bcrypt:** about 1000 lines of Blowfish tables; older glibc cannot check it.
- **Python's `crypt` module:** deprecated, removed in 3.13, and it runs in the
  salt-ssh container, not on the target.
- **Keep the existing hash if it still matches:** needs logic on the target,
  while the render happens on the master.

## Consequences

- **Breaking, but no client used appsvc `auth_basic`.** The first apply
  rewrites each file once (apr1 becomes `$6$`, passwords unchanged). Users
  added by hand are removed.
- Plaintext passwords stay on the master; only hashes travel. No `htpasswd`
  binary and no `webutil` anywhere in code. This holds only if no other state
  carries the `auth_basic` list: the built-in vhost template gets just the
  fields it reads (`BUILTIN_TEMPLATE_FIELDS`), and the tests check that a
  password appears in no state's kwargs, also through a real Salt render.
- Removing a whole vhost from pillar still leaves its conf, symlink and
  htpasswd file behind (out of scope, as for every other appsvc resource).
- Not in v1: a `password_hash` pillar key for pre-hashed passwords, and
  configurable rounds. Add them when a real case needs them.
