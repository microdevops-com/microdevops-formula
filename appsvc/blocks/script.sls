#!pyobjects
# vim: set ft=python:

# The one way the formula runs its own helper scripts (files/scripts/appsvc_*):
# straight from salt:// with cmd.script, in stateful mode (the script prints one
# JSON object: {"changed": ..., "comment": ...}), with a --dry-run twin for
# test=True. Nothing is installed on the host.


def run_script(state_id, script, args, **kwargs):
    """Cmd.script `salt://appsvc/files/scripts/<script>` with `args` (an
    already shell-quoted string). The arguments ride in `name` on purpose:
    under test=True Salt swaps `name` for test_name and re-derives the
    arguments from it - an explicit `args=` would make the dry run execute the
    real command. `source` is explicit so the file reference stays a clean
    salt:// path. cwd: cmd.script writes its temp copy into cwd (default /tmp)
    and execs it, which fails on a noexec /tmp; /var/tmp is where salt-ssh
    itself runs from. Every script accepts a trailing --dry-run."""
    source = "salt://appsvc/files/scripts/" + script
    Cmd.script(state_id,
               name="{} {}".format(source, args),
               source=source, cwd="/var/tmp",
               stateful=[{"test_name": "{} {} --dry-run".format(source, args)}],
               **kwargs)
