"""appsvc lib/docker.py

Docker containers (`docker` planning, container-name checks, environment
files, CI variable merging).

Pure Python, no Salt imports: init.sls and the blocks import it with
`from salt://appsvc/lib/docker.py import ...` (one line per import - that is all
the pyobjects renderer parses), and tests load it through tests/conftest.py.
"""

import copy
import re

from salt://appsvc/lib/core.py import _MODE_RE, _check_unknown_keys, absolute_path, check_map_key, deep_format, merge


# ── docker containers ────────────────────────────────────────────────────────
# `docker.containers` is a keyed map like `systemd.units`: the key is the
# container's identity for merging and the `{container}` placeholder; `name` is
# the Docker container name, defaulting to docker.defaults.name
# ("{name}-{container}"). `docker.defaults` is deep-merged under every entry.
# The keys below `OWN_KEYS` are appsvc's; the rest go to Salt's
# `docker_container.running` under Salt 3006's own names (no aliases), pinned
# here as a literal list.

DOCKER_KEYS = ("manage", "defaults", "containers")
OWN_KEYS = ("name", "registry_login", "pull", "ci_deploy_only", "exec", "watch", "environment_file", "delete")
# Not passed through: auto_remove (would destroy a long-running container),
# detach (the state always creates detached), host_config and lxc_conf (raw
# escape hatches), name (appsvc resolves it).
PASSTHROUGH_KEYS = (
    "image", "networks", "shutdown_timeout",
    "binds", "blkio_weight", "blkio_weight_device", "cap_add", "cap_drop", "command", "cpu_group",
    "cpu_period", "cpu_shares", "cpuset_cpus", "cpuset_mems", "device_read_bps", "device_read_iops",
    "device_write_bps", "device_write_iops", "devices", "dns", "dns_opt", "dns_search", "domainname",
    "entrypoint", "environment", "extra_hosts", "group_add", "hostname", "ipc_mode", "isolation",
    "labels", "links", "log_driver", "log_opt", "mac_address", "mem_limit", "mem_swappiness",
    "memswap_limit", "network_disabled", "network_mode", "oom_kill_disable", "oom_score_adj",
    "pid_mode", "pids_limit", "port_bindings", "ports", "privileged", "publish_all_ports", "read_only",
    "restart_policy", "security_opt", "shm_size", "stdin_open", "stop_signal", "stop_timeout",
    "storage_opt", "sysctls", "tmpfs", "tty", "ulimits", "user", "userns_mode", "volume_driver",
    "volumes", "volumes_from", "working_dir")
CONTAINER_KEYS = OWN_KEYS + PASSTHROUGH_KEYS
REGISTRY_LOGIN_KEYS = ("registry", "username", "password")
ENVIRONMENT_FILE_KEYS = ("source", "target", "target_uid", "target_mode", "vars")
EXEC_KEYS = ("cmd", "user", "when")
EXEC_WHEN = ("on_change", "always")
PULL_MODES = ("missing", "always")

ENV_FILE_SOURCE = "/etc/appsvc/docker/{container_name}.env"
DOCKER_CONFIG_ROOT = "/root/.docker/appsvc"
_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")
ENV_KEY_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def check_env(where, variables, file=False, strict=False):
    """`variables` as an ordered {name: str} mapping. Names match
    [A-Za-z_][A-Za-z0-9_]*; values are str/int/float (never bool, None or a
    collection) and are converted with str(); `strict` (CI requests) accepts
    strings only; `file` (an env file) refuses a value with a newline.
    Raises ValueError naming `where`."""
    if not isinstance(variables, dict):
        raise ValueError("{}: must be a mapping of variable names to values, got a {}".format(where, type(variables).__name__))
    result = {}
    for name, value in variables.items():
        if not isinstance(name, str) or not ENV_KEY_RE.fullmatch(name):
            raise ValueError("{}: invalid variable name {!r} - allowed: [A-Za-z_][A-Za-z0-9_]* "
                             "(quote a YAML number or boolean)".format(where, name))
        if isinstance(value, bool) or not isinstance(value, (str,) if strict else (str, int, float)):
            raise ValueError("{}: {}: value must be a {}, got {} (quote it)".format(
                where, name, "string" if strict else "string or number", type(value).__name__))
        value = str(value)
        if file and ("\n" in value or "\r" in value):
            raise ValueError("{}: {}: an env file value cannot hold a newline (Docker's --env-file format "
                             "has no multi-line values; ship a certificate as its own file with `config`)"
                             .format(where, name))
        result[name] = value
    return result


