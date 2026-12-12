# vim: set ft=python:

from salt://appsvc/lib/core.py import block_settings, check_map_key, dir_perms, flag, user_home, user_owner

import shlex


SSH_KEYS = ("keys", "authorized_keys", "config", "known_hosts")
KNOWN_HOSTS_KEYS = ("hosts", "config", "timeout")

def parse_known_host(entry):
    """Parse an `ssh.known_hosts.hosts` entry "host[:port[:enc[:key]]]" into
    (host, port, enc, key). port is an int (default 22), enc defaults to
    ssh-ed25519, key to None (ssh-keyscan fetches it).

    The int matters: Salt's ssh_known_hosts writes "[host]:port" whenever
    port != 22, so a string "22" produced an entry OpenSSH never matches for
    the default port ("Host key verification failed")."""
    parts = str(entry).split(":")
    if len(parts) > 4 or not parts[0]:
        raise ValueError("ssh.known_hosts entry {!r} is not host[:port[:enc[:key]]]".format(entry))
    host = parts[0]
    try:
        port = int(parts[1]) if len(parts) > 1 and parts[1] else 22
    except ValueError:
        raise ValueError("ssh.known_hosts entry {!r}: port {!r} is not a number".format(entry, parts[1]))
    enc = parts[2] if len(parts) > 2 and parts[2] else "ssh-ed25519"
    key = parts[3] if len(parts) > 3 and parts[3] else None
    return host, port, enc, key


def _manage_user(plan, prefix, user):
    sid = "_".join(prefix + ["user"])
    name, group = user_owner(user)
    home = user_home(user)

    plan.add("group.present", sid + "_group", name=group)

    user_kwargs = {key: value for key, value in user.items() if key not in ("manage", "name", "group", "groups")}
    user_kwargs.setdefault("home", home)
    user_kwargs.setdefault("password", "!")
    user_kwargs.setdefault("enforce_password", False)
    extra_groups = user.get("groups")
    if extra_groups is None:
        extra_groups = []
    elif not isinstance(extra_groups, list) or not all(isinstance(g, str) and g for g in extra_groups):
        raise ValueError("user.groups: must be a list of group names, got {!r}".format(extra_groups))
    user_kwargs["groups"] = [group] + [g for g in extra_groups if g != group]

    require = [("group", sid + "_group")]
    if "gid" not in user_kwargs:
        # Preserve the primary group of existing accounts unless pillar manages their GID.
        create_id = sid + "_create"
        plan.add("user.present", create_id, name=name, require=require,
                 **dict(user_kwargs, gid=group, unless="id -u -- " + shlex.quote(name)))
        require = [("user", create_id)]
    plan.add("user.present", sid, name=name, require=require, **user_kwargs)

    return name, group, home


def pubkey_write(key_path):
    """Derive `<key>.pub` from the private key. Through a temp file, so a
    failing ssh-keygen never truncates a good public key."""
    key, pub, tmp = (shlex.quote(p) for p in (key_path, key_path + ".pub", key_path + ".pub.tmp"))
    return "ssh-keygen -y -f {} > {} && mv {} {}".format(key, tmp, tmp, pub)


def pubkey_matches(key_path):
    """True (exit 0) when `<key>.pub` holds the public half of the private key:
    the `type base64` fields compared, the comment ignored. Missing, empty or
    stale after a key rotation -> false, so the key is derived again. A key
    ssh-keygen can't read (e.g. passphrase-protected) derives nothing and
    never matches: the write then fails loud."""
    key, pub = shlex.quote(key_path), shlex.quote(key_path + ".pub")
    return ("derived=$(ssh-keygen -y -f {} | cut -d' ' -f1,2) && [ -n \"$derived\" ] && "
            "[ \"$derived\" = \"$(cut -d' ' -f1,2 {} 2>/dev/null)\" ]".format(key, pub))


