# vim: set ft=python:

from salt://appsvc/lib/web.py import render_logrotate

def logrotate(plan, prefix, rotation):
    """Reconcile the instance's logrotate file from the planned log paths."""
    if rotation is None:
        return

    sid = "_".join(prefix + ["logrotate"])
    path = "/etc/logrotate.d/appsvc-{}".format(prefix[-1])

    if not rotation["stanzas"]:
        plan.add("file.absent", sid, name=path)
        return

    # check_cmd validates the candidate file before it replaces the live one:
    # a broken logrotate.d entry would stop rotation for the whole host.
    plan.add("file.managed", sid, name=path, contents=render_logrotate(rotation, prefix[-1]),
             user="root", group="root", mode="644",
             check_cmd="/usr/sbin/logrotate -d")
