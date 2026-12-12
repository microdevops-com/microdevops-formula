"""appsvc lib/web.py

Php-fpm pools, nginx vhosts and the logrotate config composed from their logs.

Pure Python, no Salt imports: formula modules import it with
`from salt://appsvc/lib/web.py import ...` (one line per import - that is all
the pyobjects renderer parses), and tests load it through tests/conftest.py.
"""

import fnmatch
import posixpath
import re

from salt://appsvc/lib/core.py import _check_unknown_keys, absolute_path, block_settings, check_map_key, check_mode, flag, is_safe_key, deep_format, merge, user_owner


# ── php-fpm ───────────────────────────────────────────────────────────────────
# Pool files only (never PHP installation). Used by blocks/php_fpm.py.

PHP_POOL_KEYS = ("version", "name", "user", "group", "listen", "listen_owner",
                 "listen_group", "listen_mode", "log", "reload", "config")
PHP_LOG_KEYS = ("error", "slow", "slow_timeout", "slow_trace_depth")
PHP_SLOW_TIMEOUT = 10        # seconds, when log.slow is set
PHP_SLOW_TRACE_DEPTH = 0
_PHP_DURATION_RE = re.compile(r"[1-9]\d*[smhd]?")


def _entry_defaults(section, defaults, allowed):
    """`<section>.defaults`: a mapping merged under every entry (the entry
    wins), like systemd.defaults under each unit. Same keys as an entry."""
    if defaults is None:
        return {}
    if not isinstance(defaults, dict):
        raise ValueError("{}.defaults must be a mapping, got {!r}".format(section, defaults))
    _check_unknown_keys(section, "defaults", defaults, allowed)
    return defaults


def _entry(section, key, item, allowed):
    """One keyed-map entry: key checked, None (`back:` in YAML) = {}, unknown
    keys rejected - on the entry as written, before defaults are merged in."""
    check_map_key(section, key)
    if item is None:
        item = {}
    if not isinstance(item, dict):
        raise ValueError("{}:{}: must be a mapping, got {!r}".format(section, key, item))
    _check_unknown_keys(section, key, item, allowed)
    return item


def _log_map(section, key, item, allowed):
    """The entry's `log` mapping ({} when absent), unknown keys rejected."""
    log = item.get("log")
    if log is None:
        return {}
    if not isinstance(log, dict):
        raise ValueError("{}:{}: `log` must be a mapping ({}), got {!r}".format(
            section, key, ", ".join(allowed), log))
    _check_unknown_keys(section, "{}.log".format(key), log, allowed)
    return log


def _php_slow_log(key, log):
    """(slow_log|None, timeout|None, trace_depth|None) from a pool's `log`.
    Timeout: positive int seconds, or a php-fpm duration string ("5s", "1m")."""
    slow = log.get("slow") or None
    if not slow:
        # slow_timeout/slow_trace_depth come from php_fpm.defaults for every
        # pool, so without a slowlog they are simply unused.
        return None, None, None
    timeout = log.get("slow_timeout", PHP_SLOW_TIMEOUT)
    if isinstance(timeout, bool) or not (
            (isinstance(timeout, int) and timeout > 0)
            or (isinstance(timeout, str) and _PHP_DURATION_RE.fullmatch(timeout))):
        raise ValueError("php_fpm.pools:{}: log.slow_timeout must be positive seconds or a "
                         "duration like \"5s\"/\"1m\", got {!r}".format(key, timeout))
    depth = log.get("slow_trace_depth", PHP_SLOW_TRACE_DEPTH)
    if isinstance(depth, bool) or not isinstance(depth, int) or depth < 0:
        raise ValueError("php_fpm.pools:{}: log.slow_trace_depth must be an integer >= 0, "
                         "got {!r}".format(key, depth))
    return slow, "{}s".format(timeout) if isinstance(timeout, int) else timeout, depth
PHP_DEFAULT_LISTEN = "/run/php/php{php_version}-fpm-{pool_name}.sock"
_PHP_VERSION_RE = re.compile(r"\d+\.\d+")


