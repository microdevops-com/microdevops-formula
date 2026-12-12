# Directory isolation

Several sites on one host, each with its own user: a compromised site runs as
its user and can read every other site's world-readable files (a fresh file is
`644`). Lock each site's **top** directory - the home, when everything of the
site lives under it - with `750 <user>:www-data`:

```yaml
user:
  manage: true
  name: helium
  home: {name: /var/www/helium, group: www-data, mode: "750"}
install_dir: /var/www/helium/app     # under the locked home: nothing more needed
```

The user owns it (ssh, sftp and `StrictModes` work: the group gets no write);
nginx (www-data) traverses it via the group; every other user is stopped at
the door, whatever the modes inside. An `install_dir` outside such a home
needs its own lock: `install_dir: {name: ..., group: www-data, mode: "750"}`. When
`install_dir` is the home itself, it takes the home's permissions.

The layers (defaults -> preset -> instance) merge these key by key, a plain
path counting as `{name: <path>}`. So a php-fpm preset can carry the policy and
the instance just the path:

```yaml
# preset                                         # instance
user: {home: {group: www-data, mode: "750"}}     user: {home: "/var/www/{name}"}
```

`mode: null` in a later layer drops the mode back to unmanaged. `group: null`
drops the group back to its default, the instance's `user.group`: appsvc
always manages the owner and group of an `install_dir`, and of a managed
home once it has a `user`, `group`, or `mode` (a home with none of those isn't
touched).

What still breaks it, so check:

- **A site user in `www-data`** (`user.group`, `user.gid` or `user.groups`):
  it can read every directory locked that way. The render fails for managed
  users, unless the lock belongs to their own instance. `user.gid` must be a
  group name, not a number. Not seen, so check on the host: users added to
  the group outside appsvc, and the primary group an existing account keeps
  when `user.gid` is omitted.
- **Anything running as www-data** reads every site: the distro's default
  php-fpm `www` pool, or a pool whose `user` is www-data.
- **nginx's path**: every directory down to a vhost's `root` must let www-data
  through (group www-data, or `o+x`). A `750 <user>:<user>` directory on that
  path gives 403s.

Without a mapping, appsvc leaves the directory mode unmanaged.