def render_env_file(variables):
    """The env file body: `KEY=VALUE\\n` per variable, sorted by key (a stable
    file, so a reordered pillar is no change). Values hold no newline."""
    variables = check_env("environment file", variables, file=True)
    return "".join("{}={}\n".format(name, variables[name]) for name in sorted(variables))


def _bind_target(bind):
    """The container-side path of a bind `src:dst[:opts]` (a single-field
    entry is an anonymous volume at that path)."""
    parts = bind.split(":")
    return parts[1] if len(parts) > 1 else parts[0]


def _container_name(raw, where):
    if not isinstance(raw, str) or not raw:
        raise ValueError("{}: `name` must be a non-empty string, got {!r}".format(where, raw))
    if not _NAME_RE.fullmatch(raw):
        raise ValueError("{}: invalid container `name` {!r} - Docker allows [A-Za-z0-9][A-Za-z0-9_.-]* "
                         "(an unresolved placeholder left braces in it?)".format(where, raw))
    return raw


def _registry_login(value, where):
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ValueError("{}: `registry_login` must be a mapping with {}, got {!r}".format(
            where, ", ".join(REGISTRY_LOGIN_KEYS), type(value).__name__))
    _check_unknown_keys(where, "registry_login", value, REGISTRY_LOGIN_KEYS)
    for field in REGISTRY_LOGIN_KEYS:
        if not isinstance(value.get(field), str) or not value[field]:
            raise ValueError("{}: registry_login.{} is required and must be a non-empty string"
                             .format(where, field))
    return {field: value[field] for field in REGISTRY_LOGIN_KEYS}


def _environment_file(value, where):
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ValueError("{}: `environment_file` must be a mapping, got a {}".format(where, type(value).__name__))
    _check_unknown_keys(where, "environment_file", value, ENVIRONMENT_FILE_KEYS)
    where = where + ": environment_file"
    target = absolute_path(value.get("target"), where + ".target (required)")
    uid = value.get("target_uid")
    if isinstance(uid, bool) or not isinstance(uid, int) or uid < 0:
        raise ValueError("{}.target_uid is required and must be a numeric uid, got {!r} (appsvc cannot "
                         "resolve a user name inside an image)".format(where, uid))
    mode = value.get("target_mode", "0400")
    if not isinstance(mode, str) or not _MODE_RE.match(mode):
        raise ValueError("{}.target_mode must be a quoted octal string like \"0400\", got {!r} "
                         "(unquoted 0400 is the int 256 in YAML)".format(where, mode))
    source = absolute_path(value.get("source"), where + ".source")
    variables = check_env(where + ".vars", value.get("vars") or {}, file=True)
    return {"source": source, "target": target, "target_uid": uid, "target_mode": mode, "vars": variables}


