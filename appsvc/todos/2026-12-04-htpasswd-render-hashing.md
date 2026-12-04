# `auth_basic`: hash at render, manage the whole htpasswd file

Status: plan, not started. Discussed 2026-12-04. Prototype checked (see
"Verified").

## Problem

- `nginx.vhosts.<k>.auth_basic` runs one `webutil.user_exists` per user:
  - it only adds and updates users;
  - a user removed from pillar stays in the file on the server.
- `webutil` needs the `htpasswd` binary (apache2-utils) on the target. We don't
  want to install it.
- The `htpasswd` dependency also forced a workaround in
  `blocks/nginx_vhost.sls`: `StateFactory("webutil")`. pyobjects only injects
  factories for state modules that load on the rendering host (the salt-ssh
  container).
- Plaintext passwords are sent to the target, because `webutil` hashes them
  there.

## Decision

Hash at render time in pure Python, and manage each vhost's htpasswd file with
one `file.managed` holding its full contents.

- **Removal:** a user removed from pillar disappears from the file.
- **Dependencies:** none on the target. No `htpasswd`, no `webutil`, and the
  `StateFactory` workaround goes away.
- **Plaintext passwords stay on the master.** Only the hashes travel.

### Algorithm: SHA-512-crypt (`$6$`)

- **How nginx checks passwords:** nginx implements only apr1 and the RFC 2307
  `{SCHEME}` formats itself. Every other hash goes to the system's `crypt()`
  (glibc / libxcrypt), and `$6$` has been in glibc since 2.7. The nginx docs
  list this as "encrypted with the crypt() function"; `openssl passwd -6`
  produces exactly this format.
- **Python's own `crypt` module is out:** it is deprecated and was removed in
  3.13. The render also runs in the salt-ssh container's Python, not on the
  target. So the code is our own: `hashlib` only.
- **Rejected:**
  - `$apr1$` (what `htpasswd` makes): MD5 based, no gain over `$6$`.
  - `{SSHA}`: one round of SHA-1, weak if the file leaks.
  - bcrypt: about 1000 lines of Blowfish tables, and older glibc can't check
    it.
- **Rounds: the default 5000, not configurable in v1.** nginx checks the hash
  on every request, in the worker, so more rounds cost CPU per request.
  5000 rounds take about 4.5 ms in Python at render, and less in C in nginx.

### Deterministic salt

- **Why:** a random salt changes the hash, and so the file, on every render.
  Every apply would then report a change.
- **How:** the salt is derived from `htpasswd_file` + `username`. It is
  unique per site and user, which is all a salt is for. It is stored in
  clear text in the file anyway.
- **Never derive the salt from the password.** The salt is stored as-is, so a
  salt derived from the password would publish a fast unsalted hash of it.
- **Rejected:** reading the existing hash on the target and keeping it if it
  still matches. That needs logic running on the target, because the render
  happens on the master: more code for no gain.

## Code (prototype, tested)

Goes into `lib/web.py` (or a small `lib/htpasswd.py`). Pure Python, no Salt
imports, like the rest of `lib/`.

