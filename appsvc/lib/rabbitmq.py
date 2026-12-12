"""appsvc lib/rabbitmq.py

The `rabbitmq` block: vhosts, users and permissions on a RabbitMQ broker,
declared per instance, merged across instances and applied once per
management API endpoint (blocks/rabbitmq.py, files/scripts/appsvc_rabbitmq).

Two steps, both pure Python with no Salt imports:

- `rabbitmq_plan(section, instance)` validates one instance's expanded
  `rabbitmq` settings and flattens them into declarations per endpoint;
- `rabbitmq_endpoints(plans, selected, blocks)` checks the declarations of
  every applicable instance against each other and returns the payload of
  each endpoint, from the selected instances only.

Errors name the pillar path and the instances, never a password.
"""

import re
import urllib.parse

from salt://appsvc/lib/core.py import _check_unknown_keys, block_settings, flag

ENDPOINT_KEYS = ("api_url", "api_user", "api_password")
RABBITMQ_KEYS = ("manage", "defaults", "users", "vhosts")
USER_KEYS = ("password", "tags", "vhosts", "perms", "absent") + ENDPOINT_KEYS
VHOST_KEYS = ("absent",) + ENDPOINT_KEYS
PERMISSION_FIELDS = ("configure", "write", "read")
_ID_UNSAFE = re.compile(r"[^A-Za-z0-9.-]")


def _name(path, key):
    """A user, vhost or permission map key: a non-empty string."""
    if isinstance(key, (bool, int, float)):
        raise ValueError("{}: invalid key {!r}, a YAML {} - quote it (\"{}\") so it is a name".format(
            path, key, type(key).__name__, key))
    if not isinstance(key, str) or not key:
        raise ValueError("{}: invalid key {!r} - a name must be a non-empty string".format(path, key))
    return key


def _mapping(path, value):
    """`value` as a dict (None is empty), else ValueError."""
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError("{} must be a mapping, got a {}".format(path, type(value).__name__))
    return value


def endpoint_id(url, stage=None):
    """The state ID of the endpoint `url` (already checked by _check_url).
    Qualified with `stage` when invoked from a stage SLS entrypoint
    (`appsvc.<stage>`) so applying several stage SLS files in one Salt run
    cannot emit duplicate state IDs for a shared broker."""
    parts = urllib.parse.urlsplit(url)
    prefix = "appsvc_rabbitmq_{}_".format(stage) if stage else "appsvc_rabbitmq_"
    return "{}{}_{}".format(prefix, _ID_UNSAFE.sub("_", parts.hostname.lower()), parts.port)


def _redacted(url):
    """`url` with any user name and password replaced: error text lands in
    Salt's output and logs."""
    scheme, sep, rest = url.partition("://")
    netloc, slash, tail = rest.partition("/")
    if "@" in netloc:
        netloc = "***@" + netloc.rpartition("@")[2]
    return scheme + sep + netloc + slash + tail


def _check_url(path, url):
    if not isinstance(url, str) or not url:
        raise ValueError("{}: api_url is required (a non-empty string), got {!r}".format(path, url))
    label = _redacted(url)
    try:
        parts = urllib.parse.urlsplit(url)
        port = parts.port
        host = parts.hostname
    except ValueError as exc:
        raise ValueError("{}: api_url {!r} is not a valid URL: {}".format(path, label, exc)) from None
    if "@" in parts.netloc:
        raise ValueError("{}: api_url {!r} must not hold a user name or password: use "
                         "api_user and api_password".format(path, label))
    if any(char.isspace() for char in url):
        raise ValueError("{}: api_url {!r} holds whitespace".format(path, label))
    if parts.scheme not in ("http", "https"):
        raise ValueError("{}: api_url {!r} must start with http:// or https://".format(path, label))
    if not host:
        raise ValueError("{}: api_url {!r} has no host name".format(path, label))
    if not port:
        raise ValueError("{}: api_url {!r} needs an explicit port (http://mq:15672, not http://mq): "
                         "the state ID is built from it".format(path, label))
    if "?" in url or "#" in url:
        raise ValueError("{}: api_url {!r} must not hold a query or a fragment".format(path, label))
    return url


def _endpoint(path, entry, defaults):
    """(url, user, password) of a users/vhosts entry: defaults under the entry."""
    values = {}
    for key in ENDPOINT_KEYS:
        value = entry[key] if key in entry else defaults.get(key)
        if not isinstance(value, str) or not value:
            raise ValueError("{}: {} is required (a non-empty string; set it on the entry or in "
                             "rabbitmq:defaults)".format(path, key))
        values[key] = value
    _check_url(path, values["api_url"])
    return values["api_url"], values["api_user"], values["api_password"]