def normalize_php_pools(pools, instance_name, user_name, user_group, defaults=None):
    """Turn the `php_fpm.pools` keyed map into an ordered list of fully resolved
    dicts (key, name, version, user, group, listen, listen_owner, listen_group,
    listen_mode, error_log|None, slow_log|None, slow_timeout|None,
    slow_trace_depth|None, reload, config, path) - from pillar `log.error`,
    `log.slow`, `log.slow_timeout`, `log.slow_trace_depth`. Each pool is
    merge(`defaults` (php_fpm.defaults), pool); then {pool} (the key) is
    filled in `name`, and {pool}, {pool_name}, {php_version} everywhere. Raises ValueError on a bad key, unknown keys, a
    `version` that is not a "N.N" string (a YAML float like 8.10 loses its
    zero), a bad `name` charset or a non-string `listen_mode`."""
    if not pools:
        return []
    if not isinstance(pools, dict):
        raise ValueError("php_fpm.pools must be a keyed map, got {!r}".format(pools))
    defaults = _entry_defaults("php_fpm", defaults, PHP_POOL_KEYS)
    result = []
    for key, item in pools.items():
        item = merge(defaults, _entry("php_fpm.pools", key, item, PHP_POOL_KEYS))

        version = item.get("version")
        if not isinstance(version, str):
            raise ValueError("php_fpm.pools:{}: `version` is required and must be a quoted "
                             "string like \"8.3\" (quote it: YAML 8.10 would become 8.1), "
                             "got {!r}".format(key, version))
        if not _PHP_VERSION_RE.fullmatch(version):
            raise ValueError("php_fpm.pools:{}: `version` must look like \"8.3\", "
                             "got {!r}".format(key, version))

        name = deep_format(item.get("name", "{}_{}".format(instance_name, key)), {"pool": key})
        if not is_safe_key(name):
            raise ValueError("php_fpm.pools:{}: invalid `name` {!r} - it becomes the pool "
                             "section and file name, allowed characters are [A-Za-z0-9_.-], "
                             "not \".\" or \"..\""
                             .format(key, name))
        item = deep_format(item, {"pool": key, "pool_name": name, "php_version": version})

        listen_mode = check_mode("php_fpm.pools:{}: `listen_mode`".format(key),
                                 item.get("listen_mode", "0660"), example="0660")

        listen = item.get("listen", PHP_DEFAULT_LISTEN)
        if not isinstance(listen, str) or not listen.startswith("/"):
            raise ValueError("php_fpm.pools:{}: `listen` must be an absolute socket path, "
                             "got {!r}".format(key, listen))
        listen = deep_format(listen, {"php_version": version, "pool_name": name, "pool": key})

        log = _log_map("php_fpm.pools", key, item, PHP_LOG_KEYS)
        error_log = log.get("error") or None
        slow_log, slow_timeout, slow_trace_depth = _php_slow_log(key, log)
        config = item.get("config") or ""
        if not isinstance(config, str):
            raise ValueError("php_fpm.pools:{}: `config` must be a string of raw pool "
                             "lines, got {!r}".format(key, config))

        result.append({
            "key": key,
            "name": name,
            "version": version,
            "user": item.get("user", user_name),
            "group": item.get("group", user_group),
            "listen": listen,
            "listen_owner": item.get("listen_owner", "www-data"),
            "listen_group": item.get("listen_group", "www-data"),
            "listen_mode": listen_mode,
            "error_log": error_log,
            "slow_log": slow_log,
            "slow_timeout": slow_timeout,
            "slow_trace_depth": slow_trace_depth,
            "reload": flag(item, "reload", True, "php_fpm.pools:{}".format(key)),
            "config": config,
            "path": "/etc/php/{}/fpm/pool.d/{}.conf".format(version, name),
        })
    return result


# ── nginx ─────────────────────────────────────────────────────────────────────
# Pure nginx-vhost normalization used by blocks/nginx_vhost.py.


ACME_CERT_DIR = "/opt/acme/cert"
NGINX_VHOST_KEYS = ("name", "names", "acme_account", "ssl_cert", "ssl_key", "upstream",
                    "template", "vars", "log", "auth_basic")