```python
import hashlib

_B64 = "./0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
_PERM = ((0, 21, 42), (22, 43, 1), (44, 2, 23), (3, 24, 45), (25, 46, 4), (47, 5, 26),
         (6, 27, 48), (28, 49, 7), (50, 8, 29), (9, 30, 51), (31, 52, 10), (53, 11, 32),
         (12, 33, 54), (34, 55, 13), (56, 14, 35), (15, 36, 57), (37, 58, 16), (59, 17, 38),
         (18, 39, 60), (40, 61, 19), (62, 20, 41))


def _b64(value, n):
    out = ""
    for _ in range(n):
        out += _B64[value & 0x3f]
        value >>= 6
    return out


def sha512_crypt(password, salt, rounds=5000):
    """crypt(3) SHA-512 ($6$), per Drepper's spec. salt: up to 16 chars of _B64."""
    p, s = password.encode(), salt[:16].encode()
    b = hashlib.sha512(p + s + p).digest()
    a = hashlib.sha512(p + s)
    a.update((b * (len(p) // 64 + 1))[:len(p)])
    i = len(p)
    while i:
        a.update(b if i & 1 else p)
        i >>= 1
    a = a.digest()
    dp = hashlib.sha512(p * len(p)).digest()
    pb = (dp * (len(p) // 64 + 1))[:len(p)]
    ds = hashlib.sha512(s * (16 + a[0])).digest()
    sb = (ds * (len(s) // 64 + 1))[:len(s)]
    for r in range(rounds):
        c = hashlib.sha512()
        c.update(pb if r & 1 else a)
        if r % 3:
            c.update(sb)
        if r % 7:
            c.update(pb)
        c.update(a if r & 1 else pb)
        a = c.digest()
    out = "".join(_b64((a[x] << 16) | (a[y] << 8) | a[z], 4) for x, y, z in _PERM)
    out += _b64(a[63], 2)
    prefix = "$6$" if rounds == 5000 else "$6$rounds={}$".format(rounds)
    return prefix + salt[:16] + "$" + out


def htpasswd_salt(htpasswd_file, username):
    """Deterministic per (file, user) salt: same input, same hash, so the file
    only changes when a password or the user list changes. Never derive it from
    the password: the salt is stored in clear text."""
    digest = hashlib.sha256("{}:{}".format(htpasswd_file, username).encode()).digest()
    return "".join(_B64[b & 0x3f] for b in digest[:16])


def htpasswd_contents(htpasswd_file, auth_basic):
    """Full file contents for one vhost: one `user:$6$...` line per entry,
    in pillar order."""
    return "".join("{}:{}\n".format(a["username"], sha512_crypt(a["password"], htpasswd_salt(htpasswd_file, a["username"])))
                   for a in auth_basic)
```

Block side (`blocks/nginx_vhost.sls`), replacing the `Webutil.user_exists`
loop:

```python
for vhost in vhosts:
    ...
    if vhost["auth_basic"]:
        File.managed(vid + "_htpasswd",
                     name=vhost["htpasswd_file"],
                     contents=htpasswd_contents(vhost["htpasswd_file"], vhost["auth_basic"]),
                     user="root", group="www-data", mode="0640",
                     show_changes=False,
                     require=[File(auth_dir)])
        vhost_requires.append(File(vid + "_htpasswd"))
```

No nginx reload is needed: nginx reads the htpasswd file on every request.

## Validation to add (`lib/web.py`, render time)

- **Usernames:**
  - a duplicate within one vhost fails;
  - one containing `:` or a newline fails (it would corrupt the file).
- **`password`:** must be a non-empty string.
- **Removal:** the last user removed (`auth_basic: []` or the key dropped)
  leaves the old file in place, and the vhost stops referencing it. Decide:
  - remove the file (`file.absent` for the known path), or
  - leave it, matching the "dropping an entry leaves it in place" rule
    elsewhere.

  Prefer `file.absent`: the path is appsvc-owned and derived from the vhost
  name.

## Verified

- **Implementation:** matches Drepper's SHA-crypt spec test vectors (default
  rounds and `rounds=10000`), and `openssl passwd -6 -salt ...` for 50 random
  passwords of 0-90 characters.
- **Salt derivation:** the same input gives the same file; the output
  matches `openssl passwd -6` with the derived salt.
- **nginx:** accepts a `$6$` line from this code: checked by the operator on
  [static-nginx](https://github.com/vvrein/static-nginx) and on Ubuntu 16.04.

## Migration (CHANGELOG)

- **First apply:** every existing htpasswd file is rewritten once (apr1
  becomes `$6$`). Passwords stay the same.
- **Users added by hand are removed.** That is intended, and it must be
  stated in the CHANGELOG.
- **Mode:** `0640 root:www-data`. Check what the files have today; webutil
  created them with its own defaults.

## Not in v1

- **Pre-hashed passwords:** a `password_hash` key in pillar. Add it when a
  real case needs it.
- **Configurable rounds.**

## Steps

1. `lib/`:
   - `sha512_crypt`, `htpasswd_salt`, `htpasswd_contents`;
   - tests: spec vectors, determinism, duplicate / `:` validation.
2. `blocks/nginx_vhost.sls`:
   - `file.managed` per vhost, replacing the webutil loop;
   - drop `StateFactory("webutil")`;
   - `file.absent` when `auth_basic` becomes empty (if decided).
3. Docs: pillar.example (unchanged keys, note the behaviour), readme,
   CHANGELOG (migration notes above).
4. Apply on a dev host with an existing apr1 file; check the diff and a
   `curl -u` login.
