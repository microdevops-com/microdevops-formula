#!pyobjects
# vim: set ft=python:

import shlex

from salt://appsvc/lib/systemd.py import render_unit, systemd_plan
from salt://appsvc/blocks/script.sls import run_script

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


def systemd_unit(prefix, settings, watch=None, require=None):
    """Render the unit file of every unit and keep it enabled & running; every
    unit restarts when its file or anything in `watch` (the dispatcher's
    `changed` list) changes. A `delete: true` unit is disabled, stopped and its
    file removed, once. Returns the
    _reconcile refs of the kept units (for commands(post)), or None."""

    reconciled = []
    for unit in systemd_plan(settings.get("systemd"), prefix[-1], settings.get("user")):
        sid = "_".join(prefix + ["systemd", unit["key"]])
        service = unit["name"] + ".service"
        flags = "--user {} ".format(shlex.quote(unit["user"])) if unit["scope"] == "user" else ""
        unit_arg = shlex.quote(service)

        if unit["delete"]:
            run_script(sid + "_delete", SCRIPT,
                       "{}delete {} --path {}".format(flags, unit_arg, shlex.quote(unit["path"])))
            continue

        if unit["scope"] == "user":
            owner = dict(user=unit["user"], group=(settings.get("user") or {}).get("group") or unit["user"],
                         makedirs=True)
        else:
            owner = dict(user="root", group="root")
        File.managed(sid + "_unit",
                     name=unit["path"],
                     contents=render_unit(unit["sections"]),
                     mode="644", **owner)

        run_script(sid + "_mark", SCRIPT, flags + "mark " + unit_arg,
                # pyobjects (Salt 3006) only converts its own REQUISITES to dicts and
                # onchanges_any is not among them, so call each ref ourselves.
                onchanges_any=[ref() for ref in [File(sid + "_unit")] + list(watch or [])])

        run_script(sid + "_reconcile", SCRIPT,
                   "{}reconcile {} --settle {:g}".format(flags, unit_arg, unit["settle"]),
                # `watch` again here, as plain require: _mark records ANY change
                # (onchanges_any tolerates a failed sibling), but activation must
                # wait until every input succeeded - the marker survives until then.
                require=[File(sid + "_unit"), Cmd(sid + "_mark")]
                        + list(watch or []) + list(require or []))
        reconciled.append(Cmd(sid + "_reconcile"))

    return reconciled or None
