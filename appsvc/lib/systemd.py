"""appsvc lib/systemd.py

Systemd units (`systemd.units` planning, unit-name checks).

Pure Python, no Salt imports: formula modules import it with
`from salt://appsvc/lib/systemd.py import ...` (one line per import - that is all
the pyobjects renderer parses), and tests load it through tests/conftest.py.
"""

import fnmatch
import re

from salt://appsvc/lib/core.py import _check_unknown_keys, block_settings, check_map_key, deep_format, flag, merge, user_home


# ── systemd units ────────────────────────────────────────────────────────────
# `systemd.units` is a keyed map: the key is the unit's identity for merging
# (a preset defines `main`, an instance overrides `main.Service.ExecStart`) and
# the `{unit}` placeholder; `name` is the systemd unit name, defaulting to
# systemd.defaults.name ("appsvc_{name}_{unit}"). Bundled presets pin
# `name: "appsvc_{name}"` so their units keep the pre-0.2 name.

SYSTEMD_KEYS = ("manage", "defaults", "units")
SYSTEMD_SECTIONS = ("Unit", "Service", "Install")
SYSTEMD_DEFAULTS_KEYS = ("name", "scope", "settle") + SYSTEMD_SECTIONS
SYSTEMD_UNIT_KEYS = ("name", "scope", "delete", "settle") + SYSTEMD_SECTIONS
SYSTEMD_UNIT_DIR = "/etc/systemd/system"
SYSTEMD_SCOPES = ("system", "user")
_UNIT_NAME_RE = re.compile(r"[A-Za-z0-9:_.-]+")
_OTHER_UNIT_SUFFIXES = (".socket", ".timer", ".target", ".path", ".mount", ".automount",
                        ".swap", ".slice", ".scope", ".device")
# A file in /etc/systemd/system overrides the packaged unit of the same name in
# /lib/systemd/system, so these would silently replace (or, with delete: true,
# stop) a distro service. Not exhaustive - the obvious ones on our hosts.
SYSTEMD_RESERVED_NAMES = ("nginx", "apache2", "php*-fpm", "redis", "redis-server", "redis-sentinel",
                          "mysql", "mysqld", "mariadb", "postgresql", "mongod", "rabbitmq-server",
                          "docker", "containerd", "ssh", "sshd", "cron", "supervisor", "ufw",
                          "networking", "dbus", "salt-minion", "salt-master", "systemd-*")


def _unit_name(raw, where, reserved_check=True):
    """Validated unit name without the `.service` suffix."""
    if not isinstance(raw, str) or not raw:
        raise ValueError("{}: `name` must be a non-empty string, got {!r}".format(where, raw))
    name = raw[:-len(".service")] if raw.endswith(".service") else raw
    if name.endswith(_OTHER_UNIT_SUFFIXES):
        raise ValueError("{}: `name` {!r} - only .service units are supported".format(where, raw))
    if not _UNIT_NAME_RE.fullmatch(name):
        raise ValueError("{}: invalid unit `name` {!r} - allowed characters are [A-Za-z0-9:_.-] "
                         "(an unresolved placeholder left braces in it?)".format(where, raw))
    if reserved_check and any(fnmatch.fnmatchcase(name, pattern) for pattern in SYSTEMD_RESERVED_NAMES):
        raise ValueError("{}: unit `name` {!r} is a distro service name - a file in {} would "
                         "override the packaged unit; pick another name".format(where, name, SYSTEMD_UNIT_DIR))
    return name