NGINX_LOG_KEYS = ("access", "error")
AUTH_BASIC_KEYS = ("username", "password")


def acme_cert_base(vhost_name, first_domain, cert_dir=ACME_CERT_DIR):
    """Prefix of the four cert files appsvc-acme installs (`_cert.cer`,
    `_key.key`, `_ca.cer`, `_fullchain.cer`); the acme formula's
    verify_and_issue.sh names them the same (ADR 0028)."""
    return "{}/{}_{}".format(cert_dir, vhost_name, first_domain)


def acme_cert_paths(vhost_name, first_domain, cert_dir=ACME_CERT_DIR):
    """Return the fullchain/key paths under acme_cert_base."""
    base = acme_cert_base(vhost_name, first_domain, cert_dir)
    return base + "_fullchain.cer", base + "_key.key"


def normalize_nginx_vhosts(nginx, instance_name):
    """Validate `nginx.vhosts` (keyed map) into an ordered list of render-ready
    dicts: key, name, names, domain, tls, acme_account, ssl_cert, ssl_key,
    upstream|None, template|None, vars, access_log, error_log (from pillar
    `log.access` / `log.error`, default /var/log/nginx/<name>.*.log), auth_basic (list),
    htpasswd_file|None. Each vhost is merge(nginx.defaults, vhost); then {vhost}
    (the key) is filled in `name`, and {vhost}, {vhost_name} everywhere.
    ACME cert paths derive from `name` + the first domain. No vhosts: [].

    Raises ValueError on unknown keys (the pre-vhosts top-level shape is
    reported by compat.py), missing/empty `names`, not exactly one
    of upstream/template, `vars` without template, ambiguous or partial TLS,
    or a bad key/name charset."""
    nginx = nginx or {}
    vhosts = nginx.get("vhosts")
    if not vhosts:
        return []
    if not isinstance(vhosts, dict):
        raise ValueError("nginx.vhosts must be a keyed map, got {!r}".format(vhosts))

    defaults = _entry_defaults("nginx", nginx.get("defaults"), NGINX_VHOST_KEYS)
    result = []
    for key, item in vhosts.items():
        item = merge(defaults, _entry("nginx.vhosts", key, item, NGINX_VHOST_KEYS))

        name = deep_format(item.get("name", "{}_{}".format(instance_name, key)), {"vhost": key})
        if not is_safe_key(name):
            raise ValueError("nginx.vhosts:{}: invalid `name` {!r} - it becomes the file, "
                             "upstream, ACME and log name, allowed characters are "
                             "[A-Za-z0-9_.-], not \".\" or \"..\"".format(key, name))
        item = deep_format(item, {"vhost": key, "vhost_name": name})
        log = _log_map("nginx.vhosts", key, item, NGINX_LOG_KEYS)

        names = item.get("names")
        if (not names or not isinstance(names, list)
                or not all(isinstance(n, str) and n for n in names)):
            raise ValueError("nginx.vhosts:{}: `names` must be a non-empty list of "
                             "server names, got {!r}".format(key, names))
        seen_names = set()
        for host in names:
            low = host.lower()
            if low in seen_names:
                raise ValueError("nginx.vhosts:{}: duplicate server name {!r} in `names`".format(key, host))
            seen_names.add(low)

        acme = item.get("acme_account")
        cert = item.get("ssl_cert")
        ssl_key = item.get("ssl_key")
        if acme and (cert or ssl_key):
            raise ValueError("nginx.vhosts:{}: sets both acme_account and ssl_cert/ssl_key "
                             "- pick one TLS source".format(key))
        if bool(cert) != bool(ssl_key):
            raise ValueError("nginx.vhosts:{}: must set both ssl_cert and ssl_key, "
                             "got only one".format(key))

        upstream = item.get("upstream") or None
        template = item.get("template") or None
        if bool(upstream) == bool(template):
            raise ValueError("nginx.vhosts:{}: set exactly one of `upstream` (built-in "
                             "reverse proxy) or `template` (custom jinja), got {}"
                             .format(key, "both" if upstream else "neither"))
        vhost_vars = item.get("vars") or {}
        if not isinstance(vhost_vars, dict):
            raise ValueError("nginx.vhosts:{}: `vars` must be a mapping, got {!r}"
                             .format(key, vhost_vars))
        if vhost_vars and not template:
            raise ValueError("nginx.vhosts:{}: `vars` is only used with a custom `template`"
                             .format(key))

        auth_basic = item.get("auth_basic") or []
        if not isinstance(auth_basic, list):
            raise ValueError("nginx.vhosts:{}: `auth_basic` must be a list of "
                             "{{username, password}}".format(key))
        seen = set()
        for auth in auth_basic:
            if not isinstance(auth, dict):
                raise ValueError("nginx.vhosts:{}: each auth_basic entry needs `username` "
                                 "and `password`, got {}".format(key, type(auth).__name__))
            _check_unknown_keys("nginx.vhosts", "{}.auth_basic".format(key), auth, AUTH_BASIC_KEYS)
            if not auth.get("username") or "password" not in auth:
                raise ValueError("nginx.vhosts:{}: each auth_basic entry needs `username` "
                                 "and `password`, got keys {}".format(key, sorted(auth)))
            user = auth["username"]
            if not isinstance(user, str) or any(c in user for c in ":\n\r"):
                raise ValueError("nginx.vhosts:{}: auth_basic username {!r} must be a string "
                                 "without ':' or newline".format(key, user))
            if user in seen:
                raise ValueError("nginx.vhosts:{}: duplicate auth_basic username {!r}"
                                 .format(key, user))
            seen.add(user)
            if not isinstance(auth["password"], str) or not auth["password"]:
                raise ValueError("nginx.vhosts:{}: auth_basic password for {!r} must be a "
                                 "non-empty string".format(key, user))

        entry = {
            "key": key,
            "name": name,
            "names": names,
            "domain": " ".join(names),
            "tls": False,
            "acme_account": None,
            "ssl_cert": None,
            "ssl_key": None,
            "upstream": upstream,
            "template": template,
            "vars": vhost_vars,
            "access_log": log.get("access") or "/var/log/nginx/{}.access.log".format(name),
            "error_log": log.get("error") or "/var/log/nginx/{}.error.log".format(name),
            "auth_basic": auth_basic,
            "htpasswd_file": "/etc/nginx/htpasswd/{}".format(name) if auth_basic else None,
        }
        if acme:
            cert, ssl_key = acme_cert_paths(name, names[0])
            entry.update(tls=True, acme_account=acme, ssl_cert=cert, ssl_key=ssl_key)
        elif cert:
            entry.update(tls=True, ssl_cert=cert, ssl_key=ssl_key)
        result.append(entry)
    return result


