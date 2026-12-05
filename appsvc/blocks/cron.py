# vim: set ft=python:

from salt://appsvc/lib/app.py import normalize_cron

def cron(plan, prefix, settings):
    """Manage crontab entries from `settings["cron"]` (a keyed map). Entries
    are tagged with a Salt `identifier` (appsvc_<instance>_<key>). Removing an
    entry from pillar does NOT remove it from the crontab: set `absent: true`.
    Adds cron.present / cron.absent states only; returns nothing."""
    user_name = (settings.get("user") or {}).get("name", "root")
    sid = "_".join(prefix + ["cron"])

    for key, fn, kwargs in normalize_cron(settings.get("cron"), prefix[-1], user_name):
        state_id = sid + "_" + key
        if fn == "present":
            plan.add("cron.present", state_id, **kwargs)
        else:
            plan.add("cron.absent", state_id, **kwargs)
