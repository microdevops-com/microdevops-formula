# vim: set ft=python:

import shlex

from salt://appsvc/blocks/script.py import run_script
from salt://appsvc/lib/core.py import user_owner

# One unit per `systemd.units.<unit>` entry (lib/systemd.py:systemd_plan validates
# and resolves names), system scope (/etc/systemd/system) or user scope
# (~/.config/systemd/user of the instance user). Presets decide unit content,
# this block only renders the file and hands activation to the appsvc-unit
# script (files/scripts/appsvc_unit), run straight from salt:// by cmd.script:
# `mark` records a restart intent, `reconcile` does daemon-reload / enable /
# restart|start and fails unless the unit is healthy `settle` seconds later.
# Nothing is installed on the host.
# For `delete: true` it stops and removes the unit. Units dropped from pillar
# are left alone (not managed); deleting one is explicit.

SCRIPT = "appsvc_unit/appsvc_unit.py"


def render_unit(sections):
    """Render an INI-style systemd unit from an ordered {section: {key: value}}
    mapping. A list value produces one `key=item` line per item (repeatable
    directives, e.g. multiple `After=`)."""
    lines = []
    for section, options in sections.items():
        lines.append("[{}]".format(section))
        for key, value in options.items():
            for item in (value if isinstance(value, list) else [value]):
                lines.append("{}={}".format(key, item))
        lines.append("")
    return "\n".join(lines).rstrip("\n") + "\n"


def systemd_unit(plan, prefix, settings, units, watch=None, require=None, account=()):
    """Render the unit file of every unit and keep it enabled & running; every
    unit restarts when its file or anything in `watch` (the dispatcher's
    `changed` list) changes. A `delete: true` unit is disabled, stopped and its
    file removed, once. `units` is the instance's lib/systemd.py:systemd_plan.
    Returns the _reconcile refs of kept units and the _delete refs (for
    commands(post): a failed teardown stops them), or None."""

    reconciled = []
    for unit in units:
        sid = "_".join(prefix + ["systemd", unit["key"]])
        service = unit["name"] + ".service"
        flags = "--user {} ".format(shlex.quote(unit["user"])) if unit["scope"] == "user" else ""
        unit_arg = shlex.quote(service)

        if unit["delete"]:
            run_script(plan, sid + "_delete", SCRIPT,
                       "{}delete {} --path {}".format(flags, unit_arg, shlex.quote(unit["path"])))
            reconciled.append(("cmd", sid + "_delete"))
            continue

        if unit["scope"] == "user":
            _, user_group = user_owner(settings.get("user"))
            owner = dict(user=unit["user"], group=user_group, makedirs=True)
            if account:
                owner["require"] = list(account)
        else:
            owner = dict(user="root", group="root")
        plan.add("file.managed", sid + "_unit",
                 name=unit["path"],
                 contents=render_unit(unit["sections"]),
                 mode="644", **owner)

        run_script(plan, sid + "_mark", SCRIPT, flags + "mark " + unit_arg,
                   onchanges_any=[("file", sid + "_unit")] + list(watch or []))

        run_script(plan, sid + "_reconcile", SCRIPT,
                   "{}reconcile {} --settle {:g}".format(flags, unit_arg, unit["settle"]),
                   # `watch` again here, as plain require: _mark records ANY change
                   # (onchanges_any tolerates a failed sibling), but activation must
                   # wait until every input succeeded - the marker survives until then.
                   require=[("file", sid + "_unit"), ("cmd", sid + "_mark")]
                           + list(watch or []) + list(require or []))
        reconciled.append(("cmd", sid + "_reconcile"))

    return reconciled or None
