#!pyobjects
# vim: set ft=python:

from salt://appsvc/lib/web.py import render_logrotate

def logrotate(prefix, plan):
    """Reconcile the instance's logrotate file from the planned log paths."""
    if plan is None:
        return

    sid = "_".join(prefix + ["logrotate"])
    path = "/etc/logrotate.d/appsvc-{}".format(prefix[-1])

    if not plan["stanzas"]:
        File.absent(sid, name=path)
        return

    # check_cmd validates the candidate file before it replaces the live one:
    # a broken logrotate.d entry would stop rotation for the whole host.
    File.managed(sid, name=path, contents=render_logrotate(plan, prefix[-1]),
                 user="root", group="root", mode="644",
                 check_cmd="/usr/sbin/logrotate -d")