# ── logrotate ─────────────────────────────────────────────────────────────────
# One /etc/logrotate.d/appsvc-<instance> composed from the logs the pillar
# already declares (php pool error_log, nginx vhost access/error logs) - no
# separate list to keep in sync.

LOGROTATE_KEYS = ("manage", "rotate", "frequency", "mode", "skip")
NGINX_KEYS = ("manage", "defaults", "vhosts")
PHP_FPM_KEYS = ("manage", "defaults", "pools")
LOGROTATE_FREQUENCIES = ("hourly", "daily", "weekly", "monthly", "yearly")
NGINX_REOPEN = "/usr/sbin/nginx -s reopen"


def php_reopen_command(version):
    """php-fpm's packaged helper (Debian/Ubuntu/ondrej) that USR1s the master."""
    helper = "/usr/lib/php/php{}-fpm-reopenlogs".format(version)
    return "if [ -x {0} ]; then {0}; fi".format(helper)


def logrotate_plan(conf, php_pools, nginx_vhosts, user_name, user_group):
    """Group the instance's declared logs into logrotate stanzas.

    `php_pools` / `nginx_vhosts` are the normalized lists from
    normalize_php_pools / normalize_nginx_vhosts (pass [] for an inactive
    block). Returns {"options": {...}, "stanzas": [{"paths", "postrotate"}]}
    with empty stanzas when there is nothing to rotate (the block then
    removes the file). Paths matching `skip` globs (default: the distro's own
    /var/log/nginx/*.log, which its logrotate config already covers) are left
    out: logrotate aborts on a log listed by two configs. A path declared twice
    within the instance raises for the same reason."""
    conf = block_settings(conf, "logrotate", LOGROTATE_KEYS)

    rotate = conf.get("rotate", 31)
    if not isinstance(rotate, int) or isinstance(rotate, bool) or rotate < 0:
        raise ValueError("logrotate.rotate must be a non-negative int, got {!r}".format(rotate))
    frequency = conf.get("frequency", "daily")
    if frequency not in LOGROTATE_FREQUENCIES:
        raise ValueError("logrotate.frequency {!r} not one of {}".format(
            frequency, ", ".join(LOGROTATE_FREQUENCIES)))
    mode = check_mode("logrotate.mode", conf.get("mode", "640"), example="640")
    skip = conf.get("skip", ["/var/log/nginx/*.log"])
    if not isinstance(skip, list) or not all(isinstance(g, str) for g in skip):
        raise ValueError("logrotate.skip must be a list of globs, got {!r}".format(skip))

    seen = {}

    def take(paths, owner):
        kept = []
        for path in paths:
            if not path:
                continue
            if not isinstance(path, str) or not path.startswith("/") or any(c.isspace() for c in path):
                raise ValueError("log path {!r} ({}) must be absolute without whitespace".format(path, owner))
            if any(fnmatch.fnmatch(path, glob) for glob in skip):
                continue
            normalized = absolute_path(path, "log path {!r} ({})".format(path, owner))
            if normalized in seen:
                raise ValueError("log {} is declared by both {} and {} - logrotate would "
                                 "abort on the duplicate".format(path, seen[normalized], owner))
            seen[normalized] = owner
            kept.append(path)
        return kept

    stanzas = []
    nginx_paths = []
    for vhost in nginx_vhosts or []:
        nginx_paths += take([vhost["access_log"], vhost["error_log"]], "nginx vhost " + vhost["key"])
    if nginx_paths:
        stanzas.append({"paths": nginx_paths, "postrotate": NGINX_REOPEN})

    by_version = {}
    for pool in php_pools or []:
        kept = take([pool["error_log"], pool.get("slow_log")], "php pool " + pool["key"])
        if kept:
            by_version.setdefault(pool["version"], []).extend(kept)
    for version, paths in by_version.items():
        stanzas.append({"paths": paths, "postrotate": php_reopen_command(version)})

    return {
        "options": {"rotate": rotate, "frequency": frequency, "mode": mode,
                    "user": user_name, "group": user_group},
        "stanzas": stanzas,
    }


