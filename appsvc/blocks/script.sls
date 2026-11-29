#!pyobjects
# vim: set ft=python:

def run_script(state_id, script, args, **kwargs):
    """Cmd.script `salt://appsvc/files/scripts/<script>` with `args` (an
    already shell-quoted string). The arguments ride in `name` on purpose:
    under test=True Salt swaps `name` for test_name and re-derives the
    arguments from it - an explicit `args=` would make the dry run execute the
    real command. Salt renders the helper's shebang with its target Python
    (template=jinja renders the whole file: keep Jinja out of the helpers'
    source, enforced by tests/test_scripts.py).
    Stage the script in /var/tmp for hosts with a noexec /tmp. Every helper
    accepts a trailing --dry-run."""
    source = "salt://appsvc/files/scripts/" + script
    Cmd.script(state_id,
               name="{} {}".format(source, args),
               source=source, template="jinja", cwd="/var/tmp",
               stateful=[{"test_name": "{} {} --dry-run".format(source, args)}],
               **kwargs)