def _exec_entries(value, where):
    if value is None:
        return []
    if not isinstance(value, dict):
        raise ValueError("{}: `exec` must be a keyed map, got {!r}".format(where, value))
    result = []
    for key, item in value.items():
        check_map_key(where + ": exec", key)    # part of the state ID
        if not isinstance(item, dict):
            raise ValueError("{}: exec.{}: must be a mapping with `cmd` and `when`, got {!r}".format(where, key, item))
        _check_unknown_keys(where + ": exec", key, item, EXEC_KEYS)
        cmd = item.get("cmd")
        if not isinstance(cmd, list) or not cmd or not all(isinstance(arg, str) for arg in cmd):
            raise ValueError("{}: exec.{}: `cmd` must be a non-empty list of strings (argv, no shell; "
                             "[\"sh\", \"-c\", \"...\"] for one), got {!r}".format(where, key, cmd))
        user = item.get("user")
        if user is not None and (isinstance(user, bool) or not isinstance(user, (str, int)) or user == ""):
            raise ValueError("{}: exec.{}: `user` must be a non-empty string or an int, got {!r}"
                             .format(where, key, user))
        if item.get("when") not in EXEC_WHEN:
            raise ValueError("{}: exec.{}: `when` is required: {}, got {!r}".format(
                where, key, " or ".join(EXEC_WHEN), item.get("when")))
        result.append((key, {"cmd": list(cmd), "user": user, "when": item["when"]}))
    return result


def _watch(value, where, config_keys):
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError("{}: `watch` must be a list like [config:<key>], got {!r}".format(where, value))
    result = []
    for entry in value:
        block, sep, key = entry.partition(":") if isinstance(entry, str) else ("", "", "")
        if block != "config" or not sep or not key:
            raise ValueError("{}: watch entry {!r} must be config:<key> - only `config` entries can be "
                             "watched".format(where, entry))
        if key not in config_keys:
            raise ValueError("{}: watch {!r} - no such config entry (declared: {})".format(
                where, entry, ", ".join(sorted(config_keys)) or "none"))
        if key not in result:
            result.append(key)
    return result