def _dirs_of(paths):
    """The parent directory of each log path, in order, each once, normalized
    like lib/core.py:absolute_path (the form dirs() keys its refs by)."""
    result = []
    for path in paths:
        if not path:
            continue
        if not isinstance(path, str) or not path.startswith("/"):
            raise ValueError("log path {!r} must be absolute".format(path))
        directory = posixpath.dirname(absolute_path(path, "log path {!r}".format(path)))
        if directory not in result:
            result.append(directory)
    return result


def pool_log_dirs(pool):
    """The directories a php-fpm pool writes its logs to."""
    return _dirs_of([pool["error_log"], pool.get("slow_log")])


def vhost_log_dirs(vhost):
    """The directories an nginx vhost writes its logs to."""
    return _dirs_of([vhost["access_log"], vhost["error_log"]])


def log_dirs(pools, vhosts):
    """Parent directories of the php-fpm pools' and nginx vhosts' logs, in
    declaration order, each once. php-fpm and nginx refuse to start (`nginx -t`,
    the pool config test) when a log's directory is missing - for every site
    on the host - so blocks/dirs.py:log_dirs creates the missing ones."""
    paths = [path for pool in pools for path in (pool["error_log"], pool.get("slow_log"))]
    paths += [path for vhost in vhosts for path in (vhost["access_log"], vhost["error_log"])]
    return _dirs_of(paths)