def _manage_ssh(plan, prefix, ssh, name, group, home):
    sid = "_".join(prefix + ["ssh"])
    ssh_dir = home.rstrip("/") + "/.ssh"
    user_id = "_".join(prefix + ["user"])

    # What a git checkout over SSH uses: the dir, private keys, config and
    # known_hosts (not authorized_keys, not the derived .pub).
    refs = [plan.add("file.directory", sid + "_dir", name=ssh_dir, user=name, group=group, mode="700",
                     require=[("user", user_id)])]

    keys = ssh.get("keys")
    if keys is not None and not isinstance(keys, dict):
        raise ValueError("ssh.keys: must be a keyed map, got {!r}".format(keys))
    for key_name, key in (keys or {}).items():
        check_map_key("ssh.keys", key_name)   # the file name under ~/.ssh
        key_path = ssh_dir + "/" + key_name

        refs.append(plan.add("file.managed", sid + "_key_" + key_name, name=key_path, user=name, group=group,
                             mode="600", contents=key, show_changes=False,   # a private key: no diff
                             require=[("file", sid + "_dir")]))
        plan.add("cmd.run", sid + "_pubkey_" + key_name,
                 name=pubkey_write(key_path), cwd=ssh_dir, runas=name,
                 unless=pubkey_matches(key_path),
                 require=[("file", sid + "_key_" + key_name)])

    if ssh.get("authorized_keys") is not None:
        auth_keys = ssh["authorized_keys"]
        if not isinstance(auth_keys, list) or not all(isinstance(k, str) for k in auth_keys):
            raise ValueError("ssh.authorized_keys: must be a list of strings, got {!r}".format(auth_keys))
        plan.add("file.managed", sid + "_authorized_keys",
                 name=ssh_dir + "/authorized_keys",
                 user=name, group=group, mode="600",
                 contents="\n".join(auth_keys),
                 require=[("file", sid + "_dir")])

    if ssh.get("config") is not None:
        if not isinstance(ssh["config"], str):
            raise ValueError("ssh.config: must be a string, got {!r}".format(ssh["config"]))
        refs.append(plan.add("file.managed", sid + "_config",
                             name=ssh_dir + "/config",
                             user=name, group=group, mode="600",
                             contents=ssh["config"],
                             require=[("file", sid + "_dir")]))

    if ssh.get("known_hosts") is not None:
        known = ssh["known_hosts"]
        timeout = known.get("timeout", 5)
        config = known.get("config", ssh_dir + "/known_hosts")
        hosts = known.get("hosts")
        if hosts is not None and not isinstance(hosts, list):
            raise ValueError("ssh.known_hosts.hosts: must be a list, got {!r}".format(hosts))

        for entry in hosts or []:
            host, port, enc, key = parse_known_host(entry)

            refs.append(plan.add("ssh_known_hosts.present", sid + "_known_{}_{}_{}".format(host, port, enc),
                                 name=host, port=port, enc=enc, key=key, config=config,
                                 user=name, hash_known_hosts=False, timeout=timeout,
                                 require=[("file", sid + "_dir")]))
    return refs


def user_and_ssh(plan, prefix, settings):
    """Manage the service's system user/group and (optionally) its SSH
    identity. A no-op unless `user.manage` is true - appsvc instances that run
    as root or an externally-managed user simply omit/disable this block.

    Returns (account refs, ssh refs): the user and its home, for whatever is
    owned by or runs as the account; the SSH identity a checkout uses."""

    user = settings.get("user")
    if user is None:
        user = {}
    elif not isinstance(user, dict):
        raise ValueError("user: must be a mapping, got {!r}".format(user))
    where = "instance {}: ssh".format(prefix[-1])
    ssh = block_settings(settings.get("ssh"), where, SSH_KEYS)
    if ssh.get("known_hosts") is not None:
        block_settings(ssh["known_hosts"], where + ".known_hosts", KNOWN_HOSTS_KEYS)

    if not flag(user, "manage", False, "user"):
        return [], []

    name, group, home = _manage_user(plan, prefix, user)
    refs = [("user", "_".join(prefix + ["user"]))]

    # user.home: {group, mode} - the home itself, never recursive. useradd
    # only sets a mode on creation (from login.defs); this keeps it enforced.
    entry = dir_perms(settings).get("home")
    if entry:
        kwargs = dict(name=entry["name"], user=entry["user"], group=entry["group"],
                      makedirs=True, require=list(refs))
        if entry.get("mode"):
            kwargs["mode"] = entry["mode"]
        home_id = "_".join(prefix + ["user", "home"])
        plan.add("file.directory", home_id, **kwargs)
        refs.append(("file", home_id))

    ssh_refs = _manage_ssh(plan, prefix, ssh, name, group, home) if ssh else []
    return refs, ssh_refs