def docker_plan(docker, instance_name, config_keys=()):
    """Validated containers of one instance, in pillar order: [{key, name,
    image, pull, ci_deploy_only, delete, shutdown_timeout (None = the container's
    StopTimeout), exec: [(key,
    {cmd, user, when})], watch: [config keys], environment_file: {source,
    target, target_uid, target_mode, vars} | None, registry_login: {registry,
    username, password} | None, config_dir, config_shared, salt}], where `salt` holds the
    pass-through arguments of docker_container.running (image and name apart),
    `binds` with the env-file bind appended and `environment` as strings.
    `config_keys` are the instance's `config` entry keys (what `watch` may
    name). [] when docker.manage is false or there are no containers.

    Each container is merge(docker.defaults, entry). `{container}` (the key) is
    filled in `name`, then `{container}` and `{container_name}` everywhere."""
    docker = docker or {}
    if not isinstance(docker, dict):
        raise ValueError("docker must be a mapping, got a {}".format(type(docker).__name__))
    _check_unknown_keys("instance {}".format(instance_name), "docker", docker, DOCKER_KEYS)
    if not docker.get("manage", True):
        return []
    defaults = docker.get("defaults") or {}
    if not isinstance(defaults, dict):
        raise ValueError("docker.defaults must be a mapping, got a {}".format(type(defaults).__name__))
    _check_unknown_keys("docker", "defaults", defaults, CONTAINER_KEYS)
    containers = docker.get("containers") or {}
    if not isinstance(containers, dict):
        raise ValueError("docker.containers must be a keyed map, got a {}".format(type(containers).__name__))

    result = []
    for key, entry in containers.items():
        check_map_key("docker.containers", key)
        where = "instance {}: docker.containers.{}".format(instance_name, key)
        entry = entry or {}
        if not isinstance(entry, dict):
            raise ValueError("{}: must be a mapping, got a {}".format(where, type(entry).__name__))
        _check_unknown_keys("docker.containers", key, entry, CONTAINER_KEYS)
        merged = merge(defaults, entry)
        delete = merged.get("delete", False)
        if not isinstance(delete, bool):
            raise ValueError("{}: `delete` must be true or false, got {!r}".format(where, delete))
        ci_deploy_only = merged.get("ci_deploy_only", False)
        if not isinstance(ci_deploy_only, bool):
            raise ValueError("{}: `ci_deploy_only` must be true or false, got {!r}".format(where, ci_deploy_only))
        pull = merged.get("pull")
        if pull not in PULL_MODES:
            raise ValueError("{}: `pull` must be {}, got {!r}".format(where, " or ".join(PULL_MODES), pull))
        name = _container_name(deep_format(merged.get("name"), {"container": key}), where)

        if isinstance(merged.get("environment_file"), dict):
            merged["environment_file"].setdefault("source", ENV_FILE_SOURCE)
        merged = deep_format(merged, {"container": key, "container_name": name})
        # Shared config dir only for the literal docker.defaults login: compared
        # after expansion, so a login using {container} / {container_name} differs
        # per container and gets its own dir (one config.json holds one login).
        shared = merged.get("registry_login") == defaults.get("registry_login")

        image = merged.get("image")
        if not delete and (not isinstance(image, str) or not image):
            raise ValueError("{}: `image` is required (a non-empty string), got {!r}".format(where, image))
        # No default: unset, Salt and `docker stop` wait for the container's own
        # StopTimeout (its `stop_timeout`), not a fixed 10 s.
        timeout = merged.get("shutdown_timeout")
        if timeout is not None and (isinstance(timeout, bool) or not isinstance(timeout, int) or timeout < 0):
            raise ValueError("{}: `shutdown_timeout` must be a number of seconds, got {!r}".format(where, timeout))
        if merged.get("log_opt") and not merged.get("log_driver"):
            raise ValueError("{}: `log_opt` without `log_driver` - Salt sets the driver to `none` then and "
                             "logging is silently off (`docker logs` empty); set log_driver (json-file, "
                             "local, ...), or `log_driver: none` for no logs on purpose".format(where))
        login = _registry_login(merged.get("registry_login"), where)
        env_file = _environment_file(merged.get("environment_file"), where)
        exec_entries = _exec_entries(merged.get("exec"), where)
        watch = _watch(merged.get("watch"), where, config_keys)

        salt = {}
        for field in PASSTHROUGH_KEYS:
            if field == "image" or merged.get(field) is None:
                continue
            salt[field] = merged[field]
        if "environment" in salt:
            salt["environment"] = check_env(where + ": environment", salt["environment"])
        if "binds" in salt:
            binds = salt["binds"]
            if not isinstance(binds, list) or not all(isinstance(bind, str) for bind in binds):
                raise ValueError("{}: `binds` must be a list of strings, got {!r}".format(where, binds))
            salt["binds"] = list(binds)
        if env_file:
            binds = salt.setdefault("binds", [])
            for bind in binds:
                if _bind_target(bind) == env_file["target"]:
                    raise ValueError("{}: binds entry {!r} mounts the environment_file target {}".format(
                        where, bind, env_file["target"]))
            binds.append("{}:{}:ro".format(env_file["source"], env_file["target"]))

        config_dir = "{}/{}/{}".format(DOCKER_CONFIG_ROOT, instance_name,
                                       "shared" if shared else "containers/" + key)
        result.append({"key": key, "name": name, "image": image, "pull": pull, "ci_deploy_only": ci_deploy_only,
                       "delete": delete, "shutdown_timeout": timeout, "exec": exec_entries, "watch": watch,
                       "environment_file": env_file, "registry_login": login, "config_dir": config_dir,
                       "config_shared": shared, "salt": salt})
    return result