def web_plan(settings, instance_name, blocks=None):
    """Normalize the web resources needed by the selected blocks."""
    enabled = {"nginx", "php_fpm", "logrotate"} if blocks is None else blocks
    if not enabled & {"nginx", "php_fpm", "logrotate"}:
        return {"vhosts": [], "pools": [], "rotation": None, "log_dirs": []}
    rotation = block_settings(settings.get("logrotate"), "instance {}: logrotate".format(instance_name), LOGROTATE_KEYS) \
        if "logrotate" in enabled else {}
    rotate = "logrotate" in enabled and flag(rotation, "manage", True, "logrotate")
    # Empty unless nginx or rotation is selected. nginx and php_fpm go by
    # their lists (vhosts, pools); `manage: false` is "hands off"
    # (docs/usage/readme.md, "`manage` inconsistency").
    nginx = block_settings(settings.get("nginx"), "instance {}: nginx".format(instance_name), NGINX_KEYS) \
        if "nginx" in enabled or rotate else {}
    vhosts = []
    if flag(nginx, "manage", True, "nginx"):
        vhosts = normalize_nginx_vhosts(nginx, instance_name)

    name, group = user_owner(settings.get("user"))
    php = block_settings(settings.get("php_fpm"), "instance {}: php_fpm".format(instance_name), PHP_FPM_KEYS)
    pools = []
    if flag(php, "manage", True, "php_fpm") and ("php_fpm" in enabled or (vhosts and "nginx" in enabled) or rotate):
        pools = normalize_php_pools(php.get("pools"), instance_name, name, group, php.get("defaults"))

    return {
        "vhosts": vhosts,
        "pools": pools,
        "rotation": logrotate_plan(rotation, pools, vhosts, name, group) if rotate else None,
        # only the logs of the blocks that write them in this run
        "log_dirs": log_dirs(pools if "php_fpm" in enabled else [],
                             vhosts if "nginx" in enabled else []),
    }


def check_web_ownership(plans, blocks=None):
    """Detect host-wide conflicts in resources managed by the selected blocks."""
    enabled = {"nginx", "php_fpm", "logrotate"} if blocks is None else blocks
    owners = {}

    def claim(kind, resource, owner):
        previous = owners.setdefault((kind, resource), owner)
        if previous != owner:
            raise ValueError("{} {!r} is declared by both {} and {}".format(kind, resource, previous, owner))

    for instance, plan in plans.items():
        if "nginx" in enabled:
            for vhost in plan["vhosts"]:
                claim("nginx vhost", vhost["name"], "{}:nginx.vhosts.{}".format(instance, vhost["key"]))
                # acme.sh keeps one certificate record per account and main
                # domain, with one set of install paths: two vhosts would
                # reinstall it to their own paths on every apply, and renewal
                # would update only the last one (ADR 0028).
                if vhost["acme_account"]:
                    claim("ACME certificate", "{} (account {})".format(vhost["names"][0], vhost["acme_account"]),
                          "{}:nginx.vhosts.{}".format(instance, vhost["key"]))
                # The built-in template serves every name on :80 (and :443
                # with TLS); nginx picks one of two blocks claiming a name
                # and only warns. A custom template's listeners are its own.
                if vhost["template"] is None:
                    for name in vhost["names"]:
                        claim("nginx server_name", name.lower(),
                              "{}:nginx.vhosts.{}".format(instance, vhost["key"]))
        if "php_fpm" in enabled:
            for pool in plan["pools"]:
                owner = "{}:php_fpm.pools.{}".format(instance, pool["key"])
                claim("PHP pool file", pool["path"], owner)
                claim("PHP pool socket", absolute_path(pool["listen"], "PHP pool socket"), owner)
        if plan["rotation"] is not None:
            for stanza in plan["rotation"]["stanzas"]:
                for path in stanza["paths"]:
                    claim("logrotate path", absolute_path(path, "logrotate path"), instance)
