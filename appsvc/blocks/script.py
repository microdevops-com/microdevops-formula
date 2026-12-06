# vim: set ft=python:

import shlex

def run_script(plan, state_id, script, args, **kwargs):
    """cmd.script `salt://appsvc/files/scripts/<script>` with `args` (an
    already shell-quoted string). The arguments ride in `name` on purpose:
    under test=True Salt swaps `name` for test_name and re-derives the
    arguments from it - an explicit `args=` would make the dry run execute the
    real command. Salt renders the helper's shebang with its target Python
    (template=jinja renders the whole file: keep Jinja out of the helpers'
    source, enforced by tests/test_scripts.py).
    Stage the script in /var/tmp for hosts with a noexec /tmp. Every helper
    accepts a trailing --dry-run."""
    source = "salt://appsvc/files/scripts/" + script
    plan.add("cmd.script", state_id,
             name="{} {}".format(source, args),
             source=source, template="jinja", cwd="/var/tmp",
             stateful=[{"test_name": "{} {} --dry-run".format(source, args)}],
             **kwargs)


STAGED_ROOT = "/etc/appsvc/staged"


def staged_path(live):
    """Where a config for `live` is rendered before it goes live (ADR 0025)."""
    return STAGED_ROOT + live


def activate_staged(plan, state_id, live, test, reload, link=None, **kwargs):
    """cmd.script appsvc_activate: put `staged_path(live)` live, run `test`,
    then `reload`; roll back on failure. Always runs and decides itself, so a
    failed activation is retried on the next apply. `require` in `kwargs`
    must name the staged file's state."""
    parts = ["--staged", staged_path(live), "--live", live]
    if link:
        parts += ["--link", link]
    parts += ["--test", test, "--reload", reload]
    run_script(plan, state_id, "appsvc_activate/appsvc_activate.py", " ".join(shlex.quote(p) for p in parts),
               **kwargs)
