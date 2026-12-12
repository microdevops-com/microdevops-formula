# vim: set ft=python:

from salt://appsvc/lib/core.py import _check_unknown_keys, check_map_key, flag, user_owner


CRON_KEYS = ("schedule", "cmd", "user", "comment", "disabled", "absent")
CRON_SPECIALS = ("@reboot", "@yearly", "@annually", "@monthly", "@weekly",
                 "@daily", "@midnight", "@hourly")
CRON_FIELDS = ("minute", "hour", "daymonth", "month", "dayweek")


def cron_identifier(instance_name, key):
    """Salt cron `identifier`, unique across instances sharing a crontab."""
    return "appsvc_{}_{}".format(instance_name, key)


def cron_schedule_kwargs(schedule):
    """`{"special": "@daily"}` for one @-token, or minute/hour/daymonth/month/
    dayweek for five whitespace-separated fields. Raises ValueError otherwise
    (including a single non-@ token or an unknown @special)."""
    parts = schedule.split() if isinstance(schedule, str) else []
    if len(parts) == 1 and parts[0].startswith("@"):
        if parts[0] not in CRON_SPECIALS:
            raise ValueError("cron schedule {!r}: unknown special, valid: {}".format(
                schedule, ", ".join(CRON_SPECIALS)))
        return {"special": parts[0]}
    if len(parts) == 5:
        return dict(zip(CRON_FIELDS, parts))
    raise ValueError("cron schedule {!r}: expected five fields or one @special "
                     "({})".format(schedule, ", ".join(CRON_SPECIALS)))


def normalize_cron(cron, instance_name, default_user):
    """Turn the `cron` keyed map into an ordered list of
    `(key, function_name, kwargs)` for Cron.present / Cron.absent.

    `cmd` and `schedule` are required unless `absent: true`, which only needs
    the user and identifier. An absent entry's schedule selects only the kind
    of job: an @special removes just that special job, five fields remove the
    ordinary job by identifier whatever its time fields (cron.absent does not
    match times). Without a schedule, cover both ordinary and special jobs.
    `disabled: true` -> commented=True. Raises ValueError on a bad key,
    unknown keys, or missing cmd/schedule."""
    if not cron:
        return []
    if not isinstance(cron, dict):
        raise ValueError("cron must be a keyed map, got {!r}".format(cron))
    result = []
    for key, item in cron.items():
        check_map_key("cron", key)
        if not isinstance(item, dict):
            raise ValueError("cron:{}: must be a mapping, got {!r}".format(key, item))
        _check_unknown_keys("cron", key, item, CRON_KEYS)
        kwargs = {"user": item.get("user", default_user),
                  "identifier": cron_identifier(instance_name, key)}
        if item.get("cmd"):
            kwargs["name"] = item["cmd"]
        if flag(item, "absent", False, "cron:{}".format(key)):
            schedule = item.get("schedule")
            if schedule:
                special = cron_schedule_kwargs(schedule).get("special")
                result.append((key, "absent", dict(kwargs, special=special)))
            else:
                result.append((key, "absent", kwargs))
                for special in CRON_SPECIALS:
                    result.append((key + special, "absent", dict(kwargs, special=special)))
            continue
        for required in ("cmd", "schedule"):
            if not item.get(required):
                raise ValueError("cron:{}: `{}` is required (unless `absent: true`)".format(key, required))
        kwargs.update(cron_schedule_kwargs(item["schedule"]))
        if item.get("comment"):
            kwargs["comment"] = item["comment"]
        if flag(item, "disabled", False, "cron:{}".format(key)):
            kwargs["commented"] = True
        result.append((key, "present", kwargs))
    return result


def check_cron_identifiers(instances):
    """Fail when two entries of different instances get one Salt cron
    `identifier` in one crontab (same user): instance `a_b` entry `c` and
    instance `a` entry `b_c` are both appsvc_a_b_c, so each apply would rewrite,
    and `absent: true` remove, the other's job. `instances` is {name: expanded
    settings}, all of them: a filtered-out instance shares the host. The
    identifier format stays: existing crontab lines carry it."""
    owners = {}
    for instance, settings in instances.items():
        user_name = (settings.get("user") or {}).get("name", "root")
        for key, _, kwargs in normalize_cron(settings.get("cron"), instance, user_name):
            entry = "{} (cron:{})".format(instance, key.split("@")[0])   # absent: one key, many specials
            who = owners.setdefault((kwargs["user"], kwargs["identifier"]), [])
            if entry not in who:
                who.append(entry)
    clashes = sorted((ident, who) for ident, who in owners.items() if len(who) > 1)
    if clashes:
        raise ValueError("cron identifiers used by more than one instance: " + "; ".join(
            "{} for user {}: {} - rename one entry".format(ident, user, " and ".join(who))
            for (user, ident), who in clashes))


def cron(plan, prefix, settings, require=()):
    """Manage crontab entries from `settings["cron"]` (a keyed map). Entries
    are tagged with a Salt `identifier` (appsvc_<instance>_<key>). Removing an
    entry from pillar does NOT remove it from the crontab: set `absent: true`.
    Adds cron.present / cron.absent states only; returns nothing."""
    user_name, _ = user_owner(settings.get("user"))
    sid = "_".join(prefix + ["cron"])

    for key, fn, kwargs in normalize_cron(settings.get("cron"), prefix[-1], user_name):
        state_id = sid + "_" + key
        if require and kwargs["user"] == user_name:
            kwargs = dict(kwargs, require=list(require))
        if fn == "present":
            plan.add("cron.present", state_id, **kwargs)
        else:
            plan.add("cron.absent", state_id, **kwargs)