def systemd_plan(systemd, instance_name, user=None):
    """Validated units of one instance, in pillar order: [{key, name (no
    .service suffix), scope ("system"|"user"), user (name for user units, else
    None), path, delete, sections}]. `user` is the instance's settings["user"]
    mapping; a `scope: user` unit belongs to it. [] when systemd.manage is false
    or there are no units. Each unit is merge(systemd.defaults, unit); `{unit}`
    (the key) is filled in `name`, then `{unit}` and `{unit_name}` in the
    sections. A unit that isn't `delete: true` needs Service.ExecStart.

    Old-shape keys (systemd.Unit/Service/Install/unit) are reported by
    compat.py before this runs; here they are just unknown keys."""
    systemd = block_settings(systemd, "instance {}: systemd".format(instance_name), SYSTEMD_KEYS)
    if not flag(systemd, "manage", True, "instance {}: systemd".format(instance_name)):
        return []
    defaults = block_settings(systemd.get("defaults"), "systemd:defaults", SYSTEMD_DEFAULTS_KEYS)
    units = systemd.get("units")
    units = {} if units is None else units
    if not isinstance(units, dict):
        raise ValueError("systemd.units must be a keyed map, got {!r}".format(units))

    result, seen = [], {}
    for key, unit in units.items():
        check_map_key("systemd.units", key)
        where = "instance {}: systemd.units.{}".format(instance_name, key)
        unit = {} if unit is None else unit
        if not isinstance(unit, dict):
            raise ValueError("{}: must be a mapping, got {!r}".format(where, unit))
        _check_unknown_keys("systemd.units", key, unit, SYSTEMD_UNIT_KEYS)
        delete = flag(unit, "delete", False, where)
        merged = merge(defaults, unit)
        settle = merged.get("settle", 5)
        if isinstance(settle, bool) or not isinstance(settle, (int, float)) or not 0 <= settle <= 300:
            raise ValueError("{}: `settle` must be 0..300 seconds, got {!r}".format(where, settle))
        scope = merged.get("scope", "system")
        if scope not in SYSTEMD_SCOPES:
            raise ValueError("{}: `scope` must be \"system\" or \"user\", got {!r}".format(where, scope))
        user_name = None
        if scope == "user":
            user_name = (user or {}).get("name")
            if not user_name or user_name == "root":
                raise ValueError("{}: scope: user needs a non-root instance user (set user.name)".format(where))
        name = _unit_name(deep_format(merged.get("name"), {"unit": key}), where, reserved_check=scope == "system")
        if (scope, name) in seen:
            raise ValueError("instance {}: systemd.units.{} and systemd.units.{} both name unit {}.service"
                             .format(instance_name, seen[(scope, name)], key, name))
        seen[(scope, name)] = key
        sections = {}
        for section in SYSTEMD_SECTIONS:
            value = merged.get(section)
            if value is None or value == {}:
                continue
            if not isinstance(value, dict):
                raise ValueError("{}: {} must be a mapping, got {!r}".format(where, section, value))
            sections[section] = deep_format(value, {"unit": key, "unit_name": name})
        if not delete:
            if scope == "user":
                service = sections.get("Service") or {}
                for forbidden in ("User", "Group"):
                    if forbidden in service:
                        raise ValueError("{}: Service.{} is meaningless in a user manager - remove it "
                                         "(scope: user runs as the instance user)".format(where, forbidden))
                wanted = (sections.get("Install") or {}).get("WantedBy")
                if "multi-user.target" in (wanted if isinstance(wanted, (list, tuple)) else [wanted]):
                    raise ValueError("{}: Install.WantedBy multi-user.target does not exist in a user manager - "
                                     "set Install.WantedBy: default.target (e.g. in systemd.defaults of a "
                                     "user-scope preset)".format(where))
            exec_start = (sections.get("Service") or {}).get("ExecStart")
            if isinstance(exec_start, (list, tuple)):
                exec_start = " ".join(str(e) for e in exec_start)
            if not exec_start or not str(exec_start).strip():
                raise ValueError("{}: Service.ExecStart is missing/empty - set it, mark the unit "
                                 "`delete: true`, or set systemd.manage: false".format(where))
            # appsvc-unit starts any unit that isn't active: a oneshot that
            # exits (no RemainAfterExit) would run again on every apply.
            service = sections.get("Service") or {}
            remain = service.get("RemainAfterExit")
            if str(service.get("Type", "")).strip() == "oneshot" and not (
                    remain is True or str(remain).strip().lower() in ("yes", "true", "on", "1")):
                raise ValueError("{}: Service.Type oneshot needs Service.RemainAfterExit: \"yes\" - "
                                 "without it the unit is inactive after its run and every apply "
                                 "would start (run) it again".format(where))
        unit_dir = "{}/.config/systemd/user".format(user_home(user)) if scope == "user" else SYSTEMD_UNIT_DIR
        result.append({"key": key, "name": name, "scope": scope, "user": user_name, "delete": delete,
                       "settle": settle, "sections": sections, "path": "{}/{}.service".format(unit_dir, name)})
    return result


def check_unit_names(plans):
    """Fail when two instances manage (define or delete) the same unit name.
    `plans` is {instance: systemd_plan(...)}. Unit names are host-global while
    state IDs are per instance, so Salt itself would not notice two instances
    fighting over one unit file."""
    owners = {}
    for instance, units in plans.items():
        for unit in units:
            identity = (unit.get("scope", "system"), unit.get("user"), unit["name"])
            owners.setdefault(identity, []).append("{}:{}".format(instance, unit["key"]))
    clashes = {ident: who for ident, who in owners.items() if len(who) > 1}
    if clashes:
        raise ValueError("systemd unit names used by more than one instance: " + "; ".join(
            "{}{}.service <- {}".format("user {}: ".format(ident[1]) if ident[0] == "user" else "",
                                        ident[2], ", ".join(who))
            for ident, who in sorted(clashes.items(), key=lambda kv: (kv[0][0], kv[0][1] or "", kv[0][2]))))
