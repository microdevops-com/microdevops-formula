# vim: set ft=python:

def render_logrotate(plan, instance_name):
    """logrotate.d body for logrotate_plan's output."""
    opts = plan["options"]
    lines = ["# Managed by salt (appsvc instance {}) - do not edit.".format(instance_name)]
    for stanza in plan["stanzas"]:
        lines.append("")
        lines.extend(stanza["paths"][:-1])
        lines.append(stanza["paths"][-1] + " {")
        lines += [
            "    " + opts["frequency"],
            "    rotate {}".format(opts["rotate"]),
            "    missingok",
            "    notifempty",
            "    compress",
            "    delaycompress",
            "    create {} {} {}".format(opts["mode"], opts["user"], opts["group"]),
            "    sharedscripts",
            "    postrotate",
            "        " + stanza["postrotate"],
            "    endscript",
            "}",
        ]
    return "\n".join(lines) + "\n"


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