def check_container_names(plans):
    """Fail when a container name or an environment_file.source is used
    twice, in one instance or across instances. `plans` is {instance: docker_plan(...)}. Container names are
    host-global while state IDs are per instance, so Salt itself would not
    notice two entries fighting over one container."""
    owners = {}
    for instance, containers in plans.items():
        for container in containers:
            owners.setdefault(container["name"], []).append("{}:{}".format(instance, container["key"]))
    clashes = {name: who for name, who in owners.items() if len(who) > 1}
    if clashes:
        raise ValueError("docker container names used more than once: " + "; ".join(
            "{} <- {}".format(name, ", ".join(who)) for name, who in sorted(clashes.items())))
    # Env-file sources are host files: two entries would overwrite each other's
    # file, and a `delete: true` entry removes it.
    sources = {}
    for instance, containers in plans.items():
        for container in containers:
            if container["environment_file"]:
                sources.setdefault(container["environment_file"]["source"], []).append(
                    "{}:{}".format(instance, container["key"]))
    clashes = {path: who for path, who in sources.items() if len(who) > 1}
    if clashes:
        raise ValueError("docker environment_file.source used more than once: " + "; ".join(
            "{} <- {}".format(path, ", ".join(who)) for path, who in sorted(clashes.items())))


def merge_ci(container, environment=None, env_file_vars=None):
    """(container, ignored): `container` (a docker_plan entry) with the CI
    request's variables merged UNDER the pillar's, and the sorted names of CI
    variables the pillar already sets (so ignored). `environment` goes to the
    container's environment, `env_file_vars` to environment_file.vars; each
    merges only with its own counterpart. CI values must be strings and are
    never placeholder-expanded. `container` is not modified."""
    environment = check_env("CI environment", environment or {}, strict=True)
    env_file_vars = check_env("CI environment_file.vars", env_file_vars or {}, file=True, strict=True)
    result = copy.deepcopy(container)
    ignored = set()
    if environment:
        own = result["salt"].get("environment") or {}
        ignored |= set(environment) & set(own)
        result["salt"]["environment"] = dict(own, **{k: environment[k] for k in sorted(environment) if k not in own})
    if env_file_vars:
        if not result["environment_file"]:
            raise ValueError("container {}: environment_file variables given but it has no environment_file"
                             .format(container["key"]))
        own = result["environment_file"]["vars"]
        ignored |= set(env_file_vars) & set(own)
        result["environment_file"]["vars"] = dict(
            own, **{k: env_file_vars[k] for k in sorted(env_file_vars) if k not in own})
    return result, sorted(ignored)


# ── CI deploy request ────────────────────────────────────────────────────────
# appsvc:_ci_deploy_docker_v1, written by CI (never by hand): deploy one
# `ci_deploy_only` container with the image CI just built.

CI_REQUEST_KEYS = ("instance", "container", "image", "environment", "environment_file")
CI_ENV_FILE_KEYS = ("vars",)


def check_ci_request(request):
    """The shape of a `_ci_deploy_docker_v1` request, checked without the
    pillar around it: {instance, container, image, environment: {...},
    environment_file_vars: {...}, has_environment_file}. Raises ValueError."""
    where = "appsvc:_ci_deploy_docker_v1"
    if not isinstance(request, dict):
        raise ValueError("{} must be a mapping with instance, container and image, got a {}".format(where, type(request).__name__))
    _check_unknown_keys("appsvc", "_ci_deploy_docker_v1", request, CI_REQUEST_KEYS)
    for field in ("instance", "container", "image"):
        if not isinstance(request.get(field), str) or not request[field]:
            raise ValueError("{}: `{}` is required (a non-empty string), got {!r}".format(
                where, field, request.get(field)))
    environment = check_env(where + ".environment", request["environment"], strict=True) \
        if "environment" in request else {}
    variables, has_file = {}, "environment_file" in request
    if has_file:
        env_file = request["environment_file"]
        if not isinstance(env_file, dict):
            raise ValueError("{}.environment_file must be a mapping with `vars`, got a {}".format(where, type(env_file).__name__))
        _check_unknown_keys(where, "environment_file", env_file, CI_ENV_FILE_KEYS)
        variables = check_env(where + ".environment_file.vars", env_file.get("vars") or {}, file=True, strict=True)
    return {"instance": request["instance"], "container": request["container"], "image": request["image"],
            "environment": environment, "environment_file_vars": variables, "has_environment_file": has_file}
