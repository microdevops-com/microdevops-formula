#!pyobjects
# vim: set ft=python:

import shlex

from salt://appsvc/lib/systemd.py import render_unit, systemd_plan

# One unit per `systemd.units.<unit>` entry (lib/systemd.py:systemd_plan validates
# and resolves names), system scope (/etc/systemd/system) or user scope
# (~/.config/systemd/user of the instance user). Presets decide unit content,
# this block only renders the file and hands activation to the appsvc-unit
# script (files/scripts/appsvc_unit), run straight from salt:// by cmd.script:
# `mark` records a restart intent, `reconcile` does daemon-reload / enable /
# restart|start. Nothing is installed on the host.
# For `delete: true` it stops and removes the unit. Units dropped from pillar
# are left alone (not managed); deleting one is explicit.

SCRIPT = "salt://appsvc/files/scripts/appsvc_unit/appsvc_unit.py"


def _script(state_id, command, **kwargs):
    """cmd.script of SCRIPT with `command` as its arguments, stateful, with a
    --dry-run twin for test=True. The arguments ride in `name` on purpose: under
    test=True Salt swaps `name` for test_name and re-derives the arguments from
    it - an explicit `args=` would make the dry run execute the real command.
    `source` is explicit so the file reference stays a clean salt:// path.
    cwd: cmd.script writes its temp copy into cwd (default /tmp) and execs it,
    which fails on a noexec /tmp; /var/tmp is where salt-ssh itself runs from."""
    flags, verb_args = command
    Cmd.script(state_id,
               name="{} {}{}".format(SCRIPT, flags, verb_args),
               source=SCRIPT, cwd="/var/tmp",
               stateful=[{"test_name": "{} {}--dry-run {}".format(SCRIPT, flags, verb_args)}],
               **kwargs)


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
            _script(sid + "_delete", (flags, "delete {} --path {}".format(unit_arg, shlex.quote(unit["path"]))))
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

        _script(sid + "_mark", (flags, "mark " + unit_arg),
                # pyobjects (Salt 3006) only converts its own REQUISITES to dicts and
                # onchanges_any is not among them, so call each ref ourselves.
                onchanges_any=[ref() for ref in [File(sid + "_unit")] + list(watch or [])])

        _script(sid + "_reconcile", (flags, "reconcile " + unit_arg),
                # `watch` again here, as plain require: _mark records ANY change
                # (onchanges_any tolerates a failed sibling), but activation must
                # wait until every input succeeded - the marker survives until then.
                require=[File(sid + "_unit"), Cmd(sid + "_mark")]
                        + list(watch or []) + list(require or []))
        reconciled.append(Cmd(sid + "_reconcile"))

    return reconciled or None