def _triple(path, value):
    if not isinstance(value, list) or len(value) != 3 or not all(isinstance(item, str) for item in value):
        raise ValueError("{}: a permission must be a list of exactly three strings "
                         "[configure, write, read] (\"\" allowed), got {!r}".format(path, value))
    return tuple(value)


def _grants(path, value):
    """{vhost: triple} of a user's `vhosts` or `perms`."""
    result = {}
    for vhost, triple in _mapping(path, value).items():
        _name(path, vhost)
        result[vhost] = _triple("{}:{}".format(path, vhost), triple)
    return result


def rabbitmq_plan(section, instance):
    """Validate one instance's `rabbitmq` settings. Returns a list of
    endpoint dicts, one per distinct (api_url, api_user, api_password) used:

        {"url", "id", "api_user", "api_password", "instance",
         "vhosts": [(name, "present" | "absent")],
         "users": [(name, {"absent": True} |
                          {"absent": False, "password", "tags": sorted list})],
         "grants": [(user, vhost, (configure, write, read))]}

    [] when `rabbitmq.manage` is false or there are no entries. `instance`
    is recorded for the cross-instance checks. Raises ValueError naming the
    pillar path (rabbitmq:users:<user>:...)."""
    section = block_settings(section, "rabbitmq", RABBITMQ_KEYS)
    if not flag(section, "manage", True, "rabbitmq"):
        return []
    defaults = block_settings(section.get("defaults"), "rabbitmq:defaults", ENDPOINT_KEYS)
    users = _mapping("rabbitmq:users", section.get("users"))
    vhosts = _mapping("rabbitmq:vhosts", section.get("vhosts"))

    endpoints = {}

    def endpoint(path, entry):
        url, user, password = _endpoint(path, entry, defaults)
        key = (url, user, password)
        if key not in endpoints:
            endpoints[key] = {"url": url, "id": endpoint_id(url), "api_user": user, "api_password": password,
                              "instance": instance, "vhosts": [], "users": [], "grants": []}
        return endpoints[key], user

    for name, entry in users.items():
        _name("rabbitmq:users", name)
        path = "rabbitmq:users:{}".format(name)
        entry = _mapping(path, entry)
        _check_unknown_keys("rabbitmq:users", name, entry, USER_KEYS)
        target, api_user = endpoint(path, entry)
        absent = flag(entry, "absent", False, path)
        if name == api_user:
            raise ValueError("{}: the user is the api_user of its endpoint: appsvc does not manage the "
                             "login it uses (rotating or deleting it would lock the helper out)".format(path))
        if absent:
            extra = [key for key in ("password", "tags", "vhosts", "perms") if key in entry]
            if extra:
                raise ValueError("{}: absent: true cannot be combined with {}".format(path, ", ".join(extra)))
            target["users"].append((name, {"absent": True}))
            continue
        password = entry.get("password")
        if not isinstance(password, str) or not password:
            raise ValueError("{}: password is required (a non-empty string), got {}".format(
                path, "none" if password is None else type(password).__name__))
        tags = entry.get("tags", [])
        if not isinstance(tags, list) or not all(isinstance(tag, str) and tag for tag in tags):
            raise ValueError("{}: tags must be a list of non-empty strings, got {!r}".format(path, tags))
        own = _grants(path + ":vhosts", entry.get("vhosts"))
        perms = _grants(path + ":perms", entry.get("perms"))
        both = sorted(set(own) & set(perms))
        if both:
            raise ValueError("{}: vhost(s) {} in both vhosts and perms: one triple per grant".format(
                path, ", ".join(repr(vhost) for vhost in both)))
        target["users"].append((name, {"absent": False, "password": password, "tags": sorted(set(tags))}))
        for vhost, triple in own.items():
            target["vhosts"].append((vhost, "present"))
            target["grants"].append((name, vhost, triple))
        for vhost, triple in perms.items():
            target["grants"].append((name, vhost, triple))

    for name, entry in vhosts.items():
        _name("rabbitmq:vhosts", name)
        path = "rabbitmq:vhosts:{}".format(name)
        entry = _mapping(path, entry)
        _check_unknown_keys("rabbitmq:vhosts", name, entry, VHOST_KEYS)
        target, _ = endpoint(path, entry)
        absent = flag(entry, "absent", False, path)
        if absent and name == "/":
            raise ValueError("{}: the default vhost \"/\" cannot be absent".format(path))
        target["vhosts"].append((name, "absent" if absent else "present"))
    return list(endpoints.values())


def _who(instances):
    names = sorted(set(instances))
    return ("instance " if len(names) == 1 else "instances ") + ", ".join(names)


def rabbitmq_endpoints(plans, selected, blocks, stage=None):
    """Merge the endpoint dicts of every applicable instance (`plans`:
    {instance: rabbitmq_plan(...)}), fail on conflicts, and return the
    payload per endpoint, from the `selected` instances only:

        [{"id": state ID, "payload": {"api": {url, user, password},
          "vhosts": {name: "present" | "absent"}, "users": {name: {...}},
          "permissions": [{user, vhost, configure, write, read}]}}]

    sorted by state ID. Nothing when `blocks` is not None and lacks
    `rabbitmq`, and no endpoint whose selected payload is empty. A conflict
    names the instances (never a password) and is raised for every applicable
    instance, selected or not."""
    by_url = {}
    for endpoints in plans.values():
        for item in endpoints:
            by_url.setdefault(item["url"], []).append(item)

    # One state ID per URL.
    by_id = {}
    for url, items in by_url.items():
        by_id.setdefault(items[0]["id"], []).append(url)
    for state_id, urls in sorted(by_id.items()):
        if len(urls) > 1:
            raise ValueError("rabbitmq: api_urls {} share one host and port (state {}) - an endpoint is "
                             "its exact api_url, one per host and port: {}".format(
                                 " and ".join(repr(url) for url in sorted(urls)), state_id,
                                 "; ".join("{} declared by {}".format(url, _who(i["instance"] for i in by_url[url]))
                                           for url in sorted(urls))))

    result = []
    for url in sorted(by_url, key=lambda u: by_url[u][0]["id"]):
        items = by_url[url]
        where = "rabbitmq: endpoint {}".format(url)

        # One login per URL.
        logins = {(i["api_user"], i["api_password"]) for i in items}
        if len(logins) > 1:
            raise ValueError("{}: api_user or api_password differs between {}".format(
                where, _who(i["instance"] for i in items)))

        # Vhosts: present vs absent.
        vhost_states = {}
        for item in items:
            for name, state in item["vhosts"]:
                vhost_states.setdefault(name, {}).setdefault(state, []).append(item["instance"])
        for name, states in sorted(vhost_states.items()):
            if len(states) > 1:
                raise ValueError("{}: vhost {!r} is present in {} and absent in {}".format(
                    where, name, _who(states["present"]), _who(states["absent"])))

        # Accounts: absent, password, tags, each compared as a whole.
        accounts = {}
        for item in items:
            for name, account in item["users"]:
                accounts.setdefault(name, []).append((account, item["instance"]))
        for name, found in sorted(accounts.items()):
            first = found[0][0]
            for account, _ in found[1:]:
                if account != first:
                    what = "absent" if account["absent"] != first["absent"] else \
                        "password" if account.get("password") != first.get("password") else "tags"
                    raise ValueError("{}: user {!r}: {} differs between {}".format(
                        where, name, what, _who(i for _, i in found)))

        # Grants: one triple per (user, vhost).
        grants = {}
        for item in items:
            for user, vhost, triple in item["grants"]:
                grants.setdefault((user, vhost), {}).setdefault(triple, []).append(item["instance"])
        for (user, vhost), triples in sorted(grants.items()):
            if len(triples) > 1:
                raise ValueError("{}: permission of user {!r} on vhost {!r} differs between {}".format(
                    where, user, vhost, _who(i for who in triples.values() for i in who)))
            if "present" not in vhost_states.get(vhost, {}):
                raise ValueError("{}: user {!r} has a permission on vhost {!r}, which no instance declares "
                                 "present here (declare it under rabbitmq:vhosts or a user's vhosts; "
                                 "{})".format(where, user, vhost,
                                              _who(i for who in triples.values() for i in who)))

        if blocks is not None and "rabbitmq" not in blocks:
            continue
        chosen = [item for item in items if item["instance"] in selected]
        payload = {"api": {"url": url, "user": items[0]["api_user"], "password": items[0]["api_password"]},
                   "vhosts": {}, "users": {}, "permissions": []}
        seen = set()
        for item in chosen:
            for name, state in item["vhosts"]:
                payload["vhosts"][name] = state
            for name, account in item["users"]:
                payload["users"][name] = account
            for user, vhost, triple in item["grants"]:
                if (user, vhost) not in seen:
                    seen.add((user, vhost))
                    payload["permissions"].append(dict(zip(("user", "vhost") + PERMISSION_FIELDS,
                                                           (user, vhost) + triple)))
        if not (payload["vhosts"] or payload["users"] or payload["permissions"]):
            continue
        payload["vhosts"] = dict(sorted(payload["vhosts"].items()))
        payload["users"] = dict(sorted(payload["users"].items()))
        payload["permissions"].sort(key=lambda p: (p["user"], p["vhost"]))
        result.append({"id": endpoint_id(url, stage=stage), "payload": payload})
    return result
